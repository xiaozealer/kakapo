"""Explicitly browse and install local language models, independent of the plugin catalogue."""
from __future__ import annotations

import json
import re
import shutil
import threading
from pathlib import Path

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from kakapo import config, hub, llm_builtin, models
from kakapo.runtime import chat_runtimes, chat_validation, runtime_manager, setup

# A snapshot can contain arbitrary executable files and alternative weight formats.
# Only fetch the root files used by the built-in text runtimes.
DATA = {"config.json", "tokenizer.json", "tokenizer_config.json", "generation_config.json",
        "special_tokens_map.json", "added_tokens.json", "tokenizer.model", "vocab.json", "merges.txt",
        "chat_template.jinja", "model.safetensors.index.json", "LICENSE", "LICENSE.md", "NOTICE"}
WEIGHT = re.compile(r"model(?:-\d+-of-\d+)?\.safetensors")
REPO = r"^[a-zA-Z0-9][\w.-]*/[a-zA-Z0-9][\w.-]*$"


class Snapshot(BaseModel):
    repo: str = Field(pattern=REPO, max_length=200)
    runtime: str | None = Field(default=None, max_length=64)
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")


class RuntimeSetup(BaseModel):
    runtime: str = Field(max_length=64)


class LocalChat(BaseModel):
    folder: str = Field(min_length=1, max_length=4096)


def local_runtime(folder):
    """Inspect metadata only. Never execute code from an imported checkpoint."""
    if not folder.is_absolute() or not config.is_llm_folder(folder):
        raise ValueError("Choose a local folder with config.json, tokenizer.json and safetensors weights.")
    index = folder / "model.safetensors.index.json"
    if index.is_file():
        if index.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("Oversized model shard index.")
        obj = json.loads(index.read_text(encoding="utf-8"))
        mapping = obj.get("weight_map") if isinstance(obj, dict) else None
        if not isinstance(mapping, dict) or not mapping or any(
            not isinstance(name, str) or Path(name).name != name or not name.endswith(".safetensors")
            or not (folder / name).is_file() for name in mapping.values()
        ):
            raise ValueError("The model folder has missing or invalid weight shards.")
    elif any(folder.glob("model-*-of-*.safetensors")):
        raise ValueError("The model folder is missing its shard index.")
    return chat_runtimes.resolve(folder, llm_builtin.engine())


def cached_models(caches):
    """Look in the configured Hub caches only. Do not launch workers or contact the Hub."""
    found = {}
    for cache in caches:
        for folder in sorted(cache.glob("models--*/snapshots/*")):
            repo = folder.parents[1].name[8:].replace("--", "/")
            if not re.fullmatch(REPO, repo):
                continue
            try:
                if not folder.resolve().is_relative_to(cache.resolve()):
                    continue
                runtime = local_runtime(folder)
            except (OSError, ValueError, ImportError, RecursionError):
                continue
            found[str(folder.resolve())] = dict(repo=repo, folder=str(folder), runtime=runtime)
    return list(found.values())


def _target(repo):
    return config.llm_dir() / repo.replace("/", "--")


def _supported(cfg):
    return chat_runtimes.options(cfg, llm_builtin.engine(), inspect_managed=True)


def _inspect(repo, revision=None):
    from huggingface_hub import HfApi, hf_hub_download
    from huggingface_hub.utils import validate_repo_id

    validate_repo_id(repo)
    if not re.fullmatch(REPO, repo):
        raise ValueError("Enter a Hugging Face owner/model ID.")
    info = HfApi().model_info(repo, revision=revision, files_metadata=True, timeout=20)
    if not re.fullmatch(r"[a-f0-9]{40}", info.sha or "") or (revision and info.sha != revision):
        raise ValueError("Unable to confirm the model revision.")
    files = {f.rfilename: f.size for f in info.siblings if f.rfilename in DATA or WEIGHT.fullmatch(f.rfilename)}
    if not {"config.json", "tokenizer.json"} <= files.keys() or not any(WEIGHT.fullmatch(n) for n in files):
        raise ValueError("This runtime needs config.json, tokenizer.json and model safetensors. "
                         "For a GGUF repository, look for a safetensors or MLX version instead.")
    if any(size is None or size < 0 for size in files.values()) or files["config.json"] > 2**20:
        raise ValueError("Cannot verify the model file sizes.")
    config_file = hf_hub_download(repo, "config.json", revision=info.sha, cache_dir=config.hub_dir())
    cfg = chat_runtimes.metadata(Path(config_file))
    runtimes = _supported(cfg)
    if len([f for f in files if WEIGHT.fullmatch(f)]) > 1 and "model.safetensors.index.json" not in files:
        raise ValueError("This model has multiple weight files without a shard index.")
    licence = next((tag[8:] for tag in info.tags or () if tag.startswith("license:")), "")
    chat = "chat_template.jinja" in files
    if not chat and 0 < files.get("tokenizer_config.json", 0) <= 2**21:
        tokenizer = hf_hub_download(repo, "tokenizer_config.json", revision=info.sha, cache_dir=config.hub_dir())
        chat = bool(json.loads(Path(tokenizer).read_text(encoding="utf-8")).get("chat_template"))
    folder = _target(repo)
    installed = config.is_llm_folder(folder)
    runtime = chat_runtimes.label(folder) if installed else None
    from kakapo.runtime import chat_discovery

    report = chat_discovery.preview(repo, info.sha, cfg, runtimes, chat)
    return dict(repo=repo, revision=info.sha, size=sum(files.values()), licence=licence, chat=chat, discovery=report,
                installed=installed, folder=str(folder) if installed else None, runtime=runtime or runtimes[0], runtimes=runtimes), files


def _search(query):
    from huggingface_hub import HfApi

    if repo := hub.repo_name(query):
        return [repo]
    # Keep text-generation candidates even when popular unrelated hits dominate.
    # Missing tags and unsupported formats affect ranking, never discovery.
    api = HfApi()
    candidates = {}
    for filters in ({}, {"pipeline_tag": "text-generation"}):
        for m in api.list_models(search=query, sort="downloads", limit=40, **filters):
            if re.fullmatch(REPO, m.id):
                candidates.setdefault(m.id.casefold(), m)
    mac = llm_builtin.engine() == "mlx"

    def rank(m):
        gguf = m.library_name == "gguf" or "gguf" in m.id.lower()
        return (gguf, "conversational" not in (m.tags or ()), mac and m.library_name != "mlx")

    return [m.id for m in sorted(candidates.values(), key=rank)]


def _lookup(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception as exc:
        # Remote error bodies may contain credentials or signed URLs.
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (401, 403, 404):
            raise HTTPException(400, "Check the repository ID, access terms and local Hugging Face sign-in.") from None
        raise HTTPException(502, "Cannot read the model from Hugging Face. Check your connection and try again.") from None


def _written(stage, files):
    """Approximate bytes saved between Hub polling ticks, including in-flight Xet writes."""
    total = 0
    partials = (stage / ".cache/huggingface/download").glob("*.incomplete")
    for path in [*(stage / name for name in files), *partials]:
        try:
            stat = path.stat()
        except OSError:  # atomic rename or cancellation while sampling
            continue
        # A sparse file may already have the final logical length.
        total += min(stat.st_size, stat.st_blocks * 512) if hasattr(stat, "st_blocks") else stat.st_size
    return total


class Download:
    """At most one active transfer in this Studio. A closed sheet can reconnect."""
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"state": "idle"}
        self.stop = threading.Event()
        self.progress = None
        self.meter = None  # setup.Meter of the download phase: its rate and time left

    def start(self, snap, before_download):
        with self.lock:
            if self.state["state"] == "running":
                raise HTTPException(409, "Another language model is downloading.")
            if isinstance(snap, Snapshot):
                before_download()
            self.stop.clear()
            if isinstance(snap, RuntimeSetup):
                self.state = dict(state="running", phase="setup", runtime=snap.runtime)
            else:
                self.state = dict(state="running", repo=snap.repo, revision=snap.revision)
            threading.Thread(target=self._run, args=(snap,), daemon=True).start()
            return self.state.copy()

    def _run(self, snap):
        try:
            if isinstance(snap, RuntimeSetup):
                chat_runtimes.prepare(snap.runtime, self.stop.is_set)
                if self.stop.is_set():
                    raise setup.Stopped()
                result = dict(state="done")
            else:
                result = self._download(snap)
        except setup.Stopped:
            result = dict(state="stopped")
        except ValueError as error:
            result = dict(state="error", error=str(error))
        except Exception:
            result = dict(state="error", error="Setup failed. Check repository access, disk space and network, then retry.")
        with self.lock:
            self.progress = self.meter = None
            self.state.update(result)

    def _download(self, snap):
        info, files = _inspect(snap.repo, snap.revision)
        if snap.runtime is not None:
            if snap.runtime not in info["runtimes"]:
                raise ValueError("This runtime cannot load the selected revision.")
            info["runtime"] = snap.runtime
        target = _target(snap.repo)
        stage = target.parent.parent / ".chat-downloads" / target.name / snap.revision
        stage.mkdir(parents=True, exist_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            raise ValueError("This model folder already exists.")
        if shutil.disk_usage(stage).free < sum(size for n, size in files.items() if not (stage / n).is_file()):
            raise ValueError("Not enough free disk space for this model.")
        if self.stop.is_set():
            raise setup.Stopped()
        if info["runtime"] in runtime_manager.chat_runtimes():
            with self.lock:
                self.state.update(phase="setup", runtime=info["runtime"])
            chat_runtimes.prepare(info["runtime"], self.stop.is_set)
        if self.stop.is_set():
            raise setup.Stopped()
        with self.lock:
            self.state.update(phase="download", size=info["size"])
            self.progress = stage, tuple(files)
            self.meter = setup.Meter(info["size"])

        def fetch(names):
            if self.stop.is_set():
                raise setup.Stopped()
            cmd = models.download_command(dict(weights=("dir", snap.repo, lambda: stage, [], names),
                                               revision=snap.revision))
            setup.run_command(cmd, self.stop.is_set)
            if self.stop.is_set():
                raise setup.Stopped()
            if any(not (stage / n).is_file() or (stage / n).stat().st_size != files[n] for n in names):
                raise ValueError("Incomplete download. Retry to resume.")

        # Check the exact revision with its selected runtime before fetching the large shards.
        weights = [n for n in files if WEIGHT.fullmatch(n)]
        fetch([n for n in files if n in DATA])
        index = stage / "model.safetensors.index.json"
        if index.exists() and not set(json.loads(index.read_text())["weight_map"].values()) <= set(weights):
            raise ValueError("The model refers to missing weight shards.")
        with self.lock:
            self.state.update(phase="validate")
        chat_validation.check(stage, info["runtime"])
        with self.lock:
            self.state.update(phase="download")
        fetch(weights)
        (stage / ".voice-source.json").write_text(json.dumps({k: v for k, v in info.items() if k != "discovery"}))
        stage.rename(target)
        return dict(state="done", folder=str(target))

    def status(self, cancel=False):
        with self.lock:
            if cancel and self.state["state"] == "running":
                self.stop.set()
            state, progress, meter = self.state.copy(), self.progress, self.meter
        from kakapo.runtime.progress import snapshot

        if progress and not cancel:
            state["downloaded"] = min(state["size"], _written(*progress))
        if state["state"] != "running":
            state["progress"] = snapshot(state["state"])
        elif progress and meter and not cancel and state.get("phase") == "download":
            state["progress"] = meter.snap("download", state["downloaded"])
        else:  # "setup" of a runtime, "validate" of the files, or reading the repo before either: no measure of them
            state["progress"] = snapshot(state.get("phase") or "inspect")
        return state


def mount(app, before_download):
    job = Download()

    @app.post("/api/chat-hub/local")
    def local(body: LocalChat, request: Request):
        from kakapo.studio.plugins_api import require_local

        require_local(request)
        try:
            folder = Path(body.folder).expanduser()
            runtime = local_runtime(folder)
            chat_validation.check(folder, runtime)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except (OSError, RuntimeError, ImportError):
            raise HTTPException(400, "Check the local model path and installed runtimes.") from None
        return {"folder": str(folder), "runtime": runtime}

    @app.get("/api/chat-hub/search")
    def search(q: str):
        return _lookup(_search, q.strip()[:200]) if q.strip() else []

    @app.get("/api/chat-hub/inspect")
    def inspect(repo: str):
        from kakapo import memory

        info, files = _lookup(_inspect, repo)
        weights = [size for name, size in files.items() if WEIGHT.fullmatch(name)]
        need = llm_builtin.estimate_gb(sum(weights)) if weights and all(weights) else None
        return {**info, "hardware": memory.hardware(need, memory.budget_gb())}

    @app.post("/api/chat-hub/download")
    def download(body: Snapshot):
        return job.start(body, before_download)

    @app.post("/api/chat-hub/setup")
    def setup_runtime(body: RuntimeSetup):
        if body.runtime not in runtime_manager.chat_runtimes() or not any(
                chat_runtimes.label(path) == body.runtime for path in config.llm_folders()):
            raise HTTPException(400, "Choose a runtime used by a local model.")
        return job.start(body, before_download)

    @app.get("/api/chat-hub/status")
    def status():
        return job.status()

    @app.post("/api/chat-hub/stop")
    def stop():
        return job.status(cancel=True)

    return job
