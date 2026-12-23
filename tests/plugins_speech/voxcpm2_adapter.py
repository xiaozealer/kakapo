"""VoxCPM2's adapter (plugins/openbmb.voxcpm2/adapter.py) with its model replaced by the stand-in (standin.py), for the
mlx-audio runtime's worker to run in tests: its lowering, its guard (assess) and its voice design are its own; loading
and one take are the stand-in's, which records what it was given as VoxCPM2's stand-in always did ({"req": request with
its seed, "out"})."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from standin import PLUGINS, Model, act, record, seconds_of, tone  # noqa: E402

FOLDER = PLUGINS / "openbmb.voxcpm2"
sys.path.insert(0, str(FOLDER))  # the adapter's lowering.py and voxcpm_text.py, as when the runtime loads it
spec = importlib.util.spec_from_file_location("voxcpm2_adapter_under_test", FOLDER / "adapter.py")
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)

from _vs_speech import TakeResult  # noqa: E402  (the runtime's, beside its worker)

RATE = 48000
DEFAULTS, lower, assess = real.DEFAULTS, real.lower, real.assess
__all__ = ["DEFAULTS", "OPS", "lower", "assess", "load_model", "speak"]


def load_model(folder):
    record({"load": folder})
    return Model(folder, RATE)


def speak(model, request, seed, out, progress):
    req = {**request.params, "seed": int(seed)}
    record({"req": req, "out": out})
    act(req, progress)
    return TakeResult(out, tone(out, seconds_of(req), RATE, progress))


real.speak = speak  # the adapter's voice design makes its take with this
OPS = real.OPS
