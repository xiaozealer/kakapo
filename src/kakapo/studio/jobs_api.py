"""Job status and cancellation. The projects router submits plans to the same executor."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException


def make_router(executor) -> APIRouter:
    router = APIRouter()

    def found(st, jid):
        if st is None:
            raise HTTPException(404, f"There is no job {jid}.")
        return st

    @router.get("/api/jobs/{jid}")
    def job_status(jid: str):
        return found(executor.status(jid), jid)

    @router.post("/api/jobs/{jid}/cancel")
    def cancel_job(jid: str):
        return found(executor.cancel(jid), jid)

    return router


def mount(app, workspace, gpu_lock=None, registry=None, pool=None):
    """Build the plugin registry, the worker pool and the executor once, and mount the projects routes (with the
    executor as their runner), the jobs routes and the intents routes on `app`. Returns the executor (its pool's
    stop_all() at shutdown). gpu_lock: the lane the studio's other models use, so a plan's step waits for a line being
    made and the reverse (the speech engine's own lock). pool: the speech service's (the studio passes it), so a plan's
    speech plugins are the chapter's workers. The speech model is a plugin worker, a memory resident with a lock of its
    own that is free while a step holds the lane: making room for a step's worker may unload it, as any resident."""
    from kakapo.project.artifacts import ArtifactStore
    from kakapo.project.store import ProjectStore
    from kakapo.runtime import registry as plugin_registry
    from kakapo.runtime.executor import Executor
    from kakapo.runtime.pool import Pool
    from kakapo.studio import intents_api, projects_api, reference_api

    artifacts = ArtifactStore(workspace)
    reg = registry or plugin_registry.load(workspace=workspace)
    from kakapo.services import steps

    executor = Executor(workspace, reg, pool or Pool(workspace=workspace, gpu_lock=gpu_lock), artifacts, ProjectStore(workspace, artifacts),
                        prefer=lambda op, installed: steps.for_op(op, executor.registry, installed),
                        prefer_step=lambda op, step: steps.for_step(op, step, executor.registry, workspace))
    if registry is None:  # a plugin added while the studio runs is found by the next plan, preview and licence check
        executor.reload = lambda: plugin_registry.load(workspace=workspace)
    app.include_router(projects_api.make_router(workspace, executor=executor))
    app.include_router(make_router(executor))
    app.include_router(intents_api.make_router(executor))
    app.include_router(reference_api.make_router(executor))

    return executor
