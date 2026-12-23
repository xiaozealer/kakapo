"""The timeline strip under a chapter's lines: where each line sits in time, and the chapter's own Music and Sounds tracks.

layout(workspace, lines, pace) answers where every line of a chapter starts and how long it lasts, computed with the
functions the chapter export joins with (joining.line_gaps for the pauses, in the whole samples
joining.write_concat_list writes them, at the first line's sample rate; joining.level_gains for each line's level), so a
line's start in the strip is where it starts in the exported file. A line without audio gets the length the studio
estimates from its characters (books.audio_minutes) and is marked estimated. Nothing is copied: the strip is drawn from
the chapter's lines every time it is read, so a line made again or edited is where it is on the next read.

The chapter's own tracks (a Music and a Sounds track to begin with; the page's Add Track adds more, of any kind, and its
grips reorder them) live in a companion project of the chapter: an ordinary project (kind "chapter") whose
`link` ({"book", "chapter"}) names the chapter, found again by that link. Every track and clip operation, plan and
licence check of the projects API applies to those tracks unchanged, and deleting them or their clips never touches the
chapter. The projects list leaves linked projects out (projects_api): they belong to their chapter's screen.

The chapter's lines are that project's Narration track (book_project.py): one speech clip per line, found by the line's
lasting id, whose takes are the line's audio; the book (books.Shelf) reads and writes its state there. What the strip
adds to them (narrate) is how they are joined: the pause before each line is its clip's gap and its level the clip's
gain, set whenever the chapter's layout is read or it is exported. The track is locked and hidden (store.LOCKED,
store.HIDDEN): the projects API refuses to change it and the page is not shown it, since the strip draws the lines
itself. A chapter's project has no other track until the page's first Add (companion(..., create=True)) gives it its
Music and Sounds.

A clip on those tracks stays with the line it was placed under: the project names the Narration track as its anchor
track (store.ANCHOR_TRACK), so each clip sits a set time after the narration clip it was placed under, and moves with it
when a line before it is made again, edited, added or removed. A clip moved by hand stays with the line it is under from
then on; one whose line is removed, with the line under where it was. follow() tells the page whether to read them again.

export_chapter(...) is the chapter's one export (POST /api/books/{id}/chapters/{n}/export, the book job's Export step):
the Narration track's clips (brought in step first) joined with their gaps at their gains (joining.join) and levelled
to audiobook loudness, then, when the companion's other tracks have clips, those mixed under them by mixdown.mix with
the project export's limiter over the sum; encoded with the book's tags and cover. With nothing on those tracks there is
nothing to mix, check or limit, and the file is the narration alone, never held in memory."""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import book_project, exports, marking
from kakapo.book_project import KIND, LINK, NARRATION, NARRATION_LOCKED, NARRATION_NAME, OWN, linked, narration_track  # noqa: F401
from kakapo.project import mixdown
from kakapo.project.model import PLACEHOLDER, Project
from kakapo.project.store import ANCHOR_TRACK, SAME_S, ProjectStore, hidden
from kakapo.studio.book_bridge import PACE, BridgeError, _asked, _audio, _shelf
from kakapo.tts import joining

EXPORT_SR = 44100  # the chapter export's rate (aresample=44100 after the levelling)
MIN_EST_S = book_project.MIN_EST_S  # the shortest a line without audio is drawn
estimate_s = book_project.estimate_s  # how long a line without audio is drawn


def _file(ws: Path, line) -> Path | None:
    res = _audio(line)
    if not res:
        return None
    p = (ws / res["path"]).resolve()
    return p if p.is_relative_to(ws) and p.is_file() else None


def layout(workspace, lines, pace: dict | None = None, lang: str | None = None) -> dict:
    """{"sample_rate", "duration_s", "estimated", "level_db", "lines": [{n, key, text, speaker, voice, audio, start_s,
    dur_s, gap_s, gain_db, estimated, path}]} for a chapter's lines (each with text, voice, label and `res.path` relative to the
    workspace when it has audio). gap_s: the pause before the line; gain_db: the level the export gives it; path: its
    audio's, as the line names it (None without); level_db:
    the gain the export's levelling gives the whole chapter, from the loudness of its levelled lines to
    joining.TARGET_LUFS (0 when fewer than two lines have audio). The page plays each line at gain_db + level_db, so it sounds as exported."""
    if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
        raise BridgeError("Send the chapter's lines as a list.")
    ws = Path(workspace).resolve()
    pace = pace or PACE
    files = [_file(ws, x) for x in lines]
    said = [(i, f) for i, f in enumerate(files) if f is not None]
    infos = {}
    for i, f in said:
        try:
            infos[i] = sf.info(str(f))
        except RuntimeError:
            files[i] = None
    said = [(i, f) for i, f in said if i in infos]
    sr = int(infos[said[0][0]].samplerate) if said else EXPORT_SR  # the export joins at its first line's rate
    gaps = [int(sr * g) / sr for g in joining.line_gaps([x.get("voice") or "" for x in lines], pace)]
    paths = [str(f) for _, f in said]
    levels = joining.level_gains(paths, [_asked(lines[i]) for i, _ in said])
    gains = dict(zip((i for i, _ in said), levels))
    own = joining.joined_lufs(paths, levels) if len(paths) > 1 else None
    out, t = [], 0.0
    for i, x in enumerate(lines):
        text = x.get("text") or (x.get("req") or {}).get("text") or ""
        if i in infos:
            info = infos[i]
            frames = info.frames if int(info.samplerate) == sr else int(round(info.frames * sr / info.samplerate))
            dur = frames / sr  # its length at the rate it is joined at (joining.at_rate resamples it)
        else:
            speed = x.get("speed") or (x.get("req") or {}).get("speed") or 1
            dur = estimate_s(text, x.get("lang") or lang) / min(2.0, max(0.5, float(speed)))  # a faster line is shorter
        gap = gaps[i - 1] if i else 0.0
        t += gap
        out.append({"n": i + 1, "key": x.get("key"), "text": text, "speaker": x.get("label") or x.get("voice") or "",
                    "voice": x.get("voice") or "", "audio": i in infos, "start_s": round(t, 6), "dur_s": round(dur, 6),
                    "gap_s": round(gap, 6), "gain_db": float(gains.get(i, 0.0)), "estimated": i not in infos,
                    "path": _audio(x)["path"] if i in infos else None})
        t += dur
    return {"sample_rate": sr, "duration_s": round(t, 6), "estimated": any(x["estimated"] for x in out),
            "level_db": round(joining.TARGET_LUFS - own, 1) if own is not None else 0.0, "lines": out}


def chapter_lines(workspace, book_id, chapter):
    """(book as shown, chapter, its lines) of a book's chapter; BridgeError 404 when there is none."""
    shelf = _shelf(workspace)
    try:
        book = shelf.shown(shelf.own() if book_id == OWN else shelf.get(book_id))  # Your own chapter's book: made when first asked for
        c = shelf.chapter(book, int(chapter))
    except (KeyError, ValueError):
        raise BridgeError("There is no such book or chapter.", 404) from None
    lines, _ = shelf.view(book_id, c["n"])
    return shelf, book, c, lines


def chapter_layout(workspace, book_id, chapter, pace=None, store: ProjectStore | None = None) -> dict:
    """Sync the strip and expose per-line pan only for the current mix. Solo playback uses the raw narration."""
    _, book, c, lines = chapter_lines(workspace, book_id, chapter)
    lay = layout(workspace, lines, pace, book.get("lang") or None)
    if store is not None:
        project = narrate(store, book_id, c["n"], lines, lay, pace)
        _voice_positions(project, lines, lay)
    return lay


def _voice_positions(project, lines, lay):
    """Only saved clip IDs can opt a line into the spatial mix. Never modify the original take."""
    positions = book_project.voice_positions(project)
    if not positions:
        return False
    clips = {(clip.payload.get("line") or {}).get(book_project.LINE_ID): clip for clip in book_project.narration_clips(project)}
    for line, row in zip(lines, lay["lines"], strict=True):
        clip = clips.get(line.get(book_project.LINE_ID))
        if not clip or not row["audio"] or clip.status != "ok":
            continue
        if clip.id in positions:
            row["pan"] = positions[clip.id]
    return any("pan" in row for row in lay["lines"])


# ---------------- the companion project
def find_companion(store: ProjectStore, book_id, chapter):
    """The chapter's project, or None."""
    return book_project.Chapters(store.workspace, store).find(book_id, chapter)


def _new_companion(store: ProjectStore, book_id, chapter, name: str, sample_rate: int) -> Project:
    return book_project.Chapters(store.workspace, store).create(book_id, chapter, name, sample_rate)


def companion(store: ProjectStore, book_id, chapter, name: str, sample_rate: int = EXPORT_SR, create: bool = False,
              music: str = "Music", sounds: str = "Sounds"):
    """The chapter's companion project as the page has it: made, or given its first tracks (an empty Music and Sounds
    track), when it has no track the page is shown and create is true. Returns (project or None, made); None (without
    create) when it has no such track either, as the page sees it (the narration alone is not shown)."""
    with store.lock:
        p = find_companion(store, book_id, chapter)
        if p is not None and shown(p):
            return p, False
        if not create:
            return None, False
        if p is None:
            p = _new_companion(store, book_id, chapter, name, sample_rate)
        store.add_track(p.id, music, "music", "anchored")
        store.add_track(p.id, sounds, "effects", "anchored")
        return store.load(p.id), True


def shown(p) -> list:
    """The companion's tracks the page is shown: every one but the narration."""
    return [t for t in p.tracks if not hidden(t)] if p else []


def clip_count(p) -> int:
    """Clips with audio on the tracks the page is shown (the narration's are not counted: it is always in the export)."""
    return sum(1 for t in shown(p) for cid in t.clips if cid in p.clips and p.clips[cid].take)


def bed(p: Project, store: ProjectStore) -> Project:
    """Project the audible backing onto the chapter clock without changing the saved tracks."""
    times = store.times(p)
    q = Project.from_dict(p.to_dict())
    # Resolve anchors first. A muted or excluded track may still position an
    # audible cue, but its own tail must never lengthen the exported chapter.
    q.tracks = shown(q)
    q.tracks = mixdown.playing_tracks(q)
    q.clips = {cid: q.clips[cid] for t in q.tracks for cid in t.clips if cid in q.clips}
    q.extra.pop(ANCHOR_TRACK, None)
    for t in q.tracks:
        for cid in t.clips:
            c = q.clips.get(cid)
            if c is not None and t.layout == "anchored" and cid in times:
                c.placement = {"start_s": times[cid][0]}
    return q


def _stereo_backing(backing, artifacts):
    """A positioned mono cue or a stereo recording needs both channels even with centred narration."""
    for clip in backing.clips.values():
        if not clip.take:
            continue
        try:
            if clip.pan or artifacts.record(clip.take).get("channels") == 2:
                return True
        except KeyError:
            continue  # mixdown.mix also skips absent takes
    return False


# ---------------- the narration track
def narrate(store: ProjectStore, book_id, chapter, lines, lay: dict, pace: dict | None = None, *, persist=True) -> Project | None:
    """Sets how the chapter's Narration clips are joined, as the export joins its lines (as Shelf.view gives them, with
    their layout lay): the pause before each (joining.line_gaps) as its gap, its level as its gain, and a line without
    audio as long as the strip draws it (model.PLACEHOLDER). A clip is its line's by the line's id. Saves the project
    only when something changed (and so settles what the other tracks hold under the lines). Returns the project (None
    when the chapter has none yet: its lines were never stored)."""
    gaps = joining.line_gaps([x.get("voice") or "" for x in lines], pace or PACE)  # as the export joins them
    rows = lay.get("lines") or []
    with store.lock:
        p = find_companion(store, book_id, chapter)
        if p is None:
            return None
        by_id = {(c.payload.get("line") or {}).get(book_project.LINE_ID): c for c in book_project.narration_clips(p)}
        t = narration_track(p)
        changed = t is not None and (p.extra.get(ANCHOR_TRACK) != t.id or book_project.FOLLOW in p.extra)
        if changed:  # a project from before clips were anchored
            p.extra[ANCHOR_TRACK] = t.id
            p.extra.pop(book_project.FOLLOW, None)
        sr = int(lay.get("sample_rate") or 0)
        if sr and any(x.get("audio") for x in rows) and p.sample_rate != sr:  # the rate the lines are joined at, so the
            p.sample_rate, changed = sr, True  # project's pauses are in the export's whole samples
        for i, (x, row) in enumerate(zip(lines, rows), 1):
            c = by_id.get(x.get(book_project.LINE_ID))
            if c is None:
                continue
            gain, gap = float(row.get("gain_db") or 0.0), float(gaps[i - 2]) if i > 1 else 0.0
            if c.gain_db != gain or (c.placement or {}).get("gap_s") != gap:
                c.gain_db = gain
                c.placement = {**(c.placement or {}), "gap_s": gap}
                changed = True
            hold = float(row["dur_s"]) if row.get("estimated") and c.status != "ok" else None  # as long as the strip draws it
            if c.extra.get(PLACEHOLDER) != hold and not (hold is None and PLACEHOLDER not in c.extra):
                if hold is None:
                    c.extra.pop(PLACEHOLDER, None)
                else:
                    c.extra[PLACEHOLDER] = hold
                changed = True
        if changed and persist:
            store.save(p)
        return p


# ---------------- clips that stay with their lines
def follow(store: ProjectStore, book_id, chapter, seen: dict | None = None) -> int:
    """How many clips of the chapter's other tracks start somewhere else than the page has them (seen: {clip id:
    start_s}). They stay with the line they were placed under by themselves (the project's anchors, store.settle):
    when a line before them gets longer or shorter, they move with it. Returns 0 without seen."""
    p = find_companion(store, book_id, chapter)
    if p is None or not isinstance(seen, dict):
        return 0
    times = store.times(p)
    return sum(1 for t in shown(p) if t.layout == "anchored" for cid in t.clips
               if cid in times and isinstance(seen.get(cid), int | float) and abs(times[cid][0] - seen[cid]) >= SAME_S)


# ---------------- the chapter's export
def _finite(path) -> bool:
    """Whether every sample of an audio file is a number, read a block at a time."""
    return all(np.isfinite(b).all() for b in sf.blocks(path, blocksize=1 << 18, dtype="float32"))


def _spatial_mix(joined, dest, rows, backing):
    """Pan the levelled mono join on the same sample clock as playback, preserving total stereo power.

    A short ramp returns to centre at a cut. Use overlapping blocks so the limiter
    looks through each boundary even on chapters too long to load into memory.
    """
    knots = {0: 0.}
    for row in rows:
        if not row.get("pan"):
            continue
        start = round(row["start_s"] * EXPORT_SR)
        stop = round((row["start_s"] + row["dur_s"]) * EXPORT_SR)
        edge = min(round(.004 * EXPORT_SR), (stop - start) // 2)
        if edge:
            knots[start] = knots[stop] = 0.
            knots[start + edge] = knots[stop - edge] = row["pan"]
    points = sorted(knots)
    values = [knots[k] for k in points]
    overlap = 2 * round(mixdown.LIMIT_WINDOW_S * EXPORT_SR) + 2
    chunk = 1 << 17
    with sf.SoundFile(joined) as audio, sf.SoundFile(dest, "w", EXPORT_SR, 2, subtype="FLOAT", format="WAV") as out:
        total = max(audio.frames, len(backing))
        for start in range(0, total, chunk):
            stop = min(total, start + chunk)
            lo, hi = max(0, start - overlap), min(total, stop + overlap)
            block = np.zeros((hi - lo, 2), np.float32)
            if lo < audio.frames:
                audio.seek(lo)
                mono = audio.read(hi - lo, dtype="float32")
                pan = np.interp(np.arange(lo, lo + len(mono)), points, values).astype(np.float32)
                block[:len(mono), 0] = mono * np.sqrt((1 - pan) / 2)
                block[:len(mono), 1] = mono * np.sqrt((1 + pan) / 2)
            layer = backing[lo:hi]
            block[:len(layer)] += layer * np.float32(2 ** -.5)
            out.write(mixdown.limit(block, EXPORT_SR)[start - lo:stop - lo])


def export_chapter(workspace, book_id, chapter, store: ProjectStore, pace=None, cache=None, levels=None, plugins=None,
                   log=None, *, mix="current") -> dict:
    """The chapter as one MP3: its lines joined with the pauses between them and levelled to audiobook loudness
    (`levels`: the loudness filter, server.LEVELS), its own tracks mixed under them when they hold anything, with the
    book's tags and cover: studio/books/<id>/export/<nnn> <title>.mp3, with its .<n>.json note beside it. Every line must
    have its audio (409 says how many lack it); audio, of the lines or under them, that may not be used under the
    project's licence setting refuses it (409, the report on the error). Returns {"path", "name", "project" (the companion's id when its tracks are
    in the mix, else None)}, and for the record of takes (feedback.py) the narration's takes in order with the book's
    title, id and the chapter. A saved voice position, backing pan or stereo bed switches the current mix to stereo. The explicit
    narration copy keeps the original mono join and is handed to the library by the API."""
    from kakapo.runtime import policy as licence_policy

    if mix not in {"current", "narration"}:
        raise BridgeError("Choose the current mix or narration only.")
    narration_only = mix == "narration"
    ws = Path(workspace).resolve()
    pace = pace or PACE
    shelf, book, c, lines = chapter_lines(ws, book_id, chapter)
    n = c["n"]
    missing = [i + 1 for i, x in enumerate(lines) if not x.get("res")]
    if not lines or missing:
        raise BridgeError(f"{len(missing) if lines else 'no'} lines have no audio yet" + (f" (first: line {missing[0]})" if missing else ""), 409)
    lay = layout(ws, lines, pace, book.get("lang") or None)
    with store.lock:  # the narration as the book has it now, read in one go
        pj = narrate(store, book_id, n, lines, lay, pace, persist=not narration_only)
        said = book_project.narration_clips(pj) if pj else []
    if ([(x.payload.get("line") or {}).get(book_project.LINE_ID) for x in said] != [x.get(book_project.LINE_ID) for x in lines]
            or any(x.status != "ok" or not x.take for x in said)):
        raise BridgeError("The chapter's lines changed while it was being exported; export it again.", 409)
    spatial = not narration_only and _voice_positions(pj, lines, lay)
    if narration_only or narration_track(pj).solo:
        # Check the exact audio that will be exported, including every
        # original voice dependency. This projected document is never saved.
        pj.tracks = [narration_track(pj)]
        pj.clips = {clip.id: clip for clip in said}
    report = licence_policy.check_project(pj, store.artifacts, plugins=plugins)
    if not report["ok"]:
        from kakapo.studio.projects_api import _refusal

        err = BridgeError(_refusal(report), 409)
        err.report = report
        raise err
    p = bed(pj, store) if clip_count(pj) else None
    if p is not None and not clip_count(p):
        p = None
    if p is not None and not spatial:
        spatial = _stereo_backing(p, store.artifacts)
    cache = cache or os.path.join(ws, "studio", "cache")
    os.makedirs(cache, exist_ok=True)
    files = [x["res"]["path"] for x in lines]  # the book's names for them: what the export is noted as made from
    full = [str(store.artifacts.path(x.take)) for x in said]  # the narration clips' takes: the same audio
    gaps = [float(x.placement.get("gap_s") or 0.0) for x in said[1:]]  # the pause before each line: longer when the voice changes
    gains = [float(x.gain_db) for x in said]  # its level: what was asked of its loudness (joining.level_gains)
    out_dir = cache if narration_only else shelf.path(book_id, "export")
    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as d:
        lst = joining.write_concat_list(full, gaps, os.path.join(d, "list.txt"), cache, gains)
        wav = os.path.join(d, "narration.wav")  # on disk: a chapter with nothing under it is never held in memory
        tail = ["-ac", "1", "-c:a", "pcm_f32le", "-map_metadata", "-1", "-fflags", "+bitexact", wav]  # samples only: no tag of its own reaches the MP3
        if joining.join(lst, tail, levels, EXPORT_SR, log=log) and not _finite(wav):
            if log:  # loudnorm on (near) silence can also give samples that are no numbers
                log("levelling gave samples that are no numbers; joined without it")
            joining.join(lst, tail, None, EXPORT_SR)
        models, composite = (), False
        if spatial:
            under = (mixdown.mix(p, store.artifacts, channels=2, sample_rate=EXPORT_SR, apply_limit=False).audio
                     if p is not None else np.empty((0, 2), np.float32))
            stereo = os.path.join(d, "spatial.wav")
            _spatial_mix(wav, stereo, lay["lines"], under)
            wav = stereo
        elif p is not None:
            voice, _ = sf.read(wav, dtype="float32", always_2d=True)
            under = mixdown.mix(p, store.artifacts, channels=1, sample_rate=EXPORT_SR, apply_limit=False).audio
            mixed = np.zeros((max(len(voice), len(under)), 1), np.float32)
            mixed[:len(voice)] += voice
            mixed[:len(under)] += under
            wav = os.path.join(d, "mix.wav")
            sf.write(wav, mixdown.limit(mixed, EXPORT_SR), EXPORT_SR, subtype="FLOAT", format="WAV")  # the project export's limiter
        if p is not None:
            # the AI mark (marking.py) names the tracks' models too; an imported recording under the lines makes it composite
            used = licence_policy.summary(p, store.artifacts, plugins=plugins)
            models, composite = [m["plugin"] for m in used["models"]], bool(used["sources"])
        # An explicit narration copy goes into the Export library. Never
        # replace the book's canonical MP3 or its chapter/line index.
        name = f"narration_{secrets.token_hex(12)}.mp3" if narration_only else exports.chapter_mp3(out_dir, n, c["title"])
        out = os.path.join(out_dir, name)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", wav,
                        *exports.chapter_tags(book, c, n, shelf.path(book_id, "cover_square.jpg")),
                        # the book's own files name the narration's models (a take kept in the artifact store before
                        # its record named one keeps that record); the tracks under it add theirs
                        *marking.ffmpeg_args(marking.of_files([str(ws / f) for f in files], models, composite)),
                        "-ac", "2" if spatial else "1", "-b:a", "192k" if spatial else "128k", "-id3v2_version", "3", out], check=True, capture_output=True)
    # what it was made from (a later change of a line makes it out of date) and where each line starts in it (the Exports
    # view's "Edit this line"); "mix": the project whose tracks are in it
    mix_id = pj.id if spatial or p else None
    revision = None if narration_only else book_project.mix_revision(pj)
    if not narration_only:
        note = {"files": files, "lines": exports.line_starts(full, gaps, lines),
                "mix_revision": revision, **({"mix": mix_id} if mix_id else {})}
        with open(os.path.join(out_dir, f".{n}.json"), "w", encoding="utf-8") as f:
            json.dump(note, f, ensure_ascii=False)
    return {"path": out, "name": name, "project": mix_id, "takes": files, "title": book.get("title"),
            "book": book_id, "chapter": n, "mix_revision": revision}
