"""Worker protocol v1 (docs/design/CONTRACTS.md section 1): the messages between the host and a model's worker process.

Newline-delimited JSON, one object per line, UTF-8, no pretty printing. Every message carries "v": 1. Requests have an
integer "id" and the reply repeats it; notifications ("progress" from the worker, "cancel" from the host) have none.
Five methods (describe, load, run, cancel, shutdown) and one notification from the worker (progress). An error reply
carries one of five codes; each has an exception type here, so the host can act on it (retry once on out_of_memory).

Standard library only: the same shapes serve the host, the fake workers in tests and, later, the plugin SDK.

A legacy worker (protocol 0; an older plugin's only: no bundled plugin is one now) speaks the shapes of before instead: {"progress": f, "stage": s} while it works,
{"ready": true, ...} once loaded, and {"ok": bool, "error": "...", "cancelled": true} as answers. error_of_legacy()
reads such an answer as one of the typed errors below.
"""
import json

VERSION = 1
METHODS = ("describe", "load", "run", "cancel", "shutdown")
NOTIFICATIONS = ("progress", "cancel")

CANCELLED = "cancelled"
OUT_OF_MEMORY = "out_of_memory"
INVALID = "invalid"
UNSUPPORTED = "unsupported"
FAILED = "failed"
CODES = (CANCELLED, OUT_OF_MEMORY, INVALID, UNSUPPORTED, FAILED)

# how a failed GPU allocation reads in a protocol 0 worker's error text (an older plugin: runtime/worker.py's protocol 0 handshake)
OUT_OF_MEMORY_WORDS = ("out of memory", "unable to allocate", "insufficient memory")


# ---------------- errors
class WorkerError(Exception):
    """An error reply from a worker: code (one of CODES), message (one plain sentence a user can read), data (a dict)."""

    code = FAILED

    def __init__(self, message="", data=None, code=None):
        super().__init__(message)
        self.message = message
        self.data = data or {}
        if code is not None:
            self.code = code

    def to_error(self):
        """The "error" object of a reply carrying this error."""
        return error_object(self.code, self.message, self.data)


class Cancelled(WorkerError):
    """The run was stopped by a cancel notification."""

    code = CANCELLED


class OutOfMemory(WorkerError):
    """The worker ran out of memory; the host may restart it and try once more."""

    code = OUT_OF_MEMORY


class Invalid(WorkerError):
    """The request was malformed or came at the wrong time (run before load)."""

    code = INVALID


class Unsupported(WorkerError):
    """The worker does not do what was asked (an operation, an option, a protocol version)."""

    code = UNSUPPORTED


class Failed(WorkerError):
    """Anything else went wrong."""

    code = FAILED


class ProtocolError(Exception):
    """A line that is not a v1 message (not JSON, not an object, another version)."""


ERRORS = {CANCELLED: Cancelled, OUT_OF_MEMORY: OutOfMemory, INVALID: Invalid, UNSUPPORTED: Unsupported, FAILED: Failed}


def exception_for(error):
    """The exception for an "error" object of a reply; an unknown code reads as failed (its code is kept)."""
    error = error if isinstance(error, dict) else {"message": str(error)}
    code = error.get("code") or FAILED
    cls = ERRORS.get(code, Failed)
    return cls(str(error.get("message") or code), error.get("data") or {}, code=code)


# ---------------- building messages
def request(id, method, params=None):
    msg = {"v": VERSION, "id": int(id), "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def notification(method, params=None):
    msg = {"v": VERSION, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def describe(id):
    return request(id, "describe")


def load(id, weights=None, cache=None, tmp=None, options=None):
    """weights: {name: absolute path}; cache and tmp: absolute folders the worker may write in."""
    return request(id, "load", {"weights": weights or {}, "cache": cache, "tmp": tmp, "options": options or {}})


def run(id, op, items, options=None):
    return request(id, "run", {"op": op, "options": options or {}, "items": list(items)})


def cancel(id):
    """A notification: the run `id` stops and still answers, with a cancelled error."""
    return notification("cancel", {"id": int(id)})


def shutdown(id):
    return request(id, "shutdown")


def progress(id, frac, stage="", item=None, text=None):
    """Progress of request `id`. text: visible output the item adds as it is generated (a delta, in order), sent only
    when the run asked for it (chat/1's `prose`); a host that does not read it sees ordinary progress."""
    params = {"id": int(id), "frac": float(frac), "stage": stage}
    if item is not None:
        params["item"] = item
    if text is not None:
        params["text"] = str(text)
    return notification("progress", params)


def result(id, value=None):
    return {"v": VERSION, "id": int(id), "result": {} if value is None else value}


def error_object(code, message, data=None):
    if code not in CODES:
        raise ValueError(f"unknown error code {code!r}")
    e = {"code": code, "message": message}
    if data:
        e["data"] = data
    return e


def error(id, code, message, data=None):
    return {"v": VERSION, "id": int(id), "error": error_object(code, message, data)}


def describe_result(protocols=(1,), plugin="", variant="", ops=(), loaded=False, **more):
    return {"protocols": list(protocols), "plugin": plugin, "variant": variant, "ops": list(ops), "loaded": bool(loaded), **more}


def item_ok(**fields):
    return {"ok": True, **fields}


def item_error(code, message, data=None):
    return {"ok": False, "error": error_object(code, message, data)}


# ---------------- reading and writing lines
def encode(msg):
    """One line (with its newline) for a message."""
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"


def decode(line):
    """A v1 message from one line; ProtocolError when it is not one. Unknown fields are kept (and ignored by readers)."""
    try:
        msg = json.loads(line)
    except (TypeError, ValueError) as ex:
        raise ProtocolError(f"not JSON: {line[:200]!r}") from ex
    if not isinstance(msg, dict):
        raise ProtocolError(f"not a JSON object: {line[:200]!r}")
    if msg.get("v") != VERSION:
        raise ProtocolError(f"not protocol version {VERSION}: {line[:200]!r}")
    return msg


def is_request(msg):
    return "method" in msg and "id" in msg


def is_notification(msg):
    return "method" in msg and "id" not in msg


def is_reply(msg):
    return "id" in msg and "method" not in msg and ("result" in msg or "error" in msg)


def is_progress(msg):
    return is_notification(msg) and msg.get("method") == "progress"


def result_of(reply):
    """The result of a reply, or the typed exception of its error raised."""
    if "error" in reply:
        raise exception_for(reply["error"])
    return reply.get("result") or {}


# ---------------- legacy workers (protocol 0)
def is_legacy_progress(msg):
    return isinstance(msg, dict) and "progress" in msg


def error_of_legacy(answer, oom_words=OUT_OF_MEMORY_WORDS):
    """A legacy answer ({"ok": ..., "error": "...", "cancelled": ...}) as a typed error, or None when it succeeded."""
    if answer.get("ok"):
        return None
    if answer.get("cancelled"):
        return Cancelled("stopped")
    text = str(answer.get("error") or "the worker failed")
    if any(w in text.lower() for w in oom_words):
        return OutOfMemory(text)
    return Failed(text)
