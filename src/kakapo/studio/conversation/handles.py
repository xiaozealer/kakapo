"""Stable handles the model passes between calls: ``kind:id@revision``.

A read returns a handle for every object it shows, with a readable alias beside it. A later call
names the object by that handle, never by a guessed name. The revision is the saved state the
handle was read from: if the saved project or chapter has changed since, the handle is stale and
the call is refused with a reason, so the model reads again instead of acting on old facts.

Handles carry only public identifiers. They are not capabilities: every call that uses one is
still checked for scope, locks and protection like any other edit.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from kakapo.project.model import ProjectError

# asset: a take of a clip (clip id and take number). draft: audio a run_code program made, by its content key;
# its revision is the key's own prefix, because the content never changes.
KINDS = ("project", "track", "clip", "asset", "chapter", "line", "draft")
PATTERN = r"^(project|track|clip|asset|chapter|line|draft):([A-Za-z0-9][A-Za-z0-9_.-]{0,79})@([0-9a-f]{8})$"
_HANDLE = re.compile(PATTERN)
DESCRIPTION = "A handle returned by list or read, such as clip:c4@1a2b3c4d. Never construct one."


@dataclass(frozen=True)
class Handle:
    kind: str
    id: str
    revision: str

    def __str__(self):
        return f"{self.kind}:{self.id}@{self.revision}"


def make(kind, ident, revision):
    if kind not in KINDS:
        raise ValueError(f"Unknown handle kind {kind!r}")
    return str(Handle(kind, str(ident), revision))


def parse(text, kinds=KINDS):
    """The handle, or a refusal the model can act on. A handle of the wrong kind is refused too."""
    match = _HANDLE.fullmatch(text) if isinstance(text, str) else None
    if not match:
        raise ProjectError.refused("Use a handle returned by list or read.", code="unknown_handle")
    handle = Handle(*match.groups())
    if handle.kind not in kinds:
        raise ProjectError.refused("This call takes a " + " or ".join(kinds) + " handle.",
                                   code="wrong_handle_kind", allowed=list(kinds))
    return handle


def draft(key):
    """The handle of a program's draft audio."""
    return make("draft", key, key[:8])


def project_revision(project):
    """The saved timeline's revision, as handles carry it."""
    from .preview import fingerprint

    return fingerprint(project)[:8]


def content_revision(value):
    """A short revision of any JSON content, such as a chapter's lines."""
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()[:8]


def check(handle, revision):
    if handle.revision != revision:
        raise ProjectError.refused("The saved state changed since this handle was read. Read it again before changing it.",
                                   code="stale_handle")


def unknown():
    return ProjectError.refused("Nothing with this handle exists here now. Read again to get current handles.",
                                code="unknown_handle")
