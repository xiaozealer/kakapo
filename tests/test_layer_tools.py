"""Typed tools for a time span, one speaker's level and a looped layer. Values are typed arguments, never words."""
import pytest
import soundfile as sf
from pydantic import ValidationError

from kakapo.project.store import LOCKED
from kakapo.studio.conversation import layer_tools
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_assistant_speaker_gain import check_change, prepare
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk


def operations(log):
    return log[-1][0]["tools"]["plan"]["operations"]


def test_a_timed_range_edits_only_the_span_and_undoes(desk, model):
    queue, log = model
    before = stamp(desk)
    original = desk.store.load(desk.p.id).clip("c1")
    queue.extend([plan(dict(op="timed_range", start_s=1, end_s=2, effect="level", gain_db=-6)), KEEP])
    card = ask(desk, "Lower 0:01 to 0:02 by 6 dB")
    assert "timed_range" in operations(log) and card["token"] and stamp(desk) == before
    receipt = act(desk, card)
    clip = desk.store.load(desk.p.id).clip("c1")
    record = desk.store.artifacts.record(clip.take)
    assert clip.take != original.take and record["op"] == "range_edit" and record["inputs"] == [original.take]
    rate = record["args"]["rate"]
    offset = round(original.trim["start_s"] * rate)
    assert (record["args"]["start"], record["args"]["end"]) == (offset + rate, offset + 2 * rate)
    assert clip.trim == original.trim and clip.placement == original.placement
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_a_timed_range_has_ordered_bounds_inside_the_take(desk, model):
    with pytest.raises(ValidationError):
        layer_tools.TimedRange(start_s=2, end_s=1, effect="mute")
    with pytest.raises(ValidationError):
        layer_tools.TimedRange(start_s=1, effect="mute")
    queue, log = model
    before = stamp(desk)
    queue.append(plan(dict(op="timed_range", start_s=1, end_s=30, effect="mute")))
    card = ask(desk, "Mute from 1 s to 30 s")
    assert not card.get("token") and stamp(desk) == before
    assert log[-1][0]["rejected"][-1]["status"] == "refused"


def test_one_speaker_is_changed_with_one_approval_and_undo(desk, model):
    original = prepare(desk)
    queue, log = model
    queue.extend([plan(dict(op="speaker_gain", speaker="Guest", gain_db=-4)), KEEP])
    card = ask(desk, "Turn the guest down 4 dB")
    assert "Guest, Host" in operations(log)["speaker_gain"]["purpose"]
    assert card["token"] and desk.store.load(desk.p.id) == original
    receipt = act(desk, card)
    check_change(desk, original, -4.0)
    act(desk, receipt, undo=True)
    assert desk.store.load(desk.p.id).clip("c1").take == original.clip("c1").take


def test_an_unknown_speaker_is_refused_with_the_saved_labels(desk, model):
    original = prepare(desk)
    queue, log = model
    queue.append(plan(dict(op="speaker_gain", speaker="Narrator", gain_db=3)))
    card = ask(desk, "Raise the narrator")
    refusal = log[-1][0]["rejected"][-1]
    assert refusal["status"] == "refused" and not card.get("token")
    assert desk.store.load(desk.p.id) == original


def test_speaker_level_is_offered_only_for_a_labelled_recording(desk, model):
    queue, log = model
    queue.append(dict(kind="reply", text="Noted."))
    ask(desk, "What can I do here?", clip="c2")
    assert "speaker_gain" not in operations(log) and "loop_layer" in operations(log)


def test_a_layer_loops_to_the_requested_length_and_undoes(desk, model):
    queue, log = model
    before = stamp(desk)
    source = desk.store.load(desk.p.id).clip("c2").take
    queue.append(plan(dict(op="loop_layer", length_s=12)))
    card = ask(desk, "Loop the theme for 12 seconds", clip="c2")
    assert card["token"] and stamp(desk) == before
    receipt = act(desk, card)
    clip = desk.store.load(desk.p.id).clip("c2")
    record = desk.store.artifacts.record(clip.take)
    assert record["op"] == "loop" and record["inputs"] == [source] and source in clip.takes
    assert abs(sf.info(str(desk.store.recording_path(clip.take))).duration - 12) < .01
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("clip, length", [("c2", 3), ("c1", 12)])
def test_a_loop_must_lengthen_a_background_layer(desk, model, clip, length):
    queue, log = model
    before = stamp(desk)
    queue.append(plan(dict(op="loop_layer", length_s=length)))
    card = ask(desk, "Loop it", clip=clip)
    assert not card.get("token") and stamp(desk) == before
    assert log[-1][0]["rejected"][-1]["status"] == "refused"
    with pytest.raises(ValidationError):
        layer_tools.Loop(length_s=layer_tools.MAX_LOOP_S + 1)


@pytest.mark.parametrize("op", [dict(op="loop_layer", length_s=12),
                                dict(op="timed_range", start_s=1, end_s=2, effect="mute")])
def test_a_locked_layer_offers_none_of_these_tools(desk, model, op):
    p = desk.store.load(desk.p.id)
    p.track(p.clip("c2").track).extra[LOCKED] = True
    desk.store.save(p)
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(op), dict(kind="reply", text="That layer is locked.")])
    card = ask(desk, "Change it", clip="c2")
    assert not {"loop_layer", "timed_range", "speaker_gain"} & set(operations(log[:1]))
    assert not card.get("token") and stamp(desk) == before
