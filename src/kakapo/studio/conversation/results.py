"""One shape for every outcome the model sees after it calls a tool, and one public boundary.

A read, a proposal and an approved action all end in a result. The model
reads it and decides what to do next; Studio never retries on its behalf.

Everything that leaves the host for a model, a saved chat or a log line
passes through this module's boundary:

- `from_exception` turns an exception into a structured result. Only host
  sentences that a tool opted into (`ProjectError.refused`, a `Preflight`
  issue, a client-side `HTTPException` detail) keep their words. Any other
  exception type, including `ValueError`, `OSError` and worker failures,
  becomes a fixed public sentence for its class.
- `redact` scrubs a host sentence of absolute and home-relative paths,
  URLs, secret-like values and worker tracebacks.
- `visible` applies `redact` to every string in a JSON value, so a caller that
  forgets the first two steps still cannot show the model private text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from kakapo.project.model import ProjectError

OK = "ok"
INVALID = "invalid"  # The call did not fit its schema. Nothing ran.
REFUSED = "refused"  # A guard or preflight check said no. Nothing ran.
FAILED = "failed"  # The tool ran and broke. Any partial work is described in facts.
INTERRUPTED = "interrupted"  # The call never started, or was stopped before any effect.
UNKNOWN = "unknown"  # The call started but no result was recorded.
STATUSES = (OK, INVALID, REFUSED, FAILED, INTERRUPTED, UNKNOWN)

_NOTHING_RAN = (INVALID, REFUSED, INTERRUPTED)
_GENERIC = {
    INVALID: "The call did not fit the tool's schema.",
    REFUSED: "The proposal is invalid for the saved state. Check the inputs and selection.",
    FAILED: "The tool stopped with an error. Check the local worker or try another approach.",
    INTERRUPTED: "The call was stopped before it had any effect. Repeat it if it is still needed.",
    UNKNOWN: ("The action started but its outcome was not recorded. Read the saved state before "
              "repeating anything that changes it. Reads and private previews can be repeated."),
}

# Codes that carry only the generic sentence for their exception class. A caller may
# replace that sentence with one for its own step, such as a failed read.
GENERIC_CODES = frozenset({"invalid_proposal", "tool_error", "storage_error"})

# Keys whose strings are the user's or the model's own words, echoed back unchanged:
# the request, the model's calls and the arguments of its reads.
ECHOED = frozenset({"user", "user_updates", "calls", "query"})

PATH = "[path]"
URL = "[url]"
SECRET = "[redacted]"
TRACE = "[worker output omitted]"

_STOP = r"""\s'"`<>|"""
_TRACEBACK = re.compile(r"Traceback \(most recent call last\):.*", re.S)
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^" + _STOP + r"]*", re.I)


def _path(separators):
    """Folders may contain spaces, since a separator follows. A last name may too, up to its extension."""
    part = rf"[^{_STOP}{separators}]+"
    folder = rf"{part}(?: {part})*[{separators}]"
    name = rf"(?:{part}(?: {part})*\.\w{{1,8}}(?![\w{separators}])|{part})"
    return rf"(?:{folder})*{name}?"


_PATHS = re.compile(
    r"\b[a-z]:[\\/]" + _path(r"\\/")  # C:\ or C:/
    + r"|\\\\" + _path(r"\\")  # \\server\share
    + r"|(?<![\w~/\\.-])~[\w.-]*/" + _path("/")  # ~/x or ~user/x
    + r"|(?<![\w/\\.:-])/" + rf"(?:[^{_STOP}/]+(?: [^{_STOP}/]+)*/)+" + _path("/"),  # /a/b: two or more segments
    re.I)
_ASSIGNED = re.compile(
    r"\b((?:access|api|auth|client|private|refresh|secret|session)[_-]?(?:key|token|secret)"
    r"|token|secret|password|passwd|passphrase|credentials?|authorization)(\"?\s*[:=]\s*\"?)[^\s\"',;&]+", re.I)
_SHAPED = re.compile(
    r"\bbearer\s+[\w.~+/=-]{8,}"
    r"|\b(?:sk|pk|rk|ghp|gho|ghu|ghs|ghr|glpat|hf|xox[abeoprs])[-_][\w-]{10,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}", re.I)
_RANDOM = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{20,}(?![\w-])")


def _opaque(segment):
    classes = ["u" if c.isupper() else "l" if c.islower() else "d" for c in segment]
    changes = sum(a != b for a, b in zip(classes, classes[1:]))
    return len(segment) >= 12 and {"u", "l", "d"} <= set(classes) and changes >= .35 * len(segment)


def _random(match):
    """Opaque high-entropy runs such as session keys. Readable names and hex digests stay."""
    return SECRET if any(map(_opaque, re.split(r"[-_]", match[0]))) else match[0]


def redact(text) -> str:
    """A host sentence safe for a model, a saved chat or a log. Never raises."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    text = _TRACEBACK.sub(TRACE, text)
    text = _URL.sub(URL, text)
    text = _PATHS.sub(PATH, text)
    text = _SHAPED.sub(SECRET, text)
    text = _ASSIGNED.sub(lambda m: m[1] + m[2] + SECRET, text)
    return _RANDOM.sub(_random, text)


_PLACEHOLDERS = re.compile("|".join(map(re.escape, (PATH, URL, SECRET, TRACE))))


def substance(text):
    """Whether redacted text still says anything besides its placeholders."""
    return bool(re.search(r"\w", _PLACEHOLDERS.sub("", text)))


def visible(value, *, echoed=ECHOED):
    """Redact every string in a JSON value, except the user's and model's own words under `echoed` keys."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(k) if isinstance(k, str) else k: v if k in echoed else visible(v, echoed=echoed)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [visible(item, echoed=echoed) for item in value]
    return value


def for_model(frame):
    """A decision frame as the model may see it. Tool definitions are static host schemas."""
    return {k: v if k in ("tools", "contract") else visible({k: v})[k] for k, v in frame.items()}


@dataclass(frozen=True)
class ToolResult:
    status: str
    code: str = ""
    reason: str = ""
    facts: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"Unknown result status {self.status!r}")

    @property
    def ok(self):
        return self.status == OK

    def public(self, **extra):
        """The JSON the model receives. Facts never override the status or reason. Always redacted."""
        out = dict(self.facts)
        out.update(extra)
        out["status"] = self.status
        if self.code:
            out["code"] = self.code
        reason = self.reason or _GENERIC.get(self.status)
        if reason:
            out["reason"] = reason
        if self.status in _NOTHING_RAN:
            out["nothing_ran"] = True
        return visible(out)


def failed(facts):
    """True for any result that is not a successful read or call."""
    return isinstance(facts, dict) and facts.get("status") in STATUSES and facts["status"] != OK


def from_exception(exc):
    """Translate any exception into a result. Only host sentences a tool opted into keep their words."""
    from fastapi import HTTPException

    from kakapo.studio.book_scope import Clarify

    from .feedback import Preflight
    from .planning import InvalidArguments, StepFailure

    if isinstance(exc, InvalidArguments):
        return ToolResult(INVALID, "invalid_arguments", facts=dict(issues=list(exc.issues)))
    if isinstance(exc, Preflight):
        facts = exc.public()
        return ToolResult(REFUSED, facts.pop("code"), facts.pop("reason"), facts)
    if isinstance(exc, StepFailure):
        facts = dict(failed=exc.failed, completed=list(exc.completed))
        if exc.problem:
            facts.update(step=exc.index + 1, worker=exc.problem)
            return ToolResult(FAILED, "worker_error", str(exc), facts)
        return ToolResult(FAILED, "step_failed", "A step stopped with an error. Nothing was applied.", facts)
    if isinstance(exc, ProjectError):
        feedback = dict(exc.feedback or {})
        if feedback:
            return ToolResult(REFUSED, feedback.pop("code", "precondition"), feedback.pop("reason", ""), feedback)
        return ToolResult(REFUSED, "invalid_proposal")
    if isinstance(exc, TimeoutError):
        return ToolResult(INTERRUPTED, "timeout", "The call did not finish in time. Nothing changed.")
    from kakapo.budgets import BudgetExceeded

    if isinstance(exc, BudgetExceeded):
        # Host-written sentence and numbers: which budget, how much was used, the limit.
        return ToolResult(REFUSED, "budget_exceeded", str(exc), exc.facts())
    if isinstance(exc, Clarify):
        # A question the editor wrote for the user. It is host text, never worker output.
        return ToolResult(REFUSED, "needs_clarification", str(exc)[:600], dict(detail=str(exc)[:600]))
    if isinstance(exc, HTTPException):
        if 400 <= exc.status_code < 500 and isinstance(exc.detail, str):
            # A client refusal is a host sentence. Server errors can wrap anything.
            return ToolResult(REFUSED, f"http_{exc.status_code}", exc.detail[:600])
        return ToolResult(FAILED, "tool_error")
    if isinstance(exc, ValueError):
        # Editor checks raise plain ValueErrors before anything runs. Their text is not
        # guaranteed to be public, so only the host's generic sentence returns.
        return ToolResult(REFUSED, "invalid_proposal")
    if isinstance(exc, OSError):
        return ToolResult(FAILED, "storage_error", "A local file or device could not be read or written.")
    return ToolResult(FAILED, "tool_error")
