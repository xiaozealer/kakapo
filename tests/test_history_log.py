"""The model's history comes back from the chat's event log after a restart, and long chats are compacted."""
import json

import pytest

from kakapo.studio.conversation import memory
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act
from tests.test_conversation import desk as desk


def post(desk, status=200, **data):
    r = desk.client.post("/api/assistant", json=data)
    assert r.status_code == status, r.text
    return r.json()


def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def without_selection(entries):
    return [{k: v for k, v in entry.items() if k != "previous_selection"} for entry in entries]


def test_history_after_a_restart_equals_the_history_before_it(desk, model):
    queue, _ = model
    ctx = context(desk)
    queue.append(dict(kind="reply", text="Use a softer fade."))
    first = post(desk, message="How should this clip end?", context=ctx, session="new")
    key = first["session"]
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, message="Lower it by 3 dB", context=ctx, session=key, previous=first["turn"])
    receipt = act(desk, draft)
    # The history the next turn would see in this process.
    live, _ = desk.service.turns.previous(ctx, receipt["turn"])
    # The same chat after a restart: the in-memory turns are gone; only the log remains.
    desk.service.turns._entries.clear()
    _, saved = desk.service.sessions.bind(key, ctx, restore=True)
    assert without_selection(saved["dialogue"]) == without_selection(live["dialogue"])
    assert all(entry["previous_selection"] for entry in saved["dialogue"])
    assert saved["dialogue"][-1]["outcome"] == "applied"
    # Nothing restored can carry an approval.
    assert draft["token"] not in json.dumps(saved) and receipt["undo"] not in json.dumps(saved)


def test_a_pending_preview_comes_back_expired_and_cannot_receive_a_result(desk, model):
    queue, log = model
    ctx = context(desk)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, message="Lower it by 3 dB", context=ctx, session="new")
    desk.service.turns._entries.clear()
    queue.append(dict(kind="reply", text="It was not applied."))
    post(desk, message="Did that apply?", context=ctx, session=draft["session"])
    entry, = log[-1][0]["history"]
    assert entry["outcome"] == "expired" and not entry["proposal"] and entry["stage"] == "expired preview only"


def test_a_private_turn_is_a_boundary_the_restore_never_crosses(desk, model):
    queue, _ = model
    ctx = context(desk)
    queue.append(dict(kind="reply", text="Noted."))
    first = post(desk, message="Remember the brass tone", context=ctx, session="new")
    recording, _ = desk.service.sessions.bind(first["session"], ctx)
    recording.boundary()  # A later private turn: its content is never logged.
    desk.service.turns._entries.clear()
    _, saved = desk.service.sessions.bind(first["session"], ctx, restore=True)
    assert saved is None
    assert {e["event"] for e in desk.service.sessions.events(first["session"])} >= {"turn/history", "turn/boundary"}


def test_a_private_exchange_never_reaches_the_log_through_a_later_turn(desk, model):
    queue, _ = model
    ctx = context(desk)
    queue.append(dict(kind="reply", text="Noted the unsaved take."))
    first = post(desk, message="Unsaved lyric: violet harbour", context=dict(ctx, dirty=True), session="new")
    queue.append(dict(kind="reply", text="Saved now."))
    post(desk, message="Thanks", context=ctx, session=first["session"], previous=first["turn"])
    logged = json.dumps(desk.service.sessions.events(first["session"]))
    assert "violet harbour" not in logged and "unsaved take" not in logged
    assert any(e["event"] == "turn/history" for e in desk.service.sessions.events(first["session"]))


@pytest.fixture
def summarizer(monkeypatch):
    prompts, replies = [], []

    def converse(self, prompt, schema, *, max_tokens=400, decode=None):
        assert list(schema["properties"]) == ["summary"]
        prompts.append(prompt)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return dict(summary=reply)

    monkeypatch.setattr(Director, "converse", converse)
    return prompts, replies


def chat(desk, model, turns, limit):
    queue, log = model
    ctx = context(desk)
    previous = None
    key = "new"
    for i in range(turns):
        queue.append(dict(kind="reply", text=f"Answer {i}."))
        reply = post(desk, message=f"Question {i}", context=ctx, session=key, historyTurns=limit,
                     **({"previous": previous} if previous else {}))
        key, previous = reply["session"], reply["turn"]
    return key, log


def test_a_long_chat_is_folded_into_one_logged_summary(desk, model, summarizer):
    prompts, replies = summarizer
    replies.append("The user asked questions 0 and 1 and got answers 0 and 1.")
    key, log = chat(desk, model, 4, 2)
    # Turn 4 has three earlier entries, more than the setting of 2: the oldest are summarized once.
    assert len(prompts) == 1 and "Question 0" in prompts[0] and "Question 2" not in prompts[0]
    history = log[-1][0]["history"]
    assert history[0]["summary"] and history[0]["assistant"].startswith("The user asked")
    assert [e["user"] for e in history[1:]] == ["Question 2"]
    summary, = [e for e in desk.service.sessions.events(key) if e["event"] == "compaction/summary"]
    assert summary["covers"] == 2 and summary["kept"] == 1
    # The next turn keeps the summary and does not summarize again yet.
    queue, _ = model
    queue.append(dict(kind="reply", text="Answer 4."))
    last = log[-1][0]
    turn = desk.service.turns._entries and next(k for k, v in reversed(desk.service.turns._entries.items())
                                                if v[1] == "turn")
    post(desk, message="Question 4", context=context(desk), session=key, historyTurns=2, previous=turn)
    assert len(prompts) == 1 and log[-1][0]["history"][0]["summary"] and last is not log[-1][0]


def test_the_summary_reaches_the_native_model_as_context(desk, model, summarizer):
    from kakapo.studio.conversation import function_calls

    prompts, replies = summarizer
    replies.append("Earlier: the user chose a brass tone.")
    _, log = chat(desk, model, 4, 2)
    messages = function_calls._messages(dict(log[-1][0], tools={}))
    context_message = messages[-1]["content"]
    assert context_message.startswith("Studio context") and "Earlier: the user chose a brass tone." in context_message
    # The summary is context, never a message the user sent.
    assert not any(m["role"] == "user" and m["content"] == '""' for m in messages)


def test_a_failed_summary_falls_back_to_trimming(desk, model, summarizer):
    prompts, replies = summarizer
    replies.append(RuntimeError("model unavailable"))
    _, log = chat(desk, model, 4, 2)
    history = log[-1][0]["history"]
    assert len(prompts) == 1 and not any(e.get("summary") for e in history)
    assert [e["user"] for e in history] == ["Question 1", "Question 2"]


def test_the_summarizer_never_sees_approval_state(desk, model, summarizer):
    prompts, replies = summarizer
    replies.append("A clip was lowered by 3 dB and applied.")
    queue, log = model
    ctx = context(desk)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, message="Lower it by 3 dB", context=ctx, session="new", historyTurns=2)
    receipt = act(desk, draft)
    previous, key = receipt["turn"], draft["session"]
    for i in range(3):
        queue.append(dict(kind="reply", text=f"Answer {i}."))
        reply = post(desk, message=f"Question {i}", context=ctx, session=key, historyTurns=2, previous=previous)
        previous = reply["turn"]
    assert prompts, "a summary should have been requested"
    text = " ".join(prompts)
    for secret in (draft["token"], receipt["undo"], draft["turn"]):
        assert secret not in text
    assert all(set(entry) <= set(memory.SUMMARY_FIELDS)
               for entry in json.loads(prompts[0].split("\n", 1)[1]))
