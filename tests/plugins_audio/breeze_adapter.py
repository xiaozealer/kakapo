"""Breeze TTS 2's adapter (plugins/breezeblue.breeze-tts2/adapter.py) with mlx-audio's model replaced by the stand-in
(breeze_model.py), for the mlx-audio runtime's worker to run in tests: everything but loading is the shipped adapter's."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common import PLUGINS  # noqa: E402
from breeze_model import Model  # noqa: E402

FOLDER = PLUGINS / "breezeblue.breeze-tts2"
sys.path.insert(0, str(FOLDER))  # the adapter's breeze_text.py, as when the runtime loads it
spec = importlib.util.spec_from_file_location("breeze_adapter_under_test", FOLDER / "adapter.py")
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)

LOAD_SETTINGS, lower, speak, OPS = real.LOAD_SETTINGS, real.lower, real.speak, real.OPS
__all__ = ["LOAD_SETTINGS", "load_model", "lower", "speak", "OPS"]


def load_model(folder):
    return Model(folder)
