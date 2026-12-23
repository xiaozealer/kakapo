"""The draft workspace: timeline and chapter drafts read the same way to the model, and a timeline
draft from timeline edits is extended by the next edit with one new approval for all of it."""
import json

from kakapo.project.store import LOCKED
from kakapo.studio.conversation import drafts
from kakapo.studio.conversation.director import Director
from tests.scene_reader import reader
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import REQUEST, story
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book

SUMMARY = {"kind", "changes", "subjects", "user_can", "model_can", "action", "title", "pending", "instruction"}


def test_a_timeline_draft_is_shown_to_the_model_without_private_handles(desk, model):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    card = ask(desk, "Lower this clip by 3 dB.")
    queue.append(dict(kind="reply", text="It is 3 dB lower."))
    ask(desk, "What did you change?", previous=card)
    draft = log[-1][0]["draft"]
    assert SUMMARY <= draft.keys() and draft["kind"] == "timeline" and draft["changes"] == 1
    clip, = draft["subjects"]
    assert clip["kind"] == "clip" and clip["controls"] == [{"field": "gain_db", "from": 0.0, "to": -3.0}]
    assert "add timeline edits" in draft["model_can"]
    wire = json.dumps(log[-1][0])
    assert card["token"] not in wire and "execute" not in wire and "/api/" not in wire


def test_a_chapter_draft_reads_the_same_way_and_its_level_revision_goes_through_the_protocol(studio, desk, model,
                                                                                           monkeypatch):
    read = reader({"The door slammed.": ("door", "slammed"), "The bell rang twice.": ("bell", "bell rang", 2)})
    monkeypatch.setattr(Director, "ask", lambda self, *a, **kw: read(*a, **kw))
    story(studio, ["The door slammed.", "They waited.", "The bell rang twice.", "They left."])
    replies, calls = model
    replies.append(plan(dict(op="score", layers=["effects"])))
    draft = act(desk, book(desk, studio, REQUEST, line=None))
    replies.extend([dict(kind="tool", name="level", arguments={"delta_db": -3})])
    quieter = book(desk, studio, "A little quieter.", draft, line=None)
    frame = calls[-1][0]
    shown = frame["draft"]
    assert SUMMARY <= shown.keys() and shown["kind"] == "chapter" and "level" in shown["model_can"]
    assert shown["audition"] and "add timeline edits" not in shown["model_can"]
    assert "level" in frame["tools"]
    assert quieter["token"] and any(d.startswith("Level change") and "-3 dB" in d for d in quieter["details"])
    assert draft["token"] not in json.dumps(frame)
    # The first approval was retired when the revision replaced it.
    act(desk, draft, status=409)
    act(desk, act(desk, quieter), undo=True)


def test_two_timeline_edits_become_one_draft_with_one_approval(desk, model):
    queue, log = model
    before = stamp(desk)
    original = desk.store.load(desk.p.id)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = ask(desk, "Lower this clip by 3 dB.")
    queue.append(plan(dict(op="timeline_track", track="Theme", mute=True)))
    both = ask(desk, "Also mute the Theme track.", previous=first)
    assert both["token"] and both["token"] != first["token"]
    assert both["title"] == "Preview 2 timeline edits" and len(both["details"]) == 2
    assert both["details"][0].startswith("1. ") and both["details"][1].startswith("2. ")
    assert stamp(desk) == before
    # The first approval is gone: only the combined draft can be applied.
    act(desk, first, status=409)
    receipt = act(desk, both)
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").gain_db == original.clip("c1").gain_db - 3
    assert next(t for t in saved.tracks if t.name == "Theme").mute
    # Undo restores the state before either edit.
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_a_third_edit_extends_the_same_draft_and_the_model_sees_every_change(desk, model):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = ask(desk, "Lower this clip by 3 dB.")
    queue.append(plan(dict(op="timeline_track", track="Theme", mute=True)))
    second = ask(desk, "Mute the Theme track.", previous=first)
    queue.append(plan(dict(op="timeline_track", track="Room tone", mute=True)))
    third = ask(desk, "And the room tone.", previous=second)
    assert third["title"] == "Preview 3 timeline edits" and len(third["details"]) == 3
    queue.append(dict(kind="reply", text="Three changes are waiting."))
    ask(desk, "What is pending?", previous=third)
    shown = log[-1][0]["draft"]
    assert shown["changes"] == 3 and shown["edits"] == 3


def test_a_draft_made_from_an_older_revision_is_not_extended(desk, model):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = ask(desk, "Lower this clip by 3 dB.")
    # The saved project changes outside the conversation: the old draft no longer describes it.
    p = desk.store.load(desk.p.id)
    p.clip("c2").gain_db = -6
    desk.store.save(p)
    after = stamp(desk)
    state = desk.service.turns._entries[first["turn"]][2].state
    assert drafts.stack_base(state, p) is None
    # As before the draft workspace, timeline edits stay closed while that stale preview is pending.
    queue.extend([plan(dict(op="timeline_track", track="Theme", mute=True)), KEEP])
    second = ask(desk, "Mute the Theme track.", previous=first)
    assert not second.get("token") and "timeline_track" not in log[-1][0]["tools"].get("plan", {}).get("operations", {})
    assert stamp(desk) == after


def test_a_protected_track_still_refuses_an_extended_draft(desk, model):
    queue, _ = model
    p = desk.store.load(desk.p.id)
    next(t for t in p.tracks if t.name == "Theme").extra[LOCKED] = True
    desk.store.save(p)
    before = stamp(desk)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = ask(desk, "Lower this clip by 3 dB.")
    assert first["token"]
    queue.extend([plan(dict(op="timeline_track", track="Theme", mute=True)), KEEP])
    reply = ask(desk, "Mute the Theme track too.", previous=first)
    assert not reply.get("token") and stamp(desk) == before


def test_dismissing_or_approving_retires_the_draft(desk, model):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = ask(desk, "Lower this clip by 3 dB.")
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    assert desk.client.post("/api/assistant/dismiss", json=dict(turn=first["turn"], context=ctx)).status_code == 200
    queue.append(dict(kind="reply", text="Nothing is pending."))
    ask(desk, "Anything pending?", previous=first)
    assert "draft" not in log[-1][0]
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-2)))
    second = ask(desk, "Lower it by 2 dB.")
    receipt = act(desk, second)
    queue.append(dict(kind="reply", text="Applied."))
    ask(desk, "Done?", previous=receipt)
    assert "draft" not in log[-1][0]
