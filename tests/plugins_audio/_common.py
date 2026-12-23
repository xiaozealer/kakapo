"""Shared by the stand-in entries: load a bundled plugin's worker.py by path, as the host starts it, without the model."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "src" / "kakapo" / "plugins"


def plugin_worker(plugin_id):
    """The plugin's worker.py as a module (its folder first on sys.path, so `_vs_worker` is the plugin's own copy)."""
    folder = PLUGINS / plugin_id
    sys.path.insert(0, str(folder))
    if str(ROOT / "src") not in sys.path:
        sys.path.append(str(ROOT / "src"))
    spec = importlib.util.spec_from_file_location("plugin_worker", folder / "worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
