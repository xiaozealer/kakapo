"""One supervisor for every model worker process: WorkerClient.

A model lives in its own environment, so it runs in a worker process and the host only talks to it over stdin and
stdout (runtime/protocol.py). WorkerClient owns everything about that process's life, once, for every model:

- the command and its environment (config.child_env() unless told otherwise) and the log file its stderr goes to;
- spawning it in its own session (Ctrl-C in the terminal reaches the host only, which then stops the worker cleanly);
- the ready handshake, reporting the worker's progress lines while it loads;
- sending a request and reading the replies, keeping `progress` current ({job, frac, stage, started, expected_s});
- cancel (a signal for a legacy worker, a message for a v1 one), killing a worker that has not stopped after a grace;
- stop, which waits for the process to be gone so its memory is released before anything else loads;
- unloading after idle_unload_s seconds without use (0: never);
- the memory-growth guard: restarted before the next request once its live memory passes max_growth times its level
  after the first request (a leak);
- one restart and retry of a request that ran out of memory;
- registering itself with the memory scheduler (kakapo.memory) as a resident, when given a name.

protocol=0 is a legacy worker, driven exactly as before this module existed: it loads at start, prints
{"progress": ...} lines and then {"ready": true, ...}; a request is the model's own JSON and the answer
{"ok": ..., "error": ..., "cancelled": ...}; SIGINT stops the line being made. request() and request_retrying() speak it.
It is kept for older plugins only (runtime/manifest.py): no bundled plugin is a protocol 0 worker now.

protocol=1 (docs/design/CONTRACTS.md section 1): start() asks describe, then load (with progress notifications);
run() sends one run with its items; cancel() sends a cancel notification; errors arrive typed and are raised as
protocol.WorkerError subclasses; stop() closes stdin (the worker exits) before it terminates anything.

Callers hold `lock` around request() (legacy engines do, because their own state changes with the answer); run()
takes it itself. One request at a time per worker.
"""
import json
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext

from kakapo.runtime import protocol
from kakapo.runtime.progress import number

TEXTS = {
    "stopped": "{name} worker stopped, see {log}",
    "start_failed": "{name} worker did not start, see {log}",
    "stage": "{name} worker: {stage}",
    "ready": "{name} worker ready in {secs:.0f} s",
    "unloaded": "{name} unloaded after {idle:.0f} s idle",
    "grew": "{name} worker: its live memory grew from {base} to {live} MB; restarting it before the next line",
    "oom": "{name} worker ran out of GPU memory: restarting it and trying the {what} once more",
}

V1_EXIT_S = 2.0  # how long a v1 worker has to exit by itself once its stdin is closed, before it is terminated


def default_stats():
    return {"loads": 0, "load_s": None, "runs": 0, "cancelled": 0, "recycled": 0, "idle_unloads": 0, "live_mb": None,
            "gpu_mb": None, "peak_mb": None, "baseline_live_mb": None, "oom_retries": 0}


class WorkerStopped(RuntimeError):
    """The worker's stdout closed: it exited or was killed."""


class WorkerClient:
    def __init__(self, command, *, protocol=0, name="worker", log_path=None, env=None, idle_unload_s=0.0, max_growth=0.0,
                 resident=None, need_gb=None, make_room=False, held=(), stats=None, before_start=None, cancel_grace_s=10.0,
                 oom_words=protocol.OUT_OF_MEMORY_WORDS, texts=None, announce=False, watch_idle=True, load_params=None,
                 close_at_exit=False):
        """command: the worker's command line (a list; may be replaced later, e.g. when the model changes).
        protocol: 0 (legacy) or 1. name: what messages call the worker (a string, or a function for a name that changes).
        log_path: the file the worker's stderr is appended to (default <workspace>/work/worker.log).
        env: the worker's environment: a dict, or a function returning one at each start (default config.child_env()).
        idle_unload_s: unload after this many seconds without use (0: never; may be changed while it runs).
        max_growth: the memory-growth guard's factor (0: off).
        resident, need_gb: register with kakapo.memory under this name, needing need_gb() GB (see register()).
        make_room: before each start, ask kakapo.memory to make room for need_gb() (held: residents whose lock
        the caller of start() already holds).
        stats: the dict the counters are kept in (callers that show stats pass theirs, with their own keys).
        before_start: called after the old worker is stopped and before the new one is spawned (checks, make_room).
        cancel_grace_s: a worker that has not stopped this long after cancel() is killed (and restarted on demand).
        oom_words: how an out-of-memory error reads in a legacy answer's error text.
        texts: replacements for TEXTS (the messages printed and raised), formatted with name, log and the like.
        announce: print the worker's progress lines while it starts.
        watch_idle: run the idle-unload thread (it sleeps while idle_unload_s is 0).
        load_params: protocol 1: the params of load (a dict, or a function returning one at each start).
        close_at_exit: stop the worker when the interpreter exits (callers that do this themselves leave it off)."""
        if protocol not in (0, 1):
            raise ValueError(f"unknown worker protocol {protocol!r} (0 legacy, 1 v1)")
        self.protocol = protocol
        self.command = list(command)
        self._name = name
        if log_path is None:
            from kakapo import config

            log_path = os.path.join(str(config.workspace()), "work/worker.log")
        self.log_path = log_path
        self.env = env
        self.idle_unload_s = idle_unload_s
        self.max_growth = max_growth
        self.resident = resident
        self.need_gb = need_gb
        self.make_room = make_room
        self.held = tuple(held)
        self.stats = default_stats() if stats is None else stats
        self.before_start = before_start
        self.cancel_grace_s = cancel_grace_s
        self.oom_words = tuple(oom_words)
        self.texts = {**TEXTS, **(texts or {})}
        self.announce = announce
        self.load_params = load_params
        self.lock = threading.Lock()  # one request at a time (held by the caller of request(), taken by run())
        self.proc = None
        self.timings = None
        self.progress = None  # the request being made: {job, frac, stage, started, expected_s} (and item, protocol 1)
        self.cancelling = False  # cancel() was called for the request being made (callers reset it before a request)
        self.description = None  # protocol 1: the worker's answer to describe
        self.settings = None  # what the worker reported when it loaded
        self.last_used = time.time()
        self.closed = False
        self._io = threading.Lock()  # writes to the worker's stdin (cancel() writes from another thread)
        self._next_id = 0
        self._current = None  # protocol 1: the id of the request being answered
        self.listener = None  # protocol 1: the listener of the run being made (run())
        if resident:
            self.register()
        if close_at_exit:
            import atexit

            atexit.register(self.close)
        if watch_idle:
            threading.Thread(target=self._idle_watch, daemon=True).start()

    # ---------------- names and messages
    @property
    def name(self):
        return self._name() if callable(self._name) else self._name

    def _text(self, key, **kw):
        return self.texts[key].format(name=self.name, log=self.log_path, **kw)

    # ---------------- the worker's lifetime
    @property
    def loaded(self):
        return self.proc is not None and self.proc.poll() is None

    def _environment(self):
        if self.env is None:
            from kakapo import config

            return config.child_env()
        return self.env() if callable(self.env) else dict(self.env)

    def start(self, load=True):
        """Start the worker and wait until it is ready; any previous worker is stopped first. Legacy: it is ready once
        its model is loaded. Protocol 1: describe is asked, then (load=True) load. RuntimeError when it did not start."""
        self.stop()
        if self.before_start is not None:
            self.before_start()
        if self.make_room and self.resident:
            from kakapo import memory

            memory.make_room(self.resident, self._need(), held=(self.resident, *self.held))
        t0 = time.time()
        with self._stop_on_failure():
            self._spawn()
            if self.protocol == 0:
                self._legacy_handshake(t0)
                return
            self._v1_handshake()
        if load:
            self.load(t0=t0)

    @contextmanager
    def _stop_on_failure(self):
        """A partially initialized worker cannot serve the next request."""
        try:
            yield
        except BaseException:
            self.stop()
            raise

    def _spawn(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.log_path)), exist_ok=True)
        self._next_id, self._current, self.description, self.settings = 0, None, None, None
        # its own session: Ctrl-C in the terminal reaches this process only, which then stops the worker cleanly
        with open(self.log_path, "a") as log:
            self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, bufsize=1,
                                         env=self._environment(), start_new_session=True)

    def _ready(self, t0, live_mb=None, gpu_mb=None):
        self.stats.update(loads=self.stats.get("loads", 0) + 1, load_s=round(time.time() - t0, 1), live_mb=live_mb, gpu_mb=gpu_mb)
        if "baseline_live_mb" in self.stats:
            self.stats["baseline_live_mb"] = None
        self.last_used = time.time()
        print(self._text("ready", secs=time.time() - t0), flush=True)

    def _legacy_handshake(self, t0):
        try:
            r = self._read()
            while protocol.is_legacy_progress(r):  # what the worker is doing before it is ready (e.g. converting the model on its first start)
                if self.progress is not None:
                    self.progress.update(stage=r.get("stage", ""))
                if self.announce:
                    print(self._text("stage", stage=r.get("stage", "")), flush=True)
                r = self._read()
        except (RuntimeError, OSError, ValueError):
            raise RuntimeError(self._text("start_failed")) from None
        if not isinstance(r, dict) or not r.get("ready"):
            raise RuntimeError(self._text("start_failed"))
        self.settings = r.get("settings")
        self._ready(t0, r.get("live_mb"), r.get("gpu_mb"))

    def _v1_handshake(self):
        try:
            self.description = self._call("describe")
        except (RuntimeError, OSError, protocol.ProtocolError, protocol.WorkerError):
            raise RuntimeError(self._text("start_failed")) from None
        if protocol.VERSION not in (self.description.get("protocols") or []):
            raise protocol.Unsupported(f"{self.name} does not speak protocol {protocol.VERSION}", {"protocols": self.description.get("protocols")})

    def load(self, params=None, t0=None):
        """Protocol 1: load the model (the worker must be started; start() does this). Returns load's result."""
        if self.protocol != 1:
            raise RuntimeError("load is a protocol 1 request; a legacy worker loads when it starts")
        with self._stop_on_failure():
            t0 = time.time() if t0 is None else t0
            params = params if params is not None else (self.load_params() if callable(self.load_params) else self.load_params)
            p = dict(params or {})
            try:
                r = self._call("load", {"weights": p.get("weights") or {}, "cache": p.get("cache"), "tmp": p.get("tmp"), "options": p.get("options") or {}})
            except (RuntimeError, OSError, protocol.ProtocolError):
                raise RuntimeError(self._text("start_failed")) from None
            self.settings = r.get("settings") or {}
            self.loaded_option_names = tuple(p.get("options") or {})
            mem = r.get("memory") or {}
            self._ready(t0, mem.get("live_mb"), mem.get("gpu_mb"))
            if mem.get("peak_mb") is not None:
                self.stats["peak_mb"] = max(self.stats.get("peak_mb") or 0, mem["peak_mb"])
            return r

    def stop(self):
        """Stop the worker and wait for it to be gone, so its memory is released before anything else is loaded."""
        proc, self.proc = self.proc, None
        if proc is not None:
            if self.protocol == 1 and proc.poll() is None:  # a v1 worker exits when its stdin closes
                try:
                    proc.stdin.close()
                    proc.wait(timeout=V1_EXIT_S)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
        self.stats.update(live_mb=None, gpu_mb=None)

    def unload(self):
        """Free the model's memory now (waits for the request being made); it is loaded again on the next request."""
        with self.lock:
            self.stop()

    def close(self):
        self.closed = True
        self.stop()

    def shutdown(self, timeout=10.0):
        """Protocol 1: ask the worker to exit (it answers, then exits), then reap it. A legacy worker is stopped."""
        if self.protocol == 1 and self.loaded:
            try:
                self._call("shutdown")
                self.proc.wait(timeout=timeout)
            except (RuntimeError, OSError, protocol.ProtocolError, protocol.WorkerError, subprocess.TimeoutExpired):
                pass
        self.stop()

    def _idle_watch(self):
        while not self.closed:
            idle = self.idle_unload_s  # 0: never
            time.sleep(min(30.0, max(idle / 4, 0.05)) if idle > 0 else 5.0)
            if idle > 0 and self.loaded and time.time() - self.last_used > idle and self.lock.acquire(blocking=False):
                try:
                    if self.loaded and time.time() - self.last_used > self.idle_unload_s > 0:
                        self.stats["idle_unloads"] = self.stats.get("idle_unloads", 0) + 1  # counted first: anyone who sees the model gone also sees why
                        self.stop()
                        print(self._text("unloaded", idle=self.idle_unload_s), flush=True)
                finally:
                    self.lock.release()

    def status(self):
        return {**self.stats, "loaded": self.loaded, "busy": self.lock.locked(), "idle_s": round(time.time() - self.last_used)}

    # ---------------- the memory scheduler
    def _need(self):
        return float(self.need_gb()) if callable(self.need_gb) else float(self.need_gb if self.need_gb is not None else 8.0)

    def register(self, name=None, need_gb=None):
        """Register this worker with kakapo.memory as the resident `name` (default: the one it was created with), so
        make_room() can count it and stop it when idle and in the way."""
        from kakapo import memory

        if name:
            self.resident = name
        if need_gb is not None:
            self.need_gb = need_gb
        if not self.resident:
            raise ValueError("a resident needs a name")
        memory.register(self.resident, lambda: self.loaded, self._need, self.stop, lock=self.lock, last_used=lambda: self.last_used)

    def unregister(self):
        from kakapo import memory

        if self.resident:
            memory.unregister(self.resident)

    # ---------------- cancel
    def _interrupt(self):
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.kill(proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass

    def _send_cancel(self):
        rid = self._current
        if rid is not None and self.loaded:
            try:
                self._write(protocol.cancel(rid))
            except (OSError, ValueError):
                pass

    def cancel(self):
        """Stop the request being made. Returns False when nothing is being made."""
        if not self.lock.locked() or self.progress is None:
            return False
        self.cancelling = True
        current = self.progress
        if self.protocol == 0:
            self._interrupt()
        else:
            self._send_cancel()

        def enforce():  # the worker normally answers within a second; a stuck one is killed and restarted on demand
            time.sleep(self.cancel_grace_s)
            proc = self.proc
            if self.progress is current and proc is not None and proc.poll() is None:
                proc.kill()

        threading.Thread(target=enforce, daemon=True).start()
        return True

    # ---------------- talking to the worker
    def _write(self, msg):
        line = protocol.encode(msg) if self.protocol == 1 else json.dumps(msg, ensure_ascii=False) + "\n"
        with self._io:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()

    def _readline(self):
        proc = self.proc
        line = proc.stdout.readline() if proc else ""
        if not line:
            raise WorkerStopped(self._text("stopped"))
        return line

    def _read(self):
        """Legacy: the next answer line, as JSON."""
        return json.loads(self._readline())

    def _new_progress(self, job, stage):
        self.progress = {"job": job, "frac": 0.0, "stage": stage, "started": time.time(), "expected_s": None}

    def _expected(self, expected):
        return expected() if callable(expected) else expected

    def request(self, req, job=None, *, loading_stage="loading the model", stage="queued", expected=None, stage_of=None):
        """Legacy: send one request (starting the worker when needed) and return its final answer, keeping `progress`
        current. expected: the seconds it should take (or a function, asked once the worker is ready). stage_of(line):
        the stage to show for a progress line (default its own). A worker that died is cleaned up; after cancel() that
        reads as {"ok": False, "cancelled": True}, otherwise RuntimeError."""
        self._new_progress(job, loading_stage)
        try:
            if not self.loaded:
                self.start()
            self.progress.update(stage=stage, started=time.time(), expected_s=self._expected(expected))
            self._write(req)
            while True:
                r = self._read()
                if "progress" not in r:
                    break
                self.progress.update(frac=r["progress"], stage=stage_of(r) if stage_of else r.get("stage", ""))
                if self.cancelling:  # the first signal can arrive before the worker has started the request
                    self._interrupt()
        except (RuntimeError, OSError):
            self.stop()  # the worker died (or was killed after a cancel): clean up, the next request starts a new one
            if self.cancelling:
                return {"ok": False, "cancelled": True}
            raise
        finally:
            self.progress = None
            self.last_used = time.time()
        self.stats.update(live_mb=r.get("live_mb"), gpu_mb=r.get("gpu_mb"))
        return r

    def request_retrying(self, req, job=None, what="line", **kw):
        """Legacy: request(), and once more on a fresh worker when the answer says it ran out of memory (and it was not
        cancelled)."""
        r = self.request(req, job, **kw)
        if isinstance(protocol.error_of_legacy(r, self.oom_words), protocol.OutOfMemory) and not self.cancelling:
            print(self._text("oom", what=what), flush=True)
            self.stop()
            self.stats["oom_retries"] = self.stats.get("oom_retries", 0) + 1
            r = self.request(req, job, **kw)
        return r

    def guard_memory(self, live_mb):
        """After a request: restart the worker (before the next request) when its live memory has passed max_growth times
        its level after the first request, i.e. when something in the model keeps arrays it should have freed."""
        if not live_mb:
            return False
        if self.stats.get("baseline_live_mb") is None:
            self.stats["baseline_live_mb"] = live_mb
        elif self.max_growth > 0 and live_mb > self.stats["baseline_live_mb"] * self.max_growth:
            print(self._text("grew", base=self.stats["baseline_live_mb"], live=live_mb), flush=True)
            self.stop()
            self.stats["recycled"] = self.stats.get("recycled", 0) + 1
            return True
        return False

    # ---------------- protocol 1
    def _call(self, method, params=None):
        """Protocol 1: send one request and return its result; progress notifications for it update `progress`. Raises the
        typed error of an error reply, WorkerStopped when the worker's output ends."""
        with self._io:
            self._next_id += 1
            rid = self._next_id
            self._current = rid
        try:
            self._write(protocol.request(rid, method, params))
            if self.cancelling and method == "run":  # cancel() came before the run was sent
                self._write(protocol.cancel(rid))
            while True:
                msg = protocol.decode(self._readline())
                if protocol.is_progress(msg):
                    p = msg.get("params") or {}
                    if p.get("id") != rid:
                        continue
                    if isinstance(p.get("text"), str):  # visible output, not a change of stage
                        self._tell("text", p.get("item"), p["text"])
                        continue
                    if self.progress is not None:
                        work = p.get("work")
                        frac = p.get("frac")
                        self.progress.update(frac=min(frac, 1.0) if number(frac) else self.progress["frac"],
                                             stage=p.get("stage") or self.progress["stage"],
                                             work=work if isinstance(work, dict) else None,
                                             **({"item": p["item"]} if "item" in p else {}))
                        if "result" in p:
                            self.progress["finished_items"] = self.progress.get("finished_items", 0) + 1
                    if method == "load":
                        self._tell("progress", p.get("frac"), p.get("stage"))
                    continue
                if protocol.is_reply(msg) and msg.get("id") == rid:
                    return protocol.result_of(msg)
                # anything else (a late reply to another id, an unknown notification) is ignored
        finally:
            self._current = None

    def describe(self):
        """Protocol 1: the worker's description (started without loading the model when needed)."""
        if self.description is None or not self.loaded:
            with self.lock:
                if not self.loaded:
                    self.start(load=False)
        return self.description

    def _tell(self, what, *args):
        """Hand one notification to the run's listener (see run()). What it does never breaks the protocol stream."""
        method = getattr(getattr(self, "listener", None), what, None)
        if method is not None:
            try:
                method(*args)
            except Exception:
                pass

    def _loading(self):
        """The listener's context around a real start or load, when it has one."""
        loading = getattr(getattr(self, "listener", None), "loading", None)
        return loading() if loading is not None else nullcontext()

    def _run_once(self, op, items, options, job, loading_stage, stage, expected):
        self._new_progress(job, loading_stage)
        try:
            cold = not self.loaded or self.settings is None
            if not self.loaded:
                with self._loading():
                    self.start()
            elif self.settings is None:  # started for describe only: the model is not loaded yet
                with self._loading():
                    self.load()
            items = list(items)
            key, estimate = None, self._expected(expected)
            if self.timings:
                key = self.timings.key(self.settings_key, op, items, options, cold)
                estimate = self.timings.expected(key) or estimate
            self.progress.update(stage=stage, started=time.time(), expected_s=estimate, frac=0.0, work=None, finished_items=0)
            started = time.monotonic()
            r = self._call("run", {"op": op, "options": options or {}, "items": items})
            results = r.get("items") or []
            if key and not self.cancelling and len(results) == len(items) and all(isinstance(x, dict) and x.get("ok") is True for x in results):
                self.timings.record(key, time.monotonic() - started)
        except protocol.Cancelled:
            self.stats["cancelled"] = self.stats.get("cancelled", 0) + 1
            raise
        except (RuntimeError, OSError, protocol.ProtocolError) as ex:
            self.stop()  # the worker died (or was killed after a cancel): the next run starts a new one
            if self.cancelling:
                self.stats["cancelled"] = self.stats.get("cancelled", 0) + 1
                raise protocol.Cancelled("stopped") from None
            raise protocol.Failed(str(ex) or self._text("stopped")) from None
        finally:
            self.progress = None
            self.last_used = time.time()
        mem = r.get("memory") or {}
        self.stats.update(live_mb=mem.get("live_mb"), gpu_mb=mem.get("gpu_mb"), runs=self.stats.get("runs", 0) + 1)
        if mem.get("peak_mb") is not None:
            self.stats["peak_mb"] = max(self.stats.get("peak_mb") or 0, mem["peak_mb"])
        return r

    def run(self, op, items, options=None, job=None, *, loading_stage="loading the model", stage="queued", expected=None, retry_oom=True,
            listener=None):
        """Protocol 1: one run of operation `op` over `items` (started and loaded when needed), under the lock. Returns the
        result ({"items": [...], "memory": ..., ...}; a failed item does not fail the run). Raises protocol.Cancelled
        after cancel(), protocol.OutOfMemory when it ran out of memory on a fresh worker too, and the other typed errors.
        Afterwards the memory-growth guard may restart the worker before the next run.
        listener: optional, called on this thread with what the worker reports, each method only when it has it:
        loading() a context manager around a real start or load of the model, progress(frac, stage) while it loads,
        text(item, text) the visible output an item adds as it is generated."""
        if self.protocol != 1:
            raise RuntimeError("run is a protocol 1 request; use request() with a legacy worker")
        with self.lock:
            self.cancelling = False
            self.listener = listener
            try:
                r = self._run_once(op, items, options, job, loading_stage, stage, expected)
            except protocol.OutOfMemory:
                if not retry_oom or self.cancelling:
                    raise
                print(self._text("oom", what="run"), flush=True)
                self.stop()
                self.stats["oom_retries"] = self.stats.get("oom_retries", 0) + 1
                r = self._run_once(op, items, options, job, loading_stage, stage, expected)
            finally:
                self.listener = None
            self.guard_memory((r.get("memory") or {}).get("live_mb"))
        return r
