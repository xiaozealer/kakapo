"""Resolve local text checkpoints for both discovery and loading. Never execute repository code."""
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kakapo import config

LOCKS = Path(__file__).with_name("locks")
FAMILIES = tomllib.loads((LOCKS / "chat-runtimes.toml").read_text())
TORCH = "torch"  # Transformers on PyTorch: in Studio's process where it has them, else in the listening models' environment
_SETUP = threading.Lock()


def _matches(rule, cfg):
    return (all(cfg.get(key) == value for key, value in rule.get("requires", {}).items())
            and all(type(cfg.get(key)) is int and cfg[key] > 0 for key in rule.get("positive", ()))
            and all(type(cfg.get(key)) is int and cfg[key] >= 0 for key in rule.get("nonnegative", ())))


@dataclass(frozen=True)
class ChatEngine:
    """Capabilities of the implementation. A particular checkpoint still has to pass its own checks."""
    backends: tuple[str, ...]
    library: str
    loaders: tuple[str, ...]
    match: Callable
    packages: tuple[str, ...]
    native_tools: bool = False
    listening: bool = False
    hidden_states: bool = False
    managed_versions: bool = False


def _torch_options(cfg, managed, inspect_managed):
    if managed and isolated(TORCH):  # the library that knows is in the worker's environment, which checks again
        names = cfg.get("architectures")
        architecture = names[0] if isinstance(names, list) and names and isinstance(names[0], str) else ""
        causal = architecture.endswith("ForCausalLM")
        conditional = architecture.endswith("ForConditionalGeneration") and isinstance(cfg.get("text_config"), dict)
        if "quantization" in cfg or not (causal or conditional):
            raise ValueError("Choose a Transformers causal language model without MLX quantization.")
        return [TORCH]
    from transformers.models.auto.modeling_auto import MODEL_FOR_CAUSAL_LM_MAPPING_NAMES
    if cfg["model_type"] not in MODEL_FOR_CAUSAL_LM_MAPPING_NAMES or "quantization" in cfg:
        raise ValueError("Choose a Transformers causal language model without MLX quantization.")
    return [TORCH]


def _mlx_options(cfg, managed, inspect_managed):
    found = []
    if managed:
        from kakapo.runtime import runtime_manager
        if cfg["model_type"] in runtime_manager.runtime_spec("mlx-lm")["model_types"]:
            found.append("mlx-lm")
    else:
        # The isolated worker must verify its own loader rather than trusting catalogue hints.
        try:
            from mlx_lm import utils
            utils._get_classes(cfg)
        except (ValueError, AttributeError, ImportError, TypeError):
            pass
        else:
            found.append("mlx-lm")
    hint = ""
    for runtime, rules in FAMILIES.items():
        for rule in rules:
            if rule["model_type"] == cfg["model_type"]:
                hint = rule.get("example", "")
                if _matches(rule, cfg):
                    found.append(runtime)
                    break
    if managed:
        found = _managed(cfg, found, inspect_managed)
    if not found:
        if hint:
            raise ValueError(f"For this architecture on Mac, search for {hint}.")
        raise ValueError("This architecture is unavailable in the installed MLX runtime.")
    return found


# An engine is implemented by Studio. Hub metadata may select one of its
# compatible loaders but cannot introduce a new engine or enable capabilities.
ENGINES = {
    "mlx": ChatEngine(("mlx",), "mlx", ("mlx-lm", "mlx-vlm"), _mlx_options, ("mlx_lm", "xgrammar"),
                      native_tools=True, listening=True, hidden_states=True, managed_versions=True),
    TORCH: ChatEngine(("cuda", "cpu"), "transformers", (TORCH,), _torch_options, ("torch", "transformers", "xgrammar")),
}


def default_engine():
    backend = config.host_backends()[0]
    for name, spec in ENGINES.items():
        if backend in spec.backends:
            return name
    raise ValueError(f"No local chat engine for backend {backend!r}.")


def for_loader(runtime):
    for name, spec in ENGINES.items():
        if runtime in spec.loaders:
            return name
    raise ValueError("Unknown chat loader.")


def profile(engine):
    if engine not in ENGINES:
        raise ValueError("Unknown chat engine.")
    return ENGINES[engine]


def options(cfg, engine, managed=True, *, inspect_managed=False):
    """Match without running model code. An isolated worker checks its own loader again."""
    if (not isinstance(cfg, dict) or cfg.get("model_file") or not isinstance(cfg.get("model_type"), str)
            or not re.fullmatch(r"[\w-]+", cfg["model_type"])):
        raise ValueError("Choose a model with a built-in architecture. Custom model code is disabled.")
    spec = profile(engine)
    matches = [name for name in spec.match(cfg, managed, inspect_managed) if name in spec.loaders]
    if not matches:
        raise ValueError("No compatible local chat loader.")
    return matches


def _managed(cfg, found, inspect_managed):
    from kakapo.runtime import runtime_manager

    try:
        verdicts = runtime_manager.supported_by_active(cfg)
    except (OSError, ValueError):
        return found
    found = list(found)
    for runtime, ok in verdicts.items():
        # Hub inspection and first load of a local import can both encounter
        # an unseen architecture. Browsing must never spin up a loader.
        if inspect_managed and ok is None and (runtime not in FAMILIES or runtime in found):
            ok = runtime_manager.Manager().check_config(runtime, cfg)
        if ok is False and runtime in found:
            found.remove(runtime)
        elif ok and runtime not in found and runtime not in FAMILIES:
            # A reviewed family still needs its rule; a native loader only needs its own check.
            found.insert(0, runtime)
    return found


def metadata(path):
    if path.stat().st_size > 2**20:
        raise ValueError("Oversized model configuration.")
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("Invalid model configuration.")
    return obj


def _model_config(folder):
    cfg = metadata(folder / "config.json")
    if cfg.get("model_file"):
        raise ValueError("Choose a model with a built-in architecture. Custom model code is disabled.")
    return cfg


def resolve(folder, engine, *, for_load=False):
    spec = profile(engine)
    cfg = _model_config(folder)
    if spec.managed_versions and (runtime := _pinned(folder)) in spec.loaders:
        return runtime
    try:
        available = options(cfg, engine)
    except ValueError:
        if not for_load or not spec.managed_versions:
            raise
        # Try the installed loader before rejecting a model missing from
        # the shipped catalogue. Known negative probes are respected.
        available = options(cfg, engine, inspect_managed=True)
    source = folder / ".voice-source.json"
    if source.is_file():
        requested = metadata(source).get("runtime")
        # Older snapshots recorded the hardware backend ('mlx'), not a loader.
        if requested in available:
            return requested
    return available[0]


def checked_label(folder):
    """Inspect the loader without starting a worker. Surface configuration errors before suggesting setup."""
    cfg = _model_config(folder)
    engine = default_engine()
    spec = profile(engine)
    if spec.managed_versions and (runtime := _pinned(folder)) in spec.loaders:
        return runtime
    if len(spec.loaders) > 1 and any(rule["model_type"] == cfg.get("model_type") for rules in FAMILIES.values() for rule in rules):
        return resolve(folder, engine)
    return spec.loaders[0] if cfg.get("model_type") or len(spec.loaders) == 1 else None


def label(folder):
    """Best-effort loader label for catalogues that can include incomplete models."""
    try:
        return checked_label(folder)
    except (OSError, ValueError, RecursionError):
        return None


def _pinned(folder):
    from kakapo.runtime import runtime_manager

    try:
        return runtime_manager.pinned_runtime(folder)
    except (OSError, ValueError):
        return None


def installable():
    """The runtimes a chat model may need set up: the managed ones, and PyTorch."""
    from kakapo.runtime import runtime_manager

    return [*runtime_manager.chat_runtimes(), TORCH]


def setup_message(runtime):
    if runtime == TORCH:
        return "This model needs PyTorch, which comes with Kakapo Director. Set up Kakapo Director in Models, then choose this model again."
    return f"Set up {runtime.upper()} in Settings → Runtimes before choosing this model."


class NeedsSetup(ValueError):
    """The model's runtime runs in an environment that is not installed."""


def executable(runtime, folder=None):
    """The Python of the isolated environment a model of `runtime` runs in (its pinned version, else the runtime's
    active one), or None when that runs in Studio's process or is not installed."""
    from kakapo.runtime import runtime_manager

    if runtime == TORCH:
        return _torch_python() if isolated(TORCH) else None
    if runtime not in runtime_manager.CATALOG:
        return None
    chosen = runtime_manager.binding(runtime, folder)
    return chosen["python"] if chosen else None


def _torch_python():
    from kakapo import models

    python = config.listening_python()
    return Path(python) if os.path.abspath(python) != os.path.abspath(sys.executable) and models.env_complete("pipeline", python) else None


def isolated(runtime, folder=None):
    """Chat engines are independently installed workers. A missing worker needs explicit setup."""
    from kakapo.runtime import runtime_manager

    if runtime == TORCH:  # the desktop app's own Python is the editor's, without PyTorch
        return not config.has_packages(profile(TORCH).packages)
    if runtime not in runtime_manager.chat_runtimes():
        return False
    chosen = runtime_manager.binding(runtime, folder)
    return chosen is None or chosen["python"] is not None


def ready(runtime, folder=None):
    """An in-process loader has no separate executable. Missing isolated workers need explicit setup."""
    for_loader(runtime)
    return not isolated(runtime, folder) or bool(executable(runtime, folder))


def worker_python(runtime, folder=None):
    """None: run in Studio's process. Else the Python to start the worker with. NeedsSetup when it is not installed."""
    if not isolated(runtime, folder):
        return None
    python = executable(runtime, folder)
    if not python:
        raise NeedsSetup(setup_message(runtime))
    return python


def _lock(runtime):
    if runtime not in FAMILIES:
        raise ValueError("Unknown chat worker runtime.")
    return LOCKS / f"chat-{runtime}.txt"


def environment(runtime):
    digest = hashlib.sha256(_lock(runtime).read_bytes()).hexdigest()[:16]
    return config.workspace() / "work" / "envs" / f"chat-{runtime}-py313-{digest}"


def prepare(runtime, stopped, manager=None):
    """Called on explicit setup only (Set Up, or downloading a model that needs it). Installs the runtime's stable
    version through the runtime manager, which reuses an environment an earlier Studio made, and, when the runtime has
    no version to run yet, activates it: the user asked for this runtime, and activation validates it first (with any
    local model that would use it). A failed or cancelled activation leaves it installed and inactive. Never installs
    packages during inference or search."""
    from kakapo.runtime import runtime_manager, setup

    if runtime == TORCH:
        return _prepare_torch(stopped)
    if runtime not in runtime_manager.chat_runtimes():
        return

    with _SETUP:
        if executable(runtime):
            return
        manager = manager or runtime_manager.studio_manager()
        try:
            vid = manager.install(runtime, "stable", stopped=stopped)
            if stopped():
                raise runtime_manager.Stopped()  # (setup.Stopped is a RuntimeError: it would read as a failed install)
            if not executable(runtime):
                manager.activate(runtime, vid, stopped=stopped)
        except runtime_manager.Stopped:
            raise setup.Stopped() from None
        except RuntimeError as exc:
            raise ValueError(f"Could not install {runtime}. Check disk space and connectivity, then retry.") from exc
        if stopped():
            raise setup.Stopped()


def _prepare_torch(stopped):
    """The listening models' environment, as setting up a Kakapo Director makes it."""
    from kakapo import models
    from kakapo.runtime import setup

    if not isolated(TORCH):
        return
    home = Path(config.listening_python()).parents[1]
    with setup.making_lock(home):
        if executable(TORCH):
            return
        was_there = home.exists()
        try:
            for command in models.env_commands("pipeline"):
                if stopped():
                    raise setup.Stopped()
                setup.run_command(command, stopped)
        except BaseException as exc:
            if not was_there:
                shutil.rmtree(home, ignore_errors=True)
            if isinstance(exc, setup.Stopped) or not isinstance(exc, Exception):
                raise
            raise ValueError("Could not set up PyTorch. Check disk space and connectivity, then retry.") from exc
