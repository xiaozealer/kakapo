"""A project as one file, over HTTP: make_router(workspace) gives

    GET  /api/projects/{id}/archive?takes=all|chosen   the .vsproj file, as a download named for the project
    POST /api/projects/open-archive                    multipart `file`; answers the new project as GET /api/projects/{id}
    POST /api/projects/{id}/duplicate                  {name?}; answers the copy the same way

Errors are {"detail": "one plain sentence"} with a 4xx status."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from kakapo.project import archive
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.store import ProjectStore
from kakapo.studio.requests import body_of, project_call
from kakapo.studio.timeline_plan import revision


def make_router(workspace, store: ProjectStore | None = None) -> APIRouter:
    ws = Path(workspace).resolve()
    store = store or ProjectStore(ws, ArtifactStore(ws))
    artifacts = store.artifacts
    router = APIRouter()

    def tmp_root() -> Path:
        d = ws / "studio" / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @router.get("/api/projects/{pid}/archive")
    def download(pid: str, takes: str = "all", expected: str | None = None):
        if takes not in ("all", "chosen"):
            raise HTTPException(400, "Takes must be all or chosen.")
        p = project_call(store.load, pid)
        d = tempfile.mkdtemp(dir=tmp_root())
        out = os.path.join(d, "project" + archive.SUFFIX)
        try:
            if expected is None:
                project_call(archive.write, pid, store, artifacts, out, takes=takes)
            else:
                with store.lock:
                    p = project_call(store.load, pid)
                    if expected != revision(p.to_dict()):
                        raise HTTPException(409, "The project changed. Request a new archive.")
                    project_call(archive.write, pid, store, artifacts, out, takes=takes)
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        # WebKit rewrites the Studio project suffix to .zip for application/zip.
        # Preserve the user-visible project name and avoid automatic archive expansion.
        return FileResponse(out, media_type="application/octet-stream", filename=archive.archive_name(p.name),
                            headers={"X-Content-Type-Options": "nosniff"},
                            background=BackgroundTask(shutil.rmtree, d, ignore_errors=True))

    @router.post("/api/projects/open-archive")
    def open_archive(file: UploadFile | None = File(None)):
        if file is None:
            raise HTTPException(400, "Choose an archive to open.")
        with tempfile.TemporaryDirectory(dir=tmp_root()) as d:
            src = os.path.join(d, "upload" + archive.SUFFIX)
            with open(src, "wb") as f:
                shutil.copyfileobj(file.file, f)
            pid = project_call(archive.read, src, store, artifacts)
        return store.view(store.load(pid))

    @router.post("/api/projects/{pid}/duplicate")
    async def duplicate(pid: str, request: Request):
        body = await body_of(request)
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise HTTPException(400, "A project's name must be text.")
        new = await run_in_threadpool(project_call, archive.duplicate, pid, store, name or None)
        return store.view(store.load(new))

    router.store = store
    return router
