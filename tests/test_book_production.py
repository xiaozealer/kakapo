"""Run the actual queue, local score, preview renderer and project writer on disposable recordings."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo import books
from kakapo.runtime import manifest, plugins_cli, registry
from kakapo.studio import book_production
from kakapo.studio.books_api import WorkflowSelection
from kakapo.studio.narration import line_request
from tests.chapter_fixture import rows
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_conversation_score import book as book  # noqa: F401
from tests.test_conversation_score import project, speech, stems


def installed(workspace, platform=None):
    fixture = Path(__file__).parent / "fixtures" / "book-workflow"
    plugins_cli.install(fixture, workspace, replace=True)
    return registry.Registry(platform=platform, workspace=workspace)


def test_workflow_cli_needs_no_worker(tmp_path, capsys):
    fixture = str(Path(__file__).parent / "fixtures" / "book-workflow")
    for args in (["check", fixture, "--run"], ["add", fixture, "--setup"], ["setup", "example.production"]):
        assert plugins_cli.main(["--workspace", str(tmp_path), *args]) == 0
        output = capsys.readouterr().out
        assert "workflow" in output and "add --run" not in output


def job(book, monkeypatch, *, chapters=(1,), preview=False, layers=None, brief="", director=None, generate=None, split=None, cast=None,
        plugin="example.production", plugins=None):
    monkeypatch.setattr(book_production, "Director", lambda: book.model)
    flow = book.workflow
    flow.plans.registry = plugins or installed(flow.engine.root)
    exports = []
    runner = flow.runner = books.Runner(
        flow.shelf, split, generate, line_request, lambda: list(flow.engine.bank), flow.engine.narrator,
        export=lambda b, n, *a: exports.append(n), direct_chapter=director, cast=cast)
    selection = WorkflowSelection(id=plugin, preview=preview, layers=layers or ["music", "effects", "ambience"], brief=brief)
    runner.start(book.bid, list(chapters), runner.STEPS, production=book_production.Production(book, selection))
    runner.thread.join(20)
    return runner.view(), exports


def test_audition_then_full_book_existing_takes_and_repeat(book, monkeypatch):
    initial = [speech(book, n) for n in (1, 2)]
    state, exports = job(book, monkeypatch, preview=True)
    assert state["state"] == "done", state
    assert not exports and not stems(book)
    a, b, backing = state["reports"][0]["audio"]
    assert a["bytes"] != b["bytes"] and backing["bytes"].startswith(b"RIFF")
    state, exports = job(book, monkeypatch, chapters=(1, 2))
    assert state["state"] == "done", state
    assert exports == [1, 2] and len(state["reports"]) == 2
    for n in (1, 2):
        # The fake model claims a door slammed, which is nowhere in this chapter.
        assert set(stems(book, n)) == {"ambience", "music"}
    before = set(project(book).clips)
    state, _ = job(book, monkeypatch)
    assert state["state"] == "done" and set(project(book).clips) == before
    assert [speech(book, n) for n in (1, 2)] == initial


def test_unfamiliar_text_mood_preview_resume_and_layer_scope(book, monkeypatch):
    shelf = book.workflow.shelf
    text = [f"地図にはまだ島がない。{i}" for i in range(11)]
    shelf.save_lines(book.bid, 1, [dict(text=s, label="NARRATOR", voice="Host") for s in text])
    calls = []

    def direct(talk, nums, stop, bid, n, brief):
        assert brief == "Understated" and talk[0]["text"] == text[0]
        return {str(i): dict(sheet={"mood": "happy"}, mood="happy", mood2="sad", mood_mix=.2, mood_strength=.4) for i in nums}

    def generate(req, name):
        assert req["mood_strength"] == .4 and req["mood_mix"] == .2 and req["mood2"] == "sad"
        calls.append(req["text"])
        path = f"studio/cache/sp_generated_{len(calls)}.wav"
        sf.write(book.workflow.engine.root / path, .1 * np.sin(np.arange(24000) * (.06 + .01 * len(calls))), 24000)
        return dict(path=path, dur=1)

    opts = dict(director=direct, generate=generate, layers=["ambience"])
    state, _ = job(book, monkeypatch, preview=True, brief="Understated", **opts)
    assert state["state"] == "done", state
    assert calls == text[:8] and not stems(book) and not rows(book)[8]["res"]
    changed, _ = job(book, monkeypatch, preview=True, brief="Different", **opts)
    assert changed["state"] == "failed" and "same speech" in changed["error"]
    state, _ = job(book, monkeypatch, brief="Different", **opts)
    assert state["state"] == "failed" and "same speech" in state["error"]
    state, _ = job(book, monkeypatch, brief="Understated", **opts)
    assert state["state"] == "done", state
    assert calls == text and stems(book) == ["ambience"]


def test_protected_later_chapter_prevents_all_changes(book, monkeypatch):
    p = project(book, 2)
    p.extra["approved"] = True
    book.store.save(p)
    state, exports = job(book, monkeypatch, chapters=(1, 2))
    assert state["state"] == "failed" and not exports and not stems(book)


def test_pause_during_scoring_never_publishes_partial_layers(book, monkeypatch):
    def pause(*a, **kw):
        book.workflow.runner.pause()
        return {}

    book.model.ask = pause
    state, exports = job(book, monkeypatch)
    assert state["state"] == "paused" and not exports and not stems(book)


@pytest.mark.parametrize("platform", ["linux-x86_64", "windows-x86_64", "darwin-arm64"])
def test_workflow_and_its_guidance_are_discovered_together(platform, tmp_path):
    from kakapo.studio.conversation import skills

    assert not registry.Registry(platform=platform, installed=False).get("example.production")
    plugins = installed(tmp_path, platform)
    plugin = plugins.get("example.production")
    assert plugin.source == "installed" and plugin.manifest.book_workflow and not plugin.manifest.variants
    assert plugin.id + ":produce" in skills.catalog(plugins.plugins())
    assert plugin.id + ":produce" not in skills.catalog([])


def test_data_only_plugin_owns_the_job_without_bundled_workflow(book, monkeypatch, tmp_path):
    folder = tmp_path / "plugins" / "local.quiet"
    folder.mkdir(parents=True)
    sample = """[plugin]
id = "local.quiet"
name = "Quiet"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "Only ambience"
zh = "仅环境声"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[book_workflow]
title_zh = "安静"
steps = ["score"]
layers = ["ambience"]
"""
    (folder / "plugin.toml").write_text(sample, encoding="utf8")
    plugins = registry.Registry(bundled=tmp_path / "empty", installed=folder.parent)
    assert not plugins.problems
    assert not plugins.get("example.production")
    opts = dict(plugins=plugins, plugin="local.quiet")
    state, exports = job(book, monkeypatch, layers=["ambience"], **opts)
    assert state["state"] == "done" and state["steps"] == ["score"]
    assert not exports and stems(book) == ["ambience"] and not project(book).extra.get("voice_pan")
    with pytest.raises(ValueError, match="workflow"):
        job(book, monkeypatch, layers=["effects"], **opts)
    with pytest.raises(ValueError, match="workflow"):
        job(book, monkeypatch, plugins=plugins)
    for bad in ('run="shell"', 'provider="custom"', 'preview_lines=30', 'book="text"'):
        with pytest.raises(manifest.ManifestError):
            manifest.parse(manifest.tomllib.loads(sample + bad))
    for bad in ('"score","generate"', '"cast","score"', '"score","score"', '"unknown"'):
        with pytest.raises(manifest.ManifestError):
            manifest.parse(manifest.tomllib.loads(sample.replace('"score"', bad)))


def test_new_epub_spans_windows_and_places_verified_effects(book, monkeypatch, tmp_path):
    from tests.test_cinematic_evidence import director_says
    from tests.test_ebook import make_epub

    epub = tmp_path / "ports.epub"
    sentences = [f"Entry {i}. A chime tinkled." for i in range(22)]
    make_epub(epub, {"day.xhtml": ("<h1>Travel log</h1>" + "".join(f"<p>{s}</p>" for s in sentences), "")})
    book.bid = book.workflow.shelf.add(epub, epub.name)["id"]
    book.model.ask = director_says("bell", quote="tinkled")
    generated = []

    def split(text, *args):
        assert all(s in text for s in sentences)
        return [dict(label="NARRATOR", text=s, voice="Host") for s in sentences], "llm"

    def generate(req, name):
        generated.append(req["text"])
        path = f"studio/cache/sp_log_{len(generated)}.wav"
        sf.write(tmp_path / path, .1 * np.sin(np.arange(24000) * (.05 + .005 * len(generated))), 24000)
        return dict(path=path, dur=1)

    options = dict(generate=generate, split=split, layers=["effects"])
    state, _ = job(book, monkeypatch, **options)
    assert state["state"] == "done", state
    assert generated == sentences
    assert state["reports"][0]["passages"] == 2
    assert state["reports"][0]["added"] == 2 and stems(book) == ["effects"]
    saved = project(book)
    layer = next(t for t in saved.tracks if t.extra.get("layer") == "effects")
    hits = [book.store.times(saved)[cid][0] for cid in layer.clips]
    assert 0 < hits[0] < 1 and hits[1] > 20
    state, _ = job(book, monkeypatch, **options)
    assert state["state"] == "done" and state["reports"][0]["added"] == 0
    assert generated == sentences


def test_partial_chapter_reuses_one_take_and_directs_only_fresh_lines(book, monkeypatch):
    shelf = book.workflow.shelf
    old = rows(book)[0]
    shelf.save_lines(book.bid, 1, [old, dict(label="New", text="You came back.", voice="Host"),
                                   dict(label="NARRATOR", text="Silence.", voice="Host", mood="sad",
                                        req=line_request(dict(text="Silence.", voice="Host", mood="sad")))])
    directed = []
    made = []

    def direct(talk, nums, stop, bid, n, brief):
        directed.extend(nums)
        return {str(i): dict(sheet={"mood": "happy"}, mood="happy") for i in nums}

    def generate(req, name):
        made.append((req["voice"], req["mood"]))
        path = f"studio/cache/sp_fresh_{len(made)}.wav"
        sf.write(book.workflow.engine.root / path, .1 * np.sin(np.arange(24000) * (.04 + .03 * len(made))), 24000)
        return dict(path=path, dur=1)

    state, _ = job(book, monkeypatch, director=direct, generate=generate, cast=lambda *a, **kw: {"New": "Guest"})
    assert state["state"] == "done", state
    assert directed == [2] and made == [("Guest", "happy"), ("Host", "sad")], state
    assert rows(book)[0]["res"] == old["res"]


def test_bad_chapter_does_not_hide_a_successful_later_export(book, monkeypatch):
    book.workflow.shelf.save_lines(book.bid, 1, [dict(text="Unrecorded.", voice="Host", label="NARRATOR")])

    def missing(*args):
        raise ValueError("Cannot read this line")

    state, exports = job(book, monkeypatch, chapters=(1, 2), generate=missing)
    assert state["state"] == "failed" and exports == [2]
    assert state["reports"][0]["error"] and state["reports"][1]["added"]
    assert not stems(book) and stems(book, 2)


def test_edit_during_score_keeps_the_edit_and_publishes_no_layers(book, monkeypatch):
    def edit(*args, **kwargs):
        book.workflow.shelf.update(book.bid, title="Revised title")
        return {}

    book.model.ask = edit
    state, exports = job(book, monkeypatch)
    assert state["state"] == "failed" and "changed" in state["error"]
    assert not exports and not stems(book)


def test_changing_direction_method_drops_previous_mood_controls():
    for answer in (dict(words="soft"), dict(delivery_id="example")):
        line = dict(text="Hello.", voice="Someone", mood="sad", mood2="happy", mstr=.6, mix=.2)
        line["req"] = line_request(line)
        assert books.direct_line(line, answer)
        req = line_request(line)
        assert not req["mood2"] and not req["mood_strength"] and not req["mood_mix"]
