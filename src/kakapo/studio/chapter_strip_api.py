"""The timeline strip under a chapter's lines, over HTTP (chapter_strip.py): a router the studio mounts.

GET  /api/books/{book_id}/chapters/{chapter}/timeline
     -> {sample_rate, duration_s, estimated, level_db, lines: [{n, key, text, speaker, voice, audio, start_s, dur_s, gap_s,
         gain_db, estimated, path, wave?}], extras: {project: id | null, clips: n}}: a line plays at gain_db + level_db, as exported
POST /api/own/timeline                                 {lines}               -> the same without extras
POST /api/timeline/waveforms                          {ids: [wave, ...]}    -> {wave: [0..255, ...]} for visible lines
POST /api/books/{book_id}/chapters/{chapter}/extras    {music?, sounds?}     -> the companion project (as GET /api/projects/{id}
     answers it), given an empty Music and Sounds track (named as given) the first time; {"made": true} then.
     The chapter's lines are its project's Narration track (book_project.py); reading the timeline sets their clips'
     gaps and gains (chapter_strip.narrate). The page is never shown that track, and extras.project stays null until
     the project has a track it is shown
POST /api/books/{book_id}/chapters/{chapter}/open
     -> {project: id}: the chapter's own project, to open in the Projects view (Open in Timeline): its lines are its
        Narration track there, locked (GET /api/projects/{id}?all=1 shows it); 409 when the chapter has no lines yet
POST /api/books/{book_id}/chapters/{chapter}/extras/follow   {starts?: {clip id: start_s}}
     -> {moved, project: id | null}: how many of the Music and Sounds clips start somewhere else than in starts (the
        page's): they stay with the line they were placed under by themselves (chapter_strip.follow); the page asks
        after the lines or the clips have changed, and reads the project again when any moved

The chapter's export (POST /api/books/{book_id}/chapters/{chapter}/export, in the studio's server) mixes those tracks in.

Chapters of your own are chapters of the built-in book books.OWN and use these routes as a book's do; the sample
chapter keeps its lines in the browser and sends them (POST /api/own/timeline), with the narration only. Errors are
{"detail": "one plain sentence"} with a 4xx status."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.studio import chapter_strip
from kakapo.studio.book_bridge import BridgeError
from kakapo.studio.chapter_waveforms import ChapterWaves
from kakapo.studio.requests import body_of


def make_router(workspace, pace: Callable[[], dict] | None = None, store=None) -> APIRouter:
    """pace() gives the speech engine's pauses between lines, as the chapter export uses them."""
    ws = Path(workspace).resolve()
    if store is None:  # the studio passes its own, so every change to a project goes through one lock
        store = ProjectStore(ws, ArtifactStore(ws))
    router = APIRouter()
    waves = ChapterWaves(ws)

    async def answer(fn, *a, **k):
        try:
            return await run_in_threadpool(fn, *a, **k)
        except BridgeError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        except ProjectError as ex:
            raise HTTPException(400, str(ex)) from None

    def book_layout(book_id, chapter):
        out = chapter_strip.chapter_layout(ws, book_id, chapter, pace() if pace else None, store)  # the Narration track follows
        p = chapter_strip.find_companion(store, book_id, chapter)
        p = p if chapter_strip.shown(p) else None  # the page is given the project once it has tracks it is shown
        out["extras"] = {"project": p.id if p else None, "clips": chapter_strip.clip_count(p)}
        return waves.offer(out)

    @router.get("/api/books/{book_id}/chapters/{chapter}/timeline")
    async def chapter_timeline(book_id: str, chapter: int):
        return await answer(book_layout, book_id, chapter)

    @router.post("/api/own/timeline")
    async def own_timeline(request: Request):
        data = await body_of(request)
        return await answer(lambda: waves.offer(chapter_strip.layout(ws, data.get("lines"), pace() if pace else None)))

    @router.post("/api/timeline/waveforms")
    async def chapter_waveforms(request: Request):
        data = await body_of(request)
        return await answer(waves.read, data.get("ids"))

    def extras(book_id, chapter, music, sounds):
        _, book, c, lines = chapter_strip.chapter_lines(ws, book_id, chapter)
        sr = chapter_strip.layout(ws, lines[:1], pace() if pace else None)["sample_rate"] if lines else chapter_strip.EXPORT_SR
        name = " · ".join(x for x in (book["title"], c["title"]) if x)[:200]  # Your own chapter's book has no title
        p, made = chapter_strip.companion(store, book_id, c["n"], name, sr, create=True, music=music, sounds=sounds)
        return {**store.view(p), "made": made}

    @router.post("/api/books/{book_id}/chapters/{chapter}/extras")
    async def chapter_extras(book_id: str, chapter: int, request: Request):
        data = await body_of(request)
        names = []
        for k, default in (("music", "Music"), ("sounds", "Sounds")):
            v = data.get(k)
            if v is not None and not isinstance(v, str):
                raise HTTPException(400, "A track's name is text.")
            names.append((v or "").strip()[:60] or default)
        return await answer(extras, book_id, chapter, *names)

    def follow(book_id, chapter, seen):
        chapter_strip.chapter_layout(ws, book_id, chapter, pace() if pace else None, store)  # the narration as the lines are now
        moved = chapter_strip.follow(store, book_id, chapter, seen)
        p = chapter_strip.find_companion(store, book_id, chapter)
        return {"moved": moved, "project": p.id if chapter_strip.shown(p) else None}

    def open_chapter(book_id, chapter):
        _, book, c, lines = chapter_strip.chapter_lines(ws, book_id, chapter)
        chapter_strip.chapter_layout(ws, book_id, chapter, pace() if pace else None, store)  # its pauses, levels and placeholders as now
        p = chapter_strip.find_companion(store, book_id, c["n"])
        if p is None or not lines:
            raise BridgeError("This chapter has no lines yet: split it first.", 409)
        if book.get("own") and c["title"] and p.name != c["title"][:200]:  # a chapter of your own: named as it is called now
            with store.lock:
                p = store.load(p.id)
                p.name = c["title"][:200]
                store.save(p)
        return {"project": p.id}

    @router.post("/api/books/{book_id}/chapters/{chapter}/open")
    async def chapter_open(book_id: str, chapter: int):
        return await answer(open_chapter, book_id, chapter)

    @router.post("/api/books/{book_id}/chapters/{chapter}/extras/follow")
    async def chapter_follow(book_id: str, chapter: int, request: Request):
        seen = (await body_of(request)).get("starts")
        return await answer(follow, book_id, chapter, seen if isinstance(seen, dict) else None)

    return router
