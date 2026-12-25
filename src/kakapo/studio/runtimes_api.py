"""Settings › Runtimes: list, check, install, activate, pin, roll back and remove runtime versions
(runtime/runtime_manager.py). Every change is a request from the user; reading the list never contacts a source.

One long job at a time (install, activate, roll back), with progress, cancel and retry, as the chat hub's transfer."""
from __future__ import annotations

import re
import threading
from contextlib import nullcontext
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from kakapo import config, llm_builtin
from kakapo.runtime import files, native_discovery, registry, runtime_plugins, runtime_sources, setup, worker_envs
from kakapo.runtime import runtime_manager as rm

RUNTIME = r"^[a-z][a-z0-9-]{1,31}$"
VERSION = r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,79}$"


class RuntimeReq(BaseModel):
    runtime: str = Field(pattern=RUNTIME)


class RuntimeFilesReq(BaseModel):
    runtime: str = Field(pattern=r"^[a-z][a-z0-9.-]{1,79}$")
    versions: list[str] = Field(min_length=1)


class VersionReq(RuntimeReq):
    version: str = Field(pattern=VERSION)


class InstallReq(RuntimeReq):
    channel: str = Field(pattern=r"^(stable|latest|experimental)$")
    version: str | None = Field(default=None, pattern=VERSION)
    commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    activate: bool = False


class PinReq(RuntimeReq):
    folder: str = Field(max_length=4096)
    version: str | None = Field(default=None, pattern=VERSION)


def _loaded_env():
    """A fallback may be running in a different environment than the selection."""
    state = llm_builtin._STATE
    worker = state.get("model")
    if state.get("engine") != "worker" or not worker or not worker.loaded:
        return None
    # Resolve the environment, not the interpreter symlink to the base Python.
    return Path(worker.command[0]).parent.parent.resolve()


def manager():
    return rm.studio_manager()


class Job:
    """The one running change, as {state, kind, runtime, phase, log}; a closed sheet can reconnect."""

    def __init__(self):
        self.lock = threading.RLock()
        self.state = {"state": "idle"}
        self.stop = threading.Event()
        self.last = None

    def start(self, kind, params, work):
        with self.lock:
            if self.state["state"] == "running":
                raise HTTPException(409, "Another runtime change is running.")
            self.stop.clear()
            self.last = (kind, params, work)
            self.state = dict(state="running", kind=kind, phase="start", log=[], **params)
            threading.Thread(target=self._run, args=(work,), daemon=True).start()
            return self.status()

    def _say(self, line):
        with self.lock:
            self.state["log"] = (self.state.get("log", []) + [line[-200:]])[-6:]

    def _phase(self, phase):
        with self.lock:
            self.state["phase"] = phase

    def _run(self, work):
        try:
            result = dict(state="done", result=work(self.stop.is_set, self._say, self._phase))
        except rm.Stopped:
            result = dict(state="stopped")
        except (ValueError, runtime_sources.SourceError) as exc:  # LockRejected is a ValueError
            result = dict(state="error", error=str(exc))
            if isinstance(exc, rm.KeepsListening):  # the page words it and offers to keep the model where it is
                result.update(code=exc.code, folder=exc.folder, label=exc.label, keep=exc.keep)
        except RuntimeError as exc:
            # A failed command: its last lines say why (no network, no disk, a package that would not build).
            tail = str(exc).strip().splitlines()[-1:] or ["unknown"]
            result = dict(state="error", error=f"The installation failed: {tail[0][:200]}")
        except Exception:
            result = dict(state="error", error="The runtime change failed. Check disk space and network, then retry.")
        with self.lock:
            self.state.update(result)

    def status(self):
        with self.lock:
            return dict(self.state, log=list(self.state.get("log", [])))

    def clear(self):
        """Forget a finished job once a later change is made, so its result is not shown as current."""
        with self.lock:
            if self.state["state"] != "running":
                self.state = {"state": "idle"}

    def cancel(self):
        with self.lock:
            if self.state["state"] == "running":
                self.stop.set()
        return self.status()

    def retry(self):
        with self.lock:
            last, state = self.last, self.state["state"]
        if last is None or state not in ("error", "stopped"):
            raise HTTPException(400, "There is nothing to retry.")
        return self.start(*last)


def _result(runtime, vid, validation=None):
    """What a finished job reports: the version id, the label people know it by, and how it was validated."""
    label = (rm.installs(runtime).get(vid) or {}).get("label") or vid
    out = dict(version=vid, label=label)
    if validation is not None:
        out["validation"] = validation
    return out


def _call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except runtime_sources.SourceError as exc:
        raise HTTPException(502, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _providers(reg=None):
    """Only bundled manifests may supply executable downloads. Clients send IDs."""
    return {p.id: p for p in (reg or registry.load(workspace=config.workspace())).programs()
            if p.source == "bundled" and p.variant and p.variant.weights
            and all(w.files and not w.owner and not w.store for w in p.variant.weights)}


def _consumers(runtime, reg=None):
    def uses(plugin):
        v = plugin.variant
        if runtime.startswith("worker."):
            return v.env == runtime.removeprefix("worker.")
        if runtime in rm.CATALOG:
            return runtime_plugins.runtime_id(plugin) == runtime
        return v.runtime == runtime or getattr(plugin.manifest.model, "runtime", None) == runtime

    return [p for p in (reg or registry.load(workspace=config.workspace())).plugins() if p.variant and uses(p)]


def _programs():
    reg = registry.load(workspace=config.workspace())
    result = []
    for plugin in _providers(reg).values():
        folders = setup.weights_paths(plugin)
        downloads = plugin.variant.weights
        result.append(dict(id=plugin.id, name=plugin.name, version=plugin.manifest.version,
                           installed=setup.weights_ready(plugin), paths=[folders[w.name] for w in downloads],
                           models=[p.name for p in _consumers(plugin.id, reg) if any(x.exists() for x in setup.owned_paths(p))],
                           bytes=sum(files.on_disk(folders[w.name], w.files) for w in downloads)))
    for key, worker in worker_envs.environments().items():
        if not _consumers(key, reg) and not worker.folder.exists():
            continue  # none of its models runs on this computer
        result.append(dict(id=key, name=worker_envs.NAMES[worker.key], worker=True, version=worker.version,
                           installed=worker.installed(), present=worker.folder.exists(), paths=[str(worker.folder)],
                           models=[p.name for p in _consumers(key, reg) if setup.weights_ready(p)], bytes=0))
    return result


def _install_program(plugin, stopped, say, progress):
    folders = setup.weights_paths(plugin)
    progress("install")
    try:
        for w in plugin.variant.weights:
            files.fetch(folders[w.name], w.files, should_stop=stopped, log=say)
    except files.Stopped:
        raise rm.Stopped() from None
    progress("verify")
    if not setup.weights_ready(plugin):
        raise ValueError("The runtime download did not match the verified build.")
    return {"version": plugin.manifest.version, "label": plugin.manifest.version}


def mount(app, make=manager, *, guard=nullcontext, retire=None):
    job = Job()

    def listing():
        view = rm.view()
        state = rm.load_state()
        for runtime in view["runtimes"]:
            if native_discovery.native(runtime["id"]):
                for version in runtime["versions"]:
                    version["discovery"] = native_discovery.summary(runtime["id"], version["id"], state)
        return dict(view, job=job.status(), programs=_programs())

    @app.get("/api/runtimes")
    def runtimes():
        return listing()

    @app.post("/api/runtimes/program")
    def program(body: RuntimeFilesReq):
        if worker := worker_envs.environments().get(body.runtime):
            if body.versions != [worker.version]:
                raise HTTPException(409, "Refresh the runtime list first.")
            return job.start("install", dict(runtime=body.runtime, version=worker.version), worker.install)
        plugin = _providers().get(body.runtime)
        if not plugin or body.versions != [plugin.manifest.version]:
            raise HTTPException(400, "Choose a verified runtime build for this computer.")
        return job.start("install", dict(runtime=plugin.id, version=plugin.manifest.version),
                         lambda *args: _install_program(plugin, *args))

    @app.post("/api/runtimes/check-all")
    def check_all():
        from concurrent.futures import ThreadPoolExecutor

        current = listing()
        targets = [r["id"] for r in current["runtimes"] if "check" in r["actions"] and r["versions"]]
        programs = {p["id"]: p for p in current["programs"] if p["installed"] and not p.get("worker")}
        mgr = make()

        def inspect(key):
            try:
                if key in programs:
                    provider = _providers()[key]
                    url = provider.variant.weights[0].files[0].url
                    repo = re.match(r"https://github[.]com/([^/]+/[^/]+)/releases/download/", url)
                    if not repo:
                        raise ValueError("No supported release source.")
                    return {"latest": mgr.sources.latest_tag(repo[1])}
                mgr.check(key)
                return {}
            except ValueError as exc:
                return {"error": str(exc)}

        keys = [*targets, *programs]
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = dict(zip(keys, pool.map(inspect, keys)))
        return dict(listing(), checks=results)

    @app.post("/api/runtimes/uninstall")
    def uninstall(body: RuntimeFilesReq):
        with guard(), job.lock:
            if job.state["state"] == "running":
                raise HTTPException(409, "Wait for the runtime change to finish.")
            plugin = _providers().get(body.runtime)
            if plugin and body.versions != [plugin.manifest.version]:
                raise HTTPException(409, "Refresh the runtime list first.")
            worker = worker_envs.environments().get(body.runtime)
            if worker and body.versions != [worker.version]:
                raise HTTPException(409, "Refresh the runtime list first.")
            if not plugin and not worker and (body.runtime not in rm.CATALOG or not rm.manageable(body.runtime)):
                raise HTTPException(400, "Unknown runtime.")
            if retire:
                retire(body.runtime, _consumers(body.runtime))
            try:
                if worker:
                    _call(worker.remove)
                elif plugin:
                    setup.remove(plugin, weights_only=True)
                    if any(path.exists() for path in setup.owned_paths(plugin)):
                        raise HTTPException(409, "Some runtime files remain. Refresh and try again.")
                else:
                    _call(make().uninstall, body.runtime, body.versions, loaded_env=_loaded_env())
            except OSError as exc:
                raise HTTPException(409, "Cannot remove runtime files. Check folder permissions.") from exc
            job.clear()
        return listing()

    @app.post("/api/runtimes/check")
    def check(body: RuntimeReq):
        _call(make().check, body.runtime)
        job.clear()
        return listing()

    @app.post("/api/runtimes/install")
    def install(body: InstallReq):
        _call(rm.runtime_spec, body.runtime)
        if not rm.manageable(body.runtime):
            raise HTTPException(400, "This runtime is set up with each model and cannot be changed here.")

        def work(stopped, say, progress):
            m = make()
            vid = m.install(body.runtime, body.channel, body.version, body.commit, stopped=stopped, say=say,
                            progress=progress)
            if body.activate:
                return _result(body.runtime, vid, m.activate(body.runtime, vid, stopped=stopped, say=say,
                                                             progress=progress))
            return _result(body.runtime, vid)

        return job.start("install", dict(runtime=body.runtime, channel=body.channel,
                                         version=body.version or body.commit or ""), work)

    @app.post("/api/runtimes/activate")
    def activate(body: VersionReq):
        _call(rm.runtime_spec, body.runtime)

        def work(stopped, say, progress):
            return _result(body.runtime, body.version, make().activate(body.runtime, body.version, stopped=stopped,
                                                                       say=say, progress=progress))

        return job.start("activate", dict(runtime=body.runtime, version=body.version), work)

    @app.post("/api/runtimes/rollback")
    def rollback(body: RuntimeReq):
        _call(rm.runtime_spec, body.runtime)

        def work(stopped, say, progress):
            validation = make().rollback(body.runtime, stopped=stopped, say=say, progress=progress)
            return _result(body.runtime, rm.active_version(body.runtime), validation)

        return job.start("rollback", dict(runtime=body.runtime), work)

    @app.post("/api/runtimes/pin")
    def pin(body: PinReq):
        if job.status()["state"] == "running":
            raise HTTPException(409, "Wait for the runtime change to finish.")
        if body.version is None:
            _call(make().pin, body.folder, body.runtime, None)
            job.clear()
            return listing()
        _call(rm.runtime_spec, body.runtime)

        def work(stopped, say, progress):
            make().pin(body.folder, body.runtime, body.version, stopped=stopped, say=say, progress=progress)
            return dict(_result(body.runtime, body.version), pinned=body.folder)

        # Pinning runs the model on that version first, so it is a job like an activation.
        return job.start("pin", dict(runtime=body.runtime, version=body.version), work)

    @app.post("/api/runtimes/probe")
    def probe(body: VersionReq):
        if job.status()["state"] == "running":
            raise HTTPException(409, "Wait for the runtime change to finish.")
        if native_discovery.native(body.runtime):
            if body.version not in rm.installs(body.runtime):
                raise HTTPException(400, "This version is not installed.")
            _call(native_discovery.refresh, body.runtime, body.version)
        elif _call(rm.is_plugin_runtime, body.runtime):
            raise HTTPException(400, "This runtime cannot check model architectures.")
        else:
            _call(make()._check_models, body.runtime, body.version)
        job.clear()
        return listing()

    @app.post("/api/runtimes/remove")
    def remove(body: VersionReq):
        if job.status()["state"] == "running":
            raise HTTPException(409, "Wait for the runtime change to finish.")
        _call(make().remove, body.runtime, body.version, loaded_env=_loaded_env())
        job.clear()  # a result about the removed version (or any earlier one) is no longer current
        return listing()

    @app.get("/api/runtimes/job")
    def status():
        return job.status()

    @app.post("/api/runtimes/cancel")
    def cancel():
        return job.cancel()

    @app.post("/api/runtimes/retry")
    def retry():
        return job.retry()

    @app.get("/api/runtimes/offers")
    def offers(repo: str):
        """Versions that could run a model being added whose architecture the active versions cannot load. Reads the
        model's config.json at its current commit (as inspecting it does); installs nothing."""
        from kakapo.runtime import chat_runtimes
        from kakapo.studio import chat_hub

        if not re.fullmatch(chat_hub.REPO, repo):
            raise HTTPException(400, "Enter a Hugging Face owner/model ID.")

        def read():
            from huggingface_hub import HfApi, hf_hub_download

            revision = HfApi().model_info(repo, timeout=20).sha
            if not re.fullmatch(r"[a-f0-9]{40}", revision or ""):
                raise ValueError("Unable to confirm the model revision.")
            path = hf_hub_download(repo, "config.json", revision=revision, cache_dir=config.hub_dir())
            return make().offers(chat_runtimes.metadata(Path(path)))

        return chat_hub._lookup(read)

    return job
