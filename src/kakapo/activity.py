"""Live activity of a run: one assistant turn or one approved job.

A run is an ordered, bounded log of small events plus the state they add up to. Code anywhere under a run
reports what actually happens through this module: steps it starts and ends, measured progress, and text a
model streams. Nothing here describes work that did not happen, and nothing estimates. Outside a run every
call is a no-op, so the agent loop, tools, model runtimes and workers can report unconditionally.

    run = HUB.start(request_id, session=session_id)
    with running(run):
        with step("tool", "excerpt", label="Read chapter") as s:
            s.progress(done=3, total=24, current="Footsteps on wet stone")
            s.detail = "43 lines"
        with message() as m:
            m.write("Here is")          # genuine model output only, as it is generated
    run.finish("completed", reply=card)

The run continues whether or not anyone reads it. A reader follows it from a sequence number and resumes
after the last one it saw; when the log no longer reaches back that far it receives one snapshot of the
state first. Event shapes are documented in docs/design/LIVE_ACTIVITY.md and mirrored by
frontend/src/features/assistant/activity.ts. Only labels, counts, durations and the model's visible text
are recorded: never prompts, private reasoning, raw tool arguments or file paths.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar

from kakapo import cancellation

MAX_EVENTS = 4096  # per run; a reader that falls further behind gets a snapshot
MAX_STEPS = 256  # steps kept in a run's state and summary
MAX_TEXT = 64_000  # characters of streamed text kept per message
MAX_LABEL = 160
FLUSH_S = 0.04  # streamed text within this window leaves as one event
PROGRESS_S = 0.1  # at most ten progress events a second per step; the last value always reaches step.ended
KEEP_S = 600  # a finished run stays readable this long
MAX_RUNS = 64
MAX_INPUTS = 64  # steering messages one run accepts
HEARTBEAT_S = 15

KINDS = ("model", "load", "tool", "job", "wait", "subagent", "code")
# unknown: the work ran, but its result could not be verified (an approved action whose saved state could not be read).
STEP_STATUSES = ("ok", "failed", "refused", "interrupted", "unknown")
RUN_STATUSES = ("completed", "cancelled", "failed")
_PROGRESS = ("done", "total", "failed", "frac", "current", "stage", "work")
_ENDED = {"step.ended", "text.ended", "run.ended"}
INPUT_ID = r"^[A-Za-z0-9_-]{8,64}$"  # a client's own id for a steering message

_current: ContextVar[Run | None] = ContextVar("kakapo_activity", default=None)
_parent: ContextVar[str | None] = ContextVar("kakapo_activity_step", default=None)


def _clip(text, limit=MAX_LABEL):
    if text is None:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _now_ms():
    return int(time.time() * 1000)


def apply(state, event):
    """Fold one event into a run's state. The frontend reducer mirrors this exactly."""
    kind = event["type"]
    if kind == "snapshot":
        state.clear()
        state.update(json.loads(json.dumps(event["state"])))
        return state
    state["seq"] = event["seq"]
    if kind == "run.started":
        state.update(run=event["run"], kind=event.get("kind", "turn"), session=event.get("session"),
                     title=event.get("title"), status="running", started=event["at"], ended=None, steps={},
                     order=[], messages={}, inputs={}, reply=None, error=None)
    elif kind == "step.started":
        step = {k: v for k, v in event.items() if k not in ("seq", "run", "type", "at")}
        step.update(status="running", started=event["at"])
        state["steps"][event["step"]] = step
        state["order"].append(event["step"])
    elif kind in ("step.progress", "step.ended") and event["step"] in state["steps"]:
        step = state["steps"][event["step"]]
        step.update({k: event[k] for k in (*_PROGRESS, "status", "elapsed", "detail", "code") if k in event})
    elif kind == "text.delta":
        message = state["messages"].setdefault(event["message"], dict(text="", status="streaming",
                                                                      after=event.get("after")))
        message["text"] = (message["text"] + event["text"])[:MAX_TEXT]
    elif kind == "text.ended" and event["message"] in state["messages"]:
        state["messages"][event["message"]]["status"] = "discarded" if event.get("discarded") else "done"
    elif kind in ("input.queued", "input.received", "input.returned"):
        entry = state["inputs"].setdefault(event["input"], dict(text=event.get("text", ""), status="queued"))
        if entry["status"] == "queued":  # received and returned are final: a late or repeated event never undoes them
            entry["status"] = kind.split(".")[1]
    elif kind == "run.ended":
        state.update(status=event["status"], ended=event["at"], reply=event.get("reply"), error=event.get("error"))
    return state


class Step:
    """A step in progress. Report measured progress only; leave a field out when it is not known."""

    def __init__(self, run, ident):
        self.run, self.id = run, ident
        self.status, self.code, self.detail = None, None, None
        self._last = None
        self._held = {}

    def progress(self, *, done=None, total=None, failed=None, frac=None, current=None, stage=None, work=None):
        """Counts of items or a measured fraction from a worker. Never an estimate. total: items expected; done: items
        finished, failed ones included; failed: the failed ones among them (docs/design/LIVE_ACTIVITY.md, Progress
        counts). Leave done out when how many finished was not measured."""
        values = dict(done=done, total=total, failed=failed, frac=None if frac is None else round(min(max(frac, 0), 1), 4),
                      current=_clip(current), stage=_clip(stage), work=work)
        values = {k: v for k, v in values.items() if v is not None}
        if not values or self.run is None:
            return
        self._held.update(values)
        now = time.monotonic()
        final = done is not None and total is not None and done >= total
        if self._last is not None and now - self._last < PROGRESS_S and not final:
            return
        self._last = now
        self.run.emit("step.progress", step=self.id, **self._held)

    def outcome(self, status, code=None, detail=None):
        """End with a result other than a raised exception, such as a tool that returned a refusal."""
        if status not in STEP_STATUSES:
            raise ValueError(status)
        self.status, self.code = status, code
        if detail is not None:
            self.detail = detail


class _NoStep(Step):
    def __init__(self):
        super().__init__(None, None)


class Message:
    """Text a model is generating, as it is generated. A message that turns out unusable is discarded."""

    def __init__(self, run, ident):
        self.run, self.id, self.closed, self.written = run, ident, False, 0

    def write(self, text):
        if self.run is None or self.closed or not text:
            return
        self.written += len(text)
        self.run.text(self.id, text)

    def discard(self):
        if self.run is not None and not self.closed:
            self.closed = True
            if self.written:
                self.run.emit("text.ended", message=self.id, discarded=True)

    def close(self):
        if self.run is not None and not self.closed:
            self.closed = True
            if self.written:
                self.run.emit("text.ended", message=self.id)


class Run:
    """One turn or job: an ordered log, its state, a steering inbox and the readers following it."""

    def __init__(self, key, kind="turn", session=None, title=None):
        self.key, self.kind, self.session = key, kind, session
        self._lock = threading.RLock()
        self._log = deque(maxlen=MAX_EVENTS)
        self._seq = 0
        self._ids = itertools.count(1)
        self._waiters = set()
        self._pending = {}  # message -> streamed text not yet in the log
        self._flushed = 0.0
        self._inbox = deque()
        self._started = time.monotonic()
        self.ended = None
        self.state = {}
        self.emit("run.started", kind=kind, session=session, title=_clip(title))

    # writing

    def emit(self, name, /, **fields):
        with self._lock:
            if self.ended is not None:
                return None
            self._flush()
            event = self._append(name, fields)
        self._wake()
        return event

    def _append(self, name, fields):
        self._seq += 1
        event = dict(seq=self._seq, run=self.key, at=_now_ms(), type=name)
        event.update({k: v for k, v in fields.items() if v is not None})
        self._log.append(event)
        apply(self.state, event)
        return event

    def _flush(self):
        pending, self._pending = self._pending, {}
        for ident, text in pending.items():
            self._append("text.delta", dict(message=ident, text=text))
        if pending:
            self._flushed = time.monotonic()

    def text(self, ident, text):
        with self._lock:
            if self.ended is not None:
                return
            if ident not in self.state["messages"] and ident not in self._pending:
                self._flush()
                # Place the message after the latest step so the reader can interleave text and activity.
                self._append("text.delta", dict(message=ident, text=text, after=self.state["order"][-1]
                                                if self.state["order"] else None))
                self._flushed = time.monotonic()
                flushed = True
            else:
                self._pending[ident] = self._pending.get(ident, "") + text
                flushed = time.monotonic() - self._flushed >= FLUSH_S
                if flushed:
                    self._flush()
        if flushed:
            self._wake()

    def next_id(self, prefix):
        return f"{prefix}{next(self._ids)}"

    def steer(self, text, ident=None):
        """A message the user sent while this run works; the agent takes it at its next decision, if any.

        Returns (id, status). `ident` is the sender's own id for the message: sending it again (a lost answer, a
        retry, a reopened panel) never adds it twice, it only says what became of it ("queued", "received" or
        "returned"), also after the run ended. (None, None) when the run did not accept a new message: it ended, it
        is not a turn, or it holds MAX_INPUTS already.
        The inbox and its event change under one lock, so the log always shows a message queued before it is read."""
        with self._lock:
            known = self.state["inputs"].get(ident) if ident is not None else None
            if known is not None:
                return ident, known["status"]
            if self.ended is not None or self.kind != "turn" or len(self.state["inputs"]) >= MAX_INPUTS:
                return None, None
            ident = ident or self.next_id("i")
            self._flush()
            self._inbox.append((ident, text))
            self._append("input.queued", dict(input=ident, text=text))
        self._wake()
        return ident, "queued"

    def take_inputs(self):
        """Steering messages that arrived since the last call, now received by the agent. Each exactly once."""
        with self._lock:
            taken, self._inbox = list(self._inbox), deque()
            if taken:
                self._flush()
            for ident, _ in taken:
                self._append("input.received", dict(input=ident))
        if taken:
            self._wake()
        return [text for _, text in taken]

    def finish(self, status, *, reply=None, error=None):
        """End the run once. Open steps end as interrupted; unread steering messages go back to the user."""
        if status not in RUN_STATUSES:
            raise ValueError(status)
        with self._lock:
            if self.ended is not None:
                return
            self._flush()
            for ident in list(self.state["order"]):
                step = self.state["steps"][ident]
                if step["status"] == "running":
                    self._append("step.ended", dict(step=ident, status="interrupted", elapsed=self._elapsed(step)))
            for ident, message in self.state["messages"].items():
                if message["status"] == "streaming":
                    self._append("text.ended", dict(message=ident, discarded=status != "completed" or None))
            for ident, text in self._inbox:
                self._append("input.returned", dict(input=ident, text=text))
            self._inbox.clear()
            self._append("run.ended", dict(status=status, elapsed=round(time.monotonic() - self._started, 3),
                                           reply=reply, error=_clip(error, 400), summary=self.summary()))
            self.ended = time.monotonic()
        self._wake()

    def _elapsed(self, step):
        return round(max(_now_ms() - step["started"], 0) / 1000, 3)

    # reading

    def summary(self):
        """What the run did, for the conversation's history: labels, outcomes, counts and durations only."""
        with self._lock:
            steps = []
            for ident in self.state["order"][:MAX_STEPS]:
                step = self.state["steps"][ident]
                row = {k: step[k] for k in ("kind", "name", "label", "label_zh", "status", "elapsed", "detail", "code",
                                            "done", "total", "failed", "parent", "attempt") if step.get(k) is not None}
                row["id"] = ident
                steps.append(row)
            elapsed = (self.ended or time.monotonic()) - self._started
            actions = sum(1 for row in steps if row["kind"] in ("tool", "job", "code", "subagent"))
            return dict(elapsed=round(elapsed, 3), actions=actions, steps=steps,
                        truncated=len(self.state["order"]) > MAX_STEPS or None)

    def snapshot(self):
        with self._lock:
            self._flush()
            return dict(seq=self._seq, run=self.key, at=_now_ms(), type="snapshot", state=json.loads(json.dumps(self.state)))

    def since(self, after):
        """Events after `after`, or one snapshot when the log has moved past it. Also says whether the run ended."""
        with self._lock:
            self._flush()
            first = self._log[0]["seq"] if self._log else self._seq + 1
            if after < first - 1:
                events = [self.snapshot()]
            else:
                events = [event for event in self._log if event["seq"] > after]
            return events, self.ended is not None

    def _wake(self):
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # the reader's loop closed
                pass

    async def follow(self, after=0, *, heartbeat=HEARTBEAT_S):
        """Yield events after `after` until the run ends. Yields None as a keep-alive while nothing happens."""
        wake = asyncio.Event()
        entry = (asyncio.get_running_loop(), wake)
        with self._lock:
            self._waiters.add(entry)
        try:
            while True:
                wake.clear()
                events, ended = self.since(after)
                for event in events:
                    after = event["seq"]
                    yield event
                if ended and not self.since(after)[0]:
                    return
                with self._lock:
                    waiting = bool(self._pending)
                try:
                    await asyncio.wait_for(wake.wait(), timeout=FLUSH_S if waiting else heartbeat)
                except TimeoutError:
                    if not waiting:
                        yield None
        finally:
            with self._lock:
                self._waiters.discard(entry)


class Hub:
    """Runs by key, bounded. Finished runs stay readable for a while so a reader can reconnect."""

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, Run] = OrderedDict()

    def start(self, key, kind="turn", session=None, title=None):
        with self._lock:
            self._trim()
            run = self._runs.get(key)
            if run is not None and run.ended is None:
                return run
            run = self._runs[key] = Run(key, kind, session, title)
            return run

    def get(self, key):
        with self._lock:
            return self._runs.get(key)

    def active(self, session):
        """Runs still working for a conversation: a reopened panel follows them again."""
        with self._lock:
            return [run for run in self._runs.values() if run.ended is None and session and run.session == session]

    async def wait_for(self, key, timeout=10.0):
        """The run a request is about to start. A reader may connect before the request arrives."""
        deadline = time.monotonic() + timeout
        while (run := self.get(key)) is None and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return run

    def _trim(self):
        limit = time.monotonic() - KEEP_S
        for key, run in list(self._runs.items()):
            if run.ended is not None and (run.ended < limit or len(self._runs) >= MAX_RUNS):
                del self._runs[key]
        while len(self._runs) >= MAX_RUNS * 4:  # only unfinished runs left; never grow without bound
            self._runs.popitem(last=False)


HUB = Hub()


# The current run, carried like cancellation through contextvars (threads started with copy_context inherit it).

def current():
    return _current.get()


@contextmanager
def running(run):
    token = _current.set(run)
    parent = _parent.set(None)
    try:
        yield run
    finally:
        _parent.reset(parent)
        _current.reset(token)


@contextmanager
def step(kind, name, *, label=None, label_zh=None, cancelable=True, attempt=None):
    """Report one unit of real work. A raised exception ends it as failed, a stop as interrupted."""
    run = _current.get()
    if run is None:
        yield _NoStep()
        return
    if kind not in KINDS:
        raise ValueError(kind)
    ident = run.next_id("s")
    started = time.monotonic()
    run.emit("step.started", step=ident, kind=kind, name=_clip(name, 80), label=_clip(label), label_zh=_clip(label_zh),
             parent=_parent.get(), cancelable=cancelable, attempt=attempt)
    handle = Step(run, ident)
    token = _parent.set(ident)
    status = "ok"
    try:
        yield handle
    except cancellation.Stopped:
        status = "interrupted"
        raise
    except BaseException as error:
        status, handle.code = "failed", handle.code or type(error).__name__
        raise
    finally:
        _parent.reset(token)
        if handle.status is not None and status == "ok":
            status = handle.status
        run.emit("step.ended", step=ident, status=status, elapsed=round(time.monotonic() - started, 3),
                 code=handle.code, detail=_clip(handle.detail), **handle._held)


@contextmanager
def message():
    """Stream a model's visible text. Close it when the text is used; it is discarded when an error escapes."""
    run = _current.get()
    handle = Message(run, run.next_id("m") if run else None)
    try:
        yield handle
    except BaseException:
        handle.discard()
        raise
    else:
        handle.close()


def encode(event):
    """One Server-Sent Event. None is a keep-alive comment."""
    if event is None:
        return ": keep-alive\n\n"
    return f"id: {event['seq']}\ndata: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"
