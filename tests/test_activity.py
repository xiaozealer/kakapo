"""The shared live-activity log: ordering, steps, streamed text, steering, resumption and bounds."""
import asyncio
import contextvars
import json
import threading
from pathlib import Path

import pytest

from kakapo import activity, cancellation


def events_of(run, after=0):
    return run.since(after)[0]


def kinds(events):
    return [event["type"] for event in events]


def test_outside_a_run_everything_is_a_no_op():
    with activity.step("tool", "excerpt") as s:
        s.progress(done=1, total=2)
        s.detail = "ignored"
    with activity.message() as m:
        m.write("ignored")
    assert activity.current() is None


def test_steps_progress_text_and_finish_are_ordered_and_folded():
    run = activity.Run("r-steps")
    with activity.running(run):
        with activity.step("tool", "excerpt", label="Read chapter", label_zh="读取章节") as s:
            s.progress(done=0, total=3)
            s.progress(done=3, total=3, current="last item")  # completion always reaches the log
            s.detail = "43 lines"
        with activity.message() as m:
            m.write("Hello")
            m.write(", world")
    run.finish("completed", reply={"reply": "Hello, world"})
    events = events_of(run)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert kinds(events)[0] == "run.started" and kinds(events)[-1] == "run.ended"
    step = run.state["steps"]["s1"]
    assert step["status"] == "ok" and step["detail"] == "43 lines" and step["done"] == 3 and step["total"] == 3
    assert step["label_zh"] == "读取章节"
    message = next(iter(run.state["messages"].values()))
    assert message["text"] == "Hello, world" and message["status"] == "done" and message["after"] == "s1"
    ended = events[-1]
    assert ended["status"] == "completed" and ended["reply"] == {"reply": "Hello, world"}
    assert ended["summary"]["actions"] == 1 and ended["summary"]["steps"][0]["detail"] == "43 lines"
    # A finished run accepts nothing more.
    assert run.emit("step.started", step="late") is None


def test_failures_interruptions_and_explicit_outcomes():
    run = activity.Run("r-fail")
    with activity.running(run):
        with pytest.raises(ValueError):
            with activity.step("tool", "a"):
                raise ValueError("private /path/in/message")
        with pytest.raises(cancellation.Stopped):
            with activity.step("model", "decide"):
                raise cancellation.Stopped()
        with activity.step("tool", "b") as s:
            s.outcome("refused", code="unavailable_here")
    steps = run.state["steps"]
    assert steps["s1"]["status"] == "failed" and steps["s1"]["code"] == "ValueError"
    assert "/path" not in json.dumps(run.state)
    assert steps["s2"]["status"] == "interrupted"
    assert steps["s3"]["status"] == "refused" and steps["s3"]["code"] == "unavailable_here"


def test_nested_steps_record_their_parent_and_open_steps_close_on_finish():
    run = activity.Run("r-nest")
    with activity.running(run):
        with activity.step("job", "render"):
            with activity.step("tool", "sfx"):
                pass
            run.finish("cancelled")
    assert run.state["steps"]["s2"]["parent"] == "s1"
    assert run.state["steps"]["s1"]["status"] == "interrupted"
    assert run.state["status"] == "cancelled"


def test_discarded_text_is_marked_and_an_error_discards_the_message():
    run = activity.Run("r-discard")
    with activity.running(run):
        with pytest.raises(RuntimeError):
            with activity.message() as m:
                m.write('{"partial')
                raise RuntimeError
    assert next(iter(run.state["messages"].values()))["status"] == "discarded"


def test_streamed_text_is_coalesced(monkeypatch):
    run = activity.Run("r-coalesce")
    monkeypatch.setattr(activity, "FLUSH_S", 3600)
    with activity.running(run), activity.message() as m:
        for piece in "abcdefghij":
            m.write(piece)
    deltas = [e for e in events_of(run) if e["type"] == "text.delta"]
    assert "".join(d["text"] for d in deltas) == "abcdefghij"
    assert len(deltas) == 2  # the first piece opens the message; the rest leave together


def test_progress_is_throttled_but_the_last_value_is_kept(monkeypatch):
    run = activity.Run("r-throttle")
    monkeypatch.setattr(activity, "PROGRESS_S", 3600)
    monkeypatch.setattr(activity.time, "monotonic", lambda: 0.0)  # a freshly booted runner
    with activity.running(run), activity.step("job", "render") as s:
        for i in range(50):
            s.progress(done=i, total=100)
    progress = [e for e in events_of(run) if e["type"] == "step.progress"]
    assert len(progress) == 1
    assert run.state["steps"]["s1"]["done"] == 49  # step.ended carries the latest measurement


def test_progress_never_invents_fields():
    run = activity.Run("r-fields")
    with activity.running(run), activity.step("load", "model") as s:
        s.progress(stage="loading")
    progress = next(e for e in events_of(run) if e["type"] == "step.progress")
    assert set(progress) == {"seq", "run", "at", "type", "step", "stage"}


def test_resuming_after_a_sequence_and_snapshot_after_a_gap(monkeypatch):
    monkeypatch.setattr(activity, "MAX_EVENTS", 8)
    run = activity.Run("r-gap")
    with activity.running(run):
        for _ in range(20):
            with activity.step("tool", "t"):
                pass
    latest = events_of(run)[-1]["seq"]
    assert events_of(run, latest - 2)[0]["seq"] == latest - 1
    snapshot, = events_of(run, 1)
    assert snapshot["type"] == "snapshot" and snapshot["seq"] == latest
    folded = activity.apply({}, snapshot)
    assert folded["steps"] == run.state["steps"]


def test_reducer_rebuilds_the_same_state_from_events():
    run = activity.Run("r-reduce")
    with activity.running(run):
        with activity.step("tool", "excerpt") as s:
            s.progress(done=1, total=2)
        with activity.message() as m:
            m.write("Hi")
        run.steer("also louder")
        run.take_inputs()
    run.finish("completed")
    state = {}
    for event in events_of(run):
        activity.apply(state, event)
    assert state == run.state


def test_steering_is_received_once_and_unread_messages_return():
    run = activity.Run("r-steer")
    first, status = run.steer("use a darker tone")
    assert status == "queued"
    assert run.take_inputs() == ["use a darker tone"] and run.take_inputs() == []
    second, _ = run.steer("never read")
    run.finish("completed")
    assert run.state["inputs"][first]["status"] == "received"
    assert run.state["inputs"][second]["status"] == "returned"
    assert run.steer("too late") == (None, None)
    assert activity.Run("r-job", kind="job").steer("x") == (None, None)


def test_a_steering_message_sent_again_with_its_id_is_never_added_twice():
    run = activity.Run("r-idempotent")
    assert run.steer("softer", "client-msg-0001") == ("client-msg-0001", "queued")
    assert run.steer("softer", "client-msg-0001") == ("client-msg-0001", "queued")  # a retry after a lost answer
    assert run.steer("softer", "client-msg-0002") == ("client-msg-0002", "queued")  # the same words sent twice: two
    assert run.take_inputs() == ["softer", "softer"]
    assert run.steer("softer", "client-msg-0001") == ("client-msg-0001", "received")
    run.finish("completed")
    # After the run ended its answer still says what became of the message; an unknown id was never accepted.
    assert run.steer("softer", "client-msg-0002") == ("client-msg-0002", "received")
    assert run.steer("softer", "client-msg-0003") == (None, None)
    types = [e["type"] for e in events_of(run) if e["type"].startswith("input.")]
    assert types == ["input.queued", "input.queued", "input.received", "input.received"]


def test_a_run_accepts_a_bounded_number_of_steering_messages():
    run = activity.Run("r-bounded")
    for i in range(activity.MAX_INPUTS):
        assert run.steer(f"note {i}")[1] == "queued"
    assert run.steer("one more") == (None, None)


def test_a_message_is_recorded_as_queued_before_any_reader_can_take_it(monkeypatch):
    # Hold the sender while it records the queued event; the agent's next decision must wait for it, not overtake it.
    run = activity.Run("r-order")
    recording, release, taken = threading.Event(), threading.Event(), threading.Event()
    append = run._append

    def held(name, fields):
        if name == "input.queued":
            recording.set()
            assert release.wait(5)
        return append(name, fields)

    monkeypatch.setattr(run, "_append", held)
    sender = threading.Thread(target=run.steer, args=("softer",))
    sender.start()
    assert recording.wait(5)
    reader = threading.Thread(target=lambda: (run.take_inputs(), taken.set()))
    reader.start()
    assert not taken.wait(0.05)  # the reader waits for the sender's record
    release.set()
    sender.join(5)
    reader.join(5)
    types = [e["type"] for e in events_of(run) if e["type"].startswith("input.")]
    assert types == ["input.queued", "input.received"]
    assert run.state["inputs"]["i1"]["status"] == "received"


def test_received_and_returned_are_final_whatever_order_events_arrive_in():
    state = {}
    activity.apply(state, dict(seq=1, run="r", at=0, type="run.started"))
    activity.apply(state, dict(seq=2, run="r", at=0, type="input.received", input="m"))
    activity.apply(state, dict(seq=3, run="r", at=0, type="input.queued", input="m", text="softer"))
    activity.apply(state, dict(seq=4, run="r", at=0, type="input.returned", input="m", text="softer"))
    assert state["inputs"]["m"]["status"] == "received"


def test_a_step_whose_result_could_not_be_verified_ends_unknown():
    run = activity.Run("r-unknown", kind="job")
    with activity.running(run), activity.step("job", "apply") as s:
        s.outcome("unknown")
    assert run.summary()["steps"][0]["status"] == "unknown"


def test_threads_with_a_copied_context_report_into_the_same_run():
    run = activity.Run("r-thread")

    def work():
        with activity.step("model", "decide"):
            pass

    with activity.running(run):
        thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
        thread.start()
        thread.join()
    assert run.state["steps"]["s1"]["status"] == "ok"


def test_follow_streams_live_events_and_ends_with_the_run():
    run = activity.Run("r-follow")

    async def read():
        seen = []
        async for event in run.follow(0, heartbeat=0.05):
            if event is not None:
                seen.append(event)
        return seen

    def produce():
        with activity.running(run):
            with activity.step("tool", "t"):
                pass
            with activity.message() as m:
                m.write("streamed")
        run.finish("completed")

    async def main():
        reader = asyncio.ensure_future(read())
        await asyncio.sleep(0.05)
        await asyncio.get_running_loop().run_in_executor(None, produce)
        return await asyncio.wait_for(reader, 5)

    seen = asyncio.run(main())
    assert seen[-1]["type"] == "run.ended"
    assert [e["seq"] for e in seen] == sorted({e["seq"] for e in seen})  # ordered, no duplicates
    assert "".join(e["text"] for e in seen if e["type"] == "text.delta") == "streamed"


def test_follow_flushes_text_that_stops_mid_window(monkeypatch):
    monkeypatch.setattr(activity, "FLUSH_S", 0.02)
    run = activity.Run("r-idle-text")
    with activity.running(run):
        handle = activity.Message(run, "m1")
        handle.write("a")
        handle.write("b")  # held: within the flush window, then the model goes quiet

    async def main():
        texts = []
        async for event in run.follow(0, heartbeat=0.05):
            if event and event["type"] == "text.delta":
                texts.append(event["text"])
                if "".join(texts) == "ab":
                    return texts

    assert asyncio.run(asyncio.wait_for(main(), 2)) == ["a", "b"]


def test_hub_is_bounded_and_keeps_live_runs(monkeypatch):
    monkeypatch.setattr(activity, "MAX_RUNS", 4)
    hub = activity.Hub()
    live = hub.start("live", session="chat")
    for i in range(10):
        hub.start(f"done{i}").finish("completed")
    assert hub.get("live") is live and len(hub._runs) <= 4
    assert hub.active("chat") == [live] and hub.active("other") == []
    assert hub.start("live") is live  # a repeated key never starts a second run


def test_encode_is_valid_server_sent_events():
    run = activity.Run("r-encode")
    with activity.running(run), activity.message() as m:
        m.write("你好")
    event = next(e for e in events_of(run) if e["type"] == "text.delta")
    text = activity.encode(event)
    assert text.startswith(f"id: {event['seq']}\ndata: ") and text.endswith("\n\n") and "你好" in text
    assert activity.encode(None) == ": keep-alive\n\n"


def test_the_shared_progress_contract_fixture_is_consistent():
    # The fixture the backend's reporter and the frontend's display are both checked against (see its "about").
    contract = json.loads((Path(__file__).parent / "fixtures" / "live_progress_contract.json").read_text(encoding="utf8"))
    assert contract["cases"]
    for case in contract["cases"]:
        p, counts = case["progress"], case["counts"]
        if "done" in p:
            assert 0 <= p.get("failed", 0) <= p["done"] <= p["total"], case["name"]
            assert counts == dict(completed=p["done"] - p.get("failed", 0), failed=p.get("failed", 0),
                                  remaining=p["total"] - p["done"]), case["name"]
        else:
            assert counts is None and case["en"] == case["zh"] == "", case["name"]
