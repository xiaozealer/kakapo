"""A chat/1 worker streams the declared prose of its answer back to the host, and its real model load is a step.

No subprocess and no model: the host side is the real llm._on_worker -> steps.run -> Pool.run -> WorkerClient over a
scripted worker that answers protocol lines; the worker side is the shipped Director worker.py and the SDK shim, called
in this process with llm_builtin.complete replaced by a scripted model that writes its answer piece by piece.
"""
import json
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo import activity, cancellation, llm, llm_builtin, model_stream
from kakapo.runtime import pool as pool_module
from kakapo.runtime import protocol
from kakapo.runtime.worker import WorkerClient
from kakapo.services import steps

ROOT = Path(__file__).resolve().parents[1]
REPLY = "Try a slower pace — 慢一点 🎧."
ANSWER = json.dumps({"answer": REPLY}, ensure_ascii=False)
SCHEMA = dict(type="object", properties=dict(answer=dict(type="string")), required=["answer"], additionalProperties=False)


def pieces(text, size=4):
    return [text[i:i + size] for i in range(0, len(text), size)]


def messages(run):
    run.since(0)
    return {ident: (m["text"], m["status"]) for ident, m in run.state["messages"].items()}


# ---------------- the host, over a scripted worker

class Scripted(WorkerClient):
    """A WorkerClient whose worker is a script: each request it writes is answered with protocol lines at once."""

    def __init__(self, log, *, streams=True, answer=ANSWER, stop_after=None, hold=False):
        super().__init__(["scripted-worker"], protocol=1, name="Director 2B", log_path=str(log), watch_idle=False,
                         load_params={}, cancel_grace_s=0.1)
        self.up, self.streams, self.answer, self.stop_after, self.hold = False, streams, answer, stop_after, hold
        self.lines, self.sent, self.read_texts = queue.Queue(), [], 0
        self.settings_key = "scripted"

    @property
    def loaded(self):
        return self.up

    def start(self, load=True):
        self.up, self._next_id, self.settings, self.description = True, 0, None, {"protocols": [1]}
        if load:
            self.load()

    def stop(self):
        self.up = False

    def _write(self, msg):
        self.sent.append(msg)
        say = lambda m: self.lines.put(protocol.encode(m))  # noqa: E731
        rid, method = msg.get("id"), msg.get("method")
        if method == "load":
            say(protocol.progress(rid, 0.0, "loading the model"))
            say(protocol.progress(rid, 0.1, "loading the chat model"))
            say(protocol.progress(rid, 1.0, "loaded"))
            say(protocol.result(rid, {"settings": {"model": "director-2b"}, "memory": {}}))
        elif method == "run":
            item = msg["params"]["items"][0]
            if self.streams and item.get("prose") == "answer":
                for piece in pieces(REPLY):
                    say(protocol.progress(rid, 0.0, item=0, text=piece))
            if self.stop_after is None and not self.hold:  # hold: still answering until cancelled
                result = {"ok": True, "key": item["key"], "text": self.answer, "usage": {"prompt_tokens": 9, "completion_tokens": 12}}
                say(protocol.result(rid, {"items": [result], "memory": {}}))
        elif method == "cancel":
            say(protocol.error(msg["params"]["id"], "cancelled", "stopped"))

    def _readline(self):
        line = self.lines.get(timeout=5)
        if self.stop_after is not None and '"text"' in line:
            self.read_texts += 1
            if self.read_texts == self.stop_after:
                self.stop_after_event.set()  # the user presses Stop while the answer streams
        return line


PLUGIN = SimpleNamespace(id="kakapo.director-2b", name="Director 2B", variant=SimpleNamespace(name="mlx", backend="mlx"),
                         manifest=SimpleNamespace(serves=lambda op: op == "chat/1"))


@pytest.fixture
def host(tmp_path, monkeypatch):
    """llm._on_worker's real path to a Scripted worker: steps.run and Pool.run as they are."""
    workers = pool_module.Pool(lambda plugin: sys.executable, workspace=tmp_path, make_room=False)
    monkeypatch.setattr(pool_module.model_options, "resolve", lambda *a: {})
    monkeypatch.setattr(steps, "pool", lambda: workers)
    monkeypatch.setattr(llm, "_WORKERS", {})

    def use(**script):
        client = Scripted(tmp_path / "worker.log", **script)
        monkeypatch.setattr(workers, "client", lambda plugin: client)
        workers.clients[pool_module.slot_of(PLUGIN)] = client  # as client() keeps it, so cancel() finds it
        return client

    return use


def ask(prose=True):
    if prose:
        with model_stream.prose("answer"):
            return llm._on_worker(PLUGIN, "How should I pace it?", SCHEMA, 640, 120)
    return llm._on_worker(PLUGIN, "How should I pace it?", SCHEMA, 640, 120)


def test_a_streaming_worker_sends_the_answer_as_it_is_written_and_the_result_is_unchanged(host):
    worker = host()
    outside = ask()  # no run: the item is exactly as before, and nothing is listened to
    assert "prose" not in worker.sent[-1]["params"]["items"][0]
    run = activity.Run("worker")
    with activity.running(run):
        inside = ask()
        assert ask(prose=False) == outside  # an undeclared ask is not asked to stream
    assert inside == outside == (ANSWER, {"prompt_tokens": 9, "completion_tokens": 12})
    runs = [m for m in worker.sent if m.get("method") == "run"]
    assert [r["params"]["items"][0].get("prose") for r in runs] == [None, "answer", None]
    assert list(messages(run).values()) == [(REPLY, "done")]


def test_a_worker_that_does_not_stream_gives_the_same_result_and_no_text(host):
    host(streams=False)
    outside = ask()
    run = activity.Run("old-worker")
    with activity.running(run):
        assert ask() == outside
    assert messages(run) == {}


def test_streamed_text_that_is_not_the_final_answer_is_discarded(host):
    host(answer=json.dumps({"answer": REPLY + " And more."}, ensure_ascii=False))
    run = activity.Run("mismatch")
    with activity.running(run):
        ask()
    assert list(messages(run).values()) == [(REPLY, "discarded")]


def test_stop_while_the_answer_streams_cancels_that_run_and_discards_its_text(host):
    worker = host(stop_after=2)
    stop = worker.stop_after_event = threading.Event()
    run = activity.Run("stopped")
    with activity.running(run), cancellation.using(threading.Event()), pytest.raises(cancellation.Stopped):
        with cancellation.using(stop):
            ask()
    cancels = [m for m in worker.sent if m.get("method") == "cancel"]
    assert len(cancels) == 1 and cancels[0]["params"]["id"] == worker.sent[-2]["id"]  # this run only, once
    (text, status), = messages(run).values()
    assert status == "discarded" and REPLY.startswith(text) and text != REPLY


def test_stop_reaches_the_worker_while_it_answers_without_streaming(host):
    worker = host(hold=True)
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    started = time.monotonic()
    with pytest.raises(cancellation.Stopped):
        with cancellation.using(stop):
            ask(prose=False)  # a route or argument answer: nothing streams, and no activity run
    assert time.monotonic() - started < 2
    runs = [m for m in worker.sent if m.get("method") == "run"]
    cancels = [m for m in worker.sent if m.get("method") == "cancel"]
    assert len(cancels) == 1 and cancels[0]["params"]["id"] == runs[-1]["id"]  # that run only, once


def test_a_request_that_is_not_stopped_is_never_cancelled(host):
    worker = host()
    with cancellation.using(threading.Event()):
        assert ask(prose=False)[0] == ANSWER
    time.sleep(0.1)
    assert not [m for m in worker.sent if m.get("method") == "cancel"]


def test_the_workers_real_load_is_a_step_with_its_stages_and_no_invented_fraction(host):
    host()
    run = activity.Run("load")
    with activity.running(run):
        ask()  # starts and loads the worker
        ask()  # loaded: no step
    events = [e for e in run.since(0)[0] if e["type"].startswith("step.")]
    started, *progress, ended = events
    assert started["kind"] == "load" and started["name"] == "chat_model" and started["label"] == "Director 2B"
    assert started["cancelable"] is False and ended["status"] == "ok" and ended["step"] == started["step"]
    assert all("frac" not in e for e in events)
    assert {e.get("stage") for e in (*progress, ended)} <= {"loading the model", "loading the chat model", "loaded"}
    assert ended["stage"] == "loaded"
    assert [e["type"] for e in run.since(0)[0]].count("step.started") == 1


# ---------------- the worker: the shipped Director worker.py and the SDK shim, in this process

@pytest.fixture
def director(monkeypatch):
    monkeypatch.setattr(sys, "path", [str(ROOT / "tests" / "plugins_audio"), *sys.path])  # restored afterwards
    monkeypatch.delitem(sys.modules, "_vs_worker", raising=False)
    from _common import plugin_worker

    module = plugin_worker("kakapo.director-0.8b")
    worker = module.Director()
    said = []
    monkeypatch.setattr(worker, "_say", said.append)
    yield SimpleNamespace(worker=worker, said=said, progress=worker._progress_for(7, item=0), module=sys.modules["_vs_worker"])
    sys.modules.pop("_vs_worker", None)
    sys.modules.pop("_common", None)


def scripted_model(monkeypatch, during=None):
    """llm_builtin.complete as the runtime streams: the declared field through model_stream, piece by piece."""
    def complete(prompt, schema, max_tokens, timeout):
        stream = model_stream.answer()
        for i, piece in enumerate(pieces(ANSWER, 3)):
            cancellation.checkpoint()
            if stream is not None:
                stream.feed(piece)
            if during:
                during(i)
        if stream is not None:
            stream.settle(ANSWER)
        return ANSWER, {"prompt_tokens": 3, "completion_tokens": 30}

    monkeypatch.setattr(llm_builtin, "complete", complete)


def test_the_director_worker_sends_the_declared_field_as_progress_text(director, monkeypatch):
    scripted_model(monkeypatch)
    item = {"key": "q", "prompt": "Pace?", "schema": SCHEMA, "max_tokens": 640}
    plain = director.worker.run_item("chat/1", item, {}, director.progress)
    assert not any("text" in m["params"] for m in director.said)
    streamed = director.worker.run_item("chat/1", dict(item, prose="answer"), {}, director.progress)
    assert streamed == plain and streamed["text"] == ANSWER
    texts = [m["params"] for m in director.said if "text" in m["params"]]
    assert "".join(p["text"] for p in texts) == REPLY and all(p["id"] == 7 and p["item"] == 0 and "frac" in p for p in texts)
    assert not any('"answer"' in p["text"] or "{" in p["text"] for p in texts)


def test_a_cancel_during_a_streamed_answer_stops_it_at_the_next_token(director, monkeypatch):
    # The cancel is the request's stop signal inside the model's token loop: the answer stops there, nothing is kept,
    # and sending text never raises meanwhile.
    scripted_model(monkeypatch, during=lambda i: director.worker._cancel.set() if i == 6 else None)
    item = {"key": "q", "prompt": "Pace?", "schema": SCHEMA, "prose": "answer"}
    with pytest.raises(director.module.Cancelled):
        director.worker.run_item("chat/1", item, {}, director.progress)
    sent = "".join(m["params"].get("text", "") for m in director.said)
    assert sent and REPLY.startswith(sent) and sent != REPLY


def test_an_answer_whole_when_the_cancel_comes_is_kept(director, monkeypatch):
    finished = []

    def complete(prompt, schema, max_tokens, timeout):
        finished.append(True)
        director.worker._cancel.set()  # arrives after the last token
        return ANSWER, {"prompt_tokens": 3, "completion_tokens": 30}

    monkeypatch.setattr(llm_builtin, "complete", complete)
    item = {"key": "q", "prompt": "Pace?", "schema": SCHEMA}
    assert director.worker.run_item("chat/1", item, {}, director.progress)["text"] == ANSWER and finished


def test_a_bad_prose_field_fails_the_item(director):
    with pytest.raises(Exception) as bad:
        director.worker.run_item("chat/1", {"key": "q", "prompt": "Pace?", "prose": 3}, {}, director.progress)
    assert getattr(bad.value, "code", None) == "invalid"


def test_shim_text_progress_never_raises_and_keeps_the_runs_fraction(director):
    director.worker._cancel.set()  # a cancel does not interrupt a model thread that sends text
    director.progress(text="Hello")
    assert director.said[-1] == {"method": "progress", "params": {"id": 7, "frac": 0.0, "text": "Hello", "item": 0}}
    with pytest.raises(sys.modules["_vs_worker"].Cancelled):
        director.progress(0.5, "answering")  # ordinary progress still raises Cancelled
