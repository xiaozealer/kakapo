"""Projects, tracks, clips and artifacts (CONTRACTS.md section 5).

Studio supplies an executor so edits and jobs share a project store and plugin registry.
A standalone router may supply a runner instead. Without either, valid plans return 501.
"""
from __future__ import annotations

import os
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from kakapo import book_project, exports, marking
from kakapo.project import media, mixdown
from kakapo.project.store import ProjectStore
from kakapo.runtime import plans
from kakapo.runtime import policy as licence_policy
from kakapo.runtime.plans import PlanError as RunError
from kakapo.storage import write_json
from kakapo.studio import cinematic_session, transcript_session
from kakapo.studio.audio_edits import AudioEdits
from kakapo.studio.recording_session import RecordingReview
from kakapo.studio.requests import body_of, project_call
from kakapo.studio.review_media import StaleReview
from kakapo.studio.review_session import Reviewer
from kakapo.studio.timeline_plan import revision

NO_MODEL = "No model for this operation is set up yet."


def no_runner(project_id: str, plan: list) -> str:
    raise RunError(NO_MODEL, 501)


def make_router(workspace, runner: Callable[[str, list], str] | None = None,
                plugins: Callable[[], list] | None = None, *, executor=None) -> APIRouter:
    """Routes for the projects of `workspace`. runner(project_id, plan) starts the plan as a job and returns its id;
    it raises RunError to refuse. plugins() gives the registry's plugins, whose manifests the licence check prefers
    to the facts stored in each artifact's record; without it the records alone are read."""
    ws = Path(workspace).resolve()
    store = executor.store if executor is not None else ProjectStore(ws)
    artifacts = store.artifacts
    edits = AudioEdits(store)
    review = RecordingReview(store, executor)
    reviewer = Reviewer(store, executor)
    router = APIRouter()
    router.include_router(cinematic_session.make_router(reviewer))

    def submit(pid, plan):
        if executor is not None:
            return executor.start(pid, plan)
        # Standalone routers can inject a minimal runner without a plugin registry.
        plans.validate_plan(store, pid, plan)
        return (runner or no_runner)(pid, plan)

    def known_plugins():
        if executor is not None:
            return executor.registry.plugins()
        return plugins() if plugins else None

    # ---------------- projects
    @router.get("/api/projects")
    def list_projects():  # a chapter's own Music and Sounds tracks (studio/chapter_strip.py) belong to its screen: not listed
        return [{"id": p.id, "name": p.name, "kind": p.kind, "updated": p.updated, "duration_s": round(store.duration_s(p), 6)}
                for p in store.list() if not p.extra.get("link")]

    @router.post("/api/projects")
    async def create_project(request: Request):
        b = await body_of(request)
        p = await run_in_threadpool(project_call, store.create, b.get("name"), b.get("kind") or "general")
        return store.view(p)

    @router.get("/api/projects/{pid}")
    def get_project(pid: str, all: int = 0):  # noqa: A002 (the query's name)
        project = project_call(store.load, pid)
        view = store.view(project, all_tracks=bool(all))  # all=1: include the locked tracks
        if all or project.kind == book_project.KIND:
            view["edit_revision"] = revision(project.to_dict())
        if project.kind == book_project.KIND:
            # Let the open Script compare the saved mix with its export on each
            # timeline refresh, without fetching the book again or reading audio.
            view["mix_revision"] = book_project.mix_revision(project)
        return view

    @router.patch("/api/projects/{pid}")
    async def change_project(pid: str, request: Request):
        b = await body_of(request)
        attested, withdrawn = b.get("attest"), b.get("withdraw")
        for what, v in (("attest", attested), ("withdraw", withdrawn)):
            if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
                raise HTTPException(400, f"{what} is a list of plugin ids or <plugin id>:<condition> names.")

        p = await run_in_threadpool(project_call, store.change, pid, name=b.get("name"), sample_rate=b.get("sample_rate"),
                                    channels=b.get("channels"), policy=b.get("policy"), remote=b.get("remote"),
                                    attest=attested, withdraw=withdrawn)
        return store.view(p)

    @router.get("/api/projects/{pid}/licence")
    def project_licence(pid: str):
        p = project_call(store.load, pid)
        pl = known_plugins()
        return {"report": licence_policy.check_project(p, artifacts, plugins=pl),
                "summary": licence_policy.summary(p, artifacts, plugins=pl)}

    def expected_project(project, expected):
        if expected != revision(project.to_dict()):
            raise HTTPException(409, "The project changed. Ask for a fresh preview.")

    @router.delete("/api/projects/{pid}")
    def delete_project(pid: str, expected: str | None = None):
        with store.lock:
            if expected is not None:
                expected_project(project_call(store.load, pid), expected)
            project_call(store.delete, pid)
        return {"ok": True}

    # ---------------- tracks
    @router.post("/api/projects/{pid}/tracks")
    async def add_track(pid: str, request: Request):
        b = await body_of(request)
        _, t = await run_in_threadpool(project_call, store.add_track, pid, b.get("name"), b.get("kind") or "dialogue",
                                       b.get("layout") or "anchored", automatic=True)
        return t.to_dict()

    @router.patch("/api/projects/{pid}/tracks/{tid}")
    async def change_track(pid: str, tid: str, request: Request):
        b = await body_of(request)
        _, t = await run_in_threadpool(project_call, store.change_track, pid, tid, name=b.get("name"), gain_db=b.get("gain_db"),
                                       mute=b.get("mute"), solo=b.get("solo"), index=b.get("index"))
        return t.to_dict()

    @router.delete("/api/projects/{pid}/tracks/{tid}")
    def delete_track(pid: str, tid: str):
        project_call(store.delete_track, pid, tid)
        return {"ok": True}

    # ---------------- import
    @router.post("/api/projects/{pid}/import")
    def import_file(pid: str, file: UploadFile | None = File(None), track: str | None = Form(None),
                    start_s: str | None = Form(None), expected: str | None = Form(None)):
        if file is None:
            raise HTTPException(400, "Choose a file to import.")

        def check(project, video, start):
            expected_project(project, expected)
            if video and (project.reference or track or start):
                raise HTTPException(409, "Video uses the reference track at zero. Review the placement in the editor.")
        return project_call(media.import_file, store, pid, file.file, file.filename, track=track, start_s=start_s,
                            validate=check if expected is not None else None)

    # ---------------- clips
    @router.post("/api/projects/{pid}/audio/{action}")
    async def edit_audio(pid: str, action: str, request: Request):
        return await run_in_threadpool(project_call, edits.apply, pid, action, await body_of(request))

    @router.patch("/api/projects/{pid}/clips/{cid}")
    async def change_clip(pid: str, cid: str, request: Request):
        b = await body_of(request)
        payload = b.get("payload")
        if payload is not None and not isinstance(payload, dict):
            raise HTTPException(400, "A clip's payload is an object.")

        p, clip = await run_in_threadpool(project_call, store.change_clip, pid, cid, name=b.get("name"), track=b.get("track"),
                                          start_s=b.get("start_s"), gain_db=b.get("gain_db"), trim=b.get("trim"),
                                          chosen=b.get("chosen"), payload_patch=payload, pan=b.get("pan"))
        return store.view(p)["clips"][clip.id]

    @router.delete("/api/projects/{pid}/clips/{cid}")
    def delete_clip(pid: str, cid: str):
        project_call(store.delete_clip, pid, cid)
        return {"ok": True}

    @router.post("/api/projects/{pid}/clips/{cid}/transcript/{action}")
    async def transcript_cut(pid: str, cid: str, action: str, request: Request):
        result = await run_in_threadpool(project_call, transcript_session.request, store, pid, cid, action, await body_of(request))
        if isinstance(result, bytes):
            return Response(result, media_type="audio/wav", headers={"Cache-Control": "no-store"})
        return result

    @router.get("/api/projects/{pid}/review")
    def review_options(pid: str):
        return JSONResponse(project_call(reviewer.choices, pid), headers={"Cache-Control": "no-store"})

    def run_review(pid, body, *, audition=False, score=None, duck=None):
        try:
            return reviewer.request(pid, body, audition=audition, score=score, duck=duck)
        except StaleReview as exc:
            raise HTTPException(409, str(exc)) from None

    @router.post("/api/projects/{pid}/review")
    async def review_output(pid: str, request: Request):
        result = await run_in_threadpool(project_call, run_review, pid, await body_of(request))
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/api/projects/{pid}/review/listen")
    async def listen_output(pid: str, request: Request):
        result = await run_in_threadpool(project_call, run_review, pid, await body_of(request), audition=True)
        return Response(result, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    async def edit_music(pid, action, request, *, duck):
        result = await run_in_threadpool(project_call, run_review, pid, await body_of(request),
                                         score=None if duck else action, duck=action if duck else None)
        headers = {"Cache-Control": "no-store"}
        if action == "preview":
            result, headers["X-Preview-Approval"] = result
        if isinstance(result, bytes):
            return Response(result, media_type="audio/wav", headers=headers)
        return JSONResponse(result, headers=headers)

    @router.post("/api/projects/{pid}/review/music-break/{action}")
    async def score_break(pid: str, action: str, request: Request):
        return await edit_music(pid, action, request, duck=False)

    @router.post("/api/projects/{pid}/review/music-duck/{action}")
    async def score_duck(pid: str, action: str, request: Request):
        return await edit_music(pid, action, request, duck=True)

    @router.post("/api/projects/{pid}/clips/{cid}/review/{action}")
    async def review_recording(pid: str, cid: str, action: str, request: Request):
        result = await run_in_threadpool(project_call, review.request, pid, cid, action, await body_of(request))
        headers = {"Cache-Control": "no-store"}
        if isinstance(result, bytes):
            return Response(result, media_type="audio/wav", headers=headers)
        return JSONResponse(result, headers=headers)

    # ---------------- export
    @router.post("/api/projects/{pid}/export")
    async def export_project(pid: str, request: Request):
        b = await body_of(request)
        fmt = b.get("format", "wav")
        if fmt not in ("wav", "mp3"):
            raise HTTPException(400, "The format must be wav or mp3.")
        channels = b.get("channels")
        if channels not in (None, 1, 2):
            raise HTTPException(400, "Channels must be 1 or 2.")

        def run():
            p = project_call(store.load, pid)
            pl = known_plugins()
            return project_call(export_mix, ws, p, artifacts, pl, fmt, channels)
        return await run_in_threadpool(run)

    # ---------------- operations
    @router.post("/api/projects/{pid}/run")
    async def run_project(pid: str, request: Request):
        b = await body_of(request)
        try:
            job = await run_in_threadpool(submit, pid, b.get("plan"))
        except RunError as ex:
            raise HTTPException(ex.status, ex.message) from None
        return {"job": job}

    # ---------------- artifacts
    def artifact_path(key):
        try:
            return artifacts.path(key)
        except KeyError:
            raise HTTPException(404, f"There is no artifact {key}.") from None

    @router.get("/api/artifacts/{key}")
    def get_artifact(key: str):
        try:
            return artifacts.record(key)
        except KeyError:
            raise HTTPException(404, f"There is no artifact {key}.") from None

    @router.get("/api/artifacts/{key}/audio")
    def artifact_audio(key: str):
        path = artifact_path(key)
        return FileResponse(path, headers={"Cache-Control": "max-age=31536000, immutable"})  # Range requests are answered by FileResponse

    @router.get("/api/artifacts/{key}/peaks")
    def artifact_peaks(key: str, n: str = "800"):
        try:
            count = int(n)
        except ValueError:
            raise HTTPException(400, "n must be a whole number.") from None
        path = artifact_path(key)
        return project_call(mixdown.peaks, path, count)

    @router.patch("/api/artifacts/{key}/rights")
    async def artifact_rights(key: str, request: Request):
        b = await body_of(request)

        def run():
            try:
                return licence_policy.set_rights(artifacts, key, b.get("basis"), b.get("note") or "")
            except KeyError:
                raise HTTPException(404, f"There is no artifact {key}.") from None
            except ValueError as ex:
                raise HTTPException(400, str(ex)) from None
        return await run_in_threadpool(run)

    router.store = store  # for the next wave and the tests: the stores behind these routes
    return router


def _refusal(report) -> str:
    """The one sentence a refused export answers with: how many clips, and the first clip and model named."""
    f = report["findings"]
    clips = list(dict.fromkeys(x["clip"] for x in f))
    first = f[0]
    who = first["clip_name"] or first["clip"]
    by = f" (made by {first['model']})" if first.get("model") else ""
    more = f" and {len(clips) - 1} more" if len(clips) > 1 else ""
    return (f"This project cannot be exported under the {report['policy']} setting: clip {who}{by}{more} may not be "
            f"used that way.")


def export_mix(ws, p, artifacts, pl, fmt, channels=None):
    """All export surfaces share policy checks, attribution and the same mixer."""
    report = licence_policy.check_project(p, artifacts, plugins=pl)
    if not report["ok"]:
        return JSONResponse(status_code=409, content={"detail": _refusal(report), "findings": report["findings"],
                                                      "report": report})
    folder = ws / exports.KEPT
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{exports.safe_title(p.name) or 'Project'} {time.strftime('%Y-%m-%d')}"
    out, k = folder / f"{stem}.{fmt}", 1
    while out.exists():
        k += 1
        out = folder / f"{stem} ({k}).{fmt}"
    summary = licence_policy.summary(p, artifacts, plugins=pl)  # its models and recordings are also the file's AI mark
    made = summary["models"] or any(x["origin"] != "imported" for x in summary["sources"]) or not summary["sources"]
    mark = marking.fields([m["plugin"] for m in summary["models"]], bool(summary["sources"])) if made else False  # recordings alone: no mark
    r = mixdown.export(p, artifacts, out, fmt=fmt, channels=channels, mark=mark)
    rel = os.path.relpath(r["path"], ws)
    summary["file"] = os.path.basename(r["path"])
    side = Path(r["path"]).with_name(Path(r["path"]).name + ".licence.json")
    write_json(side, summary)
    return {"url": "/audio?path=" + urllib.parse.quote(rel), "path": rel, "duration_s": round(r["duration_s"], 6),
            "licence": summary, "licence_path": os.path.relpath(side, ws)}
