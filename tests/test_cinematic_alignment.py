"""Word timing against deterministic local worker doubles. No downloads or inference."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo.cinematic.alignment import matched
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from tests.test_cinematic import dialogue

SCRIPT = "The station bell rang twice."
# The editor places the cue; the local chat model only quotes where in the line it is heard.
CUE = dict(anchor="c1", effect="bell")


def _words(text=SCRIPT):
    return [dict(text=w, start=.1 + i * .21, end=.24 + i * .21) for i, w in enumerate(text.split())]


def test_word_timing_prefers_the_transcription_step_without_changing_quick_checks(tmp_path, monkeypatch):
    from fastapi import FastAPI

    from kakapo.runtime.registry import Registry
    from kakapo.settings import WorkspaceSettings
    from kakapo.studio import jobs_api

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    registry = Registry(backend="mlx", installed=False, platform="darwin-arm64")
    ex = jobs_api.mount(FastAPI(), tmp_path, registry=registry, pool=SimpleNamespace())
    plain, timed = "funasr.paraformer-zh", "qwen.qwen3-asr"
    ready = {plain, timed}
    ex.budget = lambda: 16
    project = SimpleNamespace(policy="personal")

    def choose(lang="zh", **kwargs):
        choice = ex.local_choice("transcribe/1", ["lang:" + lang], ready, project, **kwargs)
        return choice.plugin.id if choice else None

    assert choose() == plain
    assert choose(step="asr") == timed
    assert choose(step="asr", exclude=[timed]) == plain
    ex.budget = lambda: 4
    assert choose(step="asr") == plain
    assert choose("en", step="asr") is None
    ex.budget = lambda: 16
    WorkspaceSettings(tmp_path).choose_step("asr", plain)
    assert choose(step="asr") == plain
    assert choose("en", step="asr") == timed
    assert choose(step="asr", exclude=[plain]) == timed
    ready.clear()
    assert choose(step="asr") is None


class Local:
    """Exercise ListeningPass selection, exclusions and transcription parsing."""

    def __init__(self, store):
        self.store = store
        self.pool = self
        self.calls = []
        self.refreshes = 0
        self.models = ["plain", "timed"]
        self.words = _words()
        self.on_call = None

    def refresh(self):
        self.refreshes += 1

    def ready(self):
        return self.models

    def local_choice(self, op, needs, ready, project, *, step):
        assert step == "asr"
        assert op == "transcribe/1" and needs == ["lang:en"] and project.policy == "commercial-safe"
        if ready:
            name = next(name for name in self.models if name in ready)
            return SimpleNamespace(plugin=SimpleNamespace(using=lambda v: SimpleNamespace(id=name)), variant="cpu")
        return None

    def run(self, plugin, op, items):
        item, = items
        assert item["lang"] == "en" and item["times"] and item["words"] and "step" not in item
        source = Path(item["audio"])
        assert not source.is_relative_to(self.store.workspace)
        self.calls.append((plugin.id, sha256_file(source)))
        if self.on_call:
            self.on_call()
        words = self.words if plugin.id == "timed" else []
        return dict(items=[dict(ok=True, segments=[dict(text=SCRIPT, words=words)])])


@pytest.fixture
def panel(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from kakapo import llm
    from kakapo.studio.cinematic_session import SceneSession
    from kakapo.studio.review_session import Reviewer

    store = ProjectStore(tmp_path / "studio")
    pid = store.create("Word timing", policy="commercial-safe").id
    _, track = store.add_track(pid, "Speech", "dialogue", "flow")
    for row in dialogue(tmp_path)[:4]:
        key = store.artifacts.put(row["audio"], origin="made")
        payload = dict(text=row["text"], speaker="NARRATOR" if row["role"] == "N" else "Speaker", lang="en")
        store.add_clip(pid, track.id, takes=[key], kind="speech", payload=payload, gap_s=.15)
    local = Local(store)
    local.quote = "rang"

    def complete(prompt, schema, **_):
        assert SCRIPT in prompt and "bell" in prompt
        return json.dumps({"quote": local.quote}), None

    monkeypatch.setattr(llm, "local_completion", lambda project: complete if local.quote else None)
    scene = SceneSession(Reviewer(store, local))

    def preview(**data):
        options = scene.choices(pid)
        brief = {field: options[field] for field in ("revision", "mood", "setting")}
        return scene.request(pid, "preview", {**brief, **data})[1]

    return local, scene, pid, preview


def test_opt_in_only_and_never_during_save(panel):
    local, scene, pid, preview = panel
    assert preview(**CUE)["aligned"] == 0
    assert not local.calls and not local.refreshes
    with pytest.raises(ProjectError):
        preview(align="true", **CUE)
    key = local.store.load(pid).clip("c1").take
    info = preview(align=True, **CUE)
    assert local.refreshes == 1 and local.calls == [("plain", key), ("timed", key)]
    assert info["recognized"] == info["aligned"] == 1
    assert info["effects"] == [("bell", .88)]
    ticket = dict(approval=info["approval"])
    assert "rang" not in repr(scene.pending)
    scene.request(pid, "current", ticket)
    if shutil.which("ffmpeg"):
        result = scene.request(pid, "apply", ticket)
        scene.request(pid, "undo", dict(approval=result["undo"]))
    assert len(local.calls) == 2 and local.refreshes == 1


def test_existing_marks_precede_optional_worker(panel):
    local, _, pid, preview = panel
    clip = local.store.load(pid).clip("c1")
    transcript = dict(segments=[dict(text=SCRIPT, words=_words())])
    local.store.save_transcript(pid, "c1", clip.take, transcript)
    info = preview(align=True, **CUE)
    assert info["aligned"] == 1 and info["recognized"] == 0
    assert not local.calls and not local.refreshes


def test_manual_cue_and_untrimmed_speech_only(panel):
    local, _, pid, preview = panel
    local.store.change_clip(pid, "c1", payload_patch={"speaker": "Nora"})
    assert not preview(align=True)["effects"] and not local.calls
    manual = dict(align=True, **CUE)
    assert preview(**manual)["recognized"] == 1
    count = len(local.calls)
    local.store.change_clip(pid, "c1", trim=dict(start_s=.1))
    assert preview(**manual)["aligned"] == 0 and len(local.calls) == count


@pytest.mark.parametrize("case", ("no_models", "untimed", "mismatch", "failure"))
def test_unverified_words_stay_estimated(panel, case):
    local, _, _, preview = panel
    if case == "no_models":
        local.models = []
    if case == "untimed":
        local.models = ["plain"]
    if case == "mismatch":
        local.models = ["timed"]
        local.words = _words("A person rang.")
    if case == "failure":
        def unavailable():
            raise RuntimeError("No recognizer available")
        local.on_call = unavailable
    info = preview(align=True, **CUE)
    assert info["effects"] and not info["aligned"] and not info["recognized"]


@pytest.mark.parametrize("quote", ("", "bell rang twice and stopped", "rang twice"))
def test_without_a_located_phrase_the_cue_sits_on_its_line(panel, quote):
    # No local chat model, a quote not in the line, or one that is fine: only the last reaches word timing.
    local, _, _, preview = panel
    local.quote = quote
    info = preview(align=True, **CUE)
    assert info["effects"] and bool(local.calls) == (quote == "rang twice")


def test_changed_while_recognizing_stops_before_fallback(panel):
    from kakapo.studio.review_media import StaleReview

    local, scene, pid, preview = panel
    keys = local.store.artifacts.keys()
    local.on_call = lambda: local.store.change_clip(pid, "c2", gain_db=-2)
    with pytest.raises(StaleReview):
        preview(align=True, **CUE)
    assert len(local.calls) == 1 and not scene.pending and local.store.artifacts.keys() == keys


def test_match_requires_a_reliable_transcript_and_monotonic_word_clock():
    text = "她敲了两下钟，想再敲一下。"
    marks = [(c, i / 5, i / 5 + .18) for i, c in enumerate("她敲了两下钟想再敲一下")]
    times = matched(text, marks, 3)
    assert [t["start"] for t in times if t["text"] == "敲"] == [.2, 1.6]
    changed = matched(text, [("他", 0, .18), *marks[1:]], 3)
    assert any(t["text"] == "钟" for t in changed)
    assert all(t["text"] != "敲" for t in changed)
    assert not matched(text, marks[::-1], 3)
    assert not matched(text, marks, 1)
    assert not matched(text, [("她", False, .3)], 3)


def test_untimed_article_does_not_erase_valid_action_time(panel):
    local, _, _, preview = panel
    local.words[0]["end"] = local.words[0]["start"]
    info = preview(align=True, **CUE)
    assert info["aligned"] == info["recognized"] == 1
    local.words[3]["end"] = local.words[3]["start"]
    assert not preview(align=True, **CUE)["aligned"]
    local.words[0]["end"] = -1
    assert not preview(align=True, **CUE)["aligned"]


def test_zero_length_mark_does_not_disambiguate_repeated_words():
    marks = [("The", 0, 0), ("bell", 0, .2), ("rang", .2, .42), ("and", .42, .6), ("rang", .6, .78)]
    assert [v["text"] for v in matched("The bell rang and rang", marks, 1)] == ["bell", "and"]
    assert not matched("Bell", [("bell", .2, .2)], 1)
