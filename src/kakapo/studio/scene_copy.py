"""Open a contiguous excerpt as a separate, editable dialogue project.

A picker reads the saved chapter directly. Shelf.state() can migrate a legacy
book or recover older takes, neither of which should happen just by looking.
Only the selected artifact keys travel into the new project, so withdrawal
and licence checks keep using the original recordings and dependencies.
"""

import hashlib
import json
import math
import secrets
from pathlib import Path

import soundfile as sf
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from kakapo import book_project, books
from kakapo.project.artifacts import now_iso, sha256_file
from kakapo.project.model import POLICIES, Clip, Project, Track, gap_samples
from kakapo.studio.chapter_strip import EXPORT_SR
from kakapo.tts import joining

CHANGED = "The chapter changed. Reopen the scene selection."
BUSY = "Wait for the chapter job to finish before creating a scene."
MISSING = "Finish generating the selected lines before creating a scene."
RANGE = "Choose consecutive lines of this chapter."
LENGTH = "Choose a scene between 2 and 90 seconds."


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: str = Field(pattern="^[a-f0-9]{64}$")
    first: str = Field(min_length=1, max_length=256)
    last: str = Field(min_length=1, max_length=256)
    spatial: bool = False


def _saved(shelf, bid, n):
    try:
        book = shelf.shown(shelf.get(bid))
        chapter = shelf.chapter(book, n)
    except KeyError:
        raise HTTPException(404, "Unknown chapter.") from None
    title = " · ".join(filter(None, (book.get("title"), chapter.get("title")))) or f"Chapter {n}"
    mirror = Path(shelf.path(bid, "state", f"{n}.json"))
    if not mirror.exists():
        return title, None, []
    stat = mirror.stat()
    pid = json.loads(mirror.read_text(encoding="utf-8"))["project"]
    project = shelf.chapters.store.load(pid)
    track = book_project.narration_track(project)
    clips = book_project.narration_clips(project)
    if (project.id != pid or project.kind != book_project.KIND or not book_project.linked(project, bid, n)
            or project.policy not in POLICIES or project.extra.get(book_project.MIRROR) != [stat.st_size, stat.st_mtime_ns]
            or project.extra.get("received") or not track or track.kind != "dialogue" or track.layout != "flow"
            or not -60 <= track.gain_db <= 24 or len(clips) != len(track.clips) or any(c.track != track.id for c in clips)):
        raise HTTPException(409, CHANGED)
    return title, project, clips


def _record(store, clip, line):
    """No fallback to an older take if the chosen one is unavailable."""
    key, take = line.get("key"), clip.take
    if (clip.kind != "speech" or clip.status != "ok" or not take or not 0 <= clip.chosen < len(clip.takes)
            or not -60 <= clip.gain_db <= 24
            or not key or (clip.extra.get(book_project.MADE) or {}).get(take, {}).get("key") != key
            or clip.trim.get("start_s") or clip.trim.get("end_s") is not None or clip.trim.get("fade_out_s")):
        return None
    req = line.get("req") or {}
    if (books.line_key(req) != key or req.get("text") != line.get("text") or req.get("voice") != line.get("voice")):
        return None
    try:
        path = store.recording_path(take)
        record = store.artifacts.record(take)
        args = record.get("args") or {}
        # A resaved line can still point at an old cached WAV. The immutable
        # recording may remember different words even when the cast matches.
        original = args.get("request") or {}
        if (record.get("key") != take or record.get("received") or record.get("origin") not in ("legacy", "made")
                or record.get("bytes") != path.stat().st_size or record.get("channels") not in (1, 2)
                or not 8000 <= record["sample_rate"] <= 192000 or not math.isfinite(record["dur"]) or record["dur"] <= 0
                or not isinstance(record.get("inputs", []), list)
                or not all(store.artifacts.valid_key(k) for k in record.get("inputs", []))
                or not isinstance(original, dict)
                or any(k in original and original[k] != req[k] for k in ("voice", "text"))
                or args.get("voice") and args["voice"] != req["voice"]):
            return None
        return record
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        return None


def _idle(workflow, bid, n):
    if workflow.runner.uses(bid, n, include_queue=True) or workflow.engine.lock.locked():
        raise HTTPException(409, BUSY)


def _snapshot(workflow, bid, n):
    _idle(workflow, bid, n)
    shelf = workflow.shelf
    title, project, clips = _saved(shelf, bid, n)
    lines = [c.payload["line"] for c in clips]
    # A brand-new chapter has no layout until the strip is opened. Use the
    # exporter's current pauses in that case, without running chapter levelling.
    gaps = [0., *joining.line_gaps([line.get("voice", "") for line in lines], workflow.engine.pace)]
    if any(c.placement.get("gap_s") for c in clips):
        gaps = [c.placement.get("gap_s", 0.) for c in clips]
    rows, records = [], []
    for i, (clip, line) in enumerate(zip(clips, lines, strict=True)):
        if (not all(isinstance(v, str) for v in (line["id"], clip.payload["text"], clip.payload["speaker"]))
                or not 1 <= len(line["id"]) <= 256 or not math.isfinite(gaps[i]) or gaps[i] < 0):
            raise HTTPException(409, CHANGED)
        record = _record(shelf.chapters.store, clip, line)
        records.append(record)
        rows.append(dict(id=line["id"], text=clip.payload["text"], speaker=clip.payload["speaker"],
                         seconds=record["dur"] if record else None, gap_s=gap_samples(gaps[i], EXPORT_SR)))
    if len({r["id"] for r in rows}) != len(rows):
        raise HTTPException(409, CHANGED)
    content = [bid, n, title, project.to_dict() if project else None, rows, records]
    revision = hashlib.sha256(json.dumps(content, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return dict(revision=revision, title=title, lines=rows), project, clips, records


def _dialogue(row, clip, number, link):
    line = clip.payload["line"]
    req = line["req"]
    text = row["text"]
    scene = dict(intent=req.get("words") or line.get("words") or "", id=row["id"])
    if row["speaker"].casefold() in ("narrator", "旁白"):
        scene["role"] = "N"
    if req.get("mood") not in (None, "", "auto"):
        scene["emotion"] = req["mood"]
    if text != line["text"] or row["speaker"] != (line.get("label") or line["voice"]):
        raise HTTPException(409, CHANGED)
    return dict(text=text, speaker=row["speaker"], voice=dict(name=req["voice"], refs=[]),
                scene=scene, lang=book_project.lang_of(text, line.get("lang")), said={clip.take: text},
                source=dict(book=link["book"], chapter=link["chapter"], line=number,
                            id=row["id"], key=line["key"], take=clip.take))


def _copy(workflow, view, source, clips, records, pick, *, preview=False):
    store = workflow.shelf.chapters.store
    if pick.revision != view["revision"]:
        raise HTTPException(409, CHANGED)
    rows = view["lines"]
    ids = [row["id"] for row in rows]
    if pick.first not in ids or pick.last not in ids:
        raise HTTPException(400, RANGE)
    start, stop = ids.index(pick.first), ids.index(pick.last) + 1
    if stop <= start:  # the scene's length (LENGTH), not a count of lines, bounds an excerpt
        raise HTTPException(400, RANGE)
    if any(row["seconds"] is None for row in rows[start:stop]):
        raise HTTPException(409, MISSING)
    link = source.extra[book_project.LINK]
    track = Track("t1", "Dialogue", layout="flow", gain_db=book_project.narration_track(source).gain_db)
    name = f'{view["title"][:176]} · {start + 1}–{stop}'
    scene = Project("p-" + secrets.token_hex(8), name, kind="drama", sample_rate=EXPORT_SR, channels=2,
                    policy=source.policy, created=now_iso(), tracks=[track],
                    extra={"training_allowed": False, "chapter_excerpt": True})
    # Stable seats for a character across different excerpts from this chapter.
    cast = sorted({r["speaker"] for r in rows if r["speaker"].casefold() not in ("narrator", "旁白", "other", "")})
    seats = {speaker: (-.16, .16, -.24, .24, -.09, .09)[i % 6] for i, speaker in enumerate(cast)} if pick.spatial else {}
    for i in range(start, stop):
        row, clip = rows[i], clips[i]
        cid = scene.next_clip_id()
        payload = _dialogue(row, clip, i + 1, link)
        scene.clips[cid] = Clip(cid, track.id, kind="speech", name=f'{i + 1}. {row["speaker"][:48]}',
                                payload=payload, takes=[clip.take], gain_db=clip.gain_db, pan=seats.get(row["speaker"], 0.),
                                placement={"gap_s": row["gap_s"] if i > start else 0.})
        track.clips.append(cid)
    scene.relink_flow(track)
    if not 2 <= store.duration_s(scene) <= 90:
        raise HTTPException(400, LENGTH)
    # Only hash the bounded selection. Hold the shared artifact lock through
    # the single project save so withdrawal cannot orphan a new project.
    with store.artifacts.locked_record(clips[start].take):
        for i in range(start, stop):
            take = clips[i].take
            path = store.recording_path(take)
            record = records[i]
            info = sf.info(path)
            if (store.artifacts.record(take) != record or sha256_file(path) != take
                    or info.duration != record["dur"] or info.samplerate != record["sample_rate"]
                    or info.channels != record["channels"]):
                raise HTTPException(409, CHANGED)
        _idle(workflow, link["book"], link["chapter"])
        if store.exists(scene.id):
            raise HTTPException(409, CHANGED)
        if preview:
            return scene
        store.save(scene)
    return dict(project=scene.id, clips=len(scene.clips))


def mount(app, workflow):
    route = "/api/books/{bid}/chapters/{n}/scene-copy"
    shelf = workflow.shelf
    store = shelf.chapters.store

    def request(bid, n, selection=None):
        with shelf.lock, store.lock:
            try:
                view, project, clips, records = _snapshot(workflow, bid, n)
                result = _copy(workflow, view, project, clips, records, selection) if selection else view
                return JSONResponse(result, headers={"Cache-Control": "no-store"})
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError, OSError, sf.LibsndfileError):
                raise HTTPException(409, CHANGED) from None

    @app.get(route)
    def choices(bid: str, n: int):
        return request(bid, n)

    @app.post(route)
    def create_scene(bid: str, n: int, selection: Selection):
        return request(bid, n, selection)
