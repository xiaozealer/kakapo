"""Local book assistant operations on generated test tones and a disposable shelf."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import books
from kakapo.studio.assistant_books import BookAssistant
from kakapo.studio.book_scope import Clarify, Scope
from tests.chapter_fixture import make_studio, rows


@pytest.fixture
def studio(tmp_path):
    app = make_studio(tmp_path)
    app.assistant = BookAssistant(app)
    return app


def run(studio, kind, previous=None, args=None, typed=None, **context):
    """One book tool call: its typed arguments and the editor context. A refusal returns as the model sees it."""
    ctx = dict(studio.context, **context)
    args = args(studio) if callable(args) else args
    try:
        return studio.assistant.propose(ctx, Scope.of(ctx, kind, previous, args, **(typed or {})))
    except Clarify as error:
        return dict(action="refused", detail=str(error), tool_error=error.tool_error)


def pace(studio, args=None, percent=10, direction="faster", **context):
    return run(studio, "pace", None, args, dict(pace_direction=direction, pace_percent=percent), **context)


def bed(studio, name, previous=None, *, args=None, delta_db=None, **context):
    """The sound tool's typed call for a built-in texture, or a relative level change to the previous one."""
    return run(studio, "sound-edit" if previous else "ambience", previous, args, dict(bed=name, delta_db=delta_db), **context)


def audio(studio, url):
    return Path(studio.workflow.engine.root, url.split("path=")[1])


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_narration_uses_the_book_and_keeps_other_speakers(studio, lang):
    before = [rows(studio, n) for n in (1, 2)]
    shelf = studio.workflow.shelf
    old_projects = [p.id for p in shelf.chapters.store.list()]
    proposal = pace(studio, dict(whole_book=True, speakers=["narrator"]), 15, lang=lang)
    assert "execute" in proposal, proposal
    assert before == [rows(studio, n) for n in (1, 2)]
    first, preview = [audio(studio, sample["url"]) for sample in proposal["audio"]]
    assert sf.info(first).duration / sf.info(preview).duration == pytest.approx(1.15, abs=.015)
    result = proposal["execute"]()
    assert result["refresh"] == "book"
    for n in (1, 2):
        for i, line in enumerate(rows(studio, n)):
            if i % 2:
                assert line == before[n-1][i]
            else:
                assert line["res"]["edit"]["ops"][0]["factor"] == 1.15
                assert line["takes"][0]["res"] == before[n-1][i]["res"]
                assert sf.info(studio.workflow.engine.root / line["res"]["path"]).duration < 2
    assert sorted(old_projects) == sorted(p.id for p in shelf.chapters.store.list())
    result["undo"]()
    assert before == [rows(studio, n) for n in (1, 2)]


@pytest.mark.parametrize("args,expected", [
    (dict(first_line=2), [(1, 1)]),
    (dict(chapter=2, speakers=["narrator"]), [(2, 0), (2, 2)]),
    (dict(chapter=2, first_line=4), [(2, 3)]),
    (dict(speakers=["Nia"]), [(1, 1)]),
    (dict(first_line=2, last_line=3), [(1, 1), (1, 2)]),
])
def test_typed_versus_selected_scope(studio, args, expected):
    proposal = pace(studio, args, direction="slower")
    assert "execute" in proposal, proposal
    proposal["execute"]()
    assert [(n, i) for n in (1, 2) for i, line in enumerate(rows(studio, n)) if line["res"].get("edit")] == expected


@pytest.mark.parametrize("args,expected", [
    (dict(whole_book=True, speakers=["Nia"]), {(1, 2), (2, 2)}),
    (dict(speakers=["Teo"]), {(1, 4)}),
    (dict(speakers=["dialogue"], exclude_speakers=["Teo"]), {(1, 2)}),
    (dict(chapter=2, speakers=["narrator"]), {(2, 1), (2, 3)}),
    (dict(speakers=["narrator"], first_line=1), {(1, 1)}),
    (dict(chapter=2, first_line=3), {(2, 3)}),
    (dict(first_line=2, last_line=3), {(1, 2), (1, 3)}),
    (lambda studio: dict(chapter=2, line_ids=[rows(studio, 2)[1]["id"]]), {(2, 2)}),
    (dict(speakers=["narrator"], exclude_speakers=["dialogue"]), {(1, 1), (1, 3)}),
    (dict(first_line=2), {(1, 2)}),
])
def test_pace_applies_to_the_intersection_of_typed_speakers_and_lines(studio, args, expected):
    before = {n: rows(studio, n) for n in (1, 2)}
    draft = pace(studio, args)
    assert before == {n: rows(studio, n) for n in (1, 2)}
    assert draft["action"] == "book-pace" and "execute" in draft, draft
    receipt = draft["execute"]()
    for n, chapter in before.items():
        for i, (old, new) in enumerate(zip(chapter, rows(studio, n), strict=True), 1):
            if (n, i) in expected:
                assert new["res"]["edit"]["ops"][0]["factor"] == 1.1
                assert new["takes"][0]["res"] == old["res"]
            else:
                assert new == old
    receipt["undo"]()
    assert before == {n: rows(studio, n) for n in (1, 2)}


@pytest.mark.parametrize("args", [
    dict(speakers=["Emily"]), dict(speakers=["Nia"], exclude_speakers=["Nia"]), dict(chapter=25),
    dict(chapter=2, whole_book=True), dict(whole_book=True, first_line=1), dict(first_line=9),
    dict(first_line=3, last_line=2), dict(last_line=2), dict(line_ids=["missing"]),
    lambda studio: dict(line_ids=[rows(studio)[0]["id"], rows(studio)[2]["id"]]),
])
def test_an_unbindable_scope_is_refused_and_never_broadened(studio, args):
    before = [rows(studio, n) for n in (1, 2)]
    proposal = pace(studio, args)
    assert proposal["action"] == "refused" and "execute" not in proposal and "audio" not in proposal
    assert before == [rows(studio, n) for n in (1, 2)]
    assert pace(studio, dict(speakers=["Emily"]))["tool_error"] is not None


def test_typed_addresses_are_shared_by_review_repair_and_ambience(studio):
    assert run(studio, "repair", args=dict(first_line=1))["title"] == "Chapter 1, line 1"
    assert run(studio, "repair", args=dict(chapter=2, first_line=4))["title"] == "Chapter 2, line 4"
    assert run(studio, "review", args=dict(first_line=3))["detail"].startswith("Check 1 ")
    assert bed(studio, "rain", args=dict(first_line=1))["state"]["first"] == 0


@pytest.mark.parametrize("args", [
    dict(speakers=["Emily"]), dict(speakers=["Nia", "Teo"]), dict(first_line=9), dict(line_ids=["missing"]),
])
def test_an_unbindable_repair_does_not_fall_back_to_the_clicked_line(studio, args):
    result = run(studio, "repair", args=args)
    assert result["action"] == "refused" and "execute" not in result


@pytest.mark.parametrize("direction,percent", [(None, 10), ("faster", None), ("slower", 100), ("faster", 0)])
def test_missing_or_invalid_pace_values_are_read_only(studio, direction, percent):
    assert pace(studio, dict(speakers=["narrator"]), percent, direction)["action"] == "refused"


def test_a_large_pace_change_is_bounded_by_the_speech_model_not_a_fixed_cap(studio):
    result = pace(studio, dict(speakers=["narrator"]), 40, "faster")
    assert result["action"] != "refused", result


def test_no_action_without_a_book_or_on_a_stale_editor(studio):
    assert pace(studio, book=None) is None
    narrator = dict(speakers=["narrator"])
    for key in ("locked", "dirty", "unsaved"):
        assert "execute" not in pace(studio, narrator, **{key: True})
    proposal = pace(studio, narrator)
    studio.workflow.runner.uses = lambda *a, **kw: True
    assert "execute" not in pace(studio, narrator)
    with pytest.raises(ValueError):
        proposal["execute"]()


def test_no_stale_approval_on_another_chapter_or_manual_change(studio):
    proposal = pace(studio, dict(whole_book=True))
    first = rows(studio, 1)
    second = rows(studio, 2)
    second[2]["label"] = "Pat"
    studio.workflow.shelf.save_lines(studio.context["book"], 2, second)
    with pytest.raises(ValueError):
        proposal["execute"]()
    assert rows(studio, 1) == first
    assert rows(studio, 2) == second
    proposal = pace(studio, dict(speakers=["narrator"]))
    applied = proposal["execute"]()
    selected = rows(studio)
    selected[1]["label"] = "Kai"
    studio.workflow.shelf.save_lines(studio.context["book"], 1, selected)
    with pytest.raises(ValueError):
        applied["undo"]()
    assert rows(studio) == selected


def test_shared_generation_key_and_locked_row_never_changed(studio):
    saved = rows(studio)
    saved[1] = dict(saved[0], label="Dialogue", id=saved[1]["id"])
    saved[2]["locked"] = True
    studio.workflow.shelf.save_lines(studio.context["book"], 1, saved)
    preview = pace(studio, dict(speakers=["narrator"]))
    assert "execute" not in preview and "shared" in preview["detail"] and "locked" in preview["detail"]
    assert rows(studio) == saved


def test_pending_and_recorded_lines_use_their_respective_controls(studio):
    saved = rows(studio)
    saved[0].update(text="There was no echo.", res=None)
    saved[0]["req"] = dict(saved[0]["req"], text=saved[0]["text"], speed=.9)
    saved[0]["key"] = books.line_key(saved[0]["req"])
    shelf = studio.workflow.shelf
    shelf.save_lines(studio.context["book"], 1, saved)
    before = rows(studio)
    proposal = pace(studio, dict(speakers=["narrator"]))
    result = proposal["execute"]()
    after = rows(studio)
    assert after[0]["req"]["speed"] == .99 == after[0]["speed"]
    assert after[0]["key"] == books.line_key(after[0]["req"]) and not after[0]["res"]
    assert after[2]["res"]["edit"]["ops"][0]["factor"] == 1.1
    result["undo"]()
    assert rows(studio) == before
    studio.workflow.engine.speech.facts = lambda: {"speed": False}
    assert "execute" not in pace(studio, dict(first_line=1))


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("scope, chapters", [({}, [1]), (dict(whole_book=True), [1, 2])])
def test_write_failure_recovers_chapters_without_repeating_the_failed_write(studio, monkeypatch, undo, scope, chapters):
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    action = pace(studio, dict(scope, speakers=["narrator"]))["execute"]
    if undo:
        action = action()["undo"]
    before = [rows(studio, n) for n in (1, 2)]
    files = []
    for n in (1, 2):
        path = shelf.chapters.store._file(shelf.chapters.find(bid, n).id)
        files.extend((path, path.with_suffix(".json.bak"), Path(shelf.path(bid, "state", f"{n}.json"))))

    def versions():
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files if p.exists()}

    saved = versions()
    write = shelf.put_state
    attempts = []

    def unstable(book, chapter, state):
        attempts.append(chapter)
        write(book, chapter, state)
        if chapter == chapters[-1]:
            raise OSError("Simulated publication failure")

    monkeypatch.setattr(shelf, "put_state", unstable)
    with pytest.raises(ValueError):
        action()
    assert attempts == chapters and versions() == saved
    assert before == [rows(studio, n) for n in (1, 2)]
    assert not any(studio.workflow.engine.root.rglob(".edit-*"))


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_ambience_previews_real_stem_and_adjusts_only_new_layer(studio, lang):
    from kakapo.studio import chapter_strip

    shelf = studio.workflow.shelf
    store = shelf.chapters.store
    book = studio.context["book"]
    pid = shelf.chapters.find(book, 1).id
    _, manual = store.add_track(pid, "Manual", "music")
    store.change_track(pid, manual.id, gain_db=-7)
    before = store.load(pid).to_dict()
    recorded = rows(studio)
    proposal = bed(studio, "rain", lang=lang, enhance="scene", startLine=1, endLine=2)
    assert "execute" in proposal, proposal
    original = audio(studio, proposal["audio"][0]["url"])
    assert sf.info(original).duration == pytest.approx(4.2, abs=.001)
    assert store.load(pid).to_dict() == before
    result = proposal["execute"]()
    current = store.load(pid)
    assert rows(studio) == recorded
    cid = result["state"]["clip"]
    track = current.clip(cid).track
    assert current.clip(cid).placement["anchor"] == current.tracks[-1].clips[0]
    assert current.track(manual.id).gain_db == -7
    assert len(chapter_strip.shown(current)) == 2
    next_turn = bed(studio, "rain", result["state"], delta_db=-6, lang=lang, enhance="scene", startLine=1, endLine=2)
    assert "execute" in next_turn, next_turn
    a, b = [sf.read(audio(studio, sample["url"]))[0] for sample in next_turn["audio"]]
    assert 20 * np.log10(np.linalg.norm(a) / np.linalg.norm(b)) == pytest.approx(6, abs=.02)
    updated = next_turn["execute"]()
    after = store.load(pid)
    assert after.clip(cid).gain_db == current.clip(cid).gain_db - 6
    assert after.track(track).clips == [cid]
    assert after.track(manual.id).gain_db == -7
    updated["undo"]()
    assert store.load(pid).clip(cid).gain_db == current.clip(cid).gain_db
    result["undo"]()
    assert [t.id for t in chapter_strip.shown(store.load(pid))] == [manual.id]


def test_preapproval_followup_and_manual_gain_edit_are_bound_to_exact_layer(studio):
    first = bed(studio, "river", line=3)
    another = bed(studio, "river", first["state"], delta_db=-3, line=3)
    result = another["execute"]()
    assert result["state"]["db"] == -3
    shelf = studio.workflow.shelf
    project = shelf.chapters.find(studio.context["book"], 1)
    cid = result["state"]["clip"]
    shelf.chapters.store.change_clip(project.id, cid, gain_db=-11)
    assert "execute" not in bed(studio, "river", result["state"], delta_db=-3, line=3)
    with pytest.raises(ValueError):
        result["undo"]()
    assert shelf.chapters.store.load(project.id).clip(cid).gain_db == -11


def test_approval_detects_tampered_pace_preview(studio):
    preview = pace(studio, dict(first_line=3))
    audio(studio, preview["audio"][1]["url"]).write_bytes(b"replaced")
    with pytest.raises(ValueError):
        preview["execute"]()
    assert not rows(studio)[2]["res"].get("edit")


def test_chapter_review_uses_real_signal_and_discloses_missing_local_models(studio):
    plans = studio.workflow.plans
    plans.refresh = lambda: None
    plans.ready = set
    plans.local_choice = lambda *args: None
    before = rows(studio)
    proposal = run(studio, "review")
    report = proposal["execute"]()
    assert "4/4" in report["detail"] and "partial" in report["detail"]
    assert any("transcript" in item or "transcribe" in item for item in report["details"])
    assert before == rows(studio)
    assert "undo" not in report


def test_memory_uses_current_assignments_and_inherited_notes(studio):
    from kakapo import book_memory

    shelf = studio.workflow.shelf
    book = shelf.get(studio.context["book"])
    book_memory.remember(book, 1, "Nia", "pronunciation", "Long first vowel.", subject="Juno")
    shelf.save(book)
    result = run(studio, "memory", args=dict(chapter=2))
    assert "execute" not in result
    assert any("Nia → Host" in row for row in result["details"])
    assert any("Juno" in row and "Long first vowel" in row for row in result["details"])


def test_audition_uses_local_voice_api_and_never_recasts(studio, monkeypatch):
    from kakapo.studio import voice_audition

    engine = studio.workflow.engine
    before = rows(studio)
    engine.plugin = lambda: None
    blocked = run(studio, "audition", args=dict(speakers=["narrator"]), lang="zh")
    assert "execute" not in blocked and len(blocked["audio"]) == 1
    engine.bank["Host"] = [dict(id="r", audio=before[1]["res"]["path"], text="Reference")]
    op = SimpleNamespace(voice=SimpleNamespace(modes=["clone"]))
    plugin = SimpleNamespace(id="speak", remote=False, variant=SimpleNamespace(network="never"), manifest=SimpleNamespace(op=lambda op_id: op))
    engine.plugin = lambda: plugin
    studio.workflow.narration = object()
    calls = []

    def audition(narration, executor, request, *, shelf):
        calls.append(request)
        return dict(model="local", url="/audio?path=local.wav", review={"findings": [], "missing": {}},
                    source=dict(basis="self", check_models=[], breeze=False))

    monkeypatch.setattr(voice_audition, "audition", audition)
    proposal = run(studio, "audition", args=dict(speakers=["Nia"]))
    assert not calls
    result = proposal["execute"]()
    assert len(calls) == 1 and calls[0].context.line == before[1]["id"]
    assert result["audio"][-1]["url"] == "/audio?path=local.wav"
    assert before == rows(studio) and "undo" not in result
    plugin.remote = True
    assert "execute" not in run(studio, "audition", args=dict(speakers=["Nia"]))


def test_repair_rejects_audio_from_another_script_even_under_a_new_filename(studio):
    line = dict(first_line=2)
    first, other = rows(studio), rows(studio, 2)
    assert first[1]["voice"] == other[1]["voice"] and first[1]["text"] != other[1]["text"]
    assert run(studio, "repair", args=line, workspace="review", chapter=2)["action"] == "book-repair"

    root = studio.workflow.engine.root
    alias = "studio/cache/sp_reused.wav"
    (root / alias).write_bytes((root / first[1]["res"]["path"]).read_bytes())
    other[1]["res"]["path"] = alias
    studio.workflow.shelf.save_lines(studio.context["book"], 2, other)
    before = rows(studio, 2)
    assert before[1]["res"]["path"] == alias
    rejected = run(studio, "repair", args=line, workspace="review", chapter=2)
    assert rejected["action"] == "book-clarify" and "execute" not in rejected
    assert run(studio, "repair", args=line, workspace="review", chapter=1)["action"] == "book-repair"
    assert rows(studio, 2) == before


@pytest.mark.parametrize("passes", [True, False])
def test_selective_repair_rechecks_before_approval_and_supports_undo(studio, monkeypatch, passes):
    from kakapo.studio import listening

    workflow = studio.workflow
    before = rows(studio)
    calls = []
    workflow.engine.plugin = lambda: SimpleNamespace(remote=False, variant=SimpleNamespace(network="never"))
    workflow.engine.speech.facts = lambda: dict(takes=True)

    def preview(source, revision, original, **kwargs):
        calls.append((source, revision))
        name = "studio/cache/sp_new.wav"
        sf.write(workflow.engine.root / name, .12 * np.sin(2 * np.pi * 520 * np.arange(48000) / 24000), 24000)
        return dict(original, path=name)

    def inspect(executor, engine, line, project, **kwargs):
        flagged = line["id"] == before[1]["id"] and not (passes and line["res"]["path"].endswith("sp_new.wav"))
        return dict(status="retry" if flagged else "pass", issues=[dict(code="silent", at_s=.2)] if flagged else [],
                    missing={}, checked=["speaker", "transcript", "signal"], models={"transcribe/1": "local"})

    workflow.narration = SimpleNamespace(preview=preview)
    monkeypatch.setattr(listening, "inspect_line", inspect)
    report = run(studio, "review")["execute"]()
    assert not calls and report["state"]["flags"] == [(1, 1)]
    assert "0.20 s" in report["details"][0]
    prepare = run(studio, "repair", report["state"], typed=dict(flagged=True))
    assert not calls
    candidate = prepare["execute"]()
    assert len(calls) == 1 and len(candidate["audio"]) == 2
    assert before == rows(studio)
    if not passes:
        assert "execute" not in candidate
        return
    assert candidate["auditionRequired"] == 2
    applied = candidate["execute"]()
    after = rows(studio)
    assert after[1]["res"]["path"].endswith("sp_new.wav")
    assert after[:1] + after[2:] == before[:1] + before[2:]
    applied["undo"]()
    assert rows(studio) == before


@pytest.mark.parametrize("args", [
    dict(whole_book=True), dict(chapter=2), dict(first_line=1, last_line=4), dict(first_line=3), dict(speakers=["Teo"]),
])
def test_direct_line_cannot_be_widened_or_reassigned(studio, args):
    before = rows(studio)
    proposal = pace(studio, args, direct=True)
    assert "execute" not in proposal and "confirm" not in proposal
    assert rows(studio) == before


def test_direct_line_addresses_exactly_the_clicked_line(studio):
    proposal = pace(studio, direct=True)
    assert proposal.get("confirm")
    assert proposal["action"] == "book-pace"
