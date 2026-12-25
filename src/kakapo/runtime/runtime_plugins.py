"""Bind compatible model workers to the same runtime selection as Settings.

The registry resolves the worker and its lock, including family/converter
overrides. A package appearing in a lock does not make it that runtime.
"""
from __future__ import annotations

import tempfile
import threading
import time
import weakref
from dataclasses import replace
from pathlib import Path

from kakapo import config
from kakapo.runtime import manifest_rules, registry
from kakapo.runtime import runtime_manager as manager


def runtime_id(plugin):
    """Only the bundled provider's normal build on this host may be replaced."""
    v = plugin.variant
    if not v or not (getattr(v, "code", "") or getattr(plugin, "code", "")) or v.env:
        return None
    provider = v.runtime or getattr(plugin.manifest.model, "runtime", None)
    if not provider or Path(plugin.code_folder) != registry.BUNDLED / provider:
        return None
    for runtime, spec in manager.CATALOG.items():
        if spec.get("plugin") != provider or not spec.get("manage") or manifest_rules.current_platform() not in spec["platforms"]:
            continue
        builds = manager.tested_builds(runtime)  # one still being tested here comes with the model instead
        if not builds:
            continue
        build = builds[0]
        if (v.backend, v.lock, v.python, v.no_deps) == (build.backend, build.lock, build.python, build.no_deps):
            return runtime
    return None


def managed_python(plugin):
    """A model pin wins over the active runtime. Unselected workers keep their original environment."""
    runtime = runtime_id(plugin)
    if runtime:
        selected = manager.binding(runtime, plugin.folder)
        if selected and selected["python"]:
            return str(selected["python"])
    return None


def _registry():
    return registry.load(workspace=config.workspace(), platform=manifest_rules.current_platform())


def _ready(plugin):
    from kakapo.runtime import setup

    # The candidate supplies the environment, so only local weights are needed.
    return setup.weights_ready(plugin)


def models(runtime):
    return [{"folder": str(p.folder), "label": p.name, "roles": [], "runtime": runtime, "ready": _ready(p),
             "size_mb": sum(w.size_mb for w in p.variant.weights)}
            for p in _registry().plugins() if runtime_id(p) == runtime]


_clients = weakref.WeakKeyDictionary()
_guard = threading.Lock()


def track(client, python):
    # Resolve the venv directory, never bin/python (usually a link to the base interpreter).
    with _guard:
        _clients[client] = Path(python).parent.parent.resolve()


def in_use(env):
    root = Path(env).resolve()
    with _guard:
        return any(path == root and c.loaded for c, path in _clients.items())


def retained(env, removing):
    """A legacy shared lock can now have consumers without a workspace symlink."""
    if in_use(env):
        return True
    state = manager.load_state()
    for runtime, spec in manager.CATALOG.items():
        if not spec.get("plugin") or not manager.manageable(runtime):
            continue
        for item in manager.stable_versions(runtime):
            if manager.plugin_env(runtime, item) != env.resolve():
                continue
            if state["active"].get(runtime) == item["id"] or any(
                pins.get(runtime) == item["id"] for pins in state["pins"].values() if isinstance(pins, dict)
            ):
                return True
            # A new model can inherit a legacy default without creating a link.
            if manager.active_version(runtime, state) == item["id"] and any(
                p.id != removing and runtime_id(p) == runtime and _ready(p)
                for p in _registry().plugins()
            ):
                return True
    return False


def validate(runtime, python, folder, stopped):
    """Check a candidate in a fresh, offline worker without changing the selected version."""
    from kakapo.runtime.pool import Pool

    if stopped():
        raise manager.Stopped()
    reg = _registry()
    provider = reg.get(manager.runtime_spec(runtime)["plugin"])
    if not provider or not provider.variant or provider.source != "bundled":
        raise ValueError("No compatible runtime worker on this computer.")
    with tempfile.TemporaryDirectory(prefix="vs-runtime-") as tmp:
        if folder:
            plugin = next((p for p in reg.plugins() if Path(p.folder).resolve() == Path(folder).resolve()
                           and runtime_id(p) == runtime), None)
            if plugin is None or not _ready(plugin):
                raise ValueError("Choose a local model with its weights installed for this runtime.")
        else:
            # Data-only model workers require --model even for a protocol handshake.
            (Path(tmp) / "model.json").write_text('{"contract":"speak/1"}')
            plugin = replace(provider, folder=tmp, code=provider.folder)
        env = dict(config.child_env(), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        pool = Pool(env_python=lambda _: str(python), env=env)
        client = pool.client(plugin)
        track(client, python)
        done = threading.Event()
        deadline = time.monotonic() + (300 if folder else 30)

        def cancel():
            while not done.wait(0.2):
                if stopped() or time.monotonic() >= deadline:
                    client.stop()
                    return

        watcher = threading.Thread(target=cancel, daemon=True)
        watcher.start()
        try:
            client.start(load=bool(folder))
            answer = client.description or {}
            if stopped():
                raise manager.Stopped()
            if time.monotonic() >= deadline:
                raise TimeoutError()
            if answer.get("plugin") != f"{plugin.id}@{plugin.manifest.version}" or not set(plugin.ops) <= set(answer.get("ops") or []):
                raise ValueError("The worker did not report the expected model and operations.")
            device = (client.settings or {}).get("device")
            if folder and plugin.variant.backend == "cuda" and device and not str(device).startswith("cuda"):
                raise ValueError(f"The CUDA worker loaded the model on {device}. Check the NVIDIA driver and GPU.")
            client.shutdown()
            return {"inference": "model loaded" if folder else "worker checked", "tools": "not applicable",
                    "model": plugin.name if folder else ""}
        except Exception as exc:
            if stopped():
                raise manager.Stopped() from None
            if time.monotonic() >= deadline:
                raise ValueError("Runtime worker validation timed out.") from None
            raise ValueError(str(exc)) from exc
        finally:
            done.set()
            watcher.join()
            client.close()
