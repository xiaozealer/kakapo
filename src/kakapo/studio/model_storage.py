"""On-demand inventory of downloaded weights. Removal accepts only IDs from a freshly built inventory."""
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from kakapo import config, llm, llm_builtin, llm_providers, models, portable
from kakapo.runtime import registry, setup
from kakapo.services import speak, steps
from kakapo.settings import WorkspaceSettings
from kakapo.storage import read_json
from kakapo.studio import chat_hub


@dataclass
class Item:
    name: str
    kind: str
    paths: list[Path]
    blocked: str = ""
    plugin: registry.Plugin | None = None
    repo: str = ""
    roles: tuple = ()

    def delete(self, workspace):
        if self.blocked:
            raise HTTPException(409, "This folder is managed outside Studio.")
        models.require_removable(self.paths)
        if self.plugin:
            setup.remove(self.plugin, workspace, weights_only=True)
        elif self.kind == "leftovers":
            models.collect_blobs(self.paths)
        elif self.kind == "cache":
            models.remove_cache(self.repo)
        elif self.kind in ("chat", "local", "partial"):
            models.remove_folder(self.paths[0])
        else:
            raise HTTPException(409, "This folder is managed outside Studio.")


def _files(paths):
    """Count files once, including Hub's second level of links, never following directory links."""
    store = config.hub_dir() / "blobs"
    for path in paths:
        if portable.is_link(path) or path.is_file():
            yield path
            continue
        for root, dirs, names in os.walk(path):
            if portable.WINDOWS:
                dirs[:] = [d for d in dirs if not portable.is_link(Path(root) / d)]
            for name in names:
                file = Path(root) / name
                if not file.is_symlink():
                    yield file
                elif file.parent.name == "blobs" and file.parent.parent.parent == config.hub_dir():
                    target = file.resolve()
                    if target.parent.parent == store and target.is_file():
                        yield target


def _measure(paths):
    files = {}
    for path in _files(paths):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        files[stat.st_dev, stat.st_ino] = stat.st_size
    return files


def _chat_source(folder):
    try:
        info = read_json(folder / ".voice-source.json", {})
    except (OSError, ValueError):
        return ""
    repo = info.get("repo") if isinstance(info, dict) else None
    if (isinstance(repo, str) and re.fullmatch(chat_hub.REPO, repo)
            and chat_hub._target(repo) == folder and (folder / models.DONE_MARK).is_file()):
        return repo
    return ""


def inventory(workspace, speech):
    root, hub = config.models_dir(), config.hub_dir()
    plugins = registry.load(workspace=workspace).plugins()
    repos = {w.repo for p in plugins for v in p.manifest.variants for w in v.weights if w.repo}
    choice = llm_providers.chosen()
    director = config.llm_path()
    folders = {"director": director, "assistant": llm_providers.folder() if choice else director,
               "reviewer": config.reviewer_path(), "loaded": llm.loaded_path() or llm_builtin.loaded_path()}
    saved = WorkspaceSettings(workspace).read()
    assigned = saved.get("steps") or {}
    listed = set()
    rows, actions, total = [], {}, {}
    can_remove = models.removal_check()

    def add(item):
        files = _measure(item.paths)
        size = sum(files.values())
        if not size or (item.kind == "cache" and size < 1_000_000):
            return  # Hub also holds small config-only probes for search results
        paths = [str(p) for p in item.paths]
        locations = {path.resolve() for path in item.paths}
        roles = [role for role, folder in folders.items() if folder and Path(folder).resolve() in locations]
        if p := item.plugin:
            if speak.narrates(p) and speak.model_id(p) == speech:
                roles.append("speech")
            if choice and choice.kind == "plugin" and choice.target == p.id:
                roles.append("assistant")
            roles += [f"step/{key}" for key, pid in assigned.items() if pid == p.id]
        item.roles = tuple(roles)
        if not all(map(can_remove, item.paths)):
            item.blocked = "external"
        key = hashlib.sha256(repr((item.kind, item.name, paths, sorted(files.items()), roles)).encode()).hexdigest()
        total.update(files)
        actions[key] = item
        rows.append(dict(id=key, name=item.name, kind=item.kind, paths=paths, bytes=size, blocked=item.blocked,
                         roles=roles, plugin=item.plugin.id if item.plugin else None))

    for p in plugins:
        if p.manifest.runtime is not None:
            continue  # Executables belong in Settings > Runtimes, even when stored under models/plugins.
        paths = [Path(x) for x in setup.kept_paths(p)] + setup.owned_paths(p, workspace)
        listed.update(paths)
        present = [path for path in paths if path.exists()]
        if present:
            add(Item(p.name, "plugin", present, plugin=p))

    for folder in config.llm_folders():
        if folder not in listed:
            local = folder.parent == config.llm_dir().resolve() and not config.llm_dir().is_symlink()
            source = _chat_source(folder) if local else ""
            add(Item(source or config.llm_label(folder), "chat" if source else "local", [folder], "" if local else "external", repo=source))

    for stage in (root / ".chat-downloads").glob("*--*"):
        if stage.is_dir() and not portable.is_link(stage) and re.fullmatch(chat_hub.REPO, stage.name.replace("--", "/")):
            add(Item(stage.name, "partial", [stage]))

    # A cache left by a removed model may also be used by a local plugin or another backend.
    if hub == root / "hub" and not portable.is_link(hub):
        for path in sorted(hub.glob("models--*")):
            if path in listed or portable.is_link(path) or not path.is_dir():
                continue
            repo = path.name.removeprefix("models--").replace("--", "/")
            if re.fullmatch(chat_hub.REPO, repo) and models.cache_folder(repo) == path:
                add(Item(repo, "cache", [path], "shared" if repo in repos else "", repo=repo))
        unused = sorted(models.unused_blobs(can_remove))
        if unused:
            add(Item("Hugging Face", "leftovers", unused))

    previous = [repo for repo in saved.get("removed_chat_models", []) if isinstance(repo, str)
                and re.fullmatch(chat_hub.REPO, repo) and not chat_hub._target(repo).exists()]
    return dict(rows=sorted(rows, key=lambda r: -r["bytes"]), bytes=sum(total.values()), previous=previous), actions


class Removal(BaseModel):
    id: str
    confirm_roles: bool = False
    confirm_folder: bool = False


def _remove(item, engine):
    """Retire idle workers, then clear only choices that used the removed download."""
    if item.plugin:
        pools = (steps.pool(), engine.speech.pool)
        if any(pool.runs(item.plugin) for pool in pools):
            raise HTTPException(409, "This model is processing a request.")
        for pool in pools:
            pool.stop(item.plugin)
    if "loaded" in item.roles:
        llm.unload()
    item.delete(engine.root)
    if not item.roles and item.kind != "chat":
        return
    with WorkspaceSettings(engine.root).edit() as saved:
        if item.kind == "chat":
            saved["removed_chat_models"] = sorted(set(saved.get("removed_chat_models", [])) | {item.repo})
        for role, key in (("director", "llm_path"), ("reviewer", "reviewer_path"), ("assistant", "assistant"), ("speech", "speech")):
            if role in item.roles:
                os.environ.pop("KAKAPO_" + key.upper(), None)
                saved.pop(key, None)
        for role in item.roles:
            if role.startswith("step/"):
                saved.get("steps", {}).pop(role[5:], None)
    if item.plugin:
        steps.refresh()
        engine.speech.refresh()
    if "speech" in item.roles:
        # The engine always has a preferred narrator, even before the first download.
        engine.set_version(config.speech_model())


def mount(app, engine, selecting, jobs, chat):
    @app.get("/api/models/storage")
    def storage():
        return inventory(engine.root, engine.version)[0]

    @app.post("/api/models/storage/remove")
    def remove(body: Removal):
        # Same lock order as chat download -> pin_director. Prevent setup and role changes during deletion.
        with chat.lock, selecting, jobs.lock:
            if chat.state["state"] == "running" or any(j["state"] == "running" for j in jobs.jobs.values()) or engine.lock.locked():
                raise HTTPException(409, "Wait for the current download or generation to finish.")
            before, actions = inventory(engine.root, engine.version)
            item = actions.get(body.id)
            if not item or item.blocked:
                raise HTTPException(409, "Model changed, in use or managed elsewhere. Refresh the list.")
            if (item.roles and not body.confirm_roles) or (item.kind == "local" and not body.confirm_folder):
                raise HTTPException(409, "Confirm removing the selected model and its files.")
            try:
                _remove(item, engine)
            except OSError as error:
                raise HTTPException(409, str(error)) from error
            after, _ = inventory(engine.root, engine.version)
            if any(os.path.lexists(p) for p in item.paths):
                raise HTTPException(409, "Some files remain. Refresh the list to check their status.")
            return dict(**after, removed_bytes=max(0, before["bytes"] - after["bytes"]))
