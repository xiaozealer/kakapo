"""Evidence of what changed: the saved records of a workspace, by kind and id, read from disk.

Studio never trusts a description of a change, its own card's or a tool's. It compares what is
saved before and after. A record is a path of (kind, id) pairs:

    ("project", pid)                                  a timeline project's own settings
    ("project", pid, "track", tid) / (..., "clip", cid)
    ("book", bid)                                     a book's own settings and cast
    ("book", bid, "chapter", n)                       the chapter: its entry, text and saved state
    ("book", bid, "chapter", n, "track"|"clip", id)   the chapter's own timeline
    ("book", bid, "chapter", n, "line", line_id)      a line, by its lasting id

A chapter's project is filed under its chapter, so a book holds everything that belongs to it.
Records are compared by content with bookkeeping left out: save times, the chapter mirror's file
stamp, and caches derived from other records (what recognition heard of a take, audio kept for
lines no longer asked for). A hidden track, such as a chapter's narration, is not a record of its
own: its clips are the chapter's lines. A line's place on the narration clock is derived from the
chapter's order and pace, so moving a line without changing it is not tracked.

Everything else Studio keeps (exports, the voice library, settings, model files) is not a record
here. An approval for such an effect is governed by its card and the operation's own checks; the
evidence still proves that the action left every project and book record it did not name alone.

Reading is cached by file identity, so a snapshot reads only files written since the last one.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from kakapo.book_project import CHAPTER, HEARD, KEPT, KIND, LINE_ID, LINK, MIRROR, NARRATION, VOICE_PAN
from kakapo.project.store import HIDDEN

# Bookkeeping, at any depth: when a record was saved, and the stamp of a mirror file.
VOLATILE = frozenset({"updated", "created", "schema", MIRROR})
# Caches a chapter derives from its lines' audio. Never content a card names.
DERIVED = frozenset({HEARD, KEPT})
_LINE = "line"


def _clean(value):
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def digest(value):
    text = value if isinstance(value, str) else json.dumps(_clean(value), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


def unit(path):
    """The smallest saved unit a record belongs to: a project, a book's own record, or a chapter."""
    if len(path) >= 4 and path[0] == "book" and path[2] == "chapter":
        return tuple(path[:4])
    return tuple(path[:2])


def key(path):
    """A record path as text, for the event log."""
    return "/".join(f"{path[i]}:{path[i + 1]}" for i in range(0, len(path) - 1, 2))


def parse_key(text):
    parts = [part.split(":", 1) for part in str(text).split("/") if ":" in part]
    return tuple(x for pair in parts for x in pair)


@dataclass
class _Parsed:
    """One file's contribution: record parts, labels and line numbers."""
    parts: dict = field(default_factory=dict)  # path -> {part name: digest}
    labels: dict = field(default_factory=dict)
    numbers: dict = field(default_factory=dict)
    project: tuple | None = None  # (pid, the unit it is filed under) for a project file


def _put(out, path, part, value, label=None):
    out.parts.setdefault(path, {})[part] = digest(value)
    if label:
        out.labels.setdefault(path, str(label))


def _project(data, folder):
    out = _Parsed()
    pid = str(data.get("id") or folder)
    link = data.get(LINK)
    if data.get("kind") == KIND and isinstance(link, dict) and link.get("book") and link.get("chapter") is not None:
        base = ("book", str(link["book"]), "chapter", str(link["chapter"]))
    else:
        base = ("project", pid)
    out.project = (pid, base)
    own = {k: v for k, v in data.items() if k not in ("tracks", "clips") and k not in DERIVED}
    # A chapter keeps each line's stereo position by clip: it belongs to that line.
    positions = own.pop(VOICE_PAN, None) if base[0] == "book" else None
    positions = positions if isinstance(positions, dict) else {}
    hidden_tracks = []
    clips = data.get("clips") if isinstance(data.get("clips"), dict) else {}
    placed = set()
    visible = 0
    for track in data.get("tracks") or ():
        if not isinstance(track, dict) or not track.get("id"):
            continue
        tid = str(track["id"])
        members = [str(c) for c in track.get("clips") or ()]
        placed.update(members)
        if track.get(HIDDEN) or track.get(NARRATION):
            # Not a record of its own. Its clips are lines when they carry one.
            hidden_tracks.append({k: v for k, v in track.items() if k != "clips"})
            for number, cid in enumerate(members, 1):
                clip = clips.get(cid)
                if not isinstance(clip, dict):
                    continue
                line = (clip.get("payload") or {}).get("line") or {}
                lid = line.get(LINE_ID) if isinstance(line.get(LINE_ID), str) and line.get(LINE_ID) else None
                path = (*base, _LINE, lid) if lid else (*base, "clip", cid)
                # Its place on the narration clock is derived from the chapter's order and pace, not line content.
                content = {k: v for k, v in clip.items() if k != "placement"}
                if cid in positions:
                    content["_position"] = positions[cid]
                _put(out, path, "clip", content, line.get("label") or line.get("voice") or clip.get("name"))
                if lid:
                    out.numbers[path] = number
            continue
        visible += 1
        _put(out, (*base, "track", tid), "track", dict(track, _position=visible), track.get("name") or tid)
        for cid in members:
            clip = clips.get(cid)
            if isinstance(clip, dict):
                _put(out, (*base, "clip", cid), "clip", clip, clip.get("name") or cid)
    for cid, clip in clips.items():
        if str(cid) not in placed and isinstance(clip, dict):
            _put(out, (*base, "clip", str(cid)), "clip", clip, clip.get("name") or cid)
    if hidden_tracks:
        own["_hidden_tracks"] = hidden_tracks
    if base[0] == "book" and isinstance(own.get(CHAPTER), dict):
        own[CHAPTER] = {k: v for k, v in own[CHAPTER].items() if k not in VOLATILE}
    _put(out, base, "project", own, data.get("name") or pid)
    return out


def _book(data, folder):
    out = _Parsed()
    bid = str(data.get("id") or folder)
    base = ("book", bid)
    _put(out, base, "book", {k: v for k, v in data.items() if k != "chapters"}, data.get("title") or bid)
    for entry in data.get("chapters") or ():
        if isinstance(entry, dict) and entry.get("n") is not None:
            n = str(entry["n"])
            _put(out, (*base, "chapter", n), "entry", entry, entry.get("title") or n)
    return out


def _text(text, book, n):
    out = _Parsed()
    _put(out, ("book", book, "chapter", n), "text", text)
    return out


_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def _read(path, parse):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    ident = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    with _CACHE_LOCK:
        cached = _CACHE.get(path)
        if cached and cached[0] == ident:
            return cached[1]
    try:
        raw = Path(path).read_bytes()
        parsed = parse(raw)
    except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError):
        # Unreadable now: its content is unknown, which differs from every readable state.
        parsed = _Parsed(parts={("file", digest(str(path))): {"unreadable": digest(str(ident))}})
    with _CACHE_LOCK:
        _CACHE[path] = (ident, parsed)
    return parsed


def _prune(seen):
    """Keep the cache to the files one scan saw: its size follows the library, and an unchanged file is never
    parsed twice however large the library grows. A fixed cap that clears would make every scan of a larger
    library cold."""
    with _CACHE_LOCK:
        for path in [p for p in _CACHE if p not in seen]:
            del _CACHE[path]


def files(workspace):
    """Every file that holds records, with a parser for each. Books first: a chapter's label is its title."""
    studio = Path(workspace) / "studio"
    books = studio / "books"
    if books.is_dir():
        for folder in sorted(books.iterdir()):
            if not folder.is_dir() or folder.name.endswith(".part"):
                continue
            f = folder / "book.json"
            if f.is_file():
                yield str(f), lambda raw, name=folder.name: _book(json.loads(raw), name)
            text = folder / "text"
            if text.is_dir():
                for page in sorted(text.glob("*.txt")):
                    yield str(page), lambda raw, b=folder.name, n=page.stem: _text(raw.decode("utf-8"), b, n)
    projects = studio / "projects"
    if projects.is_dir():
        for folder in sorted(projects.iterdir()):
            f = folder / "project.json"
            if f.is_file():
                yield str(f), lambda raw, name=folder.name: _project(json.loads(raw), name)


@dataclass
class Snapshot:
    """The saved records of a workspace at one moment."""
    digests: dict  # path -> digest
    labels: dict
    numbers: dict
    sources: dict  # path -> files that hold it
    projects: dict  # project id -> the unit it is filed under

    def units(self, within=()):
        """Digest of every saved unit under a root path."""
        grouped = {}
        for path, value in self.digests.items():
            if tuple(path[:len(within)]) == tuple(within):
                grouped.setdefault(unit(path), []).append(f"{key(path)}={value}")
        return {key(u): digest("\n".join(sorted(rows))) for u, rows in grouped.items()}

    def get(self, path):
        return self.digests.get(tuple(path))

    def unit_set(self):
        """Every saved unit that exists in this snapshot."""
        if not hasattr(self, "_units"):
            self._units = frozenset(unit(path) for path in self.digests)
        return self._units


def snapshot(workspace):
    parts, labels, numbers, sources, projects = {}, {}, {}, {}, {}
    seen = set()
    for path, parse in files(workspace):
        seen.add(path)
        parsed = _read(path, parse)
        if parsed is None:
            continue
        for record, named in parsed.parts.items():
            slot = parts.setdefault(record, {})
            slot.update(named)
            sources.setdefault(record, set()).add(path)
        labels.update({k: v for k, v in parsed.labels.items() if k not in labels})
        numbers.update(parsed.numbers)
        if parsed.project:
            projects[parsed.project[0]] = parsed.project[1]
    _prune(seen)
    digests = {record: digest(json.dumps(sorted(named.items()))) for record, named in parts.items()}
    return Snapshot(digests, labels, numbers, sources, projects)


@dataclass(frozen=True)
class Change:
    path: tuple
    change: str  # added, removed or updated
    files: frozenset


def diff(before, after):
    out = []
    for path in dict.fromkeys((*before.digests, *after.digests)):
        old, new = before.digests.get(path), after.digests.get(path)
        if old == new:
            continue
        change = "added" if old is None else "removed" if new is None else "updated"
        out.append(Change(path, change, frozenset({*before.sources.get(path, ()), *after.sources.get(path, ())})))
    return out


def subject(path, change="updated", *, before=None, after=None):
    """A record as a public approval subject: kind, id, label and chapter. Never a file path."""
    path = tuple(path)
    label = None
    number = None
    for snap in (after, before):
        if snap is not None:
            label = label or snap.labels.get(path)
            number = number or snap.numbers.get(path)
    kind, ident = path[-2], path[-1]
    item = dict(kind=kind, id=str(ident), label=label or str(ident), change=change)
    if kind in ("track", "clip", _LINE) and len(path) >= 4 and path[0] == "book":
        item["chapter"] = int(path[3]) if str(path[3]).isdigit() else path[3]
    if kind == _LINE:
        item.update(id=str(number) if number else str(ident), line_id=str(ident))
    if kind == "file":
        item.update(kind="record", id="unreadable", label="An unreadable saved file")
    return item
