"""Short-lived review evidence and batch approval for the existing book take workflow.

Each row is tied to its current speaker, script and recording. A scan can
reuse evidence, never permission to replace a take. A replacement must pass
the same local checks as a one-line repair and be individually selected.
"""

from __future__ import annotations

import secrets
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from kakapo import book_project
from kakapo.project.artifacts import sha256_file
from kakapo.reviewer.manuscript import cue_for
from kakapo.reviewer.performance import previous
from kakapo.runtime import protocol
from kakapo.tts.engine import Cancelled

from . import chapter_review, listening, take_repair
from .assistant_book_edit import Bound, Change, apply_changes, digest
from .book_scope import Scope
from .narration import TakeChanged


def _models(plans, project):
    registry = plans.refresh()
    ready = plans.ready()
    versions = []
    for name in sorted(ready):
        plugin = registry.get(name) if registry else None
        versions.append((name, str(getattr(getattr(plugin, "manifest", None), "version", None))))
    prefer = getattr(plans, "prefer", None)
    choices = [str(prefer(op, ready)) for op in ("transcribe/1", "embed_speaker/1", "emotion/1")] if prefer else []
    return ready, [project.policy, versions, choices]


class Scan:
    """Publish cache entries only after the full read-only chapter snapshot was verified."""

    def __init__(self, actions, lines, project, changed_only):
        self.owner = actions
        self.changed_only = changed_only
        self.lines = lines
        self.pending = {}
        workflow = actions.workflow
        root = Path(workflow.shelf.root).resolve()
        self.ready, models = _models(workflow.plans, project)
        self.flags = _flags(project, lines)
        # Changes in any active reference can affect a rival-speaker check.
        cast = digest([models, repr(chapter_review.cast_snapshot(workflow.engine, lines))])
        self.keys = []
        for i, (line, flags) in enumerate(zip(lines, self.flags, strict=True)):
            path = (line.get("res") or {}).get("path")
            link = previous(lines, i)
            before = chapter_review.stamp(root, link.path) if link and not link.changed else None
            self.keys.append(digest([cast, flags["revision"], chapter_review.stamp(root, path), line.get("words"),
                                     line.get("sheet"), repr(cue_for(lines, i)), repr(link), before]))

    def cached(self, index):
        if self.changed_only:
            with self.owner.workflow.shelf.lock:
                return self.owner.cache.get(self.keys[index])

    def observe(self, event):
        i = event["index"]
        if event.get("review"):
            self.pending[self.keys[i]] = event["review"]
        return dict(self.flags[i], reused=bool(event.get("reused")))

    def publish(self, bid, n):
        shelf = self.owner.workflow.shelf
        with shelf.lock, shelf.chapters.store.lock:
            current = shelf.chapters.find(bid, n)
            if not current or _flags(current, self.lines) != self.flags:
                return False
            cache = self.owner.cache
            cache.update(self.pending)
            while len(cache) > 2048:
                cache.popitem(last=False)
            return True


def _flags(project, lines):
    return [chapter_review.flags(project, clip, line)
            for line, clip in zip(lines, book_project.narration_clips(project), strict=True)]


def _manual(report, targets):
    codes = {issue["code"] for issue in report["issues"]}
    if codes & {"role_voice", "cast", "ambiguous_cast", "voice"}:
        return "manual_voice"
    if codes & {"words", "repeated_line", "reference_audio", "homophone", "readings_differ", "contraction"}:
        return "manual_words"
    if codes & {"delivery", "script_whisper", "voiced_whisper"}:
        return "manual_delivery"
    if codes & {"saturation", "level_jump", "clipping"}:
        return "manual_level"
    pace = report.get("review", {}).get("evidence", {}).get("pace") or {}
    if codes & {"rushed", "pace", "pause", "slow"} or targets.get(pace.get("unit"), 0) > pace.get("rate", 0):
        return "manual_pace"
    if report.get("missing"):
        return "unavailable"
    return "unsupported" if codes else "no_issue"


@dataclass(frozen=True)
class Selection:
    version: str
    ticket: take_repair.Ticket


class ReviewActions:
    """Own the chapter view's review cache, single-use batch previews and undo handles."""

    def __init__(self, workflow, repairs):
        self.workflow = workflow
        self.repairs = repairs
        self.cache = OrderedDict()
        self.previews = {}
        self.history = {}

    def scan(self, chapter, project, changed_only):
        return Scan(self, chapter, project, changed_only)

    def decide(self, bid, n, item):
        """Save a local editorial decision on this exact take without logging a vote or assessment."""
        shelf = self.workflow.shelf
        store = shelf.chapters.store
        with shelf.lock, store.lock:
            book = shelf.get(bid)
            if (self.workflow.runner.uses(bid, n, include_queue=True) or book.get("locked")
                    or shelf.chapter(book, n).get("locked")):
                raise TakeChanged
            project = shelf.chapters.find(bid, n)
            clips = book_project.narration_clips(project)
            if not 0 <= item.index < len(clips):
                raise TakeChanged
            clip = clips[item.index]
            line = clip.payload["line"]
            if item.revision != chapter_review.revision(project, clip, line) or clip.status != "ok" or not clip.take:
                raise TakeChanged
            if sha256_file(store.recording_path(clip.take)) != clip.take:
                raise TakeChanged
            root = Path(shelf.root).resolve()
            file = root / item.path
            if not file.resolve().is_relative_to(root) or file.is_symlink() or sha256_file(file) != clip.take:
                raise TakeChanged
            decisions = dict(project.extra.get(chapter_review.DECISIONS) or {})
            if item.choice == "reopen":
                if decisions.get(clip.id, {}).get("revision") != item.revision:
                    raise TakeChanged
                decisions.pop(clip.id)
            else:
                if chapter_review.disposition(project, clip, line) in {"approved", "locked"}:
                    raise TakeChanged
                decisions[clip.id] = dict(revision=item.revision, choice=item.choice)
            if decisions:
                project.extra[chapter_review.DECISIONS] = decisions
            else:
                project.extra.pop(chapter_review.DECISIONS, None)
            store.save(project)
            return chapter_review.flags(project, clip, line)

    def _remember(self, table, value, limit):
        while len(table) >= limit:
            table.pop(next(iter(table)))
        token = secrets.token_urlsafe(24)
        table[token] = value
        return token

    def run(self, bid, n, request):
        req = Scope.of(dict(book=bid, chapter=n), "review")
        bound = Bound(SimpleNamespace(workflow=self.workflow, url_of=self.repairs.url_of), req)
        if request.action == "preview":
            targets = request.narration_targets.model_dump(exclude_none=True) if request.narration_targets else {}
            return self._preview(bound, request.items, targets)
        if request.action == "apply":
            return self._apply(bound, request.tickets)
        with bound.shelf.lock:
            address, version, changes = self.history.get(request.undo, (None, None, None))
            if address != (bid, n) or version != bound.version:
                raise TakeChanged
            apply_changes(bound, changes, version, undo=True)
            del self.history[request.undo]
            return dict(indices=[c.i for c in changes])

    def _preview(self, bound, items, targets):
        ch, = bound.chapters
        # A bad or stale row must fail before another row starts a worker.
        if len({item.index for item in items}) != len(items):
            raise TakeChanged
        for item in items:
            i = item.index
            if i >= len(ch.lines):
                raise TakeChanged
            line = ch.lines[i]
            if (item.key != line.get("key") or item.path != (line["res"] or {}).get("path")
                    or item.revision != chapter_review.revision(ch.project, ch.clips[i], line)):
                raise TakeChanged
        scan = self.scan(ch.lines, ch.project, True)
        rows, pending = [], {}
        for item in items:
            row = item.model_dump()
            try:
                row.update(self._candidate(bound, ch, item.index, scan, targets, pending))
            except (TakeChanged, protocol.Cancelled, Cancelled):
                raise
            except (OSError, RuntimeError, ValueError, protocol.WorkerError):
                row.update(state="unavailable", reason="unavailable")
            rows.append(row)
        with bound.shelf.lock, bound.store.lock:
            bound.read(bound.version)
            for row in rows:
                if row["state"] == "ready":
                    row["ticket"] = self._remember(self.previews, pending[row["index"]], 48)
        return dict(items=rows)

    def _candidate(self, bound, ch, i, scan, targets, pending):
        line = ch.lines[i]
        protected = chapter_review.disposition(ch.project, ch.clips[i], line)
        if protected:
            return dict(state="protected", reason=protected)
        if not line.get("res"):
            return dict(state="unavailable", reason="missing")
        if sum(x.get("key") == line.get("key") for x in ch.lines) != 1:
            return dict(state="protected", reason="shared")
        address = (bound.bid, ch.n, i)
        original = bound.take(ch, i)
        cast = take_repair.context(bound.engine, ch.lines, i)
        report = scan.cached(i)
        if report is None:
            report = listening.inspect_line(self.workflow.plans, bound.engine, line, ch.project, chapter=ch.lines,
                                            include_emotion=False, session=listening.ListeningPass(self.workflow.plans, ch.project))
        offer = self.repairs.offer(address, original, report, cast, targets, requested=True)
        if not offer:
            why = _manual(report, targets)
            return dict(state="unavailable" if why == "unavailable" else "manual", reason=why)
        result = self.repairs.redeem(address, offer["ticket"], preview=True)
        candidate = dict(url=result["url"], review=result["review"], action=offer["action"])
        if not result.get("ticket"):
            return dict(candidate, state="failed", reason="failed_checks")
        with bound.shelf.lock:
            # A batch preview can only be selected by this endpoint. Do not
            # share selection authority with the one-line listen route.
            ticket = self.repairs.pending.pop(result["ticket"], None)
            if not ticket or ticket.address != address or not ticket.replacement:
                raise TakeChanged
            pending[i] = Selection(bound.version, ticket)
        return dict(candidate, state="ready")

    def _apply(self, bound, tokens):
        ch, = bound.chapters
        with bound.shelf.lock, bound.store.lock:
            bound.read(bound.version)
            selected = [self.previews.get(token) for token in tokens]
            if any(not x or x.version != bound.version or x.ticket.address[:2] != (bound.bid, ch.n) for x in selected):
                raise TakeChanged
            tickets = [x.ticket for x in selected]
            if len({t.address[2] for t in tickets}) != len(tokens):
                raise TakeChanged
            projected = list(ch.lines)
            changes = []
            for ticket in tickets:
                self.repairs._current(ticket)
                i, new = ticket.address[2], ticket.replacement
                new.verify(bound.root)
                if any(row.get("key") == new.line["key"] for j, row in enumerate(projected) if j != i):
                    raise TakeChanged
                projected[i] = dict(new.line, res=new.audio)
                changes.append(Change(ch.n, i, ch.lines[i], projected[i], ticket.original, new))

        # Two adjacent repairs may alter each other's comparison context.
        # Re-listen only where the combined selection changed that context.
        for ticket in tickets:
            i = ticket.address[2]
            alone = list(ch.lines)
            alone[i] = projected[i]
            if take_repair.context(bound.engine, projected, i) != take_repair.context(bound.engine, alone, i):
                report = listening.inspect_line(
                    self.workflow.plans, bound.engine, projected[i], ch.project, chapter=projected,
                    include_emotion="emotion/1" in ticket.report["models"] or listening.mood_target(projected[i]) is not None,
                )
                if not take_repair.cleared(ticket.report, report):
                    raise TakeChanged
        with bound.shelf.lock, bound.store.lock:
            if any(self.previews.get(token) is not selection for token, selection in zip(tokens, selected, strict=True)):
                raise TakeChanged
            for ticket in tickets:
                self.repairs._current(ticket)
            version = apply_changes(bound, changes, bound.version)
            for token in tokens:
                del self.previews[token]
            undo = self._remember(self.history, ((bound.bid, ch.n), version, changes), 16)
        return dict(undo=undo, indices=[c.i for c in changes])
