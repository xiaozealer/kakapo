"""Chats are local text, separate from the process that owns previews and actions."""
import json
import sqlite3

import pytest
from fastapi import HTTPException

from kakapo.studio.conversation import sessions
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk


def post(desk, path, status=200, **data):
    r = desk.client.post("/api/assistant" + path, json=data)
    assert r.status_code == status, r.text
    return r.json()


def test_saved_chat_restarts_with_text_and_current_selection_only(desk, model):
    queue, log = model
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    queue.append(dict(kind="reply", text="Use an intimate delivery."))
    first = post(desk, "", message="Remember the direction 轻声", context=ctx, session="new")
    key = first["session"]
    desk.service.turns._entries.clear()
    loaded = post(desk, "/sessions/open", context=ctx)
    assert loaded["id"] == key and loaded["entries"][0]["detail"] == "Use an intimate delivery."
    assert first["turn"] not in json.dumps(loaded)
    assert post(desk, "/sessions", query="轻声")["items"][0]["id"] == key
    post(desk, "/sessions/rename", id=key, title="Act one")
    assert post(desk, "/sessions", query="ACT ONE")["items"][0]["id"] == key
    other = dict(ctx, workspace="review")
    assert not post(desk, "/sessions/open", context=other, id=key)["current"]
    post(desk, "", 409, message="There too", session=key, context=other)
    queue.append(dict(kind="reply", text="A quieter voice."))
    current = post(desk, "", context=dict(ctx, clip="c2"), session=key, message="How should it sound?")
    frame = log[-1][0]
    assert current["session"] == key and frame["history"][0]["previous_selection"]
    assert frame["history"][0]["user"] == "Remember the direction 轻声"
    assert "draft" not in frame and frame["editor_changed"]
    assert len(post(desk, "/sessions/open", context=ctx)["entries"]) == 2
    post(desk, "/sessions/delete", id=key)
    post(desk, "/sessions/open", context=ctx, id=key, status=404)
    assert not post(desk, "/sessions")["items"]


def test_proposal_apply_and_undo_are_saved_but_never_restored_as_tickets(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    before = stamp(desk)
    draft = post(desk, "", context=ctx, session="new", message="Make this clip quieter by 3 dB")
    assert draft.get("token"), draft
    receipt = act(desk, draft)
    undone = act(desk, receipt, undo=True)
    assert stamp(desk) == before
    assert receipt["session"] == undone["session"] == draft["session"]
    saved = post(desk, "/sessions/open", context=ctx)
    assert len(saved["entries"]) == 3
    assert saved["entries"][0]["preview"] and saved["entries"][-1]["user"] == "Undo"
    text = json.dumps(saved)
    for secret in (draft["token"], receipt["undo"], draft["turn"], "/api/assistant/audio/"):
        assert secret not in text


@pytest.mark.parametrize("context", [
    dict(workspace="studio"), dict(workspace="voices", voice="Ming"), dict(workspace="exports"),
    dict(workspace="script", book="123456789abc", chapter=1),
    dict(workspace="review", book="123456789abc", chapter=2),
    dict(workspace="timeline", project="podcast"),
])
def test_reopen_in_a_new_store_isolated_by_workspace_and_document(tmp_path, context):
    store = sessions.Sessions(tmp_path)
    record, _ = store.bind("new", context)
    reply = dict(title="A reply", detail="Coastal breeze", token="private", audio=[dict(url="private")])
    record.append("风声", reply)
    store = sessions.Sessions(tmp_path)
    assert store.read(context)["id"] == record.id
    assert store.search(sessions.Search())["items"][0]["destination"] == context
    assert "private" not in json.dumps(store.read(context))
    assert "entries" not in store.read(dict(context, project="other"))
    assert not sessions.Sessions(tmp_path / "another").search(sessions.Search())["items"]
    for _ in range(3):
        record.append("Continue", dict(detail="OK"))
    _, limited = store.bind(record.id, context, restore=True, limit=2)
    _, full = store.bind(record.id, context, restore=True, limit="full")
    assert len(limited["dialogue"]) == 2 and len(full["dialogue"]) == 4


def test_retention_private_boundaries_and_deleted_session_cannot_be_resurrected(tmp_path):
    store = sessions.Sessions(tmp_path)
    ctx = dict(workspace="studio")
    record, _ = store.bind("new", ctx, attachments=True)
    record.append("Private", dict(detail="Reference one"))
    assert not store.bind(record.id, ctx, restore=True)[1]
    store.preference(sessions.Preference(days="off"))
    record.append("Not saved", {})
    assert len(store.read(ctx, record.id)["entries"]) == 1
    assert "entries" not in store.read(ctx)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE sessions SET updated=0")
    store.preference(sessions.Preference(days="7"))
    reply = {}
    record.append("Late result", reply)
    assert reply.get("historyError") and not store.search(sessions.Search())["items"]
    with pytest.raises(HTTPException):
        store.bind(record.id, ctx)


def test_tasks_have_independent_context_selection_and_archive(desk, model):
    queue, log = model
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    queue.extend([dict(kind="reply", text="OK") for _ in range(3)])
    a = post(desk, "", context=ctx, session="new", message="Mix the podcast")
    b = post(desk, "", context=ctx, session="new", message="写片头词")
    first, second = a["session"], b["session"]
    assert first != second and not log[-1][0].get("history")
    assert post(desk, "/sessions/open", context=ctx)["id"] == second
    for field in ("previous", "historyFrom"):
        post(desk, "", 409, context=ctx, session=second, message="continue", **{field: a["turn"]})
    post(desk, "/sessions/flag", id=first, flag="pinned", value=True)
    assert post(desk, "/sessions", context=ctx)["items"][0]["pinned"]
    assert post(desk, "/sessions/open", context=ctx)["id"] == second
    other = dict(ctx, project="elsewhere")
    assert not post(desk, "/sessions", context=other)["items"]
    assert not post(desk, "/sessions/open", context=other, id=first, activate=True)["current"]
    assert post(desk, "/sessions/open", context=ctx)["id"] == second
    post(desk, "/sessions/open", context=ctx, id=first, activate=True)
    assert post(desk, "/sessions/open", context=dict(ctx, clip="c2"))["id"] == first
    post(desk, "", context=ctx, session=first, message="another idea")
    assert [entry["user"] for entry in log[-1][0]["history"]] == ["Mix the podcast"]
    post(desk, "/sessions/flag", id=first, flag="archived", value=True)
    assert not post(desk, "/sessions/open", context=ctx).get("entries")
    assert not post(desk, "/sessions/open", context=ctx, id=first, activate=True)["current"]
    post(desk, "", 409, context=ctx, session=first, message="continue")
    assert [i["id"] for i in post(desk, "/sessions", archived=True)["items"]] == [first]
    assert [i["id"] for i in post(desk, "/sessions")["items"]] == [second]
    post(desk, "/sessions/flag", id=first, flag="archived", value=False)
    assert post(desk, "/sessions/open", context=ctx, id=first, activate=True)["current"]
    post(desk, "/sessions/delete", id=first)
    assert post(desk, "/sessions/open", context=ctx)["id"] == second


def test_task_selection_survives_restart_without_crossing_books_or_chapters(tmp_path):
    store = sessions.Sessions(tmp_path)
    chapters = [dict(workspace="script", book=b, chapter=n)
                for b, n in [("one", 1), ("two", 1), ("one", 2)]]
    for chapter in chapters:
        for title in ("Cast", "Effects"):
            recording, _ = store.bind("new", chapter)
            recording.append(title, {})
            if title == "Cast":
                selected = recording.id
        store.read(chapter, selected, activate=True)
    store = sessions.Sessions(tmp_path)
    assert len({store.read(chapter)["id"] for chapter in chapters}) == 3
    for chapter in chapters:
        assert store.read(chapter)["title"] == "Cast"
        assert len(store.search(sessions.Search(), chapter)["items"]) == 2


def test_explicit_new_chat_survives_reopen_without_empty_transcript(tmp_path):
    store = sessions.Sessions(tmp_path)
    ctx = dict(workspace="studio")
    task, _ = store.bind("new", ctx)
    task.append("Voice design", {})
    store.read(ctx, activate=True)
    assert not sessions.Sessions(tmp_path).read(ctx).get("entries")
    assert len(store.search(sessions.Search())["items"]) == 1


def test_approved_workflow_opens_only_next_step_in_new_project(desk):
    ctx = dict(workspace="studio")
    store = desk.service.sessions
    previous, _ = store.bind("new", ctx)
    previous.append("Private discussion", {})
    result = desk.service.turns.present(
        ctx, dict(project=desk.p.id, confirm="Add layer", execute=lambda: {}, title="New layer"),
        scope=desk.p.name, recording=previous, prompt="Create project")
    destination = dict(workspace="timeline", project=desk.p.id)
    assert result["session"] != previous.id
    assert store.read(ctx)["id"] == previous.id
    assert [row["user"] for row in store.read(destination)["entries"]] == ["Create project"]
    desk.service.turns.check_session(result["turn"], result["session"])
    with pytest.raises(HTTPException):
        desk.service.turns.check_session(result["turn"], previous.id)


def test_history_supplies_only_a_document_destination(desk):
    context = dict(workspace="timeline", project=desk.p.id, clip="c1", lang="zh",
                   rangeStart=0.3, rangeEnd=1.5)
    task = post(desk, "", session="new", context=context, message="轻一点")
    row, = post(desk, "/sessions")["items"]
    assert row["id"] == task["session"]
    assert row["destination"] == {"workspace": "timeline", "project": desk.p.id}
    assert task["turn"] not in json.dumps(row)
    other = dict(workspace="exports")
    assert not post(desk, "/sessions/open", context=other, id=row["id"], activate=True)["current"]
    post(desk, "", 409, context=other, session=row["id"], message="continue")


def test_the_log_records_what_the_model_saw_and_each_approved_action(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="list_projects")), plan(dict(op="timeline_clip", gain_change_db=-3))])
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    draft = post(desk, "", context=ctx, session="new", message="Check the projects, then lower this clip by 3 dB")
    receipt = act(desk, draft)
    act(desk, receipt, undo=True)
    events = desk.service.sessions.events(draft["session"])
    kinds = [e["event"] for e in events]
    assert "tool/result" in kinds
    started = [e for e in events if e["event"] == "action/started"]
    finished = [e for e in events if e["event"] == "action/finished"]
    assert [e["kind"] for e in started] == ["apply", "undo"] or [e["kind"] for e in started] == ["render", "apply", "undo"]
    assert {e["action"] for e in started} == {e["action"] for e in finished}
    # Each started under a receipt; each apply or undo is applied with what it changed.
    assert all(e["receipt"]["units"] for e in started)
    assert [e["outcome"] for e in finished if e["outcome"] != "ok"] == ["applied", "applied"]
    assert all(e["changed"][0]["id"] == "c1" for e in finished if e["outcome"] == "applied")
    assert draft["token"] not in json.dumps(events)


# Nothing was saved before each of these raised, so whatever the exception, nothing changed.
@pytest.mark.parametrize("error, outcome", [(RuntimeError("worker crashed at /private/path.wav"), "failed"),
                                            (ValueError("Cannot read /private/path.wav"), "refused"),
                                            (KeyError("/private/path.wav"), "failed")])
def test_an_approved_action_that_fails_is_reported_to_the_next_turn(desk, model, monkeypatch, error, outcome):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    draft = post(desk, "", context=ctx, session="new", message="Lower this clip by 3 dB")
    turns = desk.service.turns
    action = turns._entries[draft["token"]][2]

    def broken(*_):
        raise error

    turns._entries[draft["token"]] = turns._entries[draft["token"]][:2] + (
        type(action)(**{**action.__dict__, "call": broken, "render": False}),)
    r = desk.client.post("/api/assistant/confirm", json=dict(token=draft["token"]))
    while r.is_success and r.json().get("job"):
        r = desk.client.get("/api/assistant/jobs/" + r.json()["job"])
    assert r.status_code in (409, 500)
    # The follow-up continues the conversation instead of expiring, and the model learns the outcome.
    queue.append(dict(kind="reply", text="Noted."))
    post(desk, "", context=ctx, session=draft["session"], previous=draft["turn"], message="What happened?")
    entry, = [e for e in log[-1][0]["history"] if e.get("outcome") == outcome]
    assert "Nothing changed" in entry["result"]["detail"] and "/private/path.wav" not in json.dumps(log[-1][0])
    finished, = [e for e in desk.service.sessions.events(draft["session"]) if e["event"] == "action/finished"]
    assert finished["outcome"] == outcome


def test_an_action_interrupted_by_a_restart_is_restored_as_unknown(desk, model):
    queue, log = model
    queue.append(dict(kind="reply", text="Sure."))
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    first = post(desk, "", context=ctx, session="new", message="Lower this clip by 3 dB")
    key = first["session"]
    recording, _ = desk.service.sessions.bind(key, ctx)
    recording.event("action/started", action="job-1", kind="apply", title="Lower this clip by 3 dB",
                    prompt="Lower this clip by 3 dB")
    desk.service.turns._entries.clear()  # The app stopped before the action finished.
    queue.append(dict(kind="reply", text="Let me check."))
    post(desk, "", context=ctx, session=key, message="Did that work?")
    entry, = [e for e in log[-1][0]["history"] if e.get("outcome") == "unknown"]
    # A receipt from before receipts carried fingerprints: Studio cannot tell, so it is unknown.
    assert entry["stage"].startswith("approved action, outcome unknown") and "Read the saved state" in entry["result"]["detail"]
    # Reported once: the restore records the finish.
    assert any(e["event"] == "action/finished" and e["outcome"] == "unknown"
               for e in desk.service.sessions.events(key))


def test_an_action_still_running_is_never_restored_as_unknown(desk, model):
    queue, _ = model
    queue.append(dict(kind="reply", text="Sure."))
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    key = post(desk, "", context=ctx, session="new", message="Render the preview")["session"]
    recording, _ = desk.service.sessions.bind(key, ctx)
    recording.event("action/started", action="job-1", kind="render", title="Render", prompt="Render the preview")
    # A follow-up that is not a restore, and a restore while the job still runs here, leave it alone.
    desk.service.sessions.bind(key, ctx)
    desk.service.sessions.bind(key, ctx, restore=True, running={"job-1"})
    assert not any(e["event"] == "action/finished" for e in desk.service.sessions.events(key))
