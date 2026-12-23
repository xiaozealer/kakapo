"""Opening a chapter as a project on the timeline, over HTTP (book_bridge.py): a router the studio mounts beside the
projects router.

POST /api/books/{book_id}/chapters/{chapter}/project   {name?}                 -> {project, clips, skipped}
POST /api/own/project                                  {lines, name?, mode?}   -> {project, clips, skipped}

The second is "Your own chapter" (mode "own", the default) or the sample chapter (mode "sample"), whose lines the page
keeps in the browser: it sends them as it keeps them (text, voice, label, its direction, res.path). Errors are
{"detail": "one plain sentence"} with a 4xx status."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.studio import book_bridge
from kakapo.studio.requests import body_of


def make_router(workspace, pace: Callable[[], dict] | None = None, store=None) -> APIRouter:
    """Routes that copy chapters of `workspace` into new projects. pace() gives the speech engine's pauses between
    lines ({"gap_same", "gap_change"}), as the chapter export uses them."""
    ws = Path(workspace).resolve()
    if store is None:  # the studio passes its own, so every change to a project goes through one lock
        store = ProjectStore(ws, ArtifactStore(ws))
    artifacts = store.artifacts
    router = APIRouter()

    def name_of(data):
        name = data.get("name")
        if name is not None and not isinstance(name, str):
            raise HTTPException(400, "A project's name is text.")
        return name.strip() or None if name else None

    async def opened(fn, *a, **k) -> dict:
        try:
            return (await run_in_threadpool(fn, *a, **k)).to_dict()
        except book_bridge.BridgeError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        except ProjectError as ex:
            raise HTTPException(400, str(ex)) from None

    @router.post("/api/books/{book_id}/chapters/{chapter}/project")
    async def chapter_project(book_id: str, chapter: int, request: Request):
        data = await body_of(request)
        return await opened(book_bridge.chapter_project, ws, book_id, chapter, store, artifacts, name_of(data),
                            pace() if pace else None)

    @router.post("/api/own/project")
    async def own_project(request: Request):
        data = await body_of(request)
        mode = data.get("mode") or "own"
        if mode not in ("own", "sample"):
            raise HTTPException(400, 'mode is "own" or "sample".')
        return await opened(book_bridge.own_to_project, ws, data.get("lines"), store, artifacts, name_of(data),
                            pace() if pace else None, mode)

    return router
