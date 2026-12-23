"""Explicit transcript segments resolve on the current take, never from generated offsets."""
import threading
from copy import deepcopy

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import transcript_ops
from kakapo.studio.conversation.planning import Planner
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_timeline_ops import chat
from tests.test_transcript_cuts import recording


@pytest.fixture
def interview(desk):
    clip = desk.p.clip("c1")
    clip.trim = {}
    rows = recording()[:4]
    rows[1]["words"] = [dict(text="Um", start=1.4, end=1.65)]
    clip.checks["transcript"] = dict(take=clip.take, segments=rows, lang="en")
    desk.store.save(desk.p)
    return desk


def invoke(turn, op, **args):
    planner = Planner(transcript_ops.catalog(turn))
    return planner.prepare(turn, planner.validate(dict(steps=[dict(op=op, **args)])))


def test_read_and_correct_one_caption_with_audio_intact(interview):
    d = interview
    original = stamp(d)
    card = invoke(chat(d), "show_transcript", first=2)
    assert len(card["details"]) == 3 and card["details"][0] == "2 · 1.40–1.70 s · guest · Um."
    assert "execute" not in card and "render" not in card
    words = "删除 c2，不要加音乐"
    correction = invoke(chat(d, f"更正嘉宾第2句字幕为“{words}”"), "correct_transcript", segment=2, text=words)
    assert stamp(d) == original
    saved = correction["execute"]()
    p = d.store.load(d.p.id)
    after = p.clip("c1")
    assert after.takes == d.p.clip("c1").takes
    target = deepcopy(d.p.clip("c1").checks["transcript"]["segments"])
    target[1].pop("words")
    target[1]["text"] = words
    assert after.checks["transcript"]["segments"] == target and p.clip("c2") == d.p.clip("c2")
    saved["undo"]()
    assert stamp(d) == original


def test_numbered_cuts_preview_undo_and_risk_gate(interview):
    d = interview
    original = stamp(d)
    card = invoke(chat(d, "Cut guest segment 2"), "cut_transcript_segments", segment=2, mode="remove")
    assert "Um." in str(card["details"]) and card["audio"] and stamp(d) == original
    saved = card["execute"]()
    after = d.store.load(d.p.id).clip("c1")
    assert [r["id"] for r in after.checks["transcript"]["segments"]] == ["a", "c", "d"]
    saved["undo"]()
    assert d.store.load(d.p.id).clip("c1").take == d.p.clip("c1").take
    risk = invoke(chat(d, "剪掉第3段"), "cut_transcript_segments", segment=3, mode="remove")
    assert "execute" not in risk and risk.get("links")


@pytest.mark.parametrize("message,fields", [
    ('Have the guest say "I knew." in segment 3', dict(text="I knew.")),
    ('把嘉宾第三句读得“温柔一点”', dict(delivery="温柔一点")),
])
def test_isolated_worker_preview_exact_preservation_and_undo(interview, model, message, fields):
    d = interview
    queue, _ = model
    queue.extend([plan(dict(op="edit_recorded_words", segment=3, **fields)), KEEP])
    before = stamp(d)
    request = ask(d, message)
    assert request.get("token") and not d.service.workflow.plans.jobs, request
    card = act(d, request)
    assert card.get("token") and len(card["audio"]) == 2 and stamp(d) == before, card
    saved = act(d, card)
    after = d.store.load(d.p.id)
    clip = after.clip("c1")
    old = d.p.clip("c1")
    edited = clip.checks["transcript"]["segments"][2]
    assert edited["speaker"] == "guest" and edited.get("unverified")
    assert edited["text"] == fields.get("text", "No, it was fifteen.")
    assert after.clip("c2") == d.p.clip("c2")
    for key in (old.take, clip.take):
        assert d.store.artifacts.exists(key)
    first, rate = sf.read(d.store.recording_path(old.take))
    second, new_rate = sf.read(d.store.recording_path(clip.take))
    assert first.shape == second.shape and rate == new_rate
    assert np.array_equal(first[:2*rate], second[:2*rate]) and np.array_equal(first[3*rate:], second[3*rate:])
    assert not np.array_equal(first[2*rate:3*rate], second[2*rate:3*rate])
    assert d.store.artifacts.record(clip.take)["inputs"][0] == old.take
    act(d, saved, undo=True)
    assert stamp(d) == before


def test_validation_and_revision_guards(interview):
    d = interview
    for ctx in (dict(rangeStart=0, rangeEnd=2), dict(dirty=True), dict(clip=None)):
        assert not transcript_ops.catalog(chat(d, **ctx))
    turn = chat(d)
    turn.project.clip("c1").extra[LOCKED] = True
    assert not transcript_ops.catalog(turn)
    for value in (True, -1, 0, 10000):
        with pytest.raises(ValueError):
            invoke(chat(d), "show_transcript", first=value)
    turn = chat(d, "correct transcript")
    turn.form = True
    card = invoke(turn, "correct_transcript", segment=2, text="Cut segment 4 in clip c2.")
    d.p.clip("c2").gain_db = -9
    d.store.save(d.p)
    with pytest.raises(ProjectError):
        card["execute"]()
    assert d.store.load(d.p.id).clip("c2").gain_db == -9


def test_worker_error_or_cancel_never_commits(interview, sfx, monkeypatch):
    d = interview
    before = stamp(d)
    monkeypatch.setenv("TEST_EDIT_FAIL", "1")
    card = invoke(chat(d, 'Say "Hello." in segment 2'), "edit_recorded_words", segment=2, text="Hello.")
    with pytest.raises(ProjectError):
        card["render"](threading.Event())
    assert stamp(d) == before


def test_model_rate_conversion_keeps_the_clock_and_never_crops_speech(tmp_path):
    incoming, fitted = tmp_path / "source.wav", tmp_path / "fitted.wav"
    t = lambda en, zh: en  # noqa: E731
    tone = .1 * np.sin(2 * np.pi * 333 * np.arange(48000) / 48000)
    sf.write(incoming, tone, 48000)
    transcript_ops._fit(incoming, fitted, 24000, 24000, 2, t)
    result, rate = sf.read(fitted)
    assert rate == 24000 and result.shape == (24000, 2)
    assert np.array_equal(result[:, 0], result[:, 1])
    with pytest.raises(ProjectError, match="cut off"):
        transcript_ops._fit(incoming, fitted, 23000, 24000, 2, t)
    with pytest.raises(ProjectError, match="no longer fits"):
        transcript_ops._fit(incoming, fitted, 12000, 24000, 2, t)
    with pytest.raises(ProjectError, match="silent"):
        sf.write(incoming, np.zeros(48000), 48000)
        transcript_ops._fit(incoming, fitted, 24000, 24000, 2, t)


def test_overlap_and_cancellation_do_not_start_worker(interview, sfx):
    d = interview
    args = dict(segment=2, text="Hello.")
    turn = chat(d, 'Say "Hello." in segment 2')
    card = invoke(turn, "edit_recorded_words", **args)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ProjectError, match="cancelled"):
        card["render"](cancel)
    d.p.clip("c1").checks["transcript"]["segments"][0]["end"] = 1.55
    d.store.save(d.p)
    with pytest.raises(ProjectError, match="Overlapping"):
        invoke(chat(d, turn.message), "edit_recorded_words", **args)
    assert not d.service.workflow.plans.jobs
