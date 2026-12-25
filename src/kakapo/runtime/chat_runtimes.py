"""Resolve local text checkpoints for both discovery and loading. Never execute repository code."""
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import tomllib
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


def options(cfg, engine, managed=True, *, inspect_managed=False):
    """Start with stable discovery metadata and let a probed active runtime refine it. A worker checks
    its own loader with managed=False. Only reviewed layouts are offered to the MLX-VLM adapter."""
    if (not isinstance(cfg, dict) or cfg.get("model_file") or not isinstance(cfg.get("model_type"), str)
            or not re.fullmatch(r"[\w-]+", cfg["model_type"])):
        raise ValueError("Choose a model with a built-in architecture. Custom model code is disabled.")
    if engine == TORCH:
        if managed and isolated(TORCH):  # the library that knows is in the worker's environment, which checks again
            names = cfg.get("architectures") or [""]
            if "quantization" in cfg or not (str(names[0]).endswith("ForCausalLM")
                                             or str(names[0]).endswith("ForConditionalGeneration") and isinstance(cfg.get("text_config"), dict)):
                raise ValueError("Choose a Transformers causal language model without MLX quantization.")
            return [TORCH]
        from transformers.models.auto.modeling_auto import MODEL_FOR_CAUSAL_LM_MAPPING_NAMES
        if cfg["model_type"] not in MODEL_FOR_CAUSAL_LM_MAPPING_NAMES or "quantization" in cfg:
            raise ValueError("Choose a Transformers causal language model without MLX quantization.")
        return ["torch"]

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


def resolve(folder, engine, *, for_load=False):
    if engine == "mlx" and (runtime := _pinned(folder)):
        return runtime
    cfg = metadata(folder / "config.json")
    try:
        available = options(cfg, engine)
    except ValueError:
        if not for_load or engine != "mlx":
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


def label(folder):
    """Only inspect competing loaders for managed families. Never load model weights here."""
    try:
        cfg = metadata(folder / "config.json")
        if config.backend() != "mlx":
            return "torch"
        if runtime := _pinned(folder):
            return runtime
        if any(rule["model_type"] == cfg.get("model_type") for rules in FAMILIES.values() for rule in rules):
            return resolve(folder, "mlx")
        return "mlx-lm" if cfg.get("model_type") else None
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
        from kakapo import llm_builtin

        return not config.has_packages(llm_builtin.PACKAGES[TORCH])
    if runtime not in runtime_manager.chat_runtimes():
        return False
    chosen = runtime_manager.binding(runtime, folder)
    return chosen is None or chosen["python"] is not None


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
