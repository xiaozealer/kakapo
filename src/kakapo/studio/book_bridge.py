"""A chapter opened as a project on the timeline: a one-way copy, so music and sound effects can be laid under the
narration and the whole exported in stereo.

chapter_to_project(workspace, book_id, chapter, store, artifacts) copies a book's chapter; own_to_project(...) copies
"Your own chapter" (or the sample chapter), whose lines the page keeps in the browser and sends. Either makes a project
of kind `audiobook` at the chapter's sample rate (its first line's, as the chapter export joins at), with one `dialogue`
track of layout `flow`: one `speech` clip per line that has audio, in order. A clip's take is the line's audio put into
the artifact store as a copy (origin `legacy`); its gain is the level gain the chapter export gives the line
(joining.level_gains) and the gap before it is the pause the export puts there (joining.line_gaps, in whole samples as
joining.write_concat_list writes it), so the track's mixdown is the export's joining. Lines without audio are skipped
and counted. The book's own files are only read; opening the same chapter again makes another project."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf

from kakapo.book_project import DIRECTION, NEUTRAL  # noqa: F401  (as the bridge has always named them)
from kakapo.book_project import direction as _direction
from kakapo.book_project import lang_of as _lang
from kakapo.book_project import record_of as _record
from kakapo.books import Shelf
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.store import NarrationClip, ProjectStore
from kakapo.tts import joining

PACE = {"gap_same": 0.45, "gap_change": 0.70}  # the speech engine's pauses (tts/engine.py) when none are given


class BridgeError(ValueError):
    """A chapter that cannot be opened as a project; the message is one plain sentence, status the HTTP status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Opened:
    project: str
    clips: int
    skipped: int

    def to_dict(self) -> dict:
        return {"project": self.project, "clips": self.clips, "skipped": self.skipped}


# ---------------- what a line holds
def _audio(line):
    res = line.get("res")
    return res if isinstance(res, dict) and res.get("path") else None


def _request(line) -> dict:
    req = line.get("req")
    return dict(req) if isinstance(req, dict) else {}


def _asked(line) -> float:
    """The dB asked of a line's loudness, as the export reads it: the request's volume and gain (a book's chapter), or the
    page's own volume and gain (Your own chapter)."""
    req = _request(line)
    if req:
        return float(req.get("volume") or 0.0) + float(req.get("gain_db") or 0.0)
    return float(line.get("volume") or 0.0) + float(line.get("gain") or 0.0)


# ---------------- the copy
def lines_to_project(workspace, lines, store: ProjectStore, artifacts: ArtifactStore, name: str, source: dict,
                     pace: dict | None = None, lang: str | None = None, track: str | None = None) -> Opened:
    """A project made from a chapter's lines (each with text, voice, label, its direction and `res.path` relative to the
    workspace when it has audio). source: what every clip's payload.source starts with ({"book", "chapter"} or
    {"own": "own"}); each clip adds its line's number (from 1) and key. track: the track's name (default: name)."""
    ws = Path(workspace).resolve()
    pace = pace or PACE
    said, skipped = [], 0
    for i, line in enumerate(lines, 1):
        res = _audio(line)
        path = (ws / res["path"]).resolve() if res else None
        if path is None or not path.is_relative_to(ws) or not path.is_file():
            skipped += 1
            continue
        said.append((i, line, res, path))
    if not said:
        raise BridgeError("This chapter has no lines with audio yet; generate some lines first.", 409)
    files = [str(p) for _, _, _, p in said]
    voices = [line.get("voice") or "" for _, line, _, _ in said]
    try:
        sr = int(sf.info(files[0]).samplerate)
    except RuntimeError:
        raise BridgeError("The audio of the chapter's first line cannot be read.", 409) from None
    gaps = joining.line_gaps(voices, pace)  # the export's pauses, in the whole samples write_concat_list writes
    gaps = [int(sr * g) / sr for g in gaps]
    gains = joining.level_gains(files, [_asked(line) for _, line, _, _ in said])

    clips = []
    for j, (i, line, res, path) in enumerate(said):
        plugin, args = _record(line, res)
        text = line.get("text") or _request(line).get("text") or ""
        key = artifacts.put(path, name=f"{i:04d} {os.path.basename(path)}", origin="legacy", plugin=plugin, args=args,
                            secs=res.get("secs"))
        payload = {"text": text, "lang": _lang(text, line.get("lang") or lang),
                   "speaker": line.get("label") or line.get("voice") or "", "voice": {"name": line.get("voice") or "", "refs": []},
                   "direction": _direction(line), "source": {**source, "line": i, "key": line.get("key")}}
        clips.append(NarrationClip(name=f"{i}. {text[:40]}", take=key, payload=payload,
                                   gap_s=gaps[j - 1] if j else 0.0, gain_db=gains[j]))
    p = store.create_narration(name, track or name, sr, clips)
    return Opened(p.id, len(said), skipped)


def chapter_to_project(workspace, book_id, chapter, store: ProjectStore, artifacts: ArtifactStore, name=None,
                       pace: dict | None = None) -> str:
    """A book's chapter copied into a new project; returns its id (chapter_project gives the counts too)."""
    return chapter_project(workspace, book_id, chapter, store, artifacts, name, pace).project


def chapter_project(workspace, book_id, chapter, store: ProjectStore, artifacts: ArtifactStore, name=None,
                    pace: dict | None = None) -> Opened:
    shelf = _shelf(workspace)
    try:
        book = shelf.shown(shelf.get(book_id))
        c = shelf.chapter(book, int(chapter))
    except (KeyError, ValueError):
        raise BridgeError("There is no such book or chapter.", 404) from None
    lines, _ = shelf.view(book_id, c["n"])
    name = name or f"{book['title']} · {c['title']}"[:200]
    return lines_to_project(workspace, lines, store, artifacts, name, {"book": book_id, "chapter": c["n"]}, pace,
                            book.get("lang") or None, track=c["title"])


def own_to_project(workspace, lines, store: ProjectStore, artifacts: ArtifactStore, name=None, pace: dict | None = None,
                   mode: str = "own") -> Opened:
    """"Your own chapter" (mode "own") or the sample chapter ("sample") copied into a new project: the page keeps those
    lines in the browser and sends them as it does to Export."""
    if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
        raise BridgeError("Send the chapter's lines as a list.")
    if not lines:
        raise BridgeError("This chapter has no lines yet.", 409)
    first = next((x.get("text") for x in lines if x.get("text")), "") or ""
    name = name or (("Sample chapter" if mode == "sample" else "Your own chapter") + (f" · {first.strip()[:24]}" if first.strip() else ""))
    return lines_to_project(workspace, lines, store, artifacts, name, {"own": mode}, pace)


def _shelf(workspace) -> Shelf:
    if not os.path.isdir(os.path.join(workspace, "studio/books")):
        raise BridgeError("There is no such book or chapter.", 404)  # (Shelf would make the folder)
    return Shelf(workspace)
