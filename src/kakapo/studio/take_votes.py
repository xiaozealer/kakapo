"""Bind a single-take choice to the line and recording the editor displayed.

The chapter lock covers issue and redemption. Tickets are response metadata,
never part of the saved script. A successful click retires every outstanding
ticket for that line, including in another window. No history is read back.
"""

import hashlib
import json
import secrets
from pathlib import Path

from kakapo import book_project, books
from kakapo.project.artifacts import sha256_file


class Changed(ValueError):
    pass


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _verify(store, root, take, relative):
    """Check both the displayed cache file and the immutable take at the point of voting."""
    source = root / relative
    if source.is_symlink() or not source.resolve().is_relative_to(root):
        raise Changed
    paths = {store.recording_path(take), source}
    before = {p: _stamp(p) for p in paths}
    if any(sha256_file(p) != take for p in paths) or any(_stamp(p) != before[p] for p in paths):
        raise Changed


class TakeVotes:
    def __init__(self, workflow):
        self.shelf = workflow.shelf
        self.log = workflow.takes
        self.session = secrets.token_hex()
        self.revisions = {}

    def _offer(self, project, clip):
        line = clip.payload["line"]
        key, take = line.get("key"), clip.take
        if (not key or not take or clip.status != "ok" or not 0 <= clip.chosen < len(clip.takes)
                or (clip.extra.get(book_project.MADE) or {}).get(take, {}).get("key") != key):
            return None
        version = self.revisions.get((project.id, clip.id), self.session)
        fields = [version, project.id, clip.id, line["id"], line.get("label"), key, take]
        ticket = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
        return dict(ticket=ticket, take=take)

    def offers(self, bid, n):
        if not self.log.on or bid == books.OWN:
            return None
        project = self.shelf.chapters.find(bid, n)
        return {c.payload["line"]["id"]: offer for c in book_project.narration_clips(project)
                if (offer := self._offer(project, c))}

    def record(self, bid, n, line, decision):
        if not self.log.on:
            return {"logged": False}
        store = self.shelf.chapters.store
        with store.lock:
            project = self.shelf.chapters.find(bid, n)
            clip = next((c for c in book_project.narration_clips(project) if c.payload["line"]["id"] == line["id"]), None)
            offer = self._offer(project, clip) if clip else None
            if not offer or offer["ticket"] != decision.ticket or clip.payload["line"]["key"] != decision.key:
                raise Changed
            with store.artifacts.locked_record(clip.take) as record:
                if not record or record.get("key") != clip.take:
                    raise Changed
                _verify(store, Path(self.shelf.root).resolve(), clip.take, decision.path)
                logged = self.log.preference(bid, n, decision.key, decision.path, decision.choice, direction=line.get("words"),
                                             reason=decision.note, line_id=line["id"], take=clip.take)
                if not logged:
                    return {"logged": False}
                self.revisions[project.id, clip.id] = secrets.token_hex()
                return {"logged": True, "offer": self._offer(project, clip)}
