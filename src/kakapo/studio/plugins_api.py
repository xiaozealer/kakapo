"""The plugins over HTTP, for the Models sheet: mount(app, workspace) adds

    GET    /api/plugins                    every plugin (id, name, version, source, operations, the variant picked here,
                                           licence facts, its state, its place in the Models sheet, its last set-up job)
                                           and the plugins that failed to load, with the problem. The studio's own
                                           models are the bundled plugins: this list is the whole Models sheet. findable:
                                           the kinds of work Hugging Face can be searched for (the runtimes')
    GET    /api/plugins/{id}/licence       the licence text to read (nothing is accepted), and what Hugging Face asks first
    POST   /api/plugins/{id}/setup         starts setting it up in the background; answers {job}
    GET    /api/plugins/jobs/{job}         {job, plugin, state, frac, stage, progress, error, said, describe, result}; progress is
                                           runtime/progress.snapshot's dict: measured bytes while weights download,
                                           else the stage alone (source "unknown"); frac and stage are kept for older pages
    POST   /api/plugins/jobs/{job}/cancel  stops it (an environment it was making is deleted)
    DELETE /api/plugins/{id}               removes what was set up (its weights; an environment of its own); a plugin
                                           the user added also loses its folder, a bundled one stays in the list.
                                           409 while it is the speech or chat model in use
    POST   /api/plugins/marketplace        read the public directory on request (local Studio only)
    POST   /api/plugins/add/link           stage a public GitHub project, ZIP or pinned directory release for review
    POST   /api/plugins/add                a plugin folder (multipart: files + paths, one path per file) or a .zip of one
                                           (multipart: zip), staged and checked as `plugins check` does, nothing in it
                                           run; answers what adding it would do (add_preview), with a token when it can
    POST   /api/plugins/add/{token}/confirm  {"replace": false}: copies the staged folder in as `plugins add` does; answers
                                           the plugin as in GET /api/plugins. Nothing is run, made or downloaded
    DELETE /api/plugins/add/{token}        forgets a staged upload
    GET    /api/plugins/disk               what the environments really take on disk (runtime/share.py's report): {exact,
                                           shown, on_disk, twice, environments: [{path, name, bytes, own, plugins}]}.
                                           Measured once and kept until an environment is made, removed or shared
    POST   /api/plugins/disk/maintain      the Models sheet checks for duplicate environment files and shares them
                                           when setup is idle, returning the current disk report
    POST   /api/plugins/disk/share         makes identical files in the environments share their disk space; answers
                                           {supported, files, bytes, disk: as GET gives it afterwards}. 409 during a set-up
    GET    /api/capabilities               what the model chosen for each operation can do (CONTRACTS.md section 6)
    GET    /api/discovery?op=separate/1    what every model here can do, task-typed with verified / expected / unknown /
                                           unsupported per operation and capability (runtime/discovery.py), and whether
                                           it is set up: {schema, models: [report + ready]}. Starts and downloads nothing
    GET    /api/discovery/{id}             one model's report
    POST   /api/discovery/{id}/check       starts its worker in its own environment and asks describe (a set-up model
                                           only; 409 otherwise): checks.worker becomes "checked" or "failed". Never
                                           verifies a capability: only a checked run does
    GET    /api/hub/search?task=speech&q=  matching local ids and public repositories, including unrecognized
                                           models. Only rows with runs=true are candidates for add. A partial search
                                           includes a warning. 502 when no results could be retained after a failure.
    POST   /api/hub/add                    {"repo": "owner/name", "replace": false}: writes the plugin folder for that
                                           repo and adds it as `plugins add` does; answers the plugin as in GET
                                           /api/plugins. Nothing is downloaded: set-up is its row's own step

Errors are {"detail": "one plain sentence"} with a 4xx status. The registry is read again on every request (a plugin
added with `kakapo plugins add` appears without a restart) unless one is given.
"""
from __future__ import annotations

import io
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from kakapo.runtime import capabilities, discovery, plugins_cli, select
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from kakapo.runtime import share as sh
from kakapo.studio import plugin_marketplace as marketplace
from kakapo.studio import plugin_upload as pu

POLICY = "personal"  # the default licence policy (select.py): anything


def require_local(request: Request):
    """Model paths and loopback services are controlled only from this computer."""
    from kakapo.studio.server import LOOPBACK, passed_on

    if not request.client or request.client.host not in LOOPBACK or passed_on(request):
        raise HTTPException(403, "Manage local models from the computer running Kakapo.")


class LocalServer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port: int | None = Field(..., strict=True, ge=1024, le=65535)  # explicit null disconnects


class SetupReq(BaseModel):
    folder: str | None = None
    narrate: bool = False  # chosen as the narrator: it becomes the speech model once it is set up


class Jobs:
    """The set-up jobs, each in a thread of its own; one per plugin at a time."""

    def __init__(self, workspace, run=None, fetch=None, access=None):
        self.workspace, self.run, self.fetch, self.access = workspace, run, fetch, access
        self.jobs = {}
        self.lock = threading.Lock()

    def _new(self, plugin_id, name) -> dict:
        from kakapo.runtime.progress import snapshot

        with self.lock:
            if self.busy(plugin_id):
                raise HTTPException(409, f"{name} is already being set up.")
            job = {"job": uuid.uuid4().hex[:12], "plugin": plugin_id, "state": "running", "frac": 0.0, "stage": "starting",
                   "progress": snapshot("starting"), "error": None, "said": None, "describe": None, "result": None, "_stop": threading.Event()}
            self.jobs[job["job"]] = job
            return job

    def start_task(self, plugin_id, name, work) -> str:
        """Another long action on a model as a job: work(progress(frac, stage), should_stop) -> its `result`, a dict. It
        raises setup.Stopped or InterruptedError when it was stopped, and any other error's words are the job's."""
        from kakapo.runtime.progress import snapshot

        job = self._new(plugin_id, name)

        def progress(frac, stage):
            job["frac"] = round(float(frac), 3)
            if job["stage"] != stage:
                job["stage"], job["progress"] = stage, snapshot(stage)

        def go():
            try:
                end = {"state": "done", "stage": "ready", "frac": 1.0, "result": work(progress, job["_stop"].is_set)}
            except (su.Stopped, InterruptedError):
                end = {"state": "stopped", "stage": "stopped"}
            except OSError as ex:  # its text would name the user's folder
                end = {"state": "failed", "stage": "failed", "error": f"A file could not be used ({ex.strerror or type(ex).__name__})."}
            except Exception as ex:
                end = {"state": "failed", "stage": "failed", "error": str(ex) or type(ex).__name__}
            job.update(end, progress=snapshot(end["stage"]))

        threading.Thread(target=go, daemon=True).start()
        return job["job"]

    def start(self, plugin, local_folder=None, prepare_narration=None) -> str:
        """Reserve a narrator choice only after accepting the job. Apply it before reporting success."""
        job = self._new(plugin.id, plugin.name)
        # Storage actions take the selection lock before the jobs lock. Never nest them in reverse order.
        after = prepare_narration() if prepare_narration else None
        threading.Thread(target=self._go, args=(job, plugin, local_folder, after), daemon=True).start()
        return job["job"]

    def _go(self, job, plugin, local_folder, after=None):
        from kakapo.runtime.progress import snapshot

        def progress(frac, stage):
            job["frac"], job["stage"] = round(float(frac), 3), stage

        def report(snap):
            if job["state"] == "running":  # a download's last tick may land after the job ended
                job["progress"] = snap

        def end(state, **kw):
            job.update(state=state, stage=state if state != "done" else "ready", progress=snapshot(state if state != "done" else "ready"), **kw)

        try:
            r = su.set_up(plugin, self.workspace, progress=progress, should_stop=job["_stop"].is_set, run=self.run, fetch=self.fetch,
                          access=self.access, report=report, local_folder=local_folder)
            if after is not None and not job["_stop"].is_set():
                after(plugin)
            end("done", frac=1.0, said=r["said"], describe=r["describe"])
        except su.Stopped:
            end("stopped")
        except su.SetupError as ex:
            end("failed", error=str(ex))
        except Exception as ex:  # never leave a job running forever
            end("failed", error=f"Setting up {plugin.name} failed: {ex}")

    def view(self, jid) -> dict:
        job = self.jobs.get(jid)
        if job is None:
            raise HTTPException(404, f"There is no set-up job {jid}.")
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def cancel(self, jid) -> dict:
        job = self.jobs.get(jid)
        if job is None:
            raise HTTPException(404, f"There is no set-up job {jid}.")
        job["_stop"].set()
        return self.view(jid)

    def busy(self, plugin_id) -> bool:
        return any(j["plugin"] == plugin_id and j["state"] == "running" for j in self.jobs.values())

    def last(self, plugin_id) -> dict | None:
        """The plugin's latest set-up job as view() gives it (the one running, else the last that ended), or None."""
        mine = [j for j in self.jobs.values() if j["plugin"] == plugin_id]
        if not mine:
            return None
        j = next((j for j in mine if j["state"] == "running"), mine[-1])
        return {k: v for k, v in j.items() if not k.startswith("_")}


def entry(p, workspace, jobs=None) -> dict:
    row = _entry(p, workspace, jobs)
    if p.source == "external":  # used where the user keeps it: its folder is told only by GET /api/models/local
        from kakapo.studio import local_models_api

        row["external"] = local_models_api.state(p, workspace)
    return row


def _entry(p, workspace, jobs=None) -> dict:
    """One plugin as GET /api/plugins lists it. Its place in the Models sheet: `task` (the group: its [catalogue] task,
    else what its first operation is for; None for an operation the studio's own models do not do), `order` within the
    group, `short` (the id `kakapo models install` and the page's steps know it by), `default` (the one to start
    with here), `speech` (what the speech setting calls it) and, for a chat model kept in a folder, `chat` {folder, in_use}."""
    from kakapo import models
    from kakapo.services import speak

    m, v = p.manifest, p.variant
    lic, c = m.licence, m.catalogue or {}
    e = su._entry(p) if su._catalogued(p) else None
    task = "book_workflow" if m.book_workflow else c.get("task") or rg.task_of(m.ops[0].name)
    # `runtime`: the runtime it is a data-only model of ([model]); `runs_with`: the runtime that runs it here, that one
    # or the picked variant's (ADAPTERS.md), None for its own worker; `named_only`: its operations used only when a step
    # or setting names it ([[op]] auto = false), never chosen for it
    return {"id": p.id, "name": p.name, "version": m.version, "source": p.source, "operations": p.ops,
            "runtime": m.model.runtime if m.model else None,
            "runs_with": m.model.runtime if m.model else (v.runtime or None) if v is not None else None,
            "named_only": [o.contract for o in m.ops if not o.auto],
            "about": {"en": m.about.en, "zh": m.about.zh},
            "variant": None if v is None else {"name": v.name, "backend": v.backend, "memory_gb": v.memory_gb, "download_mb": v.size_mb,
                                               "measured": bool(v.measured), "experimental": rg.experimental(v)},
            "licence": {"weights": lic.weights, "commercial_use": lic.commercial_use, "outputs": lic.outputs,
                        "verified": lic.verified, "url": lic.url or None,
                        "has_text": bool(lic.files) or bool(su.licence_text(p, workspace).strip())},
            "short": c.get("id") if p.source == "bundled" else None, "task": task, "order": c.get("order"),
            "default": (e["id"] == models.default_speech()) if e is not None and task == "speech" else bool(c.get("default")) and p.source == "bundled",
            "speech": speak.model_id(p) if speak.narrates(p) else None,
            "chat": models.llm_status(e) if e is not None and task == "llm" and e["weights"][0] == "dir" else None,
            "tasks": tasks_of(p),
            "state": su.state(p, workspace),
            "job": jobs.last(p.id) if jobs is not None else None}


def tasks_of(p) -> list:
    """The tasks a plugin adds to the Improve and Add menus (its recipes/ folder): [{id, group, title {en, zh}}]; none
    when it brings none or they are not right."""
    from kakapo import recipes

    try:
        return [{"id": it["id"], "group": it["group"], "title": dict(it["title"])} for it in recipes.of_plugin(p)]
    except recipes.RecipeError:
        return []


class HubAdvice(BaseModel):
    repo: str


class HubAdd(BaseModel):
    repo: str
    replace: bool = False
    task: str = "speech"  # the kind of work it was found for: the runtime that runs it is one of that kind's


class PluginLink(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    url: str | None = Field(default=None, max_length=8192)
    id: str | None = Field(default=None, max_length=160)
    sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class AddConfirm(BaseModel):
    replace: bool = False  # install over an installed plugin of the same id (the sheet says so first)


def add_preview(root, workspace, reg) -> dict:
    """What adding the plugin folder `root` would do, from its manifest alone (nothing in it is run): id, name, about,
    operations, the tasks it adds to the menus, licence facts, the variant picked here and what set-up would download,
    `problems` (plain sentences; none when it can be added) and `replaces`: the installed plugin of the same id it
    would replace, or None."""
    m, problems = plugins_cli.check_folder(root)
    out = {"ok": not problems, "problems": [_unrooted(x, root) for x in problems], "id": None, "name": None, "version": None,
           "about": None, "operations": [], "tasks": [], "licence": None, "variant": None, "runs_here": False, "download_mb": 0, "weights": [],
           "next": None, "replaces": None}
    if m is None:
        return out
    m = rg._replace_licence(m, verified=False)  # verified is the registry maintainer's to set, never the plugin's
    p = rg.Plugin(m, select.variant_for(m, reg.backend, reg.platform, remote=True), "installed", str(root))
    lic, v = m.licence, p.variant
    out.update(kind="workflow" if m.book_workflow else "worker", id=m.id, name=m.name, version=m.version, about={"en": m.about.en, "zh": m.about.zh}, operations=p.ops,
               tasks=tasks_of(p),
               licence={"weights": lic.weights, "commercial_use": lic.commercial_use, "outputs": lic.outputs,
                        "verified": False, "url": lic.url or None,
                        "has_text": bool(lic.files) or bool(su.licence_text(p).strip())},
               variant=None if v is None else {"name": v.name, "backend": v.backend, "memory_gb": v.memory_gb, "download_mb": v.size_mb,
                                                        "experimental": rg.experimental(v)},
               runs_here=v is not None, weights=[] if v is None else [{"name": w.name, "size_mb": w.size_mb} for w in v.weights])
    try:
        st = su.state(p, workspace)
        out.update(download_mb=st["missing_mb"], next=st["next"], runs_here=st["runs_here"])
    except su.SetupError as ex:
        out["next"] = {"en": str(ex), "zh": str(ex)}
    have = reg.get(m.id)
    if have is not None and have.source == "installed":
        out["replaces"] = {"id": have.id, "name": have.name, "version": have.manifest.version}
    return out


def _unrooted(text, root) -> str:
    """A problem sentence without the staging folder's path: files named inside the plugin, the folder by its name."""
    root = Path(root)
    for n in sorted({str(root), str(root.resolve())}, key=len, reverse=True):
        text = text.replace(n + "/", "").replace(n, root.name)
    return text


def capabilities_view(reg, workspace, budget=None) -> dict:
    """GET /api/capabilities: for each operation some plugin here serves, the plugin select.choose picks under the default
    policy, preferring what the studio's own steps of it use (as a plan's step does), as capabilities.view shows it."""
    from kakapo.runtime.manifest import current_platform

    if budget is None:
        try:
            from kakapo import memory

            budget = memory.budget_gb()
        except Exception:
            budget = None
    platform = reg.platform or current_platform()
    serving = [p for p in reg.plugins() if p.variant is not None]
    ops = list(dict.fromkeys(o.name for p in serving for o in p.manifest.ops))
    installed = {p.id for p in serving if su.state(p, workspace)["ready"]}
    from kakapo.services import steps

    chosen = {}
    for op in ops:
        named, default = steps.for_op(op, reg, installed)  # what the studio's own steps of op use, as a plan's step does
        c = select.choose(op, (), reg.serving(op), POLICY, reg.backend, platform, budget, installed, preferred=named, default=default)
        chosen[op] = c if c else None
    return {op: v for op, v in capabilities.view(reg, chosen).items() if v is not None}


def _ready(p, ws) -> bool:
    try:
        return bool(su.state(p, ws, discover=False)["ready"])
    except Exception:
        return False


def _local_chat_reports(reg, name=None):
    from kakapo import config, llm_builtin
    from kakapo.runtime import runtime_manager

    managed = {config.llm_download_dir(p.manifest.catalogue.get("id")) for p in reg.plugins()
               if p.source == "bundled" and p.manifest.catalogue.get("id") in config.LLM_FOLDERS}
    state = runtime_manager.load_state()
    for folder in config.llm_folders():
        if folder in managed or (name is not None and folder.name != name):
            continue
        report = discovery.chat_folder(folder, state)
        try:
            ready = discovery.task(report, "chat/1")["state"] != "unsupported" and not llm_builtin.problem(folder)
        except (OSError, ValueError, KeyError):
            ready = False
        yield dict(report, ready=ready)


def discovery_view(reg, workspace, op=None) -> dict:
    """GET /api/discovery: what each model here can do (runtime/discovery.py), task-typed, with whether it is set up.
    op: only models of that operation. Local chat folders join for chat/1 (or no op) in the studio's own workspace.
    Reads manifests and one cache file: nothing is started, loaded or downloaded."""
    from kakapo import config

    rows = [dict(r, ready=_ready(reg.get(r["subject"]["id"]), workspace)) for r in discovery.reports(reg, workspace, op=op)]
    if op in (None, "chat/1", "chat") and Path(workspace).resolve() == config.workspace().resolve():
        rows.extend(_local_chat_reports(reg))
    return {"schema": discovery.SCHEMA, "models": rows}


NEED_OPS = {"speech": "speak", "music": "music", "sfx": "sfx"}  # a kind of model a piece of work needs -> its operation


def _counts(p, kind) -> bool:
    """A model used in place answers a need only once the user chose it for that work: nothing chooses it for them."""
    from kakapo import config
    from kakapo.services import speak

    return p.source != "external" or kind == "speech" and speak.model_id(p) == config.speech_model()


def needs_view(reg, workspace, kinds, budget=None, quick=False) -> list:
    """What a piece of work needs of the models here (a template, Generate All, Make All), so the page can offer the one
    set-up that is missing instead of the whole list: for each kind in `kinds` ("speech", "music", "sfx"; others are left
    out), {kind, ready, id, short, name, download_mb}. ready: a model for it is set up here, and then the rest is null.
    Otherwise the model to set up: for speech the one the studio starts with here (models.default_speech), for the
    others the one select.choose picks with nothing installed (it runs here and fits in memory); id null when none
    runs on this computer. download_mb: what is still to download.
    quick: the voice bank has no voice yet, so the speech model offered is one that also makes the starter voices
    (casting/starter.offer: the smallest chapter speech model that designs voices), when there is one: a newcomer then
    hears a line after one download, where the usual first model may be several times larger and cannot make a voice."""
    from kakapo import models
    from kakapo.casting import starter
    from kakapo.runtime.manifest import current_platform
    from kakapo.services import speak

    def ready(p):
        try:
            return bool(su.state(p, workspace)["ready"])
        except Exception:
            return False

    if budget is None:
        try:
            from kakapo import memory

            budget = memory.budget_gb()
        except Exception:
            budget = None
    platform = reg.platform or current_platform()
    out = []
    for kind in dict.fromkeys(kinds):
        op = NEED_OPS.get(kind)
        if op is None:
            continue
        have = [p for p in (speak.narrators(reg) if kind == "speech" else reg.serving(op)) if _counts(p, kind)]
        row = {"kind": kind, "ready": any(ready(p) for p in have), "id": None, "short": None, "name": None, "download_mb": None}
        if not row["ready"]:
            p = None
            if kind == "speech" and quick:
                p = starter.offer(reg)
                p = p if p is not None and speak.narrates(p) else None
            if kind == "speech" and p is None:
                p = next((x for x in have if x.manifest.catalogue.get("speech") == models.default_speech()), None)
            if p is None:
                p = select.choose(op, (), have, POLICY, reg.backend, platform, budget, set()).plugin
            if p is not None:
                try:
                    mb = su.state(p, workspace)["missing_mb"]
                except Exception:
                    mb = p.variant.size_mb if p.variant is not None else None
                row.update(id=p.id, short=p.manifest.catalogue.get("id") if p.source == "bundled" else None, name=p.name, download_mb=mb)
        out.append(row)
    return out


def make_router(workspace, registry=None, run=None, fetch=None, budget=None, in_use=None, before_setup=None, prepare_narration=None, access=None,
                licence_fetch=None, hub_fetch=None, test_pool=None, on_change=None) -> APIRouter:
    """registry: a fixed Registry (default: read again on each request). run, fetch: the command runner and downloader
    set-up uses (runtime/setup.py's by default). budget: GB free for models in /api/capabilities (default memory.budget_gb).
    in_use(plugin) -> a sentence when the plugin is a model the studio is using now and so cannot be removed, else None.
    before_setup(plugin): called before a set-up starts (the studio notes its chat model before another is downloaded).
    prepare_narration(): return a callback for applying the chosen narrator once the download finishes.
    access(repo), licence_fetch(plugin, ws): whether a gated Hugging Face repo can be read, and reading a licence from a
    repo (setup.hf_access and setup.fetch_licence by default). hub_fetch(url) -> JSON: how the hub asks Hugging Face
    (kakapo/hub's own by default). test_pool(): the worker pool a model used in place is tested in (the studio's).
    on_change(): refresh consumers of the plugin registry after installation or removal."""
    ws = Path(workspace).resolve()
    jobs = Jobs(ws, run=run, fetch=fetch, access=access)
    router = APIRouter()
    router.jobs = jobs

    def reg():
        return registry if registry is not None else rg.load(workspace=ws)

    def plugin(pid):
        p = reg().get(pid) if mf.ID.match(pid) else None
        if p is None:
            raise HTTPException(404, f"There is no plugin {pid}.")
        return p

    @router.get("/api/plugins")
    def list_plugins():
        r = reg()
        from kakapo import hub

        # a runtime does no work of its own: its models are listed, each with what it takes to set up
        rows = []
        for p in r.plugins():
            if p.manifest.runtime is not None:
                continue
            if p.source == "bundled" and p.variant is None and p.manifest.model is not None:
                runtime = r.get(p.manifest.model.runtime)
                if runtime is not None and runtime.variant is not None:
                    continue  # bundled for other systems: here its runtime finds the model on Hugging Face
            row = entry(p, ws, jobs)
            if "separate/1" in p.ops:
                row["stems"] = discovery.capabilities(discovery.inspect(p, ws), "separate/1")["stems"]["value"]
            if in_use and in_use(p):
                row["in_use"] = True
            rows.append(row)
        return {"plugins": rows,
                "problems": [{"folder": x.folder, "id": Path(x.folder).name, "problem": x.message} for x in r.problems],
                "findable": hub.findable(r)}  # the kinds of work a model can be found for on Hugging Face (the model picker)

    @router.get("/api/models/local")
    def local_models(request: Request):
        """Explicit discovery. Cache hits are suggestions only, never automatically selected."""
        from kakapo import models
        from kakapo.runtime import local_weights, weights
        from kakapo.studio import chat_hub

        require_local(request)
        caches = list(dict.fromkeys((models.hf_cache(), models.shared_hf_cache())))
        audio = []
        for p in reg().plugins():
            if chosen := local_weights.target(p, ws):
                w, _ = chosen
                paths = []
                for cache in caches:
                    if snap := weights.snapshot(cache, w.repo, w.revision):
                        if snap.resolve().is_relative_to(cache.resolve()):
                            paths.append(str(snap))
                audio.append(dict(id=p.id, name=p.name, repo=w.repo, paths=paths))
        return {"audio": audio, "chat": chat_hub.cached_models(caches), "offline": local_weights.offline(), **router.local_listing(caches)}

    from kakapo.studio import local_models_api

    local_models_api.mount(router, ws, jobs, reg, require_local=require_local, in_use=in_use, pool=test_pool, budget=budget)

    @router.get("/api/plugins/jobs/{jid}")
    def job(jid: str):
        return jobs.view(jid)

    @router.post("/api/plugins/jobs/{jid}/cancel")
    def cancel(jid: str):
        return jobs.cancel(jid)

    @router.get("/api/plugins/{pid}/licence")
    def licence(pid: str):
        """hf: what must be done on Hugging Face first ({en, zh, url}: agree to the repo's terms, or sign in), or null.
        A licence read from the weights' repo is fetched here once the repo can be read."""
        p = plugin(pid)
        view = su.licence_view(p, ws, access=access, fetch=licence_fetch)
        return {"plugin": p.id, "name": p.name, "weights": p.manifest.licence.weights, "url": p.manifest.licence.url or None,
                "text": view["text"], "hf": view["hf"], "problem": view["problem"], "repo_url": view["repo_url"]}

    @router.post("/api/plugins/{pid}/local-server")
    def local_server(pid: str, body: LocalServer, request: Request):
        from kakapo.runtime import remote_config

        require_local(request)
        p = plugin(pid)
        if p.source != "bundled" or not remote_config.is_local_server(p):
            raise HTTPException(400, "This model does not use a local server on this platform.")
        try:
            if body.port is not None:
                remote_config.check_local(body.port)
            with jobs.lock:
                if jobs.busy(pid):
                    raise HTTPException(409, "Wait for setup to finish.")
                if in_use and remote_config.status(ws, p)["set_up"] and (reason := in_use(p)):
                    raise HTTPException(409, reason)
                if body.port is None:
                    remote_config.remove(ws, pid)
                else:
                    remote_config.set_local(ws, pid, body.port)
                return remote_config.status(ws, p)
        except remote_config.RemoteConfigError as ex:
            raise HTTPException(400, str(ex)) from ex

    @router.post("/api/plugins/{pid}/setup")
    def setup(pid: str, request: Request, body: SetupReq | None = None):
        folder = body.folder if body else None
        if folder is not None:
            require_local(request)
            if not folder.strip() or len(folder) > 4096:
                raise HTTPException(400, "Choose a local model folder.")
        p = plugin(pid)
        if p.variant is None:
            raise HTTPException(400, su.state(p, ws)["next"]["en"])
        if p.variant.network == "loopback":
            raise HTTPException(400, f"Choose Connect local server for {p.name} under Models.")
        options = {}
        if body and body.narrate:
            from kakapo.services import speak

            if prepare_narration is None or not speak.narrates(p):
                raise HTTPException(400, f"{p.name} cannot narrate here.")
            options["prepare_narration"] = prepare_narration
        if before_setup is not None and not jobs.busy(p.id):
            before_setup(p)
        return {"job": jobs.start(p, folder, **options) if folder is not None else jobs.start(p, **options)}

    @router.delete("/api/plugins/{pid}")
    def delete(pid: str, request: Request):
        p = plugin(pid)
        if p.source == "external":
            require_local(request)
            router.detach_local(pid)
            if on_change:
                on_change()
            return {"removed": p.id, "deleted": [], "kept": "external"}
        if jobs.busy(p.id):
            raise HTTPException(409, f"{p.name} is being set up; stop that first.")
        why = in_use(p) if in_use is not None else None
        if why:
            raise HTTPException(409, why)
        try:
            with jobs.lock:
                if setup_running():
                    raise HTTPException(409, "Wait for the current download to finish.")
                gone = su.remove(p, ws)
        except OSError as error:
            raise HTTPException(409, str(error)) from error
        if p.source != "installed":  # bundled with the studio: what was downloaded for it goes, the model stays in the list
            return {"removed": p.id, "deleted": gone, "kept": "listed"}
        linked = plugins_cli.remove_folder(p.folder)  # of a linked plugin only the link goes: the author's folder stays
        if on_change:
            on_change()
        return {"removed": p.id, "deleted": gone + [p.folder], **({"linked_folder_kept": linked} if linked else {})}

    disk = {"sig": None, "view": None, "maintained": None}
    disk_lock = threading.Lock()  # one measurement or one sharing at a time

    def disk_sig():
        out = []
        for f in sh.folders(ws):
            mark = next((m for m in (f / su.DONE, f / "pyvenv.cfg") if m.exists()), f)
            out.append((str(f), mark.stat().st_mtime_ns, tuple(su.env_users(f, ws))))
        # Installing packages can change an existing environment without touching pyvenv.cfg.
        with jobs.lock:
            finished = sum(j["state"] != "running" for j in jobs.jobs.values())
        return finished, tuple(out)

    def disk_view():
        sig = disk_sig()
        if disk["sig"] != sig or disk["view"] is None:
            disk["view"], disk["sig"] = sh.report(ws, reg().plugins()), sig
        return disk["view"]

    @router.get("/api/plugins/disk")
    def get_disk():
        with disk_lock:
            return disk_view()

    def setup_running():
        return any(j["state"] == "running" for j in jobs.jobs.values())

    def share_files():
        result = sh.share(sh.folders(ws))
        disk["view"] = None
        return result

    @router.post("/api/plugins/disk/maintain")
    def maintain_disk():
        with disk_lock:
            view = disk_view()
            sig = disk["sig"]
            if not view["twice"] or sig == disk["maintained"]:
                return view
            with jobs.lock:
                if setup_running():
                    return view
                share_files()
            disk["maintained"] = sig
            return disk_view()

    @router.post("/api/plugins/disk/share")
    def share_disk():
        with disk_lock:
            with jobs.lock:
                if setup_running():
                    raise HTTPException(409, "A plugin is being set up; share the files when that is done.")
                result = share_files()
            return {**result, "disk": disk_view()}

    staging = pu.Staging(ws)
    router.staging = staging

    def stage(zipped, files, *, package=None):
        """Write an upload into a new staging folder and check it; a refused or bad one is not kept."""
        tok, folder = staging.new()
        try:
            n = pu.write_zip(folder, zipped) if zipped is not None else pu.write_files(folder, files)
            root = pu.plugin_root(folder)
            out = add_preview(root, ws, reg())
            if package and package.listing and any(out.get(k) != package.listing[k] for k in ("id", "version", "kind")):
                raise pu.UploadRefused("The plugin manifest does not match the listing. Nothing was added.", 409)
        except OSError as ex:
            pu._rm(folder)
            raise pu.UploadRefused(f"The upload could not be written ({ex.strerror or ex}); nothing was added.") from None
        except BaseException:
            pu._rm(folder)
            raise
        out["files"] = n
        out["token"] = tok if out["ok"] else None
        if out["ok"]:
            staging.keep(tok, folder, root, out["id"], local_only=package is not None)
        else:
            pu._rm(folder)
        return out

    @router.post("/api/plugins/marketplace")
    def market(request: Request):
        require_local(request)
        try:
            return {"plugins": marketplace.listings()}
        except pu.UploadRefused as ex:
            raise HTTPException(ex.status, str(ex)) from None

    @router.post("/api/plugins/add/link")
    def add_link(request: Request, body: PluginLink):
        require_local(request)
        try:
            package = marketplace.download(body.url, body.id, body.sha256)
            out = stage(io.BytesIO(package.data), None, package=package)
            return {**out, "source_url": package.source_url, "sha256": package.sha256, "listed": package.listing is not None}
        except pu.UploadRefused as ex:
            raise HTTPException(ex.status, str(ex)) from None

    @router.post("/api/plugins/add")
    async def add(request: Request):
        choose = "Choose a plugin folder or a .zip of one."
        size = request.headers.get("content-length", "")
        if size.isdigit() and int(size) > pu.MAX_BYTES + pu.MAX_FILES * 1024 + (1 << 20):
            raise HTTPException(413, pu.too_large())
        try:
            form = await request.form(max_files=pu.MAX_FILES + 1, max_fields=pu.MAX_FILES + 10)
        except Exception as ex:  # starlette's own: too many files or fields, or a body that is not a form
            if "Too many" in str(getattr(ex, "detail", "")) + str(ex):
                raise HTTPException(413, pu.too_many()) from None
            raise HTTPException(400, choose) from None
        try:
            zipped = form.get("zip")
            files, paths = form.getlist("files"), [str(x) for x in form.getlist("paths")]
            if zipped is not None and not hasattr(zipped, "file"):
                raise HTTPException(400, choose)
            if zipped is None and (not files or len(paths) != len(files) or any(not hasattr(f, "file") for f in files)):
                raise HTTPException(400, choose)
            try:
                return await run_in_threadpool(stage, zipped.file if zipped is not None else None,
                                               None if zipped is not None else list(zip(paths, (f.file for f in files))))
            except pu.UploadRefused as ex:
                raise HTTPException(ex.status, str(ex)) from None
        finally:
            await form.close()

    @router.post("/api/plugins/add/{tok}/confirm")
    def add_confirm(tok: str, request: Request, body: AddConfirm | None = None):
        x = staging.take(tok)
        if x is None:
            raise HTTPException(404, "That plugin is no longer waiting to be added (it was added or cancelled, or chosen more "
                                     "than an hour ago); choose it again.")
        if x["local_only"]:
            try:
                require_local(request)
            except HTTPException:
                staging.put_back(tok, x)
                raise
        if jobs.busy(x["id"]):
            staging.put_back(tok, x)
            raise HTTPException(409, f"{x['id']} is being set up; stop that first.")
        try:
            m, _ = plugins_cli.install(x["root"], ws, replace=bool(body and body.replace))
        except plugins_cli.AlreadyInstalled as ex:
            staging.put_back(tok, x)  # the sheet may say so, then confirm again with replace
            raise HTTPException(409, f"{ex.manifest.id} is already installed; adding this copy replaces it.") from None
        except plugins_cli.AddRefused as ex:
            pu._rm(x["folder"])
            raise HTTPException(400, _unrooted(str(ex), x["root"])) from None
        except BaseException:
            pu._rm(x["folder"])
            raise
        pu._rm(x["folder"])
        p = rg.load(workspace=ws).get(m.id)  # read again even with a fixed registry: it cannot know the new plugin
        if p is None:
            raise HTTPException(500, f"{m.id} was copied in but could not be loaded.")
        if on_change:
            on_change()
        return entry(p, ws)

    @router.delete("/api/plugins/add/{tok}")
    def add_cancel(tok: str):
        if not staging.discard(tok):
            raise HTTPException(404, "That plugin is no longer waiting to be added.")
        return {"cancelled": tok}

    hub_get = hub_fetch  # the Hugging Face reader; tests give their own

    @router.post("/api/hub/suggest")
    def hub_suggest(body: HubAdvice):
        from kakapo.runtime import metadata_advice

        try:
            return metadata_advice.suggest(body.repo, ws)
        except metadata_advice.AdviceError as exc:
            raise HTTPException(400, str(exc)) from None

    def model_budget():
        from kakapo import memory

        return memory.budget_gb() if budget is None else budget() if callable(budget) else budget

    @router.get("/api/hub/fit")
    def hub_fit(repo: str, task: str = "speech"):
        from kakapo import hub, memory

        return memory.hardware(hub.preview_memory(repo, task, reg(), get=hub_get), model_budget())

    @router.get("/api/hub/search")
    def hub_search(q: str = "", task: str = "speech", limit: int = 20):
        from kakapo import hub, memory
        from kakapo.runtime import local_inspect, remote_config

        r = reg()
        room = model_budget()
        local = {p.id: memory.hardware(p.variant.memory_gb, room, measured=p.variant.measured, server=remote_config.is_service(p))
                 for p in r.plugins() if p.variant and not p.manifest.runtime}
        out = {"runtime": hub.labels(r), "task": task, "searchable": hub.searchable(task, r), "rows": [], "local_hardware": local}
        catalogue = hub.Catalogue(r, task)
        out["matches"] = catalogue.matches(q) if q.strip() else None
        if not out["searchable"] or catalogue.bundled(q):
            return out
        try:
            warnings = []
            rows = hub.search(q, task=task, limit=max(1, min(int(limit), 50)), get=hub_get,
                              installed={p.id for p in r.plugins()}, registry=r, warnings=warnings)
            if warnings:
                out["warning"] = warnings[0]
            for row in rows:
                if catalogue.bundled(row["repo"]):
                    continue
                result = {**row, "capabilities": discovery.from_hub(row), "can_inspect_local": local_inspect.can_inspect(row)}
                if row.get("plugin") in local:
                    result["hardware"] = local[row["plugin"]]
                elif row.get("gated"):
                    result["hardware"] = memory.hardware(None, room)
                out["rows"].append(result)
        except hub.HubError as ex:
            if not out["matches"]:
                raise HTTPException(502, str(ex)) from None
            out["warning"] = str(ex)
        return out

    @router.post("/api/hub/add")
    def hub_add(body: HubAdd):
        from kakapo import hub

        pid = hub.model_id(body.repo, task=body.task, registry=reg())
        if jobs.busy(pid):
            raise HTTPException(409, f"{pid} is being set up; stop that first.")
        try:
            m, _ = hub.add(body.repo, ws, get=hub_get, replace=body.replace, task=body.task)
        except plugins_cli.AlreadyInstalled as ex:
            raise HTTPException(409, f"{ex.manifest.name} is already added.") from None
        except (hub.HubError, plugins_cli.AddRefused) as ex:
            raise HTTPException(400, str(ex)) from None
        p = rg.load(workspace=ws).get(m.id)  # read again even with a fixed registry: it cannot know the new plugin
        if p is None:
            raise HTTPException(500, f"{m.id} was added but could not be loaded.")
        if on_change:
            on_change()
        return entry(p, ws)

    @router.get("/api/capabilities")
    def get_capabilities():
        return capabilities_view(reg(), ws, budget=budget() if callable(budget) else budget)

    @router.get("/api/discovery")
    def get_discovery(op: str | None = None):
        return discovery_view(reg(), ws, op)

    @router.get("/api/discovery/{pid}")
    def get_discovery_one(pid: str):
        from kakapo import config

        if not (mf.ID.fullmatch(pid) and reg().get(pid)) and Path(ws).resolve() == config.workspace().resolve():
            local = next(_local_chat_reports(reg(), pid), None)
            if local:
                return local
        p = plugin(pid)
        return dict(discovery.inspect(p, ws), ready=_ready(p, ws))

    @router.post("/api/discovery/{pid}/check")
    async def check_discovery(pid: str):
        p = plugin(pid)
        if jobs.busy(pid):
            raise HTTPException(409, f"{p.name} is being set up.")
        try:
            rep = await run_in_threadpool(discovery.validate, p, ws)
        except ValueError as ex:
            raise HTTPException(409, str(ex)) from None
        return dict(rep, ready=_ready(p, ws))

    return router


def mount(app, workspace, registry=None, **kw) -> APIRouter:
    """Add the plugin routes to `app` (the studio: plugins_api.mount(app, engine.root)). Returns the router (its `jobs`)."""
    router = make_router(workspace, registry=registry, **kw)
    app.include_router(router)
    return router
