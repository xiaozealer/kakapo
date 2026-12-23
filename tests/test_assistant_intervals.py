"""A typed target chooses an object, and the card discloses whole-object scope before any change."""
import pytest

from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_transcript_ops import interview as interview


@pytest.mark.parametrize("message", [
    "After listening back I want the clip a little to the right.",
    "Pan my selection right.",
    "Pan the selected segment right.",
    "请把这一段的声像偏向右边。",
    "让当前部分靠右一点。",
])
@pytest.mark.parametrize("operation", ["timeline_clip", "mix"])
def test_selected_clip_is_not_a_missing_waveform_range(desk, model, message, operation):
    queue, _ = model
    queue.extend([plan(dict(op=operation, pan=.25)), KEEP])
    before = stamp(desk)
    preview = ask(desk, message)
    assert preview.get("token"), preview
    assert stamp(desk) == before
    if operation == "mix":
        preview = act(desk, preview)
        assert preview.get("token") and stamp(desk) == before
    assert preview.get("audio") and "Entire clip" in str(preview["details"])
    applied = act(desk, preview)
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").pan == .25
    assert saved.clip("c2") == desk.p.clip("c2")
    assert saved.clip("c3") == desk.p.clip("c3")
    act(desk, applied, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("message", [
    "Silence the layer behind my selection.",
    "请把这一段用的伴奏静音。",
])
def test_whole_track_scope_is_disclosed_before_any_change(desk, model, message):
    queue, _ = model
    queue.extend([plan(dict(op="timeline_track", track="Theme", mute=True)), KEEP])
    before = stamp(desk)
    preview = ask(desk, message)
    assert preview.get("token") and "Entire track" in str(preview["details"]), preview
    assert [(s["kind"], s["id"]) for s in preview["subjects"]] == [("track", "t2")]
    assert stamp(desk) == before
    act(desk, act(desk, preview), undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("message", [
    "Put this segment’s caption back to “Um…”.",
    "请把这一段的字幕改成“Um…”。",
])
def test_typed_caption_target_still_corrects_only_one_segment(interview, model, message):
    queue, _ = model
    queue.extend([plan(dict(op="correct_transcript", segment=2, text="Um…")), KEEP])
    before = stamp(interview)
    preview = ask(interview, message)
    assert preview.get("token"), preview
    assert stamp(interview) == before
    applied = act(interview, preview)
    clip = interview.store.load(interview.p.id).clip("c1")
    prior = interview.p.clip("c1")
    old = prior.checks["transcript"]["segments"]
    new = clip.checks["transcript"]["segments"]
    assert new[1]["text"] == "Um…"
    assert new[:1] + new[2:] == old[:1] + old[2:]
    assert clip.takes == prior.takes
    act(interview, applied, undo=True)
    assert stamp(interview) == before
