"""The fake host's side of the pipe: start a worker, send requests, collect replies, progress and anything else on stdout."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections import deque

from . import schema

_EOF = object()
STDERR_KEPT = 50_000  # stderr lines a WorkerProcess keeps in full


class WorkerProcess:
    def __init__(self, argv: list[str], cwd: str, env: dict | None = None):
        self.argv = argv
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env)
        self.inbox: queue.Queue = queue.Queue()
        self.noise: list[str] = []  # stdout lines that are not protocol v1 messages
        self.envelope_errors: list[str] = []  # protocol messages that do not match protocol_1.json
        self.stray: list[dict] = []  # replies to no request we were waiting for
        self.stderr: deque = deque(maxlen=200)  # its last lines
        self.stderr_lines: list[str] = []  # every line, in order (up to STDERR_KEPT), so a part of the run can be found
        self.next_id = 1
        self.dead = False
        self.threads = [threading.Thread(target=self._read_stdout, daemon=True), threading.Thread(target=self._read_stderr, daemon=True)]
        for t in self.threads:
            t.start()

    def _read_stdout(self):
        proto = schema.load("protocol_1.json")
        for raw in iter(self.p.stdout.readline, b""):
            text = raw.decode("utf-8", "replace").rstrip("\n")
            if not text.strip():
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                msg = None
            if not isinstance(msg, dict) or msg.get("v") != 1:
                self.noise.append(text[:200])
                continue
            for e in schema.validate(msg, proto)[:3]:
                self.envelope_errors.append(f"{text[:120]} -> {e}")
            self.inbox.put(msg)
        self.inbox.put(_EOF)

    def _read_stderr(self):
        for raw in iter(self.p.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\n")
            self.stderr.append(line)
            if len(self.stderr_lines) < STDERR_KEPT:
                self.stderr_lines.append(line)

    def stderr_mark(self, settle: float = 0.02) -> int:
        """Where the stderr written so far ends: stderr_lines[mark:] is what comes after. It waits `settle` seconds
        first, so lines the worker wrote before its last answer are read before the mark, not after it."""
        time.sleep(settle)
        return len(self.stderr_lines)

    def send(self, obj: dict) -> bool:
        if self.dead:
            return False
        try:
            self.p.stdin.write((json.dumps({"v": 1, **obj}, ensure_ascii=False) + "\n").encode("utf-8"))
            self.p.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            self.dead = True
            return False

    def request(self, method: str, params: dict | None = None, timeout: float = 60.0, on_progress=None, rid: int | None = None):
        """Send a request and wait for its reply. Returns (reply or None, [progress params for it], why-none)."""
        if rid is None:
            rid = self.next_id
            self.next_id += 1
        msg = {"id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        if not self.send(msg):
            return None, [], "the worker is not running"
        progress = []
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                self.kill()
                return None, progress, f"no answer within {timeout:.0f} s"
            try:
                m = self.inbox.get(timeout=left)
            except queue.Empty:
                continue
            if m is _EOF:
                self.dead = True
                return None, progress, f"the worker exited (code {self.p.poll()})"
            if m.get("method") == "progress" and "id" not in m:
                params_ = m.get("params") or {}
                if params_.get("id") == rid:
                    progress.append(params_)
                    if on_progress:
                        on_progress(params_)
                continue
            if m.get("id") == rid:
                return m, progress, ""
            self.stray.append(m)

    def close_stdin(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass

    def wait(self, timeout: float) -> int | None:
        try:
            return self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        self.dead = True
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait(timeout=10)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close_stdin()
        if self.wait(5) is None:
            self.kill()
        for t in self.threads:
            t.join(timeout=5)
        for f in (self.p.stdout, self.p.stderr):
            try:
                f.close()
            except OSError:
                pass


def environment(identity: dict | None = None) -> dict:
    """The worker's environment: this one, plus what the worker is told it is (identity_env), as the studio tells it."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.update(identity or {})
    return env


def identity_env(manifest: dict, variant: dict) -> dict:
    """VS_PLUGIN, VS_VARIANT and VS_OPS from the manifest and the variant picked, as the studio sets them for a worker;
    the shim uses them for what the worker's class does not say itself (so a worker that says otherwise still fails
    describe_matches_manifest)."""
    p = manifest.get("plugin") if isinstance(manifest.get("plugin"), dict) else {}
    ops = [o["contract"] for o in manifest.get("op") or [] if isinstance(o, dict) and isinstance(o.get("contract"), str)]
    out = {"VS_OPS": ",".join(ops)}
    if isinstance(p.get("id"), str) and p.get("version") is not None:
        out["VS_PLUGIN"] = f"{p['id']}@{p['version']}"
    if isinstance((variant or {}).get("name"), str):
        out["VS_VARIANT"] = variant["name"]
    return {k: v for k, v in out.items() if v}
