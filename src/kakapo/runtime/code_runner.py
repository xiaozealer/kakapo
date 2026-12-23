"""Host side of the code worker: start it confined, answer its tool calls, enforce the limits.

Everything the worker sends is untrusted: a line must be a protocol message of the expected shape and size,
calls are counted, and anything else ends the run. The answer to a call comes from a callback the caller
supplies, which runs Studio's own checks; this module never decides what a tool may do.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import sandbox

WORKER = Path(__file__).with_name("code_worker.py")
MAX_LINE = 4 * 1024 * 1024
MAX_DEPTH = 32
DISK_EVERY = 10  # polls: the scratch folder's size is measured every half second


@dataclass
class Budget:
    limits: sandbox.Limits = field(default_factory=sandbox.Limits)
    calls: int = 64
    output: int = 16384


class Refusal(Exception):
    """A tool call the program asked for and Studio refused. The program sees it as studio.ToolRefused."""

    def __init__(self, code, reason, facts=None):
        super().__init__(reason)
        self.code, self.reason, self.facts = code, reason, facts or {}


@dataclass
class Outcome:
    status: str  # ok, error (the program raised), limit, protocol, cancelled
    value: object = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    error_type: str = ""
    traceback: str = ""
    limit: str = ""  # time, memory, cpu, calls, output, disk
    calls: int = 0
    seconds: float = 0.0


def _depth(value, limit=MAX_DEPTH):
    """True when value nests no deeper than limit. Iterative: a hostile message cannot exhaust the stack."""
    stack = [(value, 1)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, (dict, list)):
            if level > limit:
                return False
            stack.extend((child, level + 1) for child in (item.values() if isinstance(item, dict) else item))
    return True


def run(code, scratch, tools, handle, *, budget=None, python=None, cancel=None, readonly=()):
    """Run one program confined to scratch. tools: [{"name", "doc"}]; handle(name, args) -> facts or Refusal.

    readonly: folders the program may read but not write (the host's inputs). Raises RuntimeError only when the
    platform cannot confine the program; every fault of the program or of a tool call becomes the Outcome.
    """
    budget = budget or Budget()
    python = python or sandbox.interpreter()
    scratch = os.path.realpath(scratch)
    Path(scratch, "tmp").mkdir(parents=True, exist_ok=True)
    argv = sandbox.command(scratch, [python, "-I", "-B", "-c", WORKER.read_text(encoding="utf-8")], readonly)
    started = time.monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd=scratch, env=sandbox.environment(scratch), start_new_session=True)
    stopped = threading.Event()
    reason = {}

    def kill(why):
        reason.setdefault("limit", why)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def watch():
        polls = 0
        while not stopped.wait(0.05):
            polls += 1
            if proc.poll() is not None:
                return
            if time.monotonic() - started > budget.limits.wall_s:
                return kill("time")
            if cancel is not None and cancel.is_set():
                return kill("cancelled")
            used = sandbox.memory(proc.pid)
            if used is not None and used > budget.limits.memory_bytes:
                return kill("memory")
            if polls % DISK_EVERY == 0 and sandbox.usage(scratch, budget.limits.disk_bytes) > budget.limits.disk_bytes:
                return kill("disk")

    watcher = threading.Thread(target=watch, name="run-code-watch", daemon=True)
    watcher.start()
    outcome = Outcome("protocol")
    calls, broke = 0, False  # broke: the worker sent something that is not the protocol
    try:
        _send(proc, {"v": 1, "id": 0, "method": "run", "params": {
            "code": code, "tools": list(tools), "scratch": scratch, "output": budget.output,
            "rlimits": sandbox.rlimits(budget.limits)}})
        while True:
            line = proc.stdout.readline(MAX_LINE + 1)
            if not line:
                break
            if len(line) > MAX_LINE:
                kill("output")
                break
            try:
                msg = json.loads(line)
            except (RecursionError, ValueError):
                broke = True
                break
            if not isinstance(msg, dict) or msg.get("v") != 1 or not isinstance(msg.get("id"), int):
                broke = True
                break
            if msg["id"] == 0 and "method" not in msg:
                outcome = _final(msg, budget.output)
                break
            params = msg.get("params")
            if msg.get("method") != "call" or not isinstance(params, dict) or not isinstance(params.get("tool"), str) \
                    or not isinstance(params.get("args", {}), dict) or not _depth(params.get("args") or {}):
                broke = True
                break
            calls += 1
            if calls > budget.calls:
                _send(proc, {"v": 1, "id": msg["id"], "error": {
                    "code": "limit", "message": f"This program may call tools at most {budget.calls} times."}})
                kill("calls")
                break
            try:
                facts = handle(params["tool"], params.get("args") or {})
                reply = {"v": 1, "id": msg["id"], "result": facts}
            except Refusal as ex:
                reply = {"v": 1, "id": msg["id"], "error": {"code": ex.code, "message": ex.reason, "data": ex.facts}}
            except Exception:  # noqa: BLE001 - any fault in a tool call is the program's refusal, never a stall
                reply = {"v": 1, "id": msg["id"], "error": _FAILED}
            try:
                _send(proc, reply)
            except (TypeError, ValueError):
                # A result that cannot be sent (such as a non-finite number) is a failed call, not a protocol stop.
                _send(proc, {"v": 1, "id": msg["id"], "error": _FAILED})
    except (ValueError, OSError, BrokenPipeError):
        pass
    finally:
        if broke and proc.poll() is None:
            # The conversation broke off: never leave the worker waiting for a reply until the wall time.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            proc.wait(timeout=max(0.5, budget.limits.wall_s - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            kill("time")
            proc.wait()
        stopped.set()
        watcher.join(1)
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
    if "limit" in reason:
        outcome = Outcome("cancelled" if reason["limit"] == "cancelled" else "limit", limit=reason["limit"])
    elif outcome.status == "protocol" and not broke and proc.returncode is not None and proc.returncode < 0:
        # Killed by the kernel: SIGXCPU or SIGKILL after RLIMIT_CPU.
        outcome = Outcome("limit", limit="cpu" if -proc.returncode in (signal.SIGXCPU, signal.SIGKILL) else "signal")
    outcome.calls, outcome.seconds = calls, round(time.monotonic() - started, 3)
    return outcome


_FAILED = {"code": "failed", "message": "The tool call failed. Nothing changed.", "data": {}}


def _send(proc, msg):
    proc.stdin.write((json.dumps(msg, ensure_ascii=False, allow_nan=False, default=str) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _text(value, cap):
    return value[:cap] if isinstance(value, str) else ""


def _final(msg, cap):
    if isinstance(msg.get("result"), dict):
        body = msg["result"]
        value = body.get("value")
        if not _depth(value):
            value = {"truncated": True, "reason": f"The result nests deeper than {MAX_DEPTH} levels."}
        return Outcome("ok", value=value, stdout=_text(body.get("stdout"), cap),
                       stderr=_text(body.get("stderr"), cap), truncated=bool(body.get("truncated")))
    error = msg.get("error")
    if isinstance(error, dict):
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        return Outcome("error", error_type=_text(data.get("type"), 120) or "Error",
                       traceback=_text(data.get("traceback"), 4000), stdout=_text(data.get("stdout"), cap),
                       stderr=_text(data.get("stderr"), cap), truncated=bool(data.get("truncated")))
    return Outcome("protocol")
