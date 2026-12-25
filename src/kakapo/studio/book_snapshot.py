"""Read-only book guards and rollback for approved edits spanning several saved files."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from shutil import copy2, rmtree
from tempfile import mkdtemp

from fastapi import HTTPException

from kakapo import book_project, books, portable
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED

from . import chapter_review, scene_copy
from .timeline_plan import revision

CHANGED = "The book changed. Reopen it and review the selection."
PROTECTED = "This includes protected material. Check the chapter, tracks and approved takes in Script."


@contextmanager
def _rollback(paths):
    """Keep independent copies next to the originals until every write succeeds.

    Call under the shelf and project locks. A source can be truncated, and a
    state mirror is identified by its size and mtime. Recover the exact files
    on failure instead of retrying an edit that might assign new IDs.
    """
    backups, original = {}, {}
    try:
        for path in paths:
            if path.is_symlink() or path.parent.is_symlink():
                raise ProjectError(CHANGED)
            try:
                links = path.stat().st_nlink
            except FileNotFoundError:
                original[path] = None
                continue
            if links != 1:  # A write in place could also truncate another chapter or recovery copy.
                raise ProjectError(CHANGED)
            if path.parent not in backups:
                backups[path.parent] = mkdtemp(dir=path.parent, prefix=".edit-")
            original[path] = Path(copy2(path, backups[path.parent]))
        try:
            yield
        except Exception:
            failed = False
            for path, saved in original.items():
                try:
                    if saved is None:
                        path.unlink(missing_ok=True)
                    else:
                        portable.replace(saved, path)
                except OSError:
                    # Keep the recovery copy if the filesystem itself is failing.
                    backups.pop(path.parent, None)
                    failed = True
            if failed:
                raise ProjectError("Could not restore every file. Check the book before editing again.") from None
            raise
    finally:
        for folder in backups.values():
            rmtree(folder, ignore_errors=True)


def edit_sources(shelf, bid, numbers):
    paths = [Path(shelf.path(bid, "text", f"{n}.txt")) for n in numbers]
    return _rollback([*paths, Path(shelf.path(bid, "book.json"))])


def edit_scripts(shelf, bid, chapters):
    """Snapshot only the selected chapters' metadata. Audio stays in the artifact store."""
    paths = []
    for chapter in chapters:
        if not local_files(shelf, bid, chapter.n):
            raise ProjectError(CHANGED)
        path = shelf.chapters.store._file(chapter.project.id)
        mirror = Path(shelf.path(bid, "state", f"{chapter.n}.json"))
        paths.extend((path, path.with_suffix(".json.bak"), mirror))
    return _rollback(paths)


def _protected(item):
    return item.get("locked") or item.get("approved")


def local_files(shelf, bid, n):
    root = Path(shelf.path(bid))
    return not any(p.is_symlink() for p in (
        root, root / "book.json", root / "text", root / "state",
        root / "text" / f"{n}.txt", root / "state" / f"{n}.json",
    ))


def editable(workflow, bid, n):
    """Call under shelf then project lock. Never migrate a legacy chapter to inspect it."""
    shelf = workflow.shelf
    book = shelf.get(bid)
    chapter = shelf.chapter(book, n)
    if book["id"] != bid or workflow.runner.uses(bid, include_queue=True):
        raise ProjectError(CHANGED)
    if _protected(book) or _protected(chapter):
        raise ProjectError(PROTECTED)
    if not local_files(shelf, bid, n):
        raise ProjectError(CHANGED)
    _, project, clips = scene_copy._saved(shelf, bid, n)
    if project:
        track = book_project.narration_track(project)
        expected = book_project.OWN_LOCKED if bid == books.OWN else book_project.NARRATION_LOCKED
        if (track.extra.get(LOCKED) != expected or track.extra.get("approved") or _protected(project.extra)
                or any(_protected(t.extra) for t in project.tracks if t != track)
                or any(_protected(c.extra) for c in project.clips.values())
                or any(chapter_review.disposition(project, c, c.payload["line"]) for c in clips)):
            raise ProjectError(PROTECTED)
        _, loose = shelf.chapters.read(project)
        if loose:
            raise ProjectError(CHANGED)
    return book, chapter, project


def deletion(workflow, bid, chapter=None):
    """Bind the native confirmation to the same book, chapter projects and side files."""
    shelf = workflow.shelf
    book = shelf.get(bid)
    if (bid == books.OWN) != (chapter is not None):
        raise ProjectError(CHANGED)
    ns = [chapter] if chapter else [c["n"] for c in book["chapters"]]
    if not ns or len(set(ns)) != len(ns) or not all(type(n) is int and n > 0 for n in ns):
        raise ProjectError(CHANGED)
    projects = {}
    for n in ns:
        _, _, p = editable(workflow, bid, n)
        if p:
            projects[p.id] = revision(p.to_dict())
    if set(projects) != {p.id for p in shelf.chapters.store.list() if book_project.linked(p, bid, chapter)}:
        raise ProjectError(CHANGED)
    root = Path(shelf.path(bid))
    if chapter:
        files = [root / "text" / f"{chapter}.txt", root / "state" / f"{chapter}.json",
                 root / "comparisons" / f"{chapter}.json"]
    else:
        files = root.rglob("*")
    stamps = []
    for path in files:
        if path.is_symlink() or path.parent.is_symlink():
            raise ProjectError(CHANGED)
        if path.is_file():
            stat = path.stat()
            stamps.append((str(path.relative_to(root)), stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return revision([book, ns, projects, sorted(stamps)])


def verify_deletion(workflow, expected, bid, chapter=None):
    if expected is None:  # ordinary editor confirmation
        return
    try:
        if expected == deletion(workflow, bid, chapter):
            return
    except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException):
        pass
    raise HTTPException(409, CHANGED)
