"""Model selection and the plugin lifecycle share one view of the active speech and chat models."""

import os
import threading
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from kakapo import config, director_profile, llm, llm_builtin, llm_providers, memory
from kakapo import models as catalog
from kakapo import narrators as narrator_options
from kakapo.runtime import chat_discovery, chat_runtimes
from kakapo.settings import WorkspaceSettings
from kakapo.studio import chat_hub, model_options_api, model_storage, plugins_api, runtimes_api


class ModelReq(BaseModel):
    speech: str | None = None  # catalogue speech id or plugin id
    llm: str | None = None  # the chat model's folder
    reviewer: str | None = None  # local folder, or "" to follow the Director
    assistant: str | None = None  # what holds the assistant's conversation (llm_providers); "" follows the chat model
    local_translation: bool | None = None  # the Director's local model may draft translations (config.local_translation)


class LlmReq(BaseModel):
    path: str  # folder of the chat model (Hugging Face or MLX format)


def _folder_option(folder, active):
    """Summarize local weights without loading a model or traversing its caches."""
    size = None
    try:
        if config.is_llm_folder(folder):
            size = llm_builtin.weight_bytes(folder)
    except OSError:
        pass  # Keep a saved selection visible even if its drive is offline.
    option = {"id": str(folder), "label": config.llm_label(folder), "loaded": active == folder.resolve(), "weight_bytes": size}
    if runtime := chat_runtimes.label(folder):
        option["runtime"] = runtime
        if not chat_runtimes.ready(runtime, folder):
            option["needs_setup"] = True
    return option


def _test_chat(folder):
    """One bounded local generation. The offered tool has no implementation or dispatcher."""
    identity = director_profile.identity(folder)
    if not identity or llm_builtin.problem(folder):
        raise HTTPException(400, "Check the model files and set up its runtime first.")
    tools = [dict(type="function", function=dict(name="studio_test", description="Confirm readiness.",
                  parameters={"type": "object", "properties": {}, "additionalProperties": False}))]
    options = dict(path=folder, expected=identity, max_tokens=256, timeout=120, thinking=False)
    try:
        if not llm_builtin.loaded_for(folder):
            memory.make_room("llm", llm_builtin.need_gb(folder))
        prompt = [dict(role="user", content="Call studio_test once with no arguments. If unavailable, reply OK.")]
        reply = llm_builtin.complete(prompt, None, tools=tools, **options)
        if reply is NotImplemented:  # The runtime declined tools before generating any tokens.
            text, usage = llm_builtin.complete("Reply with just OK.", None, **options)
            if usage.get("completion_tokens", 0) >= options["max_tokens"]:
                raise ValueError("Incomplete reply")
        elif calls := reply.get("tool_calls"):
            if not chat_discovery.valid_proposal(calls, tools):
                raise ValueError("Invalid proposal")
            return {"tools": True}
        else:
            text = reply.get("content")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("No reply")
        return {"tools": False}
    except TimeoutError:
        raise HTTPException(504, "The model timed out. Free some memory and retry.") from None
    except Exception:
        raise HTTPException(422, "No usable reply. Check the model files and runtime version, then retry.") from None


def mount(app, engine, *, on_plugins_changed=None):
    """Register model and plugin endpoints for the same live engine and workspace."""
    model_options_api.mount(app, engine.root)
    settings = WorkspaceSettings(engine.root)
    selecting = threading.RLock()
    pending_narrator = None

    def speech_choices(reg=None):
        """The chapter's speech models: every speak/1 plugin here that can narrate, bundled or added (read again on each
        call, so one just added is listed), in their [catalogue] order (services/speak.choices)."""
        from kakapo.runtime import registry
        from kakapo.services import speak as speak_service

        return speak_service.choices(reg or registry.load(workspace=engine.root), engine.root)

    @app.get("/api/models")
    def get_models():
        """Show the active models even when the chat folder is outside the search path."""
        speech = {
            "current": engine.version,
            # server: runs from the user's own local server, so it narrates only when the user picks it
            "options": [{"id": c["id"], "label": c["name"], "available": c["available"], **({"server": True} if c["server"] else {})}
                        for c in speech_choices()],
        }
        path, folders = config.llm_path(), config.llm_folders()
        loaded = llm.loaded_path()
        active = loaded.resolve() if loaded else None
        def include(folder):
            # Resolve aliases for comparison while retaining the displayed symlink name.
            target = folder.resolve()
            for candidate in folders:
                if candidate.resolve() == target:
                    return str(candidate)
            folders.append(folder)
            return str(folder)

        current = include(path) if path else ""
        choice = llm_providers.chosen()
        agent = llm_providers.folder()
        holds = include(agent) if agent else str(choice) if choice else current
        independent = config.reviewer_chosen()
        reviewer = include(independent) if independent else current
        options = [_folder_option(p, active) for p in folders]
        others = llm_providers.options(skip=("folder",))  # chat plugins set up here, and a chosen model server
        return {"speech": speech, "llm": {"current": current, "options": options},
                "reviewer": {"current": reviewer, "follows": not independent,
                             "options": [dict(o, audio=llm.can_listen(Path(o["id"]))) for o in options]},
                "assistant": {"current": holds, "options": [dict(o, kind="folder") for o in options] + others,
                              "follows": not choice},
                "translation": {"local": config.local_translation()}}

    def select(speech=None, folder=None, assistant=None, reviewer=None, local_translation=None):
        """Validate every choice before changing any, then save them together."""
        nonlocal pending_narrator
        with selecting:
            changes = {}
            if speech is not None:
                from kakapo.runtime import registry, remote_config

                reg = registry.load(workspace=engine.root)
                choice = next((c for c in speech_choices(reg) if c["id"] == speech and c["available"]), None)
                if not choice:
                    raise HTTPException(400, f"the speech model {speech} is not installed")
                try:
                    remote_config.check_selected(engine.root, reg.get(choice["plugin"]))
                except remote_config.RemoteConfigError as ex:
                    raise HTTPException(503, str(ex)) from ex
                if engine.lock.locked():
                    raise HTTPException(409, "a line is being generated; stop it or wait, then switch")
                changes["speech"] = speech
            if folder is not None:
                path = Path(folder.strip()).expanduser()
                if why := llm_builtin.problem(path):
                    raise HTTPException(400, why)
                # Retain the symlink name so sibling folders stay in the picker.
                path = path.parent.resolve() / path.name
                changes["llm_path"] = str(path)
            if reviewer is not None:
                changes["reviewer_path"] = None
                if reviewer.strip():
                    target = llm_providers.Folder.normal(reviewer)
                    if why := llm_builtin.problem(target):
                        raise HTTPException(400, why)
                    changes["reviewer_path"] = target
            if assistant is not None:
                try:
                    choice = llm_providers.accept(assistant)
                except ValueError as why:
                    raise HTTPException(400, str(why)) from None
                chat = path if folder is not None else config.llm_path()
                # Legacy clients selected the Director by its bare path to follow it.
                # An explicit folder: selection stays pinned when the Director changes.
                if (choice and choice.kind == "folder" and not assistant.startswith("folder:")
                        and chat and Path(choice.target).resolve() == chat.resolve()):
                    choice = None
                changes["assistant"] = str(choice) if choice else None

            if local_translation is not None:
                changes["local_translation"] = bool(local_translation)

            if speech is not None:
                engine.set_version(speech)
                pending_narrator = None  # a manual choice supersedes any earlier download
            if folder is not None:
                loaded = llm.loaded_path()
                if ((loaded and loaded.resolve() != path.resolve())
                        or (llm_builtin.loaded() and not llm_builtin.loaded_for(path))):
                    llm.unload()
                os.environ["KAKAPO_LLM_PATH"] = str(path)
            if assistant is not None:
                if changes["assistant"]:
                    os.environ["KAKAPO_ASSISTANT"] = changes["assistant"]
                else:
                    os.environ.pop("KAKAPO_ASSISTANT", None)
            if reviewer is not None:
                if changes["reviewer_path"]:
                    os.environ["KAKAPO_REVIEWER_PATH"] = changes["reviewer_path"]
                else:
                    os.environ.pop("KAKAPO_REVIEWER_PATH", None)
            if local_translation is not None:
                # the saved choice is the one read: an older environment value must not override it
                os.environ.pop("KAKAPO_LOCAL_TRANSLATION", None)
            settings.update(**changes)
            if (assistant is not None or reviewer is not None) and llm_builtin.loaded() and not any(
                    llm_builtin.loaded_for(p) for p in (config.llm_path(), llm_providers.folder(), config.reviewer_chosen()) if p):
                llm_builtin.unload()  # the folder no role uses now

    @app.get("/api/narrators")
    def get_narrators():
        """The narrators this computer can use, with their download, memory and licence (kakapo/narrators.py)."""
        from kakapo.runtime import registry

        shown = narrator_options.view(registry.load(workspace=engine.root), engine.root, engine.version)
        for row in shown["options"]:
            row["setting_up"] = router.jobs.busy(row["plugin"])
        return shown

    def prepare_narration():
        """Keep the last request, even if two downloads complete in the opposite order."""
        nonlocal pending_narrator
        with selecting:
            pending_narrator = request = object()

        def finished(plugin):
            from kakapo.services import speak

            with selecting:
                if request is not pending_narrator:
                    return
                speech = speak.model_id(plugin)
                try:
                    select(speech)
                except HTTPException as ex:
                    if ex.status_code != 409:
                        raise
                    # Don't interrupt an active line. Use the chosen narrator on restart.
                    settings.update(speech=speech)

        return finished

    @app.post("/api/model")
    def set_model(r: ModelReq):
        """The selected models load on first use."""
        select(r.speech, r.llm, r.assistant, r.reviewer, r.local_translation)
        return get_models()

    @app.get("/api/setup")
    def get_setup():
        """Host and chat settings shown beside the list from /api/plugins."""
        return {
            "uv": bool(catalog.uv()),
            "backend": config.backend(),
            "gpus": list(config.nvidia_gpus()),
            # the chat model: its folder, where folders are looked for, and why it cannot run ("" when it can)
            "models_dir": str(config.models_dir()),  # the one folder the downloads are kept in
            "llm": {
                "path": str(config.llm_path() or ""),
                "assistant": llm_providers.label(),  # the model that holds the conversation; "" while the chat model does
                "dir": str(config.llm_dir()),
                "problem": llm_builtin.problem(),
                "room": catalog.llm_room(),
            },
        }

    def catalog_entry(p):
        if p.source == "bundled":
            return next((m for m in catalog.entries() if m.get("plugin") == p.id), None)

    def plugin_in_use(p):
        """Why a plugin's weights cannot be removed now: it serves speech, the Director or the assistant. Else None."""
        from kakapo.services import speak as speak_service
        from kakapo.services import steps

        if steps.pool().runs(p):
            return "this model is processing a request"
        if p.manifest.serves("speak/1") and speak_service.model_id(p) == engine.version:  # bundled or added
            return "it is the speech model in use: choose another one under Models first"
        assistant = llm_providers.chosen()
        if assistant and assistant.kind == "plugin" and assistant.target == p.id:
            return "it is the assistant model in use: choose another one under Models first"
        m = catalog_entry(p)
        if m is None:
            return None
        if m.get("speech") and m["speech"] == engine.version:
            return "it is the speech model in use: choose another one under Models first"
        if m["task"] == "llm":
            status = catalog.llm_status(m)
            if status["in_use"]:
                return "it is the chat model in use: choose another one under Models first"
            if (reviewer := config.reviewer_chosen()) and reviewer.resolve() == Path(status["folder"]).resolve():
                return "it is the reviewer model in use: choose another one under Models first"
            folder = llm_providers.folder()
            if folder and folder.resolve() == Path(status["folder"]).resolve():
                return "it is the assistant model in use: choose another one under Models first"
        return None

    def before_plugin_setup(p):
        engine.speech.refresh()  # a speech model whose worker could not start is tried again on its next line
        m = catalog_entry(p)
        if m is not None and m["task"] == "llm":
            pin_director()

    def pin_director():
        # Keep an auto-discovered Director when a download changes the folder order.
        with selecting:
            if not config.llm_chosen() and (path := config.llm_path()):
                settings.update(llm_path=str(path))
                os.environ["KAKAPO_LLM_PATH"] = str(path)

    chat = chat_hub.mount(app, pin_director)

    router = plugins_api.mount(app, engine.root, on_change=on_plugins_changed, in_use=plugin_in_use, before_setup=before_plugin_setup, prepare_narration=prepare_narration)

    from contextlib import contextmanager

    @contextmanager
    def idle():
        with chat.lock, selecting, router.jobs.lock:
            if chat.state["state"] == "running" or any(j["state"] == "running" for j in router.jobs.jobs.values()) or engine.lock.locked():
                raise HTTPException(409, "Wait for downloads and generation to finish.")
            yield

    @app.post("/api/models/test")
    def test_model(body: LlmReq):
        with idle():
            folder = next((p for p in config.llm_folders() if str(p) == body.path), None)
            if folder is None:
                raise HTTPException(400, "Choose an installed language model.")
            if not engine.lock.acquire(blocking=False):
                raise HTTPException(409, "Wait for generation to finish.")
        try:
            return _test_chat(folder)
        finally:
            engine.lock.release()

    def retire(runtime, plugins):
        from kakapo.services import steps

        pools = (steps.pool(), engine.speech.pool)
        if any(pool.runs(p) for pool in pools for p in plugins):
            raise HTTPException(409, "Wait for the runtime to finish processing.")
        for pool in pools:
            for plugin in plugins:
                pool.stop(plugin)
        folder = llm_builtin.loaded_path()
        if folder and chat_runtimes.label(Path(folder)) == runtime:
            llm.unload()

    runtime_change = runtimes_api.mount(app, guard=idle, retire=retire)

    def updating_models():
        if runtime_change.status()["state"] == "running":
            return True
        with chat.lock, router.jobs.lock:
            return chat.state["state"] == "running" or any(j["state"] == "running" for j in router.jobs.jobs.values())

    get_models.updating = updating_models
    model_storage.mount(app, engine, selecting, router.jobs, chat)

    # Local discovery can bind an exact setup job and detect a model in use
    # without exposing a job handle, workers or paths to the language model.
    def setup_status(p):
        with router.jobs.lock:
            job = router.jobs.last(p.id)
        return (job["job"] if job and job["state"] == "running" else None), bool(plugin_in_use(p))

    get_models.setup_status = setup_status

    @app.post("/api/setup/llm")
    def setup_llm(r: LlmReq):
        select(folder=r.path)
        return get_setup()

    return get_models, select
