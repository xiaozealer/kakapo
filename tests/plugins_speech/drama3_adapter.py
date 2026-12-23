"""Drama 3's adapter (plugins/fishaudio.drama3/adapter.py) with its model replaced by the stand-in (standin.py), for the
mlx-audio runtime's worker to run in tests: its lowering, its guard (assess) and its retry seeds are its own; loading,
one take and several lines together are the stand-in's, which records what it was given as Drama 3's stand-in always
did ({"req": request with its seed, "out"}, {"together": [requests], "outs", "batch"})."""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from standin import PLUGINS, Model, act, record, said, seconds_of, tone  # noqa: E402

FOLDER = PLUGINS / "fishaudio.drama3"
sys.path.insert(0, str(FOLDER))  # the adapter's lowering.py and drama3_text.py, as when the runtime loads it
spec = importlib.util.spec_from_file_location("drama3_adapter_under_test", FOLDER / "adapter.py")
real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(real)

from _vs_speech import TakeResult  # noqa: E402  (the runtime's, beside its worker)

RATE = 44100
DEFAULTS, RETRY_OFFSETS, lower, assess = real.DEFAULTS, real.RETRY_OFFSETS, real.lower, real.assess
__all__ = ["DEFAULTS", "RETRY_OFFSETS", "lower", "assess", "load_model", "speak", "speak_together"]


def load_model(folder):
    record({"load": folder})
    return Model(folder, RATE)


def speak(model, request, seed, out, progress):
    req = {**request.params, "seed": int(seed)}
    record({"req": req, "out": out})
    act(req, progress)
    return TakeResult(out, tone(out, seconds_of(req), RATE, progress))


def speak_together(model, requests, seeds, outs, batch, progress):
    reqs = [{**q.params, "seed": int(s)} for q, s in zip(requests, seeds)]
    record({"together": reqs, "outs": outs, "batch": batch})
    if any(said(r).startswith("fail") for r in reqs):
        raise RuntimeError("model exploded")
    return [TakeResult(o, tone(o, seconds_of(r), RATE, lambda f, stage, k=k: progress((k + f) / len(reqs), stage)))
            for k, (r, o) in enumerate(zip(reqs, outs))]
