"""A pending timeline draft as a change log: a base revision and the typed steps that made it.

The draft workspace (drafts.py) keeps a before/after pair in memory. This log is what survives a
restart: the saved project's revision the draft started from, and each batch of typed timeline
steps with the editor selection it ran in. Generated media is referenced by artifact key inside the
steps (``draft:<key>`` handles), never copied. Approval tokens, callbacks, paths and media are
never part of a log.

A log has named branches. Each branch is an alternative list of batches on the same base; one is
active, and only the active branch is ever offered for approval. Forking copies the active branch.

Replaying a branch (timeline_ops.replay) rebuilds the draft:
- on the base revision, as saved;
- on a changed project, "rebased" when every batch still validates;
- otherwise "stale": the batches that no longer apply are dropped and listed for the model.
A replayed draft is only a proposal. It always needs a fresh approval.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace

VERSION = 1
MAIN = "main"
MAX_BRANCHES = 8
MAX_BATCHES = 64
MAX_BYTES = 256_000
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$")
# The selection keys a batch needs to replay exactly as it ran. Never playback, revision or model state.
CONTEXT_KEYS = ("workspace", "project", "clip", "lang", "direct", "_fixed_selection")
MEDIA = re.compile(r"\bdraft:([0-9a-f]{64})\b")


class LogError(ValueError):
    """A stored log that cannot be read. It is ignored, never partly replayed."""


def batch(steps, ctx):
    """One typed request as it ran: the validated steps and the selection they ran in."""
    return dict(steps=json.loads(json.dumps(list(steps))),
                ctx={k: ctx[k] for k in CONTEXT_KEYS if ctx.get(k) is not None})


def media(entry):
    """Artifact keys of generated audio a batch places on the timeline."""
    return sorted(set(MEDIA.findall(json.dumps(entry["steps"]))))


@dataclass(frozen=True)
class Log:
    project: str
    base: str
    address: list
    branches: dict = field(default_factory=dict)
    active: str = MAIN

    @classmethod
    def start(cls, project, base, address, entry):
        return cls(project, base, list(address), {MAIN: (entry,)}, MAIN)

    @property
    def batches(self):
        return self.branches[self.active]

    def appended(self, entry):
        batches = (*self.batches, entry)
        if len(batches) > MAX_BATCHES:
            raise LogError("This draft has too many edits. Apply or dismiss it first.")
        return replace(self, branches={**self.branches, self.active: batches})

    def forked(self, name):
        if name in self.branches:
            raise LogError("An alternative with that name already exists.")
        if len(self.branches) >= MAX_BRANCHES:
            raise LogError("This draft has the most alternatives it can keep.")
        return replace(self, branches={**self.branches, name: self.batches}, active=name)

    def switched(self, name):
        if name not in self.branches:
            raise LogError("No alternative with that name.")
        return replace(self, active=name)

    def with_batches(self, batches):
        """The active branch after a replay dropped batches that no longer apply."""
        return replace(self, branches={**self.branches, self.active: tuple(batches)})

    def rebased(self, base):
        return replace(self, base=base)

    def listing(self):
        """Public branch list: names, edit counts and which is active. No steps or media."""
        return [dict(name=name, edits=sum(len(b["steps"]) for b in batches), active=name == self.active)
                for name, batches in self.branches.items()]

    def dump(self):
        body = json.dumps(dict(version=VERSION, project=self.project, base=self.base, address=self.address,
                               active=self.active, branches={k: list(v) for k, v in self.branches.items()}),
                          ensure_ascii=False, sort_keys=True)
        if len(body.encode()) > MAX_BYTES:
            raise LogError("This draft is too large to keep.")
        return body

    @classmethod
    def load(cls, body):
        try:
            data = json.loads(body) if isinstance(body, str) else body
            if data.get("version") != VERSION:
                raise LogError("Unknown draft format.")
            branches = data["branches"]
            if not isinstance(branches, dict) or not branches or len(branches) > MAX_BRANCHES:
                raise LogError("Unreadable draft.")
            out = {}
            for name, batches in branches.items():
                if not isinstance(name, str) or not BRANCH.match(name) or not isinstance(batches, list):
                    raise LogError("Unreadable draft.")
                if len(batches) > MAX_BATCHES:
                    raise LogError("Unreadable draft.")
                for entry in batches:
                    if (not isinstance(entry, dict) or set(entry) != {"steps", "ctx"}
                            or not isinstance(entry["steps"], list) or not entry["steps"]
                            or not all(isinstance(s, dict) and isinstance(s.get("op"), str) for s in entry["steps"])
                            or not isinstance(entry["ctx"], dict) or not set(entry["ctx"]) <= set(CONTEXT_KEYS)):
                        raise LogError("Unreadable draft.")
                out[name] = tuple(batches)
            if data["active"] not in out or not isinstance(data["project"], str) or not isinstance(data["base"], str):
                raise LogError("Unreadable draft.")
            return cls(data["project"], data["base"], list(data["address"]), out, data["active"])
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            raise LogError("Unreadable draft.") from exc


# The restore status of a draft kept for a different selection than the one the chat reopened on.
OTHER_SELECTION = "kept for another selection"


def address_key(address):
    """The stored form of a selection address (turns.address), for matching a restore."""
    return json.dumps(list(address))
