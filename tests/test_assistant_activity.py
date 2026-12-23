"""The assistant's live activity: turn and job runs, the event stream, steering and the saved summary.

A scripted local model drives the real harness, reads, proposals and approvals (tests/test_conversation.py).
"""
import json
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import pytest

from kakapo import activity, cancellation
from kakapo.studio.conversation import dialogue, function_calls, harness, turns
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.tasks import ExecutorSteps
from tests.test_conversation import desk as desk  # noqa: F401
from tests.test_conversation import stamp
from tests.test_conversation import studio as studio  # noqa: F401

READ = dict(kind="tool", name="lookup", arguments=dict(source="actions"))
REPLY = dict(kind="reply", text="Done.")


class Script(deque):
    """Scripted decisions, and the frames the model was sent."""

    def __init__(self):
        super().__init__()
        self.frames = []


@pytest.fixture
def model(desk, monkeypatch):
    """A scripted local model: each entry is a decision, or a callable of the frame that returns one."""
    queue = Script()
    frames = queue.frames

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        frames.append(frame)
        assert queue, frame
        step = queue.popleft()
        return step(frame) if callable(step) else step

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", turn)
    return queue


def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def post(desk, message, request_id=None, status=200, **fields):
    payload = dict(message=message, context=context(desk), **fields)
    if request_id:
        payload["requestId"] = request_id
    r = desk.client.post("/api/assistant", json=payload)
    assert r.status_code == status, r.text
    return r.json()


def events(key, after=0):
    return activity.HUB.get(key).since(after)[0]


def steps(evs):
    """step.started events with their matching step.ended, in order."""
    ended = {e["step"]: e for e in evs if e["type"] == "step.ended"}
    return [(e, ended.get(e["step"])) for e in evs if e["type"] == "step.started"]


def sse(body):
    """Parse an event-stream body into (id, event) pairs, skipping keep-alive comments."""
    out = []
    for block in body.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        lines = dict(line.split(": ", 1) for line in block.split("\n"))
        out.append((int(lines["id"]), json.loads(lines["data"])))
    return out


def test_a_turn_with_a_read_then_a_reply_is_one_ordered_run(desk, model):
    model.extend([READ, REPLY])
    card = post(desk, "Which actions can I use here?", "turn-read-reply-1")
    evs = events("turn-read-reply-1")
    assert [e["seq"] for e in evs] == list(range(1, len(evs) + 1))
    assert evs[0]["type"] == "run.started" and evs[0]["kind"] == "turn"
    assert evs[-1]["type"] == "run.ended" and evs[-1]["status"] == "completed"
    rows = [(start["kind"], start["name"], start.get("label"), end["status"]) for start, end in steps(evs)]
    assert rows == [("model", "decide", None, "ok"), ("tool", "assistant_lookup", "Look up", "ok"),
                    ("model", "decide", None, "ok")]
    lookup = steps(evs)[1][0]
    assert lookup["label_zh"] == "查询" and lookup.get("parent") is None
    # The POST answers as before, plus the summary; the run's last event carries the same card.
    assert card["detail"] == "Done." and card["activity"]["actions"] == 1
    assert [s["kind"] for s in card["activity"]["steps"]] == ["model", "tool", "model"]
    assert evs[-1]["reply"]["detail"] == "Done." and evs[-1]["reply"]["turn"] == card["turn"]
    assert evs[-1]["summary"]["actions"] == 1
    # Labels, outcomes and durations only: no arguments, results or prompts.
    text = json.dumps(evs)
    assert "Which actions" not in json.dumps(card["activity"]) and '"source"' not in text


def test_the_event_stream_frames_resumes_and_never_runs_anything_again(desk, model, monkeypatch):
    reads = []
    real = dialogue.Dialogue._read
    monkeypatch.setattr(dialogue.Dialogue, "_read", lambda self, query: reads.append(query) or real(self, query))
    model.extend([READ, REPLY])
    post(desk, "Which actions can I use here?", "turn-stream-1")
    assert len(reads) == 1
    r = desk.client.get("/api/assistant/runs/turn-stream-1/events")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-accel-buffering"] == "no"
    full = sse(r.text)
    assert [i for i, _ in full] == [e["seq"] for _, e in full] == list(range(1, len(full) + 1))
    assert full[-1][1]["type"] == "run.ended"
    # Resume after the last event seen: nothing is repeated or skipped.
    again = sse(desk.client.get("/api/assistant/runs/turn-stream-1/events", headers={"Last-Event-ID": "3"}).text)
    assert [i for i, _ in again] == list(range(4, len(full) + 1))
    after = sse(desk.client.get("/api/assistant/runs/turn-stream-1/events?after=5").text)
    assert [e for _, e in after] == [e for _, e in full[5:]]
    # Reading, however often, never executes the read again.
    assert len(reads) == 1


def test_an_unknown_run_answers_no_content_and_a_bad_key_is_refused(desk, monkeypatch):
    wait = activity.Hub.wait_for
    monkeypatch.setattr(activity.Hub, "wait_for", lambda self, key, timeout=10: wait(self, key, .1))
    assert desk.client.get("/api/assistant/runs/never-started-run/events").status_code == 204
    assert desk.client.get("/api/assistant/runs/short/events").status_code == 404
    assert desk.client.get("/api/assistant/runs?session=not-a-session").status_code == 422


def test_stop_mid_decision_cancels_the_run_and_interrupts_its_step(desk, model):
    before = stamp(desk)
    started = threading.Event()

    def generate(frame):
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            cancellation.checkpoint()
            time.sleep(.005)
        raise AssertionError("Stop did not reach the model")

    model.append(generate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(desk.client.post, "/api/assistant",
                            json=dict(requestId="turn-stop-001", message="Make it quieter", context=context(desk)))
        assert started.wait(3)
        assert desk.client.post("/api/assistant/stop", json=dict(requestId="turn-stop-001")).is_success
        assert reply.result(timeout=5).status_code == 409
    evs = events("turn-stop-001")
    (start, end), = steps(evs)
    assert start["kind"] == "model" and end["status"] == "interrupted"
    assert evs[-1]["type"] == "run.ended" and evs[-1]["status"] == "cancelled" and "reply" not in evs[-1]
    assert stamp(desk) == before


def test_a_refused_call_is_refused_then_retried_as_a_second_attempt(desk, model):
    model.extend([dict(kind="tool", name="no_such_tool", arguments={}), REPLY])
    post(desk, "Do something", "turn-retry-1")
    (first, refused), (retry, done) = steps(events("turn-retry-1"))
    assert first["name"] == retry["name"] == "decide"
    assert refused["status"] == "refused" and refused["code"] == "unavailable_tool" and "attempt" not in first
    assert retry["attempt"] == 2 and done["status"] == "ok"


def test_a_message_sent_while_the_turn_works_reaches_the_next_decision_and_history(desk, model):
    def steer_then_read(frame):
        assert "user_updates" not in frame
        assert activity.HUB.get("turn-steer-1").steer("Only the dialogue, please.")[0]
        return READ

    def answer(frame):
        assert frame["user_updates"] == ["Only the dialogue, please."]
        return REPLY

    model.extend([steer_then_read, answer])
    card = post(desk, "Which actions can I use here?", "turn-steer-1", session="new")
    evs = events("turn-steer-1")
    kinds = [e["type"] for e in evs]
    assert kinds.index("input.queued") < kinds.index("input.received") < kinds.index("run.ended")
    assert "input.returned" not in kinds
    # The next turn sees what the user added, on that exchange's history entry.
    model.append(lambda frame: frame["history"][-1]["user_updates"] == ["Only the dialogue, please."] and REPLY)
    post(desk, "Thanks", "turn-steer-2", previous=card["turn"], session=card["session"])
    assert model.frames[-1]["history"][-1]["user_updates"] == ["Only the dialogue, please."]
    logged = desk.service.sessions.events(card["session"])
    assert {"event": "user/update", "text": "Only the dialogue, please."} in logged


def test_a_message_the_turn_never_read_comes_back_when_it_ends(desk, model):
    def late(frame):
        assert activity.HUB.get("turn-late-001").steer("And louder.")[0]
        return REPLY

    model.append(late)
    post(desk, "Hello", "turn-late-001")
    evs = events("turn-late-001")
    returned = [e for e in evs if e["type"] == "input.returned"]
    assert [e["text"] for e in returned] == ["And louder."] and evs[-1]["type"] == "run.ended"
    assert "input.received" not in [e["type"] for e in evs]


def test_steering_a_run_through_the_route(desk):
    run = activity.HUB.start("turn-route-steer-1", session="a" * 32)
    r = desk.client.post("/api/assistant/runs/turn-route-steer-1/steer", json=dict(message="  Shorter, please. "))
    assert r.status_code == 200 and r.json() == {"input": "i1", "status": "queued"}
    assert run.take_inputs() == ["Shorter, please."]
    assert desk.client.post("/api/assistant/runs/turn-route-steer-1/steer", json=dict(message=" ")).status_code == 422
    assert desk.client.get(f"/api/assistant/runs?session={'a' * 32}").json() == [
        dict(run="turn-route-steer-1", kind="turn", title=None)]
    run.finish("completed")
    assert desk.client.post("/api/assistant/runs/turn-route-steer-1/steer", json=dict(message="x")).status_code == 409
    job = activity.HUB.start("job-route-steer-1", kind="job")
    assert desk.client.post("/api/assistant/runs/job-route-steer-1/steer", json=dict(message="x")).status_code == 409
    job.finish("completed")
    # No such run (never started, or no longer kept): the sender cannot learn what became of a message, so 404.
    assert desk.client.post("/api/assistant/runs/never-started-run/steer", json=dict(message="x")).status_code == 404
    assert desk.client.get(f"/api/assistant/runs?session={'a' * 32}").json() == []


def test_concurrent_turns_keep_their_own_events(desk, model):
    both = threading.Barrier(2, timeout=5)

    def first_read(frame):
        both.wait()
        return READ

    model.extend([first_read, first_read, REPLY, REPLY])
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [pool.submit(post, desk, "Which actions can I use here?", key) for key in ("turn-pair-a1", "turn-pair-b1")]
        for reply in replies:
            reply.result(timeout=10)
    for key in ("turn-pair-a1", "turn-pair-b1"):
        evs = events(key)
        assert {e["run"] for e in evs} == {key}
        assert [(s["kind"], e["status"]) for s, e in steps(evs)] == [("model", "ok"), ("tool", "ok"), ("model", "ok")]


def test_the_summary_is_saved_with_the_exchange_and_old_exchanges_still_open(desk, model):
    model.extend([REPLY, READ, REPLY])
    first = post(desk, "Hello", session="new")  # no requestId: no run, the card is unchanged
    assert "activity" not in first and activity.HUB.get("turn-saved-1") is None
    second = post(desk, "Which actions can I use here?", "turn-saved-1", session=first["session"], previous=first["turn"])
    r = desk.client.post("/api/assistant/sessions/open", json=dict(context=context(desk), id=first["session"]))
    old, saved = r.json()["entries"]
    assert "activity" not in old and old["user"] == "Hello"
    worked = saved["activity"]
    assert worked["actions"] == 1 and [s["kind"] for s in worked["steps"]] == ["model", "tool", "model"]
    assert worked["steps"][1]["label"] == "Look up" and worked["steps"][1]["status"] == "ok"
    assert all(set(s) <= {"id", "kind", "name", "label", "label_zh", "status", "elapsed", "detail", "code", "done",
                          "total", "failed", "parent", "attempt"} for s in worked["steps"])
    assert second["activity"]["actions"] == 1


def test_callers_without_a_request_id_get_the_same_card(desk, model):
    model.extend([READ, REPLY, READ, REPLY])
    plain = post(desk, "Which actions can I use here?")
    followed = post(desk, "Which actions can I use here?", "turn-plain-1")
    assert set(followed) - set(plain) == {"activity"}
    assert {k: v for k, v in followed.items() if k not in ("turn", "activity")} == {
        k: v for k, v in plain.items() if k != "turn"}


def test_an_approved_apply_is_a_job_run_that_cannot_be_cancelled(desk, model):
    model.append(dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="timeline_clip", gain_change_db=-5)])))
    card = post(desk, "Make this clip 5 dB quieter", "turn-job-0001", session="new")
    proposal = steps(events("turn-job-0001"))[1]
    assert proposal[0]["kind"] == "tool" and proposal[0]["name"] != "decide" and proposal[1]["status"] == "ok"
    r = desk.client.post("/api/assistant/confirm", json=dict(token=card["token"]))
    assert r.is_success, r.text
    # A quick apply answers with its card at once; its run is keyed by the job key either way.
    key, = desk.service.turns._jobs
    assert r.json().get("job", key) == key
    deadline = time.monotonic() + 20
    while (run := activity.HUB.get(key)).ended is None:
        assert time.monotonic() < deadline
        time.sleep(.02)
    evs = run.since(0)[0]
    assert evs[0]["kind"] == "job" and evs[0]["session"] == card["session"]
    (start, end), = steps(evs)
    assert start["kind"] == "job" and start["name"] == "apply" and start["cancelable"] is False
    assert end["status"] == "ok" and evs[-1]["status"] == "completed" and evs[-1]["reply"]["outcome"] == "applied"
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -5


def test_executor_steps_report_measured_progress_only(monkeypatch):
    run = activity.Run("job-executor-1", kind="job")
    waiting = {}
    monkeypatch.setattr(activity, "PROGRESS_S", 0)

    def status(*rows, frac=0.0):
        return dict(state="running", frac=frac, steps=[dict(index=i, op=op, state=state, frac=f, stage=stage, items=items,
                                                             failed_items=failed)
                                                        for i, (op, state, f, stage, items, failed) in enumerate(rows)])

    token = turns._waiting.set(waiting)
    try:
        with activity.running(run):
            reported = ExecutorSteps()
            reported.update(status(("speak/1", "waiting", 0.0, "", 0, 0), ("mix/1", "waiting", 0.0, "", 0, 0)))
            assert "steps" not in run.state or not run.state["steps"]
            reported.update(status(("speak/1", "running", 0.0, "", 0, 0), ("mix/1", "waiting", 0.0, "", 0, 0)))
            assert waiting == {}  # nothing measured yet: the poll shows no number
            reported.update(status(("speak/1", "running", .25, "running", 4, 0), ("mix/1", "waiting", 0.0, "", 0, 0),
                                   frac=.125))
            assert waiting == {"progress": .125}
            reported.update(status(("speak/1", "done", .25, "running", 4, 1), ("mix/1", "running", 0.0, "", 0, 0),
                                   frac=.5))
            reported.close(stopped=True)
    finally:
        turns._waiting.reset(token)
    evs = run.since(0)[0]
    (speak, speak_end), (mix, mix_end) = steps(evs)
    assert speak["name"] == "speak/1" and speak["label"] == "Speak" and mix["label"] == "Mix"
    progress = [e for e in evs if e["type"] == "step.progress" and e["step"] == speak["step"]]
    assert progress and "frac" not in json.dumps([e for e in evs if e["seq"] < progress[0]["seq"]
                                                   and e["type"] == "step.progress"])
    assert progress[0]["frac"] == .25 and progress[0]["total"] == 4 and progress[0]["stage"] == "running"
    # done counts every finished item, the failed one included (the progress contract): 3 completed, 1 failed.
    assert speak_end["status"] == "failed" and (speak_end["done"], speak_end["total"], speak_end["failed"]) == (4, 4, 1)
    assert mix_end["status"] == "interrupted" and "frac" not in mix_end and "total" not in mix_end
    assert waiting["progress"] == .5


def test_tool_step_details_are_generic_counts_of_the_result_shape():
    assert harness.shape(dict(status="ok", source="chapter", matches=[3, 9, 12], chapter="One")) == "3 items"
    assert harness.shape(dict(rows=[1])) == "1 item"
    assert harness.shape(dict(stdout="a\nb\nc", query={})) == "3 lines"
    assert harness.shape(dict(contents="Words.", controls=[])) is None  # an empty list beside other data
    assert harness.shape(dict(a=[1], b=[2])) is None and harness.shape(dict(status="ok")) is None


def test_messages_sent_during_a_turn_stay_with_it_for_native_models():
    frame = dict(contract="assistant/1", tools={}, user="Next", user_updates=["Louder"],
                 history=[dict(user="Make it quieter", user_updates=["Only the music"], assistant="Done.")])
    messages = function_calls._messages(frame)
    assert "user_updates" in messages[0]["content"]
    assert messages[1] == dict(role="user", content='"Make it quieter"\nSent while you worked\n["Only the music"]')
    assert "Louder" in messages[-1]["content"]


def test_a_subagent_is_one_step_holding_its_own_decisions_and_reads(desk, model):
    model.extend([dict(kind="tool", name="delegate", arguments=dict(kind="reviewer", task="Check the levels.")),
                  dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="list")])),
                  dict(kind="tool", name="finish", arguments=dict(summary="Fine.")), REPLY])
    post(desk, "Have a reviewer check the interview.", "turn-subagent-1")
    rows = [(s["kind"], s["name"], s.get("parent"), e["status"]) for s, e in steps(events("turn-subagent-1"))]
    (_, _, _, _), delegate, sub, *inside, last = rows
    assert delegate[:2] == ("tool", "assistant_delegate") and sub[:3] == ("subagent", "reviewer", "s2")
    assert [row[0] for row in inside] == ["model", "tool", "model"] and {row[2] for row in inside} == {"s3"}
    assert all(row[3] == "ok" for row in rows) and last[:3] == ("model", "decide", None)


# ---------------- delivery, outcomes and progress contracts

def test_a_steering_message_sent_again_with_its_id_is_delivered_once(desk):
    run = activity.HUB.start("turn-route-steer-2", session="b" * 32)
    url = "/api/assistant/runs/turn-route-steer-2/steer"
    first = desk.client.post(url, json=dict(message="Softer.", id="client-msg-0001"))
    again = desk.client.post(url, json=dict(message="Softer.", id="client-msg-0001"))  # the first answer was lost
    twin = desk.client.post(url, json=dict(message="Softer.", id="client-msg-0002"))  # the same words, a new message
    assert first.json() == again.json() == {"input": "client-msg-0001", "status": "queued"}
    assert twin.json() == {"input": "client-msg-0002", "status": "queued"}
    assert run.take_inputs() == ["Softer.", "Softer."]
    assert desk.client.post(url, json=dict(message="Softer.", id="client-msg-0001")).json()["status"] == "received"
    run.finish("completed")
    # After the end the run still answers for messages it accepted; one it never saw was not accepted.
    assert desk.client.post(url, json=dict(message="Softer.", id="client-msg-0002")).json()["status"] == "received"
    assert desk.client.post(url, json=dict(message="Softer.", id="client-msg-0003")).status_code == 409
    assert desk.client.post(url, json=dict(message="Softer.", id="bad id!")).status_code == 422
    queued = [e for e in run.since(0)[0] if e["type"] == "input.queued"]
    assert [e["input"] for e in queued] == ["client-msg-0001", "client-msg-0002"]


def test_executor_steps_follow_the_shared_progress_contract(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(activity, "PROGRESS_S", 0)
    contract = json.loads((Path(__file__).parent / "fixtures" / "live_progress_contract.json").read_text(encoding="utf8"))
    for case in contract["cases"]:
        run = activity.Run("job-contract", kind="job")
        with activity.running(run):
            ExecutorSteps().update(dict(steps=[dict(index=0, op="speak/1", **case["executor"])],
                                        frac=case["executor"]["frac"]))
        step = next(iter(run.state["steps"].values()), {}) if run.state["steps"] else {}
        reported = {k: step[k] for k in ("done", "total", "failed", "frac", "stage") if k in step}
        assert reported == case["progress"], case["name"]


def test_an_approved_action_whose_result_is_unknown_is_never_shown_as_done():
    from types import SimpleNamespace

    for failed in (False, True):  # it returned with an unknown result, or it stopped after saving something
        run = activity.Run(f"job-unknown-{failed}", kind="job")
        job = turns._Job(waiting={})

        def apply(*args, job=job, failed=failed):
            job.outcome = "unknown"
            job.answer = dict(turn="t1", title="Saved state unreadable", outcome="unknown", warning="Check it first.")
            if failed:
                job.failure = turns.HTTPException(409, "The action stopped after saving changes.")

        turns.Turns._job(SimpleNamespace(_run=apply), run, None, job, run.key, "apply")
        (_, ended), = steps(run.since(0)[0])
        assert ended["status"] == "unknown" and ended["code"] == "unknown"
        assert run.summary()["steps"][0]["status"] == "unknown"
        if not failed:
            assert run.state["status"] == "completed" and run.state["reply"]["outcome"] == "unknown"


def test_an_unknown_result_pauses_the_goal_it_would_have_resumed():
    from types import SimpleNamespace

    from kakapo.studio.conversation import goals

    active = dict(goals.new("Finish the chapter"), status=goals.ACTIVE)
    exchange = turns._Exchange(target=(), state=dict(goal=active, mode="autonomous"), direct=False, card={}, paused=None,
                               document=None)
    host = SimpleNamespace(_lock=threading.RLock(), _entries={"turn-1": (0.0, "turn", exchange)})
    job = turns._Job(waiting={})
    job.answer = dict(turn="turn-1", outcome="unknown", goal=goals.public(active, cont=True))
    logged = []
    turns.Turns._unverified(host, job, lambda kind, **fields: logged.append(kind))
    assert job.answer["goal"]["continue"] is False and job.answer["goal"]["status"] == goals.PAUSED
    assert host._entries["turn-1"][2].state["goal"]["reason"] == goals.AWAITING_CHECK
    assert logged == ["goal/paused"]
