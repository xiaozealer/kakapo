"""The model can follow and stop its own jobs and keep a stage list. Neither approves or applies anything."""
import json
import threading

from kakapo.project.model import ProjectError
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def helper(name, **arguments):
    return dict(kind="tool", name=name, arguments=arguments)


STAGES = [dict(title="Trim the intro", status="done"), dict(title="Lower the music", status="in_progress"),
          dict(title="Export", status="pending")]


def held_job(desk, *, render=True, clip="c1"):
    """Approve a proposal whose action waits until it is cancelled, so the job stays running."""
    turns = desk.service.turns
    released = threading.Event()

    def slow(cancel=None):
        (cancel or released).wait(5)
        raise ProjectError("Preview cancelled.")

    def start(card):
        action = turns._entries[card["token"]][2]
        turns._entries[card["token"]] = turns._entries[card["token"]][:2] + (
            type(action)(**{**action.__dict__, "call": slow, "render": render}),)
        reply = desk.client.post("/api/assistant/confirm", json=dict(token=card["token"])).json()
        assert reply.get("job"), reply
        return reply["job"]

    return start, released


def test_the_stage_list_is_shown_and_carried_to_the_next_turn(desk, model):
    queue, log = model
    queue.extend([helper("todo", items=STAGES), dict(kind="reply", text="Working through the stages.")])
    first = ask(desk, "Tidy this episode for release.")
    assert first["stages"] == STAGES and "Stage list · 3" in first["checked"]
    assert log[1][0]["observations"][0]["stages"] == STAGES
    queue.append(dict(kind="reply", text="Still on the music."))
    ask(desk, "Where are we?", previous=first)
    assert log[-1][0]["stages"] == STAGES


def test_the_stage_list_is_capped_and_validated(desk, model):
    queue, log = model
    too_many = [dict(title=f"Step {i}", status="pending") for i in range(13)]
    queue.extend([helper("todo", items=too_many), helper("todo", items=[dict(title="x" * 121, status="pending")]),
                  dict(kind="reply", text="Fine.")])
    card = ask(desk, "Plan the whole edit.")
    refused = log[-1][0]["rejected"]
    assert [r["status"] for r in refused] == ["invalid", "invalid"] and "stages" not in card


def test_job_status_lists_only_this_conversations_jobs_without_private_fields(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", gain_change_db=-3))])
    card = ask(desk, "Lower this clip by 3 dB.")
    start, released = held_job(desk)
    key = start(card)
    try:
        # A new chat on the same selection is another conversation: it sees no jobs.
        queue.extend([helper("job_status"), dict(kind="reply", text="None here.")])
        ask(desk, "Any jobs?")
        assert log[-1][0]["observations"][0] == dict(log[-1][0]["observations"][0], jobs=[], total=0)
        queue.extend([helper("job_status"), dict(kind="reply", text="One job is running.")])
        ask(desk, "Is it still running?", previous=card)
        jobs = log[-1][0]["observations"][0]
        assert jobs["total"] == 1 and jobs["jobs"][0] == dict(job="job1", title=card["confirm"], state="running",
                                                               can_cancel=True)
        assert key not in json.dumps(log[-1][0]) and card["token"] not in json.dumps(log[-1][0])
        # Another selection is another conversation: its jobs are not listed.
        queue.extend([helper("job_status"), dict(kind="reply", text="None here.")])
        ask(desk, "Any jobs?", clip="c2")
        assert log[-1][0]["observations"][0] == dict(log[-1][0]["observations"][0], jobs=[], total=0)
    finally:
        released.set()


def test_job_cancel_stops_only_a_cancellable_job_of_this_conversation(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", gain_change_db=-3))])
    card = ask(desk, "Lower this clip by 3 dB.")
    start, released = held_job(desk)
    key = start(card)
    job = desk.service.turns._jobs[key]
    # Not from another conversation: another selection, or a new chat on the same one.
    for other in (dict(clip="c2"), {}):
        queue.extend([helper("job_cancel", job="job1"), dict(kind="reply", text="Nothing to stop.")])
        ask(desk, "Stop it.", **other)
        refusal = log[-1][0]["observations"][0]
        assert refusal["status"] == "refused" and refusal["code"] == "unknown_job" and not job.cancelled.is_set()
    queue.extend([helper("job_cancel", job="job1"), dict(kind="reply", text="Stopping it.")])
    reply = ask(desk, "Stop the preview.", previous=card)
    assert log[-1][0]["observations"][0]["cancelled"] == "job1" and job.cancelled.is_set()
    assert "Stop requested · job1" in reply["checked"] and not reply.get("token")
    job.finished.wait(5)
    assert stamp(desk) == before
    released.set()


def test_an_apply_cannot_be_cancelled_by_the_model(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", gain_change_db=-3))])
    card = ask(desk, "Lower this clip by 3 dB.")
    start, released = held_job(desk, render=False)
    key = start(card)
    try:
        queue.extend([helper("job_cancel", job="job1"), KEEP])
        ask(desk, "Cancel that.", previous=card)
        result = log[-1][0]["observations"][0]
        assert result["status"] == "refused" and result["code"] == "not_cancellable"
        assert not desk.service.turns._jobs[key].cancelled.is_set()
    finally:
        released.set()


def test_native_calls_to_job_and_stage_tools_replay_like_other_helpers(desk, provider):
    queue, sent = provider
    queue.extend([response(call("assistant_todo", {"items": STAGES[:1]})),
                  response(call("assistant_job_status", {})),
                  response(text="All done.")])
    card = ask(desk, "Plan this, then check the jobs.")
    assert card["stages"] == STAGES[:1]
    names = {t["function"]["name"] for t in sent[0]["tools"]}
    assert {"assistant_todo", "assistant_job_status", "assistant_job_cancel"} <= names
    replayed = [m for m in sent[-1]["messages"] if m["role"] == "assistant" and m.get("tool_calls")]
    assert [m["tool_calls"][0]["function"]["name"] for m in replayed] == ["assistant_todo", "assistant_job_status"]
    results = [json.loads(m["content"]) for m in sent[-1]["messages"] if m["role"] == "tool"]
    assert results[0]["stages"] == STAGES[:1] and results[1]["jobs"] == []
