"""The HTTP API of intents (recipes/, CONTRACTS.md section 9.3), as a FastAPI router: make_router(executor).

    GET  /api/intents?project=<id>&clip=<cid>              the intents that apply, each with available, missing and optional models
    POST /api/projects/{id}/intents/{intent}/plan          {clip?, params, track?, model?} -> {plan, preview, runnable, problem}; nothing runs

The page runs a plan it was given with POST /api/projects/{id}/run; it never builds one itself."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from kakapo import recipes
from kakapo.studio.requests import body_of


def make_router(executor) -> APIRouter:
    router = APIRouter()

    def call(fn, *a, **k):
        try:
            return fn(*a, **k)
        except recipes.RecipeError as ex:
            raise HTTPException(ex.status, ex.message) from None

    @router.get("/api/intents")
    def list_intents(project: str | None = None, clip: str | None = None):
        if clip and not project:
            raise HTTPException(400, "Name the project the clip is in.")
        executor.refresh()
        if project:
            p = call(recipes.project_of, project, executor)
            return call(recipes.for_project, p, clip, executor.registry, executor, include_models=True)
        return call(recipes.for_project, None, None, executor.registry, executor)

    @router.post("/api/projects/{pid}/intents/{iid}/plan")
    async def plan_intent(pid: str, iid: str, request: Request):
        body = await body_of(request)
        clip = body.get("clip")
        if clip is not None and not isinstance(clip, str):
            raise HTTPException(400, "A clip is given by its id.")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise HTTPException(400, "The parameters are an object of names and values.")
        track = body.get("track")  # where what an Add task makes goes; without it, on a new track
        if track is not None and not isinstance(track, str):
            raise HTTPException(400, "A track is given by its id.")
        return await run_in_threadpool(call, recipes.plan, iid, pid, clip, params, executor, None, track, model=body.get("model"))

    return router
