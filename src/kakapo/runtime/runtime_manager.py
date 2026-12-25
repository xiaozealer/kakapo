"""Runtime libraries managed apart from Studio's releases (docs/design/RUNTIME_MANAGER.md).

A runtime (runtimes.toml) is a third-party library that runs models: MLX-LM, MLX-VLM, MLX Audio, Transformers. Each
installed version lives in its own environment under config.runtimes_dir(), outside the repository and every workspace;
versions for the same build with identical locks share one environment.

    state       config.runtimes_dir()/state.json: installed versions, the active one per runtime, earlier active ones
                (for rollback), per-model pins, cached model checks, the last update check and the last fallback
    versions    "app": legacy in-process version, only for catalogs explicitly opting in
                stable-*: a bundled lock; latest-*: a PyPI release; experimental-*: one GitHub commit
    adoption    an environment an earlier Studio made from a bundled lock (work/envs/chat-mlx-vlm-py313-<digest>) is
                listed and used in place until explicit uninstall

Every change is explicit: install, check for updates, activate, pin, roll back, remove. Listing, model selection and
inference read state only and never contact a source or install anything. A version becomes active only after it is
verified (the lock passes the source policy, the environment imports the package at the expected version or commit)
and validated. Chat checks architecture, quantization, structured answers and tool calls. Plugin runtimes load a
local model or check the worker protocol when no weights are available. When validation fails the active version
stays as it was. When an active chat version fails to start at inference, the model runs on the
previous validated version for that load and the failure is shown; the choice itself is not changed.

The command runner, the sources, the probe and the inference check are arguments, so tests run every flow on stand-ins
in a disposable folder."""
from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from pathlib import Path

from kakapo import config, portable
from kakapo.runtime import lockfiles, native_discovery, runtime_sources
from kakapo.storage import atomic_write

LOCKS = Path(__file__).with_name("locks")
CATALOG = tomllib.loads((LOCKS / "runtimes.toml").read_text())
PROBE = Path(__file__).with_name("runtime_probe.py")
CHANNELS = ("stable", "latest", "experimental")
APP = "app"
DEFAULT = "plugin"  # a plugin runtime with nothing chosen: each plugin's own tested environment, made at set-up
READY = ".ready"
WITH_MODELS = {"en": "Installed with each model that uses it.", "zh": "随使用它的模型一起安装。"}  # set_up_with_models
PY = f"py{sys.version_info.major}{sys.version_info.minor}"
# Index settings a user's environment could set; every uv command here uses PyPI alone.
UV_SOURCES = ("UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_DEFAULT_INDEX", "UV_FIND_LINKS", "UV_CONFIG_FILE",
              "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS")
_STATE_LOCK = threading.RLock()
_ENV_LOCK = threading.Lock()


class Stopped(RuntimeError):
    """The user cancelled."""


class LockRejected(ValueError):
    """A lock names something other than exact releases from PyPI or full commits of an allowlisted repository."""


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_spec(runtime):
    spec = CATALOG.get(runtime)
    if not isinstance(spec, dict):
        raise ValueError("Unknown runtime.")
    return spec


def available(runtime):
    """Whether the runtime's versions are managed here: a plugin runtime's where its provider has a tested build for this
    computer, a chat runtime's on the platforms it names."""
    from kakapo.runtime.manifest_rules import current_platform

    if is_plugin_runtime(runtime):
        return bool(tested_builds(runtime))
    return current_platform() in runtime_spec(runtime).get("platforms", ())


def tested_builds(runtime):
    """The builds of a plugin runtime whose versions are managed here: not those still being tested on this system, which
    come with each model (set_up_with_models)."""
    from kakapo.runtime import manifest_rules

    return [v for v in plugin_builds(runtime) if not v.previewed(manifest_rules.current_platform())]


def set_up_with_models(runtime):
    """Whether a plugin runtime runs here though its versions are not managed here (a build still being tested): each model that uses
    it is set up with the provider's own build for this computer."""
    if not is_plugin_runtime(runtime) or available(runtime):
        return False
    return bool(plugin_builds(runtime))


def manageable(runtime):
    return bool(runtime_spec(runtime).get("manage")) and available(runtime)


def chat_runtimes():
    return [r for r, s in CATALOG.items() if s.get("uses") == "chat"]


def is_plugin_runtime(runtime):
    return runtime_spec(runtime).get("uses") == "plugins"


# ----------------------------------------------------------------------------------------------- plugin runtimes

def host_backends():
    """The backends whose builds run on this computer, best first. CUDA only where there is an NVIDIA GPU (or
    KAKAPO_BACKEND says cuda): not every Linux computer has one. The CPU last, everywhere."""
    return config.host_backends()


@functools.cache
def _provider(plugin_id):
    """The bundled provider plugin's folder and manifest (read, never run)."""
    from kakapo.runtime import manifest, registry

    folder = Path(registry.BUNDLED) / plugin_id
    return folder, manifest.load(folder)


def plugin_builds(runtime):
    """The variants of a plugin runtime's provider that run here, best first: a lock of their own inside the plugin, this
    platform, a backend this computer has (host_backends) and this Python; one still being tested here only when those
    are asked for. [] for a chat runtime or none here."""
    from kakapo.runtime.manifest_rules import current_platform
    from kakapo.runtime.registry import previews

    spec = runtime_spec(runtime)
    if spec.get("uses") != "plugins" or not spec.get("plugin"):
        return []
    try:
        folder, m = _provider(spec["plugin"])
    except Exception:
        return []
    here, py = current_platform(), f"{sys.version_info.major}.{sys.version_info.minor}"
    rank = {b: i for i, b in enumerate(host_backends())}
    builds = [v for v in m.variants
              if v.lock and not v.env and not v.no_deps and v.backend in rank
              and (not v.platforms or here in v.platforms) and (previews() or not v.previewed(here)) and v.python.strip() == py
              and _inside(folder, folder / v.lock)]
    return sorted(builds, key=lambda v: rank[v.backend])


def _inside(folder, path):
    try:
        return Path(path).resolve().is_relative_to(Path(folder).resolve()) and Path(path).is_file()
    except OSError:
        return False


def worker_requirements(runtime, item):
    """What Latest and Experimental resolve beside the library: a chat runtime's `requires`; a plugin runtime's worker
    dependencies, from its build's lock input (locks/<name>.in, -r followed inside the plugin), without the library's own
    line. Returns (extras of the library's line such as "[tts,stt]", [requirement lines])."""
    spec = runtime_spec(runtime)
    if not is_plugin_runtime(runtime):
        return "", list(spec.get("requires", ()))
    folder = _provider(spec["plugin"])[0]
    extras, lines = "", []

    def read(path, depth=0):
        nonlocal extras
        if depth > 4 or not _inside(folder, path):
            raise LockRejected("A worker requirement file must be inside its plugin.")
        for raw in Path(path).read_text().splitlines():
            line = raw.split("#", 1)[0].strip()
            line, _, marker = (x.strip() for x in line.partition(" ;"))
            if not line or (marker and not lockfiles.applies(marker)):  # another system's
                continue
            if line.startswith("-r "):
                read(Path(path).parent / line[3:].strip(), depth + 1)
                continue
            if line.startswith("-"):
                raise LockRejected(f"The worker requirement {line[:60]!r} is not a package.")
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9._, -]*\])?", line)
            if not m:
                raise LockRejected(f"The worker requirement {line[:60]!r} is not a package.")
            if norm(m[1]) == norm(spec["package"]):
                extras = (m[2] or "").replace(" ", "")
            elif line not in lines:
                lines.append(line)

    source = Path(item["path"]).with_suffix(".in")
    if source.is_file():
        read(source)
    return extras, lines


def plugin_env(runtime, item):
    """The environment the provider plugin's set-up made from this build's lock, if it is there and finished: the shared
    lock-<key> folder, else the plugin's own folder when it was made from this lock. Computed from setup's paths only
    (setup asks binding() for a selection, so its env_python is never called from here). None otherwise."""
    from types import SimpleNamespace

    try:
        from kakapo.runtime import setup

        folder, m = _provider(runtime_spec(runtime)["plugin"])
        variant = next(v for v in m.variants if v.name == item["variant"])
        plugin = SimpleNamespace(id=m.id, variant=variant, code_folder=str(folder))
        own = setup.env_dir(plugin)
        key = setup.lock_key(plugin)
        candidates = [own.parent / f"{setup.LOCK_ENV}{key}"] if own is not None and key else []
        if own is not None and not setup.env_stale(plugin):
            candidates.append(own)
        for d in candidates:
            root = d.resolve()
            if portable.env_python(root).exists() and (root / setup.DONE).exists():
                return root
    except Exception:
        return None
    return None


# ----------------------------------------------------------------------------------------------------------- locks

_REQ = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9._, -]*\])?\s*"
                  r"(?:==\s*(?P<version>[A-Za-z0-9][A-Za-z0-9.+!_-]*)"
                  r"|@\s*https://download\.pytorch\.org/whl/[a-z0-9]+/(?P<wheel>torch|torchvision|torchaudio)-(?P<built>[0-9][0-9a-z.]*)(?:%2B[a-z0-9]+)?-[a-z0-9_.-]+\.whl"
                  r"|@\s*git\+https://github\.com/(?P<repo>[A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?@(?P<commit>[0-9a-f]{40}))"
                  r"\s*(?:;[^\\#]*)?\\?\s*$")
_HASH = re.compile(r"^--hash=sha256:(?P<digest>[0-9a-f]{64})\s*\\?\s*$")
_REPOS = {norm(s["package"]): s["repository"].lower() for s in CATALOG.values()}


def lock_here(path):
    """A bundled lock as this computer installs it (a provider's lock may serve several systems)."""
    return lockfiles.here(Path(path).read_text(encoding="utf-8"), python=f"{sys.version_info.major}.{sys.version_info.minor}")


def parse_lock(text):
    """{normalized name: {"version" | "repo" and "commit", "hashes"}} for a lock that names only exact PyPI releases and
    full commits of a catalogued runtime's own repository, and PyTorch's own wheels by their address and hash (PyPI has no
    CUDA build for Windows); LockRejected for anything else (other URLs, paths, indexes, editable or nested requirements,
    options)."""
    out, last, wheels = {}, None, []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if m := _HASH.fullmatch(line):
            if last is None:
                raise LockRejected("A hash in the lock belongs to no requirement.")
            out[last]["hashes"].append(m["digest"])
            continue
        m = _REQ.fullmatch(line)
        if not m:
            raise LockRejected(f"The lock line {line[:80]!r} is not an exact release or an allowlisted commit.")
        name = norm(m["name"])
        if m["commit"]:
            if _REPOS.get(name) != m["repo"].lower():
                raise LockRejected(f"{m['name']} may come only from its own allowlisted repository.")
            entry = {"repo": m["repo"], "commit": m["commit"], "hashes": []}
        elif m["wheel"]:
            if m["wheel"] != name:
                raise LockRejected(f"{m['name']} is not what its address names.")
            entry = {"version": m["built"], "hashes": []}
            wheels.append(name)
        else:
            entry = {"version": m["version"], "hashes": []}
        if name in out:
            raise LockRejected(f"{m['name']} is named twice in the lock.")
        out[name], last = entry, name
    if bare := next((x for x in wheels if not out[x]["hashes"]), None):
        raise LockRejected(f"{bare} is named by its address without a hash.")
    return out


def label_of(entry):
    return entry["version"] if entry.get("version") else f"git-{entry['commit'][:7]}"


@functools.cache
def _stable(runtime, hosts, platform, previews):
    return tuple(_read_stable(runtime))


def stable_versions(runtime):
    """The bundled, verified pins of a runtime: id, label, lock file (name and path), date verified, the pin itself; for
    a plugin runtime also the build (variant and backend), which is part of the id: a CPU and a CUDA build of one
    version are different environments."""
    from kakapo.runtime.manifest_rules import current_platform
    from kakapo.runtime.registry import previews

    hosts = host_backends() if is_plugin_runtime(runtime) else ()
    return [dict(item) for item in _stable(runtime, hosts, current_platform(), previews())]


def _read_stable(runtime):
    spec, out = runtime_spec(runtime), []
    if spec.get("uses") == "plugins":
        folder = _provider(spec["plugin"])[0] if spec.get("plugin") else None
        for v in tested_builds(runtime):
            path = folder / v.lock
            entry = parse_lock(lock_here(path)).get(norm(spec["package"]))
            if entry is None:
                raise LockRejected(f"{spec['plugin']}/{v.lock} does not pin {spec['package']}.")
            out.append({"id": f"stable-{label_of(entry)}-{v.name}", "label": label_of(entry), "lock": f"{spec['plugin']}/{v.lock}",
                        "path": str(path), "verified": "", "entry": entry, "variant": v.name, "backend": v.backend})
        return out
    for item in spec.get("stable", ()):
        lock = LOCKS / item["lock"]
        entries = parse_lock(lock.read_text())
        entry = entries.get(norm(spec["package"]))
        if entry is None:
            raise LockRejected(f"{item['lock']} does not pin {spec['package']}.")
        out.append({"id": f"stable-{label_of(entry)}", "label": label_of(entry), "lock": item["lock"], "path": str(lock),
                    "verified": item.get("verified", ""), "entry": entry})
    return out


def env_key(lock_text, build=None):
    # Universal locks may have identical bytes for CPU and CUDA, but the
    # resulting installations cannot be shared. Preserve existing chat keys.
    if build:
        lock_text = f"{build['backend']}/{build['variant']}\n{lock_text}"
    return f"{PY}-{hashlib.sha256(lock_text.encode()).hexdigest()[:16]}"


def legacy_env(lock_name):
    """Where an earlier Studio made the environment of a bundled lock (chat_runtimes before the manager)."""
    digest = hashlib.sha256((LOCKS / lock_name).read_bytes()).hexdigest()[:16]
    return config.workspace() / "work" / "envs" / f"{Path(lock_name).stem}-{PY}-{digest}"


def existing_env(runtime, item):
    """An environment made from a stable lock before this manager chose anything, used where it is: an earlier
    Studio's chat environment, or the provider plugin's own (made at a model's set-up). None when there is none."""
    if is_plugin_runtime(runtime):
        return plugin_env(runtime, item)
    old = legacy_env(item["lock"])
    return old if env_ready(old) else None


def env_ready(env):
    env = Path(env)
    return portable.env_python(env).is_file() and (env / READY).is_file()


def python_of(env):
    return portable.env_python(env)


# ----------------------------------------------------------------------------------------------------------- state

def _state_file():
    return config.runtimes_dir() / "state.json"


def load_state():
    with _STATE_LOCK:
        try:
            data = json.loads(_state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for key in ("installs", "active", "history", "pins", "probes", "updates", "notices"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return data


def save_state(state):
    with _STATE_LOCK:
        atomic_write(_state_file(), json.dumps(state, indent=1, sort_keys=True).encode())


def _folder_key(folder):
    try:
        return str(Path(folder).expanduser().resolve())
    except OSError:
        return str(folder)


def app_version(runtime):
    """The version the Studio environment brings, when the runtime can run in Studio's own process here."""
    spec = runtime_spec(runtime)
    if not spec.get("app") or not available(runtime) or importlib.util.find_spec(spec["module"]) is None:
        return None
    try:
        return importlib.metadata.version(spec["package"])
    except importlib.metadata.PackageNotFoundError:
        return None


def installs(runtime, state=None):
    """Every installed version of a runtime, by id: what the state records, the Studio environment's own version, and
    an environment an earlier Studio made from a bundled lock (adopted where it is)."""
    state = load_state() if state is None else state
    found = {}
    if version := app_version(runtime):
        found[APP] = {"channel": "bundled", "label": version, "version": version, "source": "studio", "env": None,
                      "managed": False}
    for item in stable_versions(runtime) if available(runtime) else ():
        if runtime not in state.get("detached", {}) and (old := existing_env(runtime, item)):
            found[item["id"]] = {"channel": "stable", "label": item["label"], "env": str(old), "lock_file": item["lock"],
                                 "managed": False, **_expect(item["entry"]), **_build(item)}
            if is_plugin_runtime(runtime):
                found[item["id"]].update(source="plugin", plugin_env=True)  # runs as the plugin always did
            else:
                found[item["id"]]["source"] = "existing"
    builds = {(v.name, v.backend) for v in plugin_builds(runtime)} if is_plugin_runtime(runtime) else None
    for vid, record in (state["installs"].get(runtime) or {}).items():
        if not (isinstance(record, dict) and record.get("env") and env_ready(record["env"])):
            continue
        if builds is not None and (record.get("variant"), record.get("backend")) not in builds:
            continue  # made for another computer's build (a Mac's CPU, a CUDA GPU): never offered or run here
        found[vid] = dict(record, managed=True)
    return found


def _expect(entry):
    return {"version": entry.get("version"), "commit": entry.get("commit")}


def _build(item):
    return {k: item[k] for k in ("variant", "backend") if item.get(k)}


def default_version(runtime, state=None, *, found=None):
    """What a runtime uses when the user chose nothing: Studio's own version, else the stable environment an earlier
    Studio (or, for a plugin runtime, the provider plugin's set-up) made: what ran before this manager existed. Never a
    version this manager installed: installing only installs, and a managed version runs only once an activation (or a
    pin) validated it. None for a plugin runtime means the same as its plugin's own environment, made at set-up."""
    found = installs(runtime, state) if found is None else found
    if APP in found:
        return APP
    for item in stable_versions(runtime) if available(runtime) else ():
        if item["id"] in found and existing_env(runtime, item):
            return item["id"]
    return None


def active_version(runtime, state=None, *, found=None):
    state = load_state() if state is None else state
    found = installs(runtime, state) if found is None else found
    chosen = state["active"].get(runtime)
    if chosen and chosen in found:
        return chosen
    return default_version(runtime, state, found=found)


def pinned(folder, state=None):
    """{runtime: version id} pinned for a model folder."""
    state = load_state() if state is None else state
    pins = state["pins"].get(_folder_key(folder)) if folder is not None else None
    return dict(pins) if isinstance(pins, dict) else {}


def binding(runtime, folder=None, state=None):
    """How a model of `runtime` runs: {"version": id, "python": Path | None}. python None: a chat model runs in Studio's
    process. A plugin model always gets a python (an adopted plugin environment's too); a result of None means nothing
    was chosen or installed, so it runs in its plugin's own environment as before. A pin wins over the active version."""
    state = load_state() if state is None else state
    found = installs(runtime, state)
    vid = pinned(folder, state).get(runtime)
    if vid not in found:
        vid = active_version(runtime, state, found=found)
    if vid is None:
        return None
    return {"version": vid, "python": _python(vid, found[vid])}


def _python(vid, record):
    """Studio's own version runs in its process (None); every other version, an adopted plugin environment included,
    by its environment's python: a model set up later runs there too, without a link of its own to it."""
    return None if vid == APP else python_of(record["env"])


def pinned_runtime(folder, state=None):
    """The chat runtime a folder is pinned to, when that version is installed (its pin was validated when set)."""
    state = load_state() if state is None else state
    for runtime, vid in pinned(folder, state).items():
        if runtime in chat_runtimes() and vid in installs(runtime, state):
            return runtime
    return None


def config_digest(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:16]


def cached_support(runtime, vid, cfg, state=None):
    """What the last check of this version said about this configuration: True, False or None (not checked)."""
    state = load_state() if state is None else state
    result = ((state["probes"].get(runtime) or {}).get(vid) or {}).get(config_digest(cfg))
    if not isinstance(result, dict):
        return None
    return bool(result.get("architecture")) and result.get("quantization") is not False


def supported_by_active(cfg, state=None):
    """Chat runtimes whose active managed version is known to load this configuration (Studio's own version is judged
    by chat_runtimes itself)."""
    state = load_state() if state is None else state
    out = {}
    for runtime in chat_runtimes():
        vid = active_version(runtime, state)
        if vid and vid != APP:
            out[runtime] = cached_support(runtime, vid, cfg, state)
    return out


def note_fallback(runtime, failed, used, error):
    with _STATE_LOCK:
        state = load_state()
        state["notices"][runtime] = {"version": failed, "fallback": used, "error": str(error)[:300], "at": time.time()}
        save_state(state)


def fallback(runtime, folder, failed, state=None):
    """The version to run a model on when `failed` would not start: the newest earlier active version that is installed
    and was validated, else Studio's own version. None when there is none."""
    state = load_state() if state is None else state
    found = installs(runtime, state)
    for vid in reversed(state["history"].get(runtime) or []):
        if vid != failed and vid in found and (vid == APP or (found[vid].get("validation") or {}).get("ok")):
            return {"version": vid, "python": _python(vid, found[vid])}
    if failed != APP and APP in found:
        return {"version": APP, "python": None}
    if is_plugin_runtime(runtime):
        return {"version": DEFAULT, "python": None}  # the plugin's own environment, made at set-up as before any choice
    return None


# ----------------------------------------------------------------------------------------------------------- probes

def run_probe(python, request, timeout=180):
    """Run runtime_probe.py in an environment: isolated (-I), offline, no Studio code on its path."""
    env = {k: v for k, v in config.child_env().items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update(HF_HUB_OFFLINE="1", PYTHONNOUSERSITE="1")
    try:
        done = subprocess.run([str(python), "-I", str(PROBE)], input=json.dumps(request), capture_output=True,
                              text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": f"The runtime check did not finish: {type(exc).__name__}"}
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "The runtime check failed: " + (done.stderr.strip().splitlines() or ["no output"])[-1][:200]}


def probe_in_process(runtime, configs):
    """Studio's own version, judged in this process the same way (nothing is loaded but the library)."""
    import importlib as _il

    probe = _il.import_module("kakapo.runtime.runtime_probe")
    out = {}
    for key, cfg in configs.items():
        ok, why = probe._architecture(runtime, cfg)
        quant, qwhy = probe._quantization(cfg) if ok else (None, "")
        out[key] = {"architecture": ok, "quantization": quant, "reason": why or qwhy}
    return {"version": app_version(runtime), "models": out}


# ----------------------------------------------------------------------------------------------------------- models

def _roles():
    """{resolved folder: [role]} for the chat roles that hold a local folder now."""
    roles = {}
    try:
        from kakapo import llm_providers

        for role, folder in (("llm", config.llm_path()), ("reviewer", config.reviewer_chosen()),
                             ("assistant", llm_providers.folder())):
            if folder:
                roles.setdefault(_folder_key(folder), []).append(role)
    except Exception:
        pass  # a role whose folder is gone is no reason to hide the runtimes
    return roles


def chat_models():
    """Local chat folders with their configuration, roles and the runtime Studio would use (None: none can)."""
    from kakapo.runtime import chat_runtimes as chat

    roles, out = _roles(), []
    for folder in config.llm_folders():
        try:
            cfg = chat.metadata(folder / "config.json")
        except (OSError, ValueError):
            continue
        out.append({"folder": str(folder), "label": config.llm_label(folder), "config": cfg, "runtime": chat.label(folder),
                    "roles": roles.get(_folder_key(folder), [])})
    return out


def _site_packages(env):
    """Where an environment keeps its packages: lib/python3.x/site-packages, or Lib/site-packages on Windows."""
    env = Path(env)
    return sorted(env.glob("lib/python*/site-packages")) or [p for p in [env / "Lib" / "site-packages"] if p.is_dir()]


def plugin_versions(runtime):
    """Versions of a library found in plugin environments: {version: [plugin names]}. Read only."""
    package = norm(runtime_spec(runtime)["package"])
    found = {}
    try:
        from kakapo.runtime import registry, setup

        for plugin in registry.load(workspace=config.workspace()).plugins():
            root = setup.env_root(plugin)
            if root is None:
                continue
            for dist in importlib.metadata.distributions(path=[str(p) for p in _site_packages(root)]):
                if norm(dist.metadata["Name"] or "") == package:
                    found.setdefault(dist.version, []).append(plugin.manifest.name or plugin.id)
    except Exception:
        return {}
    return found


# ----------------------------------------------------------------------------------------------------------- manager

def _uv():
    from kakapo import models

    tool = models.uv() or shutil.which("uv")
    if not tool:
        raise ValueError("Install uv to manage runtimes.")
    return tool


def _default_run(cmd, stopped, say):
    from kakapo.runtime import setup

    try:
        setup.run_command(cmd, stopped, log=say, unset=UV_SOURCES)
    except setup.Stopped:
        raise Stopped() from None


SMOKE_STATUS = "ready"
SMOKE_TOOL = {"type": "function", "function": {
    "name": "report_status", "description": "Report a status word.",
    "parameters": {"type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"]}}}


def check_answer(got):
    """The JSON-constrained answer must be exactly what was asked for: an object whose "ok" is the boolean true."""
    if not got.get("ok"):
        raise ValueError((got.get("error") or {}).get("message") or "The model did not answer.")
    try:
        answer = json.loads(got.get("text") or "")
    except (TypeError, ValueError):
        raise ValueError("The constrained answer was not JSON.") from None
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise ValueError('The constrained answer was not {"ok": true}.')


def check_tool_answer(got):
    """'passed' when the model called report_status with the requested status and nothing else; 'not applicable' only
    when the worker said the model's chat template has no tool support. Anything else fails."""
    if not got.get("ok"):
        raise ValueError((got.get("error") or {}).get("message") or "The tool request failed.")
    if got.get("unsupported") is True:
        return "not applicable"
    message = got.get("message")
    if not isinstance(message, dict):
        raise ValueError("The tool answer was malformed.")
    calls, content = message.get("tool_calls"), message.get("content")
    if not isinstance(calls, list) or not (content is None or isinstance(content, str)):
        raise ValueError("The tool answer was malformed.")
    if not calls:
        raise ValueError("The model did not call report_status.")
    for call in calls:
        function = (call or {}).get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or function.get("name") != "report_status":
            raise ValueError("The tool answer named an unknown function.")
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                raise ValueError("The tool call arguments were not JSON.") from None
        status = arguments.get("status") if isinstance(arguments, dict) else None
        if not isinstance(status, str) or status.strip().strip(".").lower() != SMOKE_STATUS:
            raise ValueError(f'report_status was not called with status "{SMOKE_STATUS}".')
    return "passed"


def default_smoke(runtime, python, folder, stopped):
    """Load one local model on the candidate version in an isolated worker and ask it twice: a JSON-constrained answer,
    then a report_status call. Returns {"inference", "tools", "model"}; raises when either answer is wrong."""
    from kakapo.runtime import chat_client

    client = chat_client.start(runtime, Path(folder), python=python)
    deadline = time.time() + 300
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    try:
        if stopped():
            raise Stopped()
        check_answer(client.run("chat/1", [dict(key="q", prompt='Answer with the JSON object {"ok": true}.',
                                                schema=schema, tools=None, thinking=False, max_tokens=32,
                                                deadline=deadline, stream=False, prose=None)],
                                retry_oom=False)["items"][0])
        if stopped():
            raise Stopped()
        prompt = [{"role": "user", "content": f"Call report_status with status {SMOKE_STATUS}."}]
        tools = check_tool_answer(client.run("tool_chat/1", [dict(key="q", prompt=prompt, schema=None, tools=[SMOKE_TOOL],
                                                                  thinking=False, max_tokens=96, deadline=deadline,
                                                                  stream=False, prose=None)],
                                             retry_oom=False)["items"][0])
        return {"inference": "passed", "tools": tools, "model": Path(folder).name}
    finally:
        client.stop()


class KeepsListening(ValueError):
    """A switch would move the model the Reviewer listens with to a version where it could not listen. `keep` is the
    version it listens on now (what the page offers to pin it to)."""

    code = "listening"

    def __init__(self, runtime, folder, label, keep=APP, why=""):
        reason = f" ({why})" if why else ""
        super().__init__(f"{label} listens to takes for the Reviewer, and that version could not listen to it{reason}. "
                         f"Keep {label} on the version it listens with now, or choose another Reviewer, then try again.")
        self.runtime, self.folder, self.label, self.keep = runtime, str(folder), label, keep or APP


def in_process_listens(folder):
    """Whether Studio's own process can listen to a model: only through its verified audio adapter."""
    from kakapo import moss_audio

    return importlib.util.find_spec("mlx_lm") is not None and moss_audio.metadata(folder) is not None


def _audio_identity(folder):
    """Invalidate passed and unsupported checks when a checkpoint is replaced in place."""
    from kakapo import director_profile

    identity = director_profile.identity(folder)
    return config_digest(identity) if identity else None


def _listening_result(record, folder):
    cached = (record.get("listening") or {}).get(_folder_key(folder)) or {}
    if cached.get("checkpoint") and cached["checkpoint"] == _audio_identity(folder):
        return cached.get("result")
    return None


def _heard_on(record, folder):
    """Whether a version's listening check passed on this model (activation or pin; kept apart from the validation
    it ran with)."""
    return _listening_result(record, folder) == "passed"


def listening_result(runtime, folder, state=None):
    """The listening check's answer on the managed version a model is bound to: "passed", "unsupported", "failed", or
    None (Studio's process, or never checked)."""
    state = load_state() if state is None else state
    chosen = binding(runtime, folder, state)
    if not chosen or chosen["python"] is None:
        return None
    record = installs(runtime, state).get(chosen["version"]) or {}
    return _listening_result(record, folder)


def listens(runtime, folder, state=None):
    """Whether a model listens on the managed version it is bound to: that version's listening check passed on it. False
    when it runs in Studio's process (in_process_listens decides there) or on a version never checked."""
    return listening_result(runtime, folder, state) == "passed"


def current_reviewer():
    """The Reviewer's folder when its checkpoint declares audio input (chat_listen.declares_audio), else None: the model
    whose listening a switch checks, whether or not it listens yet."""
    try:
        from kakapo.runtime import chat_listen

        path = config.reviewer_path()
        return _folder_key(path) if path and chat_listen.declares_audio(path) else None
    except Exception:
        return None


class _Asked:
    """A job's stopped() as the event cancellation.using expects."""

    def __init__(self, stopped):
        self.stopped = stopped

    def is_set(self):
        return bool(self.stopped())


def default_hear(runtime, python, folder, stopped):
    """Load the model on the candidate in an isolated worker and ask one lettered question about a synthetic clip
    (chat_listen.probe_clip): {"listening": "passed", "route"} or {"listening": "unsupported"}; raises when it fails.
    A capability check, not a judgement: only that the scores come back whole and finite."""
    from kakapo import cancellation
    from kakapo.runtime import chat_client, chat_listen

    client = chat_client.start(runtime, Path(folder), python=python)
    try:
        with cancellation.using(_Asked(stopped)):
            got = chat_client.listen(client, chat_listen.probe_clip(), chat_listen.PROBE_CHECK, time.time() + 300)
    except cancellation.Stopped:
        raise Stopped() from None
    finally:
        client.stop()
    if got is NotImplemented:
        return {"listening": "unsupported"}
    return {"listening": "passed", "route": getattr(client, "heard_by", None)}


def current_listener():
    """The folder the Reviewer listens with now, or None: the Reviewer's model when it can listen (Studio's verified
    adapter in its process, or a managed version whose listening check passed on it). Capability, not a name:
    llm.can_listen decides."""
    try:
        from kakapo import llm

        path = config.reviewer_path()
        return _folder_key(path) if path and llm.can_listen(Path(path)) else None
    except Exception:
        return None


def studio_smoke(runtime, python, folder, stopped):
    """default_smoke inside Studio: the candidate loads a model of its own, so the chat model loaded now is unloaded
    first (it loads again on its next use)."""
    from kakapo import llm_builtin

    llm_builtin.unload()
    return default_smoke(runtime, python, folder, stopped)


def studio_hear(runtime, python, folder, stopped):
    """default_hear inside Studio: the model loaded now is unloaded first, as for studio_smoke."""
    from kakapo import llm_builtin

    llm_builtin.unload()
    return default_hear(runtime, python, folder, stopped)


def studio_manager():
    """The manager Studio itself uses: real commands, sources and probe; Studio's smoke; a change to a chat runtime
    unloads the chat model so its next use runs on the version now chosen (plugin workers are the pool's to restart)."""
    from kakapo import llm_builtin

    def changed(runtime):
        if not is_plugin_runtime(runtime):
            llm_builtin.unload()

    return Manager(smoke=studio_smoke, on_change=changed, hear=studio_hear)


class Manager:
    """Every change to runtimes. `run(cmd, stopped, say)` runs a command, `sources` reads PyPI and GitHub, `probe(python,
    request)` checks an environment, `smoke(runtime, python, folder, stopped)` runs a chat model; for plugin runtimes
    `plugin_models(runtime)` lists their models, `validate(runtime, python, folder, stopped)` starts their worker and
    `in_use(env)` says whether a worker runs from an environment. Tests pass stand-ins."""

    def __init__(self, run=None, sources=None, probe=None, smoke=None, models=None, on_change=None, listener=None,
                 plugin_models=None, validate=None, in_use=None, hear=None, reviewer=None, native=None):
        self.hear = hear or default_hear
        # native(runtime, vid): read what an installed plugin runtime version supports, in its own environment
        # (runtime/native_discovery.py); never raises, and a failed read is kept as such rather than failing a change
        self.native = native or native_discovery.ensure
        self.reviewer = reviewer or current_reviewer
        from kakapo.runtime import runtime_plugins

        self.plugin_models = plugin_models or runtime_plugins.models
        self.validate = validate or runtime_plugins.validate
        self.in_use = in_use or runtime_plugins.in_use
        self.listener = listener or current_listener
        self.run = run or _default_run
        self.sources = sources or runtime_sources.Sources()
        self.probe = probe or run_probe
        self.smoke = smoke or default_smoke
        self.models = models or chat_models
        self.on_change = on_change or (lambda runtime: None)

    def _models_of(self, runtime):
        """The local models that run on this runtime: chat folders, or the plugin runtime's models."""
        if is_plugin_runtime(runtime):
            # A failed scan must never downgrade validation to a handshake.
            return self.plugin_models(runtime)
        return [m for m in self.models() if m["runtime"] == runtime]

    # -- update checks (network, explicit) --------------------------------------------------------------------

    def check(self, runtime):
        """Ask PyPI for releases and GitHub for recent commits. Nothing is installed."""
        spec = self._manageable(runtime)
        releases = self.sources.releases(spec["package"])
        try:
            commits = self.sources.commits(spec["repository"])
        except runtime_sources.SourceError:
            commits = []
        with _STATE_LOCK:
            state = load_state()
            state["updates"][runtime] = {"checked": time.time(), "releases": releases, "commits": commits}
            save_state(state)
        return state["updates"][runtime]

    # -- install ------------------------------------------------------------------------------------------------

    def plan(self, runtime, channel, version=None, commit=None, stopped=lambda: False, say=lambda line: None):
        """The lock a request installs, checked against the source policy: {id, label, channel, source, lock_text,
        expect, origin}."""
        spec = self._manageable(runtime)
        package = spec["package"]
        if channel == "stable":
            items = stable_versions(runtime)
            item = next((i for i in items if i["label"] == version or i["id"] == version), None) if version else items[0]
            if item is None:
                raise ValueError("Choose one of the verified versions.")
            text = lock_here(item["path"])
            parse_lock(text)
            return {"id": item["id"], "label": item["label"], "channel": "stable", "source": "bundled lock",
                    "lock_text": text, "lock_file": item["lock"], "expect": _expect(item["entry"]), "origin": item["verified"],
                    "build": _build(item), "item": item}
        build = self._build_for(runtime)
        extras = worker_requirements(runtime, build)[0] if build else ""
        if channel == "latest":
            release = self.sources.release(package, version)
            line = f"{package}{extras}=={release['version']}"
            text = self._compile(runtime, line, stopped, say)
            entry = parse_lock(text).get(norm(package)) or {}
            if entry.get("version") != release["version"]:
                raise LockRejected("The resolved lock does not pin the chosen release.")
            if not set(entry["hashes"]) & set(release["sha256"]):
                raise LockRejected("The release's files could not be verified against PyPI's digests.")
            return {"id": f"latest-{release['version']}{_suffix(build)}", "label": release["version"], "channel": "latest",
                    "source": "pypi", "lock_text": text, "expect": {"version": release["version"], "commit": None},
                    "origin": release["uploaded"], "build": _build(build or {})}
        if channel == "experimental":
            info = self.sources.commit(spec["repository"], commit)
            line = f"{package}{extras} @ git+https://github.com/{spec['repository']}.git@{info['commit']}"
            text = self._compile(runtime, line, stopped, say)
            entry = parse_lock(text).get(norm(package)) or {}
            if entry.get("commit") != info["commit"]:
                raise LockRejected("The resolved lock does not pin the chosen commit.")
            return {"id": f"experimental-git-{info['commit'][:12]}{_suffix(build)}", "label": f"git-{info['commit'][:7]}",
                    "channel": "experimental", "source": "github", "lock_text": text,
                    "expect": {"version": None, "commit": info["commit"]}, "origin": info["date"], "title": info["title"],
                    "build": _build(build or {})}
        raise ValueError("Choose Stable, Latest or Experimental.")

    def _build_for(self, runtime):
        """The stable build an upstream version is resolved beside: a plugin runtime's best build here (its worker's
        requirements and its backend), else the first stable lock. None when there is none."""
        stable = stable_versions(runtime)
        return stable[0] if stable else None

    def _compile(self, runtime, line, stopped, say):
        """Resolve one upstream pin with the runtime's own requirements (a plugin runtime's: its worker's) into a hashed
        lock, PyPI only, preferring the stable lock's versions so only what must change does."""
        spec = runtime_spec(runtime)
        build = self._build_for(runtime)
        requires = worker_requirements(runtime, build)[1] if build else list(spec.get("requires", ()))
        work = config.runtimes_dir() / "tmp" / uuid.uuid4().hex
        work.mkdir(parents=True)
        try:
            (work / "in.txt").write_text("\n".join([line, *requires]) + "\n")
            seed = lock_here(build["path"]).splitlines() if build else []
            # Preferences: exact registry pins only; the runtime's own pin and commits are the request's to choose.
            keep = [s for s in seed if "==" in s and not s.strip().startswith("#")
                    and norm(s.split("==")[0].strip()) != norm(spec["package"])]
            (work / "lock.txt").write_text("\n".join(keep) + "\n")
            self.run([_uv(), "pip", "compile", str(work / "in.txt"), "-o", str(work / "lock.txt"), "--generate-hashes",
                      "--no-header", "--default-index", runtime_sources.PYPI_INDEX, "--no-config",
                      "--python", sys.executable], stopped, say)
            if stopped():
                raise Stopped()
            return (work / "lock.txt").read_text()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def install(self, runtime, channel, version=None, commit=None, *, stopped=lambda: False, say=lambda line: None,
                progress=lambda phase: None):
        """Install one version side by side and verify it. Returns its id. Nothing becomes active here."""
        progress("resolve")
        plan = self.plan(runtime, channel, version, commit, stopped, say)
        if stopped():
            raise Stopped()
        spec = runtime_spec(runtime)
        # A second resolution of a release can have different dependencies.
        # Installing alone must never change the worker behind an active ID
        # or erase the validation history of models pinned to it.
        current = installs(runtime).get(plan["id"])
        if current and current.get("managed"):
            progress("verify")
            self._verify(runtime, current["env"], plan["expect"])
            self._check_models(runtime, plan["id"])
            self._native(runtime, plan["id"])
            return plan["id"]
        key = env_key(plan["lock_text"], plan.get("build"))
        env = config.runtimes_dir() / "envs" / key
        with _ENV_LOCK:
            reuse = env if env_ready(env) else None
            if reuse is None and plan.get("item"):
                reuse = existing_env(runtime, plan["item"])  # made from this very lock already: used where it is
            if reuse is None:
                progress("install")
                self._build(env, plan["lock_text"], stopped, say)
                reuse = env
        progress("verify")
        facts = self._verify(runtime, reuse, plan["expect"])
        record = {"channel": plan["channel"], "label": plan["label"], "source": plan["source"], "env": str(reuse),
                  "lock": key, "installed": time.time(), "origin": plan.get("origin", ""), "version": facts["version"],
                  "commit": facts.get("commit"), "python": facts.get("python"), "packages": facts.get("packages", []),
                  "title": plan.get("title", ""), "package": spec["package"], **plan.get("build", {})}
        if is_plugin_runtime(runtime) and plan.get("item") and Path(reuse) == existing_env(runtime, plan["item"]):
            record["plugin_env"] = True  # the plugin's own environment: it runs as it always did
        if plan.get("lock_file"):
            record["lock_file"] = plan["lock_file"]
        with _STATE_LOCK:
            state = load_state()
            state.get("detached", {}).pop(runtime, None)
            records = state["installs"].setdefault(runtime, {})
            previous = records.get(plan["id"]) or {}
            if not previous.get("env") or not env_ready(previous["env"]):
                records[plan["id"]] = record
                save_state(state)
        self._check_models(runtime, plan["id"])
        self._native(runtime, plan["id"])
        return plan["id"]

    def _build(self, env, lock_text, stopped, say):
        root = env.parent
        root.mkdir(parents=True, exist_ok=True)
        stage = root / f".staging-{uuid.uuid4().hex}"
        try:
            lock = stage.with_suffix(".lock.txt")
            lock.write_text(lock_text)
            uv = _uv()
            for cmd in ([uv, "venv", "--relocatable", "--python", sys.executable, str(stage)],
                        [uv, "pip", "install", "--python", str(python_of(stage)), "--no-deps", "--default-index",
                         runtime_sources.PYPI_INDEX, "--no-config", "-r", str(lock)]):
                if stopped():
                    raise Stopped()
                self.run(cmd, stopped, say)
            if stopped():
                raise Stopped()
            (stage / READY).write_text(lock_text)
            if env.exists():
                # An unfinished or damaged environment is kept aside for diagnosis, never installed over.
                env.rename(env.with_name(env.name + ".incomplete-" + uuid.uuid4().hex[:8]))
            stage.rename(env)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            stage.with_suffix(".lock.txt").unlink(missing_ok=True)

    def _verify(self, runtime, env, expect):
        spec = runtime_spec(runtime)
        facts = self.probe(python_of(env), {"runtime": runtime, "package": spec["package"], "module": spec["module"],
                                            # a plugin runtime: the modules its worker imports (torch, pipelines...)
                                            "requires": spec.get("imports", []) if is_plugin_runtime(runtime)
                                            else spec.get("requires", []),
                                            "configs": {}})
        if facts.get("error"):
            raise ValueError(facts["error"])
        if expect.get("version") and facts.get("version") != expect["version"]:
            raise ValueError(f"The environment has {spec['package']} {facts.get('version')}, not {expect['version']}.")
        if expect.get("commit") and facts.get("commit") != expect["commit"]:
            raise ValueError(f"The environment's {spec['package']} is not the chosen commit.")
        missing = [name for name, ok in (facts.get("imports") or {}).items() if not ok]
        if missing:
            raise ValueError(f"The environment cannot import {', '.join(missing)}.")
        return facts

    def check_config(self, runtime, cfg):
        """Check one new Hub configuration in the active chat environment, without downloading weights."""
        vid = active_version(runtime)
        if not vid or vid == APP:
            return None
        try:
            result = self._check_models(runtime, vid, [{"config": cfg}]).get(config_digest(cfg))
        except ValueError:
            return False
        return bool(result and result.get("architecture") and result.get("quantization") is not False)

    def _check_models(self, runtime, vid, models=None):
        """Check every local chat model against one version (architecture, quantization) and keep the answers."""
        if runtime_spec(runtime).get("uses") != "chat":
            return {}
        models = self.models() if models is None else models
        configs = {config_digest(m["config"]): m["config"] for m in models}
        if not configs:
            return {}
        if vid == APP:
            result = probe_in_process(runtime, configs)
        else:
            record = installs(runtime).get(vid)
            if record is None:
                raise ValueError("This version is not installed.")
            result = self.probe(python_of(record["env"]), {"runtime": runtime, "package": runtime_spec(runtime)["package"],
                                                           "module": runtime_spec(runtime)["module"], "configs": configs})
        if result.get("error"):
            raise ValueError(result["error"])
        with _STATE_LOCK:
            state = load_state()
            state["probes"].setdefault(runtime, {}).setdefault(vid, {}).update(result.get("models") or {})
            save_state(state)
        return result.get("models") or {}

    # -- activation -------------------------------------------------------------------------------------------

    def activate(self, runtime, vid, *, stopped=lambda: False, say=lambda line: None, progress=lambda phase: None,
                 smoke=True, remember=True):
        """Validate a version against the models that would use it, then make it the runtime's version. On any failure
        the active version stays as it was. `remember`: the version left becomes the one a rollback returns to."""
        self._manageable(runtime)
        found = installs(runtime)
        if vid not in found:
            raise ValueError("This version is not installed.")
        progress("validate")
        if vid != APP:
            record = found[vid]
            self._verify(runtime, record["env"], {"version": None if record.get("commit") else record.get("version"),
                                                  "commit": record.get("commit")})
        state = load_state()
        plugins = is_plugin_runtime(runtime)
        users = [m for m in self._models_of(runtime) if runtime not in pinned(m["folder"], state)]
        verdicts = self._check_models(runtime, vid, users) if users and not plugins else {}
        broken = [m for m in users if not plugins and (v := verdicts.get(config_digest(m["config"]))) is not None
                  and (not v.get("architecture") or v.get("quantization") is False)]
        held = [m for m in broken if m["roles"]]
        if held:
            raise ValueError("This version cannot load " + ", ".join(m["label"] for m in held)
                             + ". Pin those models to the current version first, or choose other models.")
        validation = {"ok": True, "at": time.time(), "inference": "not tested",
                      "tools": "not applicable" if plugins else "not tested", "model": "",
                      "incompatible": [m["label"] for m in broken]}
        if not smoke and vid != APP and (found[vid].get("validation") or {}).get("ok"):
            # A rollback to a version that passed before keeps that result rather than "not tested".
            validation = dict(found[vid]["validation"], incompatible=validation["incompatible"])
        if smoke and vid != APP and plugins:
            target = min((m for m in users if m.get("ready")), key=lambda m: m.get("size_mb") or float("inf"), default=None)
            if stopped():
                raise Stopped()
            try:
                result = self.validate(runtime, python_of(found[vid]["env"]), target and target["folder"], stopped)
            except Stopped:
                raise
            except Exception as exc:
                self._record_validation(runtime, vid, {"ok": False, "at": time.time(), "error": str(exc)[:300],
                                                       "model": target["label"] if target else ""})
                where = f" on {target['label']}" if target else ""
                raise ValueError(f"Validation failed{where}: {str(exc)[:200]}. The active version is unchanged.") from None
            validation.update(result, tools="not applicable")
            if target:
                validation["folder"] = _folder_key(target["folder"])
        elif smoke and vid != APP:
            fit = [m for m in users if m not in broken]
            fit.sort(key=lambda m: (not m["roles"], _weights(m["folder"])))
            if fit:
                if stopped():
                    raise Stopped()
                try:
                    validation.update(self.smoke(runtime, python_of(found[vid]["env"]), fit[0]["folder"], stopped),
                                      folder=_folder_key(fit[0]["folder"]))
                except Stopped:
                    raise
                except Exception as exc:
                    self._record_validation(runtime, vid, {"ok": False, "at": time.time(), "error": str(exc)[:300],
                                                           "model": fit[0]["label"]})
                    raise ValueError(f"Validation failed on {fit[0]['label']}: {str(exc)[:200]}. "
                                     "The active version is unchanged.") from None
            else:
                validation["inference"] = "no local model"
        heard, shown = ({}, None) if plugins else self._check_listening(runtime, vid, users, found, stopped)
        if shown:
            validation["listening"] = shown
        if stopped():
            raise Stopped()
        progress("activate")
        self._record_listening(runtime, vid, heard)
        with _STATE_LOCK:
            state = load_state()
            previous = active_version(runtime, state)
            if plugins and not state["active"].get(runtime):
                previous = DEFAULT  # nothing was chosen: a rollback returns to each plugin's own environment
            if vid != APP:
                state["installs"].setdefault(runtime, {}).setdefault(vid, _adopted(found[vid]))["validation"] = validation
            if remember and previous and previous != vid:
                history = [v for v in state["history"].get(runtime, []) if v != previous]
                state["history"][runtime] = (history + [previous])[-10:]
            state["active"][runtime] = vid
            state["notices"].pop(runtime, None)
            save_state(state)
        self._native(runtime, vid)  # what the hub offers follows the active version
        self.on_change(runtime)
        return validation

    def _native(self, runtime, vid):
        """Keep a snapshot of what a plugin runtime's version supports (install, activation, a return to the plugin's
        own environment). Never fails the change it follows."""
        if not vid or vid in (APP, DEFAULT) or not native_discovery.native(runtime):
            return
        try:
            self.native(runtime, vid)
        except Exception:
            pass

    def _record_validation(self, runtime, vid, validation, model_key=None):
        """Keep a validation result: the version's own (activation), or one model's (pin) when model_key is given."""
        with _STATE_LOCK:
            state = load_state()
            found = installs(runtime, state)
            if vid in found and vid != APP:
                record = state["installs"].setdefault(runtime, {}).setdefault(vid, _adopted(found[vid]))
                if model_key is None:
                    record["validation"] = validation
                else:
                    record.setdefault("pinned_checks", {})[model_key] = validation
                save_state(state)

    def rollback(self, runtime, **kw):
        """Return to the most recent earlier active version that is still installed."""
        self._manageable(runtime)
        state = load_state()
        current, found = active_version(runtime, state), installs(runtime, state)
        for vid in reversed(state["history"].get(runtime) or []):
            if vid == DEFAULT and is_plugin_runtime(runtime) and state["active"].get(runtime):
                return self._to_default(runtime)
            if vid != current and vid in found:
                ok = vid == APP or (found[vid].get("validation") or {}).get("ok")
                result = self.activate(runtime, vid, smoke=not ok, remember=False, **kw)
                with _STATE_LOCK:
                    state = load_state()
                    history = state["history"].get(runtime, [])
                    state["history"][runtime] = history[:len(history) - history[::-1].index(vid) - 1]
                    save_state(state)
                return result
        raise ValueError("There is no earlier version to return to.")

    def _to_default(self, runtime):
        """Undo a plugin runtime's first choice: nothing chosen, so each model runs in its plugin's own environment,
        the one its set-up makes from the plugin's tested lock (validated with the plugin; nothing to switch to)."""
        with _STATE_LOCK:
            state = load_state()
            state["active"].pop(runtime, None)
            history = state["history"].get(runtime, [])
            if DEFAULT in history:
                history = history[:len(history) - history[::-1].index(DEFAULT) - 1]
            state["history"][runtime] = history
            state["notices"].pop(runtime, None)
            save_state(state)
        self._native(runtime, default_version(runtime))
        self.on_change(runtime)
        return {"ok": True, "at": time.time(), "inference": "not tested", "tools": "not applicable", "model": "",
                "default": True}

    # -- pins and removal -------------------------------------------------------------------------------------

    def pin(self, folder, runtime, vid, *, stopped=lambda: False, say=lambda line: None, progress=lambda phase: None):
        """Keep one model on one installed version (vid None: follow the runtime's active version again). A pin runs
        that model on the version, so it is validated like an activation: unless the version already passed on this
        model, the model is loaded there and asked for JSON and a tool call first. On failure nothing changes."""
        self._manageable(runtime)
        plugins = is_plugin_runtime(runtime)
        pool = self._models_of(runtime) if plugins else self.models()
        model = next((m for m in pool if _folder_key(m["folder"]) == _folder_key(folder)), None)
        if model is None:
            raise ValueError("Choose a local model.")
        if vid is None and not plugins:
            # Unpinning moves the model to the active version at once (no job): it may listen there only if that
            # version's listening already passed on it; otherwise pin it there, which checks.
            self._check_listening(runtime, active_version(runtime), [model], installs(runtime), lambda: False,
                                  check=False)
        if vid is not None:
            found = installs(runtime)
            if vid not in found:
                raise ValueError("This version is not installed.")
            progress("validate")
            if vid != APP:
                record = found[vid]
                self._verify(runtime, record["env"], {"version": None if record.get("commit") else record.get("version"),
                                                      "commit": record.get("commit")})
            if not plugins:
                verdict = self._check_models(runtime, vid, [model]).get(config_digest(model["config"])) or {}
                if not verdict.get("architecture") or verdict.get("quantization") is False:
                    raise ValueError(verdict.get("reason") or "This version cannot load the model.")
            if vid != APP and not _passed_on(found[vid], model["folder"]):
                if stopped():
                    raise Stopped()
                key = _folder_key(model["folder"])
                check = self.validate if plugins else self.smoke
                try:
                    result = check(runtime, python_of(found[vid]["env"]), model["folder"], stopped)
                except Stopped:
                    raise
                except Exception as exc:
                    self._record_validation(runtime, vid, {"ok": False, "at": time.time(), "error": str(exc)[:300],
                                                           "model": model["label"]}, key)
                    raise ValueError(f"Validation failed on {model['label']}: {str(exc)[:200]}. "
                                     "The model keeps the version it had.") from None
                self._record_validation(runtime, vid, dict(result, ok=True, at=time.time()), key)
            if not plugins:
                self._record_listening(runtime, vid, self._check_listening(runtime, vid, [model], found, stopped)[0])
            if stopped():
                raise Stopped()
        progress("pin")
        with _STATE_LOCK:
            state = load_state()
            pins = state["pins"].setdefault(_folder_key(folder), {})
            if vid is None:
                pins.pop(runtime, None)
            else:
                # Resolution picks one chat loader. Keeping another loader's
                # pin would make the effective selection depend on key order.
                if not plugins:
                    for other in chat_runtimes():
                        pins.pop(other, None)
                pins[runtime] = vid
            if not pins:
                state["pins"].pop(_folder_key(folder), None)
            save_state(state)
        self.on_change(runtime)

    def _check_listening(self, runtime, vid, moving, found, stopped, check=True):
        """The audio Reviewer's listening on `vid`, for the models moving there: ({folder key: "passed" | "unsupported" |
        "failed"} to record, the word for the version's validation) for the Reviewer's model when it declares audio
        input. Studio's own version listens only through its adapter; a managed version is asked once per model
        (self.hear, cached in its record; `check` False: only the cached answer counts). Where a managed version cannot
        listen, a model with Studio's adapter keeps listening through Studio's own process ("bundled"). Raises
        KeepsListening, changing nothing, when the model the Reviewer listens with now would have no way to listen
        there: listening is never turned off silently. A model that does not listen yet may move anyway; it starts
        listening once a check passes."""
        listener, reviewer = self.listener(), self.reviewer()
        out, shown = {}, None
        for m in moving:
            key = _folder_key(m["folder"])
            if key not in (listener, reviewer):
                continue
            keep = (binding(runtime, m["folder"]) or {}).get("version")
            if vid in (APP, None) or vid not in found:
                if key == listener and not in_process_listens(m["folder"]):
                    raise KeepsListening(runtime, m["folder"], m["label"], keep, "Studio's own version cannot listen")
                continue
            record, why = found[vid], ""
            known = _listening_result(record, key)
            if known in ("passed", "unsupported"):
                # An environment never changes under its id: what it answered stands. A failure is asked again.
                out[key] = known
            elif not check:
                known, why = "unchecked", "its listening has not been checked on that version"
            else:
                if stopped():
                    raise Stopped()
                before = _audio_identity(key)
                try:
                    result = self.hear(runtime, python_of(record["env"]), m["folder"], stopped).get("listening")
                except Stopped:
                    raise
                except Exception as exc:
                    result, why = "failed", str(exc)[:200]
                if stopped():
                    raise Stopped()
                if before != _audio_identity(key):
                    raise ValueError("The Reviewer's model changed during validation. Try again.")
                out[key] = result if result in ("passed", "unsupported") else "failed"
            heard = out.get(key, known)
            bundled = heard != "passed" and in_process_listens(m["folder"])
            shown = "bundled" if bundled else heard
            if heard != "passed" and key == listener and not bundled:
                if check and key in out and known != out[key]:
                    self._record_listening(runtime, vid, {key: out[key]})
                raise KeepsListening(runtime, m["folder"], m["label"], keep,
                                     why or "this version has no audio input for it")
        return out, shown

    def _record_listening(self, runtime, vid, results):
        if not results or vid == APP:
            return
        with _STATE_LOCK:
            state = load_state()
            found = installs(runtime, state)
            if vid in found:
                record = state["installs"].setdefault(runtime, {}).setdefault(vid, _adopted(found[vid]))
                for key, result in results.items():
                    record.setdefault("listening", {})[key] = {"result": result, "checkpoint": _audio_identity(key), "at": time.time()}
                save_state(state)

    def uninstall(self, runtime, versions, loaded_env=None):
        """Explicit whole-runtime uninstall. Unlike pruning a version, release its selection and model pins too."""
        self._manageable(runtime)
        from kakapo.runtime import registry, runtime_plugins, setup

        with _ENV_LOCK, _STATE_LOCK:
            state = load_state()
            found = installs(runtime, state)
            if not found or set(found) != set(versions) or APP in found:
                raise ValueError("Installed versions changed. Refresh Runtimes and try again.")
            # Old Studio versions installed a stable lock under work/envs. Only adopt exact known paths.
            envs = config.workspace() / "work" / "envs"
            legacy = set()
            links = set()
            if is_plugin_runtime(runtime):
                provider = runtime_spec(runtime)["plugin"]
                for plugin in registry.load(workspace=config.workspace()).plugins():
                    if plugin.id == provider or runtime_plugins.runtime_id(plugin) == runtime:
                        if path := setup.env_dir(plugin):
                            links.add(path)
                            legacy.add(path)
                            if key := setup.lock_key(plugin):
                                legacy.add(envs / f"{setup.LOCK_ENV}{key}")
            else:
                legacy.update(legacy_env(item["lock"]) for item in stable_versions(runtime))
            # Include an older installation even if a managed record shadows the same stable version.
            candidates = {Path(r["env"]) for r in found.values()}
            candidates.update(p for p in legacy if p.is_dir() and not p.is_symlink() and
                              ((p / setup.DONE).is_file() or env_ready(p)))
            keep = {Path(r["env"]).resolve() for other, records in state["installs"].items() if other != runtime
                    for r in records.values() if r.get("env")}
            for other in chat_runtimes():
                if other != runtime:
                    keep.update(Path(r["env"]).resolve() for r in installs(other, state).values() if r.get("env"))
            deleting = set()
            for env in candidates:
                if env.is_symlink() or (not _owned(env) and (env not in legacy or envs.is_symlink())):
                    raise ValueError("This runtime uses an external environment. Its files were kept.")
                if self.in_use(env) or (loaded_env and env.resolve() == Path(loaded_env).resolve()):
                    raise ValueError("This runtime is running a model. Stop it first.")
                if env.resolve() in keep or (env in legacy and any(envs / u not in links for u in setup.env_users(env))):
                    continue
                deleting.add(env)
            # Detach a retained legacy environment from discovery until the user installs this runtime again.
            state.setdefault("detached", {})[runtime] = True
            for key in ("active", "installs", "history", "notices", "probes"):
                state[key].pop(runtime, None)
            for key, pins in list(state["pins"].items()):
                pins.pop(runtime, None)
                if not pins:
                    del state["pins"][key]
            # Rename first so a failed preflight or state write never leaves a partly usable environment.
            staged = []
            try:
                for path in deleting | {p for p in links if p.is_symlink() and p.resolve() in candidates}:
                    target = path.with_name(".removing-" + uuid.uuid4().hex)
                    path.rename(target)
                    staged.append((path, target))
                save_state(state)
            except BaseException:
                for path, target in reversed(staged):
                    target.rename(path)
                raise
            for _, target in staged:
                if target.is_symlink():
                    target.unlink()
                else:
                    shutil.rmtree(target)
        native_discovery.drop(runtime)
        self.on_change(runtime)

    def removable(self, runtime, vid, state=None):
        """'' when a version can be removed, else why not."""
        state = load_state() if state is None else state
        found = installs(runtime, state)
        if vid not in found:
            return "not installed"
        if vid == APP:
            return "Studio's own version"
        if found[vid].get("plugin_env"):
            return "the plugin's own environment; kept where it is"
        if not _owned(found[vid].get("env")):
            return "made by an earlier Studio; kept where it is"
        if active_version(runtime, state) == vid:
            return "active"
        if any(pins.get(runtime) == vid for pins in state["pins"].values() if isinstance(pins, dict)):
            return "pinned by a model"
        return ""

    def remove(self, runtime, vid, loaded_env=None):
        """Forget an unused version; delete its environment when no other version uses it."""
        self._manageable(runtime)
        with _STATE_LOCK:
            state = load_state()
            if why := self.removable(runtime, vid, state):
                raise ValueError(f"This version cannot be removed: {why}.")
            env = Path(state["installs"][runtime][vid]["env"])
            running = loaded_env is not None and Path(loaded_env).resolve() == env.resolve()
            if is_plugin_runtime(runtime) and not running:
                try:
                    running = bool(self.in_use(env))
                except Exception:
                    running = True  # cannot tell: keep it
            if running:
                raise ValueError("This version is running a model now. Wait for it to finish.")
            del state["installs"][runtime][vid]
            (state["probes"].get(runtime) or {}).pop(vid, None)
            state["history"][runtime] = [v for v in state["history"].get(runtime, []) if v != vid]
            shared = any(isinstance(r, dict) and r.get("env") == str(env)
                         for records in state["installs"].values() for r in records.values())
            save_state(state)
        native_discovery.drop(runtime, vid)  # a removed version's support is no longer anyone's
        if not shared and _owned(env):
            shutil.rmtree(env, ignore_errors=True)

    # -- model setup -------------------------------------------------------------------------------------------

    def offers(self, cfg, upstream=True):
        """Runtime versions that can load a configuration the active versions cannot: installed versions first (each
        checked in its own environment), else the newest upstream release whose tree defines the architecture (read
        from GitHub, never run; it is validated after install like any other). Nothing is installed here."""
        from kakapo.runtime import chat_runtimes as chat

        if not isinstance(cfg, dict) or cfg.get("model_file") or cfg.get("auto_map"):
            return []
        model_type = cfg.get("model_type")
        if not isinstance(model_type, str) or not re.fullmatch(r"[\w-]+", model_type):
            return []
        out = []
        state = load_state()
        for runtime in chat_runtimes():
            if not manageable(runtime):
                continue
            if runtime in chat.FAMILIES and not any(rule["model_type"] == model_type and chat._matches(rule, cfg)
                                                    for rule in chat.FAMILIES[runtime]):
                continue  # a reviewed family needs its rule whatever the library version
            spec, found = runtime_spec(runtime), installs(runtime, state)
            fits = []
            for vid, record in found.items():
                try:
                    verdict = self._check_models(runtime, vid, [{"config": cfg}]).get(config_digest(cfg))
                except ValueError:
                    continue  # an environment that does not answer offers nothing
                if verdict and verdict.get("architecture") and verdict.get("quantization") is not False:
                    fits.append({"runtime": runtime, "version": vid, "label": record.get("label"), "installed": True,
                                 "active": vid == active_version(runtime, state), "channel": record.get("channel")})
            out += fits
            if fits or not upstream or not spec.get("architectures"):
                continue
            try:
                release = self.sources.releases(spec["package"], limit=1)
                if not release:
                    continue
                version = release[0]["version"]
                path = spec["architectures"].format(model_type=model_type)
                if self.sources.defines(spec["repository"], path, [f"v{version}", version]):
                    out.append({"runtime": runtime, "version": f"latest-{version}", "label": version,
                                "installed": False, "active": False, "channel": "latest"})
            except runtime_sources.SourceError:
                continue  # offline: installed versions are all there is to offer
        return out

    def _manageable(self, runtime):
        spec = runtime_spec(runtime)
        if not spec.get("manage"):
            raise ValueError("This runtime is set up with each model and cannot be changed here.")
        if not available(runtime):
            raise ValueError("This runtime does not run on this computer.")
        return spec


def _owned(env):
    """Whether an environment is one this manager made (and so may delete)."""
    try:
        return env is not None and Path(env).resolve().parent == (config.runtimes_dir() / "envs").resolve()
    except OSError:
        return False


def _adopted(record):
    keep = ("channel", "label", "source", "env", "version", "commit", "lock_file")
    return {k: record.get(k) for k in keep}


def _passed_on(record, folder):
    """Whether a version's last validation on this model passed (its activation check or a pin check)."""
    key = _folder_key(folder)
    own = record.get("validation") or {}
    if own.get("ok") and own.get("folder") == key:
        return True
    return bool(((record.get("pinned_checks") or {}).get(key) or {}).get("ok"))


def _weights(folder):
    try:
        return sum(f.stat().st_size for f in Path(folder).glob("*.safetensors"))
    except OSError:
        return 0


# ----------------------------------------------------------------------------------------------------------- view

def view(models=None):
    """Everything the Runtimes section shows, from local state only."""
    from kakapo.runtime.manifest_rules import current_platform

    state = load_state()
    models = chat_models() if models is None else models
    manager = Manager(models=lambda: models)
    listener = current_listener()
    out = []
    for runtime, spec in CATALOG.items():
        by_model = set_up_with_models(runtime)
        is_on = available(runtime) or by_model
        found = installs(runtime, state) if is_on else {}
        active = active_version(runtime, state, found=found) if is_on else None
        entry = {"id": runtime, "name": spec["name"], "package": spec["package"], "repository": spec["repository"],
                 "uses": spec["uses"], "available": is_on, "manage": bool(spec.get("manage")) and is_on and not by_model,
                 "reason": WITH_MODELS if by_model else spec.get("reason"), "active": active, "default": default_version(runtime, state, found=found) if is_on else None,
                 "notice": state["notices"].get(runtime), "updates": None, "stable": [], "versions": [],
                 "builds": [{"variant": v.name, "backend": v.backend, "experimental": v.previewed(current_platform())}
                            for v in plugin_builds(runtime)] if is_on else []}
        mine = (models if spec["uses"] == "chat" else manager._models_of(runtime)) if entry["manage"] else []
        if entry["manage"]:
            for item in stable_versions(runtime):
                entry["stable"].append({"id": item["id"], "label": item["label"], "lock": item["lock"],
                                        "verified": item["verified"], "installed": item["id"] in found, **_build(item)})
            if update := state["updates"].get(runtime):
                have = {r.get("version") for r in found.values()}
                commits = {r.get("commit") for r in found.values()}
                entry["updates"] = {"checked": update.get("checked"),
                                    "releases": [dict(r, installed=r["version"] in have) for r in update.get("releases", [])],
                                    "commits": [dict(c, installed=c["commit"] in commits) for c in update.get("commits", [])]}
            def hears(m):
                # Where the Reviewer's listening model was checked to listen: the page offers only those moves.
                if listener is None or _folder_key(m["folder"]) != listener or spec["uses"] != "chat":
                    return []
                return [v for v, r in found.items() if v != APP and _heard_on(r, m["folder"])] + (
                    [APP] if in_process_listens(m["folder"]) else [])

            for vid, record in found.items():
                users = []
                for m in mine:
                    pin = pinned(m["folder"], state).get(runtime)
                    uses = pin == vid or (pin is None and m["runtime"] == runtime and active == vid)
                    support = cached_support(runtime, vid, m["config"], state) if spec["uses"] == "chat" else None
                    if uses or support:
                        verified = hears(m)
                        users.append({"folder": m["folder"], "label": m["label"], "roles": m["roles"], "using": uses,
                                      "pinned": pin == vid, "compatible": support, "ready": m.get("ready"),
                                      "pinnable": spec["uses"] == "plugins",
                                      "listens": listener is not None and _folder_key(m["folder"]) == listener,
                                      "hears": verified, "bundled": APP in verified})
                    elif spec["uses"] == "plugins":
                        # a plugin model can be pinned to any installed build of its runtime (validated when pinned)
                        users.append({"folder": m["folder"], "label": m["label"], "roles": [], "using": False,
                                      "pinned": False, "compatible": None, "ready": m.get("ready"), "pinnable": True,
                                      "listens": False})
                why = manager.removable(runtime, vid, state)
                entry["versions"].append({
                    "id": vid, "label": record.get("label"), "channel": record.get("channel"),
                    "source": record.get("source"), "active": vid == active, "default": vid == entry["default"],
                    "version": record.get("version"), "commit": record.get("commit"), "origin": record.get("origin", ""),
                    "title": record.get("title", ""), "installed": record.get("installed"),
                    "packages": record.get("packages") or [], "validation": record.get("validation"),
                    "variant": record.get("variant"), "backend": record.get("backend"),
                    "removable": not why, "why": why,
                    "models": users})
        elif is_on:
            for version, names in sorted(plugin_versions(runtime).items()):
                entry["versions"].append({"id": f"plugin-{version}", "label": version, "channel": "plugin",
                                          "source": "plugin", "active": False, "default": False, "packages": [],
                                          "models": [{"label": n, "roles": [], "using": True} for n in sorted(set(names))],
                                          "removable": False, "why": "managed by each model's set-up"})
            if version := app_version(runtime):
                entry["versions"].insert(0, {"id": APP, "label": version, "channel": "bundled", "source": "studio",
                                             "active": False, "default": False, "packages": [], "models": [],
                                             "removable": False, "why": "Studio's own version"})
        history = [v for v in state["history"].get(runtime) or []
                   if (v in found or (v == DEFAULT and spec["uses"] == "plugins" and state["active"].get(runtime))) and v != active]
        entry["actions"] = _actions(entry, bool(history))
        if history and history[-1] == DEFAULT:
            stable = stable_versions(runtime)
            entry["previous"] = {"id": DEFAULT, "label": stable[0]["label"] if stable else "", "default": True}
        else:
            entry["previous"] = {"id": history[-1], "label": found[history[-1]].get("label")} if history else None
        entry["recommended"] = recommend(runtime, entry, found, state, mine) if is_on else None
        out.append(entry)
    unsupported = [{"folder": m["folder"], "label": m["label"], "model_type": m["config"].get("model_type"),
                    "roles": m["roles"],
                    "fits": [{"runtime": r, "version": v} for r in chat_runtimes() if available(r)
                             for v in installs(r, state) if cached_support(r, v, m["config"], state)]}
                   for m in models if m["runtime"] is None]
    heard = next((m for m in models if listener is not None and _folder_key(m["folder"]) == listener), None)
    return {"platform": current_platform(), "runtimes": out, "unsupported": unsupported,
            "listener": {"folder": heard["folder"], "label": heard["label"]} if heard else None}


def _newer(a, b):
    """Whether version `a` is strictly newer than `b` (PEP 440); False when either is unknown or not a version."""
    try:
        from packaging.version import Version

        return Version(str(a)) > Version(str(b))
    except Exception:
        return False


def recommend(runtime, entry, found, state, models):
    """The one action the Runtimes page offers first for a managed runtime, or None for a view-only one:
    - "install": nothing runs this runtime yet; install and use its first stable pin (verified with this Studio).
    - "use": the same, when that pin is already installed but not in use: activate it (validated), never reinstall.
    - "update": a stable pin, verified with this Studio, that is strictly newer than the version in use, not known to
      fail a model a role uses there, and not failed before. Never a downgrade, never an upstream build.
    - "check": otherwise; "upstream_newer" counts newer upstream releases from the last check, which stay opt-in under
      Advanced (Latest) because Studio has not verified them.
    "installed" says the target is installed already, so the action only activates it. Every one of them still
    validates on a local model before anything switches."""
    if not entry["manage"]:
        return None
    stable = stable_versions(runtime)
    active = entry["active"]
    if active is None:
        if not stable:
            return None
        first = stable[0]
        if first["id"] in found:
            return {"action": "use", "version": first["id"], "label": first["label"], "installed": True}
        return {"action": "install", "version": first["id"], "label": first["label"], "installed": False}
    current = found[active].get("version")
    following = [m for m in models if m["runtime"] == runtime and runtime not in pinned(m["folder"], state)]
    for item in stable:
        record = found.get(item["id"]) or {}
        version = item["entry"].get("version") or record.get("version")
        if item["id"] == active or not (version and current and _newer(version, current)):
            continue
        if (record.get("validation") or {}).get("ok") is False:
            continue
        if any(m["roles"] and cached_support(runtime, item["id"], m["config"], state) is False for m in following):
            continue
        return {"action": "update", "version": item["id"], "label": version, "from": found[active].get("label"),
                "installed": item["id"] in found}
    releases = (state["updates"].get(runtime) or {}).get("releases") or []
    newer = [r["version"] for r in releases if current and _newer(r["version"], current)]
    return {"action": "check", "upstream_newer": len(newer)}


def _suffix(build):
    """A plugin runtime's build in a version id (a CUDA and a CPU environment of one release differ); '' for chat."""
    return f"-{build['variant']}" if build and build.get("variant") else ""


def _actions(entry, earlier):
    """Only what works for this runtime here."""
    if not entry["manage"]:
        return []
    actions = ["install", "check", "activate", "pin", "remove"]
    if entry["uses"] == "chat":
        actions.append("probe")
    if earlier:
        actions.append("rollback")
    return actions
