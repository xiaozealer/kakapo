"""Exercise local operations, real temporary WAVs, approvals and the application history."""
from threading import Event

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.studio import chapter_strip
from kakapo.studio.conversation import audio_math
from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def item(source="synth", prompt="sin(440*pi*t)*exp(-2*t)", **kwargs):
    return dict(source=source, prompt=prompt, dur_s=.3, **kwargs)


def arrange(*events, **kwargs):
    return plan(dict(op="arrange_audio", events=list(events), **kwargs))


def advance(desk, card, context, status=200):
    reply = desk.client.post("/api/assistant/advance", json=dict(turn=card["turn"], context=context))
    assert reply.status_code == status, reply.text
    return reply.json()


def test_chapter_stages(desk, studio, model):
    queue, _ = model
    get = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(get())
    ctx = dict(studio.context, enhance="auto", playheadLine=1, line=None)
    queue.extend([arrange(item("music", "piano", line=1, stage="Opening"),
                          item("effect", "wood", line=3, stage="Movement"),
                          item("music", "viola", line=2, stage="Opening"), style="sparse"),
                  arrange(item("effect", "wood", line=3, stage="Movement"), style="sparse"), KEEP, KEEP])
    proposal = book(desk, studio, "编排配乐和音效，分步试听", line=None)
    assert proposal["remaining"] == ["Movement (1)"], proposal
    assert not studio.workflow.plans.jobs
    advance(desk, proposal, ctx, 409)
    preview = act(desk, proposal)
    assert len(preview["audio"]) == 3 and fingerprint(get()) == before
    applied = act(desk, preview)
    assert applied["canAdvance"]
    track, = chapter_strip.shown(get())
    assert track.kind == "music" and len(track.clips) == 2
    prior = fingerprint(get())
    second = advance(desk, applied, ctx)
    assert second["title"] == "Movement" and fingerprint(get()) == prior
    draft = act(desk, second)
    assert fingerprint(get()) == prior
    done = act(desk, draft)
    assert len(chapter_strip.shown(get())) == 2
    back = act(desk, done, undo=True)
    assert fingerprint(get()) == prior
    act(desk, back, undo=True)
    assert fingerprint(get()) == before


def test_quote_anchor_uses_line_timing_and_follows_narration(desk, studio, model):
    queue, _ = model
    queue.extend([arrange(item(line=2, quote="anyone")), KEEP])
    proposal = book(desk, studio, "听到 anyone 时响一下", line=None)
    assert "estimated" in str(proposal["details"])
    act(desk, act(desk, proposal))
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    lane, = chapter_strip.shown(project)
    placement = project.clip(lane.clips[0]).placement
    assert placement["anchor"] == chapter_strip.narration_track(project).clips[1]
    assert 0 < placement["offset_s"] < 2


def test_read_request_during_step_feedback_cannot_retarget_the_plan(desk, studio, model):
    queue, _ = model
    queue.extend([arrange(item(line=1, stage="First"), item(line=3, stage="Second")),
                  plan(dict(op="revise_step", trim_db=-2))])
    first = book(desk, studio, "Plan the whole chapter", line=None)
    revised = book(desk, studio, "Read lines 2 to 3, then lower this step", first, line=None)
    assert revised["remaining"] == first["remaining"] and "-2 dB" in str(revised["details"]), revised


def test_timeline_custom_audio(desk, model):
    queue, _ = model
    queue.extend([arrange(item(pan=.4), item("ambience", "gentle air", start_s=.4), process="tanh(2*x)"), KEEP])
    before = stamp(desk)
    card = ask(desk, "Create a soft notification and add room tone.", clip=None)
    assert card["confirm"] == "Render preview", card
    draft = act(desk, card)
    assert draft["audio"] and stamp(desk) == before
    saved = act(desk, draft)
    p = desk.store.load(desk.p.id)
    new = [c for c in p.clips.values() if c.id not in desk.p.clips]
    assert len(new) == 2 and new[0].pan == .4
    assert desk.store.artifacts.record(new[1].take)["inputs"]
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("expr", ["open('data')", "x.size", "t[0]", "noise**2", "1e999", "[0]*100", "sin(*x)", "sin(x, x)", "1/0"])
def test_only_safe_numeric_expressions(expr):
    with pytest.raises(ProjectError):
        audio_math.process(audio_math.parse(expr), np.zeros((100, 2)), 44100, Event())


def test_cancelled_math():
    cancel = Event()
    cancel.set()
    with pytest.raises(ProjectError, match="cancelled"):
        audio_math.process(audio_math.parse("noise + t"), np.zeros((100, 2)), 44100, cancel)


def test_feedback_replaces_just_the_live_stage_and_retires_the_old_approval(desk, model):
    queue, calls = model
    ctx = dict(workspace="timeline", project=desk.p.id)
    before = stamp(desk)
    first = item(stage="First")
    queue.extend([arrange(first, item(stage="Other", start_s=.45)),
                  plan(dict(op="revise_step", trim_db=-4.)), arrange(item(stage="Other", start_s=.45)), KEEP])
    card = ask(desk, "Propose two sound layers, one at a time", clip=None)
    draft = act(desk, card)
    assert draft["canReviseStep"] and draft["remaining"] == ["Other (1)"]
    new = ask(desk, "Make the first one quieter", clip=None, previous=draft)
    assert calls[-1][0]["current_step"]["later"] == ["Other (1)"]
    assert new.get("remaining") == draft["remaining"] and "-4 dB" in str(new["details"]), new
    act(desk, draft, status=409)
    assert stamp(desk) == before
    revised = act(desk, new)
    receipt = act(desk, revised)
    assert advance(desk, receipt, ctx)["title"] == "Other"
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("name, kept", [("Opening", True), ("Different", False)])
def test_full_named_stage_resubmission(desk, model, name, kept):
    queue, _ = model
    queue.extend([arrange(item(stage="Opening"), item(stage="Close", start_s=.5)),
                  arrange(item(stage=name, gain_db=-2)), KEEP])
    first = ask(desk, "Plan two layers", clip=None)
    new = ask(desk, "Adjust that", clip=None, previous=first)
    assert new.get("remaining", []) == (["Close (1)"] if kept else [])
    assert "-2 dB" in str(new["details"])
    act(desk, first, status=409)


def test_generic_non_music_revision(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="timeline_clip", gain_db=-4), dict(op="mix", pan=.2)),
                  plan(dict(op="revise_step", gain_db=-2)), KEEP])
    first = ask(desk, "Adjust the level then the stereo position")
    assert first.get("canReviseStep")
    new = ask(desk, "A little louder please", previous=first)
    assert new["remaining"] == first["remaining"]
    receipt = act(desk, new)
    assert receipt.get("canAdvance")
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -2


def test_cannot_start_outside_selection(desk, model):
    queue, _ = model
    queue.extend([arrange(item(start_s=200))] * 3)
    before = stamp(desk)
    card = ask(desk, "Add something to this recording")
    assert "token" not in card and stamp(desk) == before


@pytest.mark.parametrize("span", [{}, {"rangeStart": .45, "rangeEnd": 1.6}])
def test_process_preserves_source_outside_interval_and_undo(desk, model, span):
    queue, _ = model
    queue.append(plan(dict(op="process_audio", expression="x*(0.6+0.2*sin(4*pi*t))")))
    store = desk.store
    before = stamp(desk)
    clip = store.load(desk.p.id).clip("c1")
    original, rate = sf.read(store.recording_path(clip.take))
    card = ask(desk, "Apply a soft tremolo", **span)
    assert card.get("confirm") == "Render preview", card
    draft = act(desk, card)
    assert stamp(desk) == before
    receipt = act(desk, draft)
    updated = store.load(desk.p.id).clip("c1")
    assert clip.take in updated.takes and updated.take != clip.take
    rendered, sr = sf.read(store.recording_path(updated.take))
    assert sr == rate and original.shape == rendered.shape
    start = round((.6 + span.get("rangeStart", 0)) * rate)
    end = round((.6 + span.get("rangeEnd", 4.1)) * rate)
    assert np.array_equal(original[:start], rendered[:start])
    assert np.array_equal(original[end:], rendered[end:])
    assert not np.array_equal(original[start:end], rendered[start:end])
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_stale_step_revision_cannot_rebind_to_new_edit(desk, model):
    queue, _ = model
    queue.extend([arrange(item(stage="A"), item(stage="B", start_s=.45)),
                  plan(dict(op="revise_step", trim_db=-1.))])
    first = ask(desk, "Plan in two stages", clip=None)
    desk.store.change_track(desk.p.id, desk.p.tracks[0].id, gain_db=-3)
    before = stamp(desk)
    ask(desk, "Lower the first step", clip=None, previous=first, status=409)
    assert stamp(desk) == before and not desk.service.workflow.plans.jobs


def test_last_stage_failure_keeps_earlier_audio_reversible(desk, model):
    queue, _ = model
    queue.append(arrange(item(stage="First"), item(prompt="1/0", stage="Last")))
    before = stamp(desk)
    card = ask(desk, "Create two stages", clip=None)
    receipt = act(desk, act(desk, card))
    saved = stamp(desk)
    assert saved != before
    # After the first approval the model proposes its last stage again.
    queue.append(arrange(item(prompt="1/0", stage="Last")))
    last = advance(desk, receipt, dict(workspace="timeline", project=desk.p.id))
    assert last["undo"]
    queue.append(KEEP)
    failure = act(desk, last, status=409)
    assert failure["detail"] and stamp(desk) == saved
    act(desk, last, undo=True)
    assert stamp(desk) == before

def test_blocked_later_stage_can_ask_without_repeating_the_applied_edit(desk, model):
    queue, log = model
    queue.append(arrange(item(stage="Start"), item(stage="Next", line=2)))
    before = stamp(desk)
    card = ask(desk, "Two steps, please.", clip=None)
    receipt = act(desk, act(desk, card))
    saved = stamp(desk)
    assert saved != before
    queue.append(dict(kind="clarify", text="Where should the second sound start?"))
    question = advance(desk, receipt, dict(workspace="timeline", project=desk.p.id))
    assert log[-1][0]["progress"]["completed"] == ["arrange_audio"]
    assert question["detail"] == "Where should the second sound start?"
    assert "token" not in question and stamp(desk) == saved
    act(desk, question, undo=True)
    assert stamp(desk) == before


def test_relative_gain_changes_take_the_timeline_range():
    """One range for every relative level change the model may ask for: the timeline's ±24 dB."""
    from pydantic import ValidationError

    from kakapo.studio.conversation import agent, arrangement

    for value in (-24, -18.5, 12.5, 24):
        assert agent.Level(delta_db=value).delta_db == value
        assert arrangement.Event(source="effect", prompt="door", dur_s=1, gain_db=value).gain_db == value
    for value in (-24.5, 25):
        with pytest.raises(ValidationError):
            agent.Level(delta_db=value)
        with pytest.raises(ValidationError):
            arrangement.Event(source="effect", prompt="door", dur_s=1, gain_db=value)
