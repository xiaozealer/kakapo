"""The code worker: runs one model-written Python program inside the OS sandbox (runtime/sandbox.py).

Started as ``python -I -B -c <this file's source>``, so it needs no file outside the interpreter. It speaks the
worker protocol's framing (docs/design/CONTRACTS.md section 1: newline-delimited JSON, "v": 1, integer ids) on
the process's original stdin and stdout, with one method of its own in each direction:

- host -> worker, once: {"v": 1, "id": 0, "method": "run", "params": {"code", "tools", "scratch", "output"}}
- worker -> host, any number: {"v": 1, "id": n, "method": "call", "params": {"tool", "args"}}, answered by a
  result (the tool's facts) or an error {"code", "message", "data"}, which the program sees as studio.ToolRefused
- worker -> host, last: the reply to id 0: {"value", "stdout", "stderr", "truncated"}, or an error whose data
  holds the exception type and a traceback of the program's own frames only.

Everything the program prints is captured and capped; file descriptors 0, 1 and 2 are pointed at /dev/null so
that it cannot write protocol lines by accident. A program that writes to the protocol descriptor on purpose
gains nothing: every call it could forge goes through the host's own checks. Standard library only.
"""
import io
import json
import os
import sys
import traceback
import types

FILENAME = "<run_code>"


class _Capped(io.TextIOBase):
    def __init__(self, limit):
        self.limit, self.parts, self.size, self.truncated = limit, [], 0, False

    def writable(self):
        return True

    def write(self, text):
        text = str(text)
        room = self.limit - self.size
        if room > 0:
            self.parts.append(text[:room])
            self.size += min(len(text), room)
        if len(text) > room:
            self.truncated = True
        return len(text)

    def value(self):
        return "".join(self.parts)


def _main():
    proto_in = os.fdopen(os.dup(0), "rb")
    proto_out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)

    def send(msg):
        proto_out.write(json.dumps(msg, ensure_ascii=False, allow_nan=False, default=repr) + "\n")
        proto_out.flush()

    def receive():
        line = proto_in.readline()
        if not line:
            raise SystemExit(3)
        return json.loads(line)

    start = receive()
    params = start["params"]
    import resource

    for name, value in params.get("rlimits", {}).items():
        # Soft and hard alike: the program cannot raise them again.
        resource.setrlimit(getattr(resource, name), (value, value))
    os.chdir(params["scratch"])
    limit = int(params.get("output", 16384))
    out, err = _Capped(limit), _Capped(limit)
    sys.stdout, sys.stderr = out, err

    class ToolRefused(Exception):
        """A tool call the host refused or that failed. code and reason say why."""

        def __init__(self, code, reason, facts=None):
            super().__init__(f"{code}: {reason}")
            self.code, self.reason, self.facts = code, reason, facts or {}

    counter = [0]

    def call(tool, args):
        counter[0] += 1
        send({"v": 1, "id": counter[0], "method": "call", "params": {"tool": tool, "args": args}})
        reply = receive()
        if reply.get("id") != counter[0]:
            raise SystemExit(4)
        if "error" in reply:
            error = reply["error"]
            raise ToolRefused(error.get("code", "failed"), error.get("message", ""), error.get("data"))
        return reply.get("result")

    studio = types.ModuleType("studio")
    studio.__doc__ = "Studio's read tools for this conversation. Each call is checked by Studio like any other."
    studio.ToolRefused = ToolRefused
    studio.scratch = params["scratch"]
    for spec in params.get("tools", ()):
        name = spec["name"]

        def tool(*args, _name=name, **kwargs):
            if args:
                if _name != "audio" or len(args) != 1 or kwargs:
                    raise TypeError("Pass tool arguments by name.")
                kwargs = {"handle": args[0]}
            return call(_name, kwargs)

        tool.__name__ = name
        tool.__doc__ = spec.get("doc", "")
        setattr(studio, name, tool)
    sys.modules["studio"] = studio

    namespace = {"__name__": "__main__", "studio": studio}
    try:
        exec(compile(params["code"], FILENAME, "exec"), namespace)
    except BaseException as ex:  # noqa: BLE001 - the program's own failure is the result
        frames = [frame for frame in traceback.extract_tb(ex.__traceback__) if frame.filename == FILENAME]
        lines = traceback.format_list(frames) + traceback.format_exception_only(type(ex), ex)
        send({"v": 1, "id": 0, "error": {"code": "failed", "message": type(ex).__name__, "data": {
            "type": type(ex).__name__, "traceback": "".join(lines)[-4000:],
            "stdout": out.value(), "stderr": err.value(), "truncated": out.truncated or err.truncated}}})
        return
    value = namespace.get("result")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        value = repr(value)[:limit]
    send({"v": 1, "id": 0, "result": {"value": value, "stdout": out.value(), "stderr": err.value(),
                                      "truncated": out.truncated or err.truncated}})


if __name__ == "__main__":
    _main()
