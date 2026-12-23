"""A conversation can move to another selection. Its capabilities stay behind."""
import json

import pytest

from kakapo.studio.conversation import function_calls
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_continuity import ask
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_attachment_import import attach
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk

MOVE = plan(dict(op="timeline_clip", pan=.32))


def follow(desk, context, key, *, status=200, text="Do the same here.", **extra):
    response = desk.client.post("/api/assistant", json=dict(context=context, message=text, historyFrom=key, **extra))
    assert response.status_code == status, response.text
    return response.json()


def timeline(desk, clip="c2", **extra):
    return dict(project=desk.p.id, workspace="timeline", clip=clip, **extra)


@pytest.mark.parametrize("message", ["Do the same here.", "这段也一样。"])
def test_repeat_on_another_clip_is_a_fresh_proposal(desk, model, message):
    queue, calls = model
    queue.extend([MOVE, MOVE, KEEP])
    first = act(desk, ask(desk, "Sit this a bit further to the right."))
    updated = stamp(desk)
    card = follow(desk, timeline(desk), first["turn"], text=message)
    assert card.get("token") and not card.get("resume"), card
    assert [(s["kind"], s["id"]) for s in card["subjects"]] == [("clip", "c2")]
    assert stamp(desk) == updated
    frame, schema = next((frame, schema) for frame, schema in calls if frame.get("user") == message)
    assert frame["editor_changed"] and "draft" not in frame
    old, = frame["history"]
    assert old["previous_selection"] and old["outcome"] == "applied"
    assert old["proposed_settings"] == [dict(op="timeline_clip", pan=.32)]
    selected, = (c for c in frame["reference"]["clips"] if c["selected"])
    assert "Theme" in selected["name"]
    native = function_calls.Menu(frame, schema).request["messages"]
    prior = json.loads(native[2]["content"])
    assert prior["outcome"] == "applied" and prior["previous_selection"]
    assert prior["proposed_settings"][0]["pan"] == .32
    assert "Interview" in native[2]["content"]
    assert all(x not in str(native) for x in (first["turn"], first["undo"], "/api/"))
    act(desk, first, undo=True, status=409)
    follow(desk, timeline(desk), first["turn"], status=409)
    second = act(desk, card)
    p = desk.store.load(desk.p.id)
    assert p.clip("c1").pan == p.clip("c2").pan == .32
    assert p.clip("c3") == desk.p.clip("c3")
    undo = act(desk, second, undo=True)
    assert stamp(desk) == updated
    follow(desk, timeline(desk, "c3"), undo["turn"], text="What happened?")
    assert calls[-1][0]["history"][-1]["outcome"] == "undone"


def test_reading_a_previous_draft_clears_paused_capabilities_and_preserves_manual_edits(desk, model):
    queue, calls = model
    queue.extend([MOVE, KEEP, KEEP, KEEP])
    draft = ask(desk, "Place the interview on the right.")
    aside = ask(desk, "Why?", previous=draft)
    assert aside["resume"] == "preview"
    p = desk.store.load(desk.p.id)
    p.clip("c1").pan = -.55
    desk.store.save(p)
    before = stamp(desk)
    card = follow(desk, timeline(desk), aside["turn"])
    frame = calls[-1][0]
    assert frame["history"][0]["outcome"] == "preview"
    assert all(e["previous_selection"] for e in frame["history"])
    assert not card.get("resume") and "draft" not in frame
    assert not card.get("token") and stamp(desk) == before
    act(desk, draft, status=409)
    for context in [timeline(desk), timeline(desk, "c1")]:
        assert desk.client.post("/api/assistant/resume", json=dict(turn=aside["turn"], context=context)).status_code == 409


def test_scope_restrictions_are_checked_before_consuming_a_turn(desk, model):
    queue, calls = model
    queue.extend([MOVE, KEEP])
    card = ask(desk, "Move to the right.")
    key = card["turn"]
    other = desk.store.create("Second studio")
    for context in [
        timeline(desk, "c1"), timeline(desk, direct=True), timeline(desk, dirty=True),
        dict(workspace="timeline", project=other.id), dict(workspace="studio"),
        dict(workspace="review", project=desk.p.id, clip="c2"),
    ]:
        follow(desk, context, key, status=409)
    for extra in (dict(previous=key), dict(historyOnly=True), dict(attachments=["a" * 18]), dict(intent="preview")):
        follow(desk, timeline(desk), key, status=422, **extra)
    assert not any(f.get("history") for f, _ in calls)
    saved = act(desk, card)
    assert saved.get("undo")
    act(desk, saved, undo=True)


def test_selection_handoff_does_not_expose_inspector_or_unsaved_threads(desk, model):
    queue, _ = model
    for context in (timeline(desk, "c1", direct=True), timeline(desk, "c1", dirty=True)):
        queue.append(KEEP)
        source = desk.client.post("/api/assistant", json=dict(context=context, message="What do I have?")).json()
        follow(desk, timeline(desk), source["turn"], status=409)


def test_cross_line_memory_cannot_change_chapters_or_reuse_an_approval(desk, studio, model):
    queue, calls = model
    queue.extend([KEEP, KEEP, KEEP])
    c = dict(studio.context, enhance="auto", line=1)
    key = desk.client.post("/api/assistant", json=dict(context=c, message="这句稍慢一些。")).json()["turn"]
    for invalid in [dict(c, chapter=2, line=2), dict(c, book="ffffffffffff", line=2),
                    dict(c, enhance="book", line=None), timeline(desk)]:
        follow(desk, invalid, key, status=409)
    response = follow(desk, dict(c, line=2), key, text="这句呢？")
    frame = calls[-1][0]
    assert frame["selection"]["line"] == 2 and frame["history"][-1]["previous_selection"]
    assert frame["history"][-1]["user"] == "这句稍慢一些。"
    assert not response.get("token") and not response.get("resume")
    fresh = desk.client.post("/api/assistant", json=dict(context=c, message="Fresh chat"))
    assert fresh.status_code == 200 and not calls[-1][0]["history"]


@pytest.mark.parametrize(("budget", "count"), [(1, 1), (8, 2), ("full", 2)])
def test_handoff_uses_the_configured_memory_and_latest_clip_boundaries(desk, model, budget, count):
    queue, calls = model
    queue.extend([KEEP] * 3)
    first = ask(desk, "Can you hear a cut?", historyTurns=budget)
    second = follow(desk, timeline(desk, rangeStart=.1, rangeEnd=.8), first["turn"], historyTurns=budget)
    follow(desk, timeline(desk, rangeStart=.9, rangeEnd=1.4), second["turn"], historyTurns=budget)
    frame = calls[-1][0]
    assert len(frame["history"]) == count and all(x["previous_selection"] for x in frame["history"])
    assert frame["selection"]["rangeStart"] == .9 and frame["selection"]["rangeEnd"] == 1.4
    selected, = (item for item in frame["reference"]["clips"] if item["selected"])
    assert selected["selection_seconds"] == [.9, 1.4]


def test_files_and_expired_turns_do_not_silently_become_context(desk, model):
    queue, calls = model
    queue.extend([KEEP, KEEP])
    ref = attach(desk, "private-example.txt", b"untouched test reference")
    prior = ask(desk, "Describe the text.", attachments=[ref])
    follow(desk, timeline(desk), prior["turn"], status=409)
    follow(desk, timeline(desk), "unknown-previous-turn", status=409)
    assert len(calls) == 1
    ask(desk, "A new chat", clip="c2")
    assert not calls[-1][0]["history"] and "private-example.txt" not in str(calls[-1][0])


def test_current_levels_supersede_historical_changes_after_manual_edit(desk, model):
    queue, calls = model
    queue.extend([plan(dict(op="timeline_track", track="Room tone", gain_change_db=-4)), KEEP, KEEP])
    saved = act(desk, ask(desk, "Turn the atmosphere down 4 dB.", clip=None))
    project = desk.store.load(desk.p.id)
    project.track("t3").gain_db = 1
    desk.store.save(project)
    ask(desk, "Tell me where it is now.", clip=None, previous=saved, historyOnly=True)
    frame = calls[-1][0]
    prior, = frame["history"]
    assert prior["outcome"] == "applied" and not prior.get("previous_selection")
    assert prior["proposed_settings"][0]["gain_change_db"] == -4
    now = next(t for t in frame["reference"]["tracks"] if "Room tone" in t["name"])
    assert frame["editor_changed"] and now["level_db"] == 1
    act(desk, saved, undo=True, status=409)


@pytest.mark.parametrize("undo", [False, True])
def test_question_about_a_preview_never_receives_the_approval_outcome(desk, model, undo):
    queue, calls = model
    queue.extend([MOVE, KEEP, KEEP, KEEP])
    draft = ask(desk, "Put this to the right.")
    discussion = ask(desk, "Why did you choose that?", previous=draft)
    assert discussion["resume"] == "preview"
    resumed = desk.client.post("/api/assistant/resume", json=dict(
        turn=discussion["turn"], context=timeline(desk, "c1")))
    assert resumed.status_code == 200
    saved = act(desk, resumed.json())
    if undo:
        queue.append(KEEP)
        last = ask(desk, "How can I undo it?", previous=saved)
        receipt = desk.client.post("/api/assistant/resume", json=dict(
            turn=last["turn"], context=timeline(desk, "c1"))).json()
        assert receipt["undo"] == saved["undo"]
        saved = act(desk, receipt, undo=True)
    follow(desk, timeline(desk), saved["turn"])
    history = calls[-1][0]["history"]
    if undo:
        assert len(history) == 3 and history[-1]["user"] == "How can I undo it?"
    action, answer = history[:2]
    assert action["outcome"] == ("undone" if undo else "applied")
    assert action["proposed_settings"][0]["pan"] == .32
    assert answer["stage"] == "written reply only" and not answer.get("result")


def test_undo_cannot_turn_a_reference_into_portable_history(desk, model):
    queue, _ = model
    queue.extend([MOVE, KEEP])
    ref = attach(desk, "private-notes.txt", b"private production note")
    draft = ask(desk, "Pan this recording right.", attachments=[ref])
    assert draft.get("token"), draft
    saved = act(desk, draft)
    undone = act(desk, saved, undo=True)
    follow(desk, timeline(desk), undone["turn"], status=409)
