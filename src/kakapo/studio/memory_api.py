"""Edit local character notes before or after rendering a chapter.

Save and undo both recheck the chapter, cast and book revision. An undo keeps
only one changed slot in memory, never a second copy of a book on disk.
"""

import hashlib
import json
import secrets
from dataclasses import dataclass, replace

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from kakapo import book_memory
from kakapo.studio import take_comparisons


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(min_length=64, max_length=64)


class Correction(Revision):
    speaker: str = Field(min_length=1, max_length=256)
    kind: str = Field(min_length=1, max_length=24)
    subject: str = Field(default="", max_length=64)
    note: str = Field(max_length=160)
    stop: bool = False


class Restore(Revision):
    undo: str = Field(min_length=1, max_length=64)


@dataclass(frozen=True)
class Undo:
    revision: str
    speaker: str
    kind: str
    subject: str
    ticket: str
    edit: book_memory.Edit
    chapter: int


def _revision(book, n, lines):
    # Undo restores an indexed slot. A change anywhere in the array can move it.
    state = [book["id"], book.get("added"), n, [c["n"] for c in book["chapters"]], book.get("characters", {}), book.get("direction_notes", []),
             [(line.get("label"), line.get("voice"), line.get("text")) for line in lines]]
    return hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def require_idle(workflow, bid, n):
    if workflow.runner.uses(bid, n, include_queue=True):
        raise HTTPException(409, "Wait for the book job to finish before changing notes.")


class History:
    """A single local history for both the notes dialog and Studio actions."""

    def __init__(self, workflow, get_book):
        self.workflow = workflow
        self.get_book = get_book
        self.recent: dict[str, Undo] = {}

    def chapter(self, bid, n):
        book = self.get_book(bid)
        if not any(c["n"] == n for c in book["chapters"]):
            raise HTTPException(404, "Unknown chapter.")
        return book, self.workflow.shelf.state(bid, n)["lines"]

    def available(self, bid, n):
        with self.workflow.shelf.lock:
            item = self.recent.get(bid)
            return item if item and item.chapter == n else None

    def inspect(self, bid, n):
        with self.workflow.shelf.lock:
            item = self.available(bid, n)
            if item:
                book, lines = self.chapter(bid, n)
                require_idle(self.workflow, bid, n)
                if _revision(book, n, lines) == item.revision:
                    return item
            raise HTTPException(409, "This edit can no longer be undone.")

    def restore(self, bid, n, change):
        shelf = self.workflow.shelf
        with shelf.lock:
            previous = self.inspect(bid, n)
            if previous.revision != change.revision or previous.ticket != change.undo:
                raise HTTPException(409, "This edit can no longer be undone.")
            book, lines = self.chapter(bid, n)
            edit = previous.edit
            after = book["direction_notes"][edit.at:edit.at + edit.written]
            inverse = book_memory.Edit(edit.at, after, len(edit.previous))
            edit.undo(book)
            shelf.save(book)
            del self.recent[bid]
            revision = _revision(book, n, lines)

        def reapply():
            with shelf.lock:
                current, rows = self.chapter(bid, n)
                require_idle(self.workflow, bid, n)
                if bid in self.recent or _revision(current, n, rows) != revision:
                    raise HTTPException(409, "The chapter or notes changed. Reopen direction notes.")
                inverse.undo(current)
                shelf.save(current)
                self.record(bid, replace(previous, ticket=secrets.token_urlsafe(24)))

        return reapply

    def record(self, bid, item):
        self.recent.pop(bid, None)
        while len(self.recent) >= 32:
            self.recent.pop(next(iter(self.recent)))
        self.recent[bid] = item


def mount(app, workflow, get_book):
    shelf = workflow.shelf
    history = app.state.note_history = History(workflow, get_book)
    path = "/api/books/{bid}/chapters/{n}/memory"
    chapter = history.chapter

    @app.get(path)
    def read_memory(bid: str, n: int):
        with shelf.lock:
            book, lines = chapter(bid, n)
            roles = book_memory.cast(lines)
            revision = _revision(book, n, lines)
            order = [c["n"] for c in book["chapters"]]
            try:
                comparisons = take_comparisons.evidence(shelf, bid, set(order[:order.index(n) + 1]))
            except (OSError, ValueError):
                # A damaged optional history must never lock the author out of the script.
                comparisons = None
            result = dict(
                revision=revision, chapter=n, cast=roles,
                notes=book_memory.history(book, n, roles),
                context=(book_memory.context(None, book, n, lines) or {}).get("direction_notes", ""),
                comparisons=comparisons, training_allowed=False,
            )
            previous = history.available(bid, n)
            if previous and previous.revision == revision:
                result["undo"] = dict(speaker=previous.speaker, kind=previous.kind, subject=previous.subject, ticket=previous.ticket)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.put(path)
    def write_memory(bid: str, n: int, change: Correction | Restore):
        with shelf.lock:
            if isinstance(change, Restore):
                history.restore(bid, n, change)
            else:
                book, lines = chapter(bid, n)
                require_idle(workflow, bid, n)
                if _revision(book, n, lines) != change.revision:
                    raise HTTPException(409, "The chapter or notes changed. Reopen direction notes.")
                roles = book_memory.cast(lines)
                if change.speaker not in roles:
                    raise HTTPException(409, "The chapter or notes changed. Reopen direction notes.")
                voices = roles[change.speaker]
                try:
                    edit = book_memory.remember(book, n, change.speaker, change.kind, change.note, subject=change.subject, stop=change.stop,
                                                voice=voices[0] if len(voices) == 1 else "")
                except ValueError as ex:
                    raise HTTPException(400, str(ex)) from ex
                if edit:
                    shelf.save(book)
                    history.record(bid, Undo(_revision(book, n, lines), change.speaker, change.kind, change.subject,
                                             secrets.token_urlsafe(24), edit, n))
            return JSONResponse({"saved": True}, headers={"Cache-Control": "no-store"})

    def forget(bid):
        history.recent.pop(bid, None)

    return forget
