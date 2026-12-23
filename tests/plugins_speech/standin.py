"""A bundled speech plugin's worker with its model replaced by a stand-in, for tests: no model is loaded or run.

The entry files beside this one load a plugin's own worker.py by path, subclass its worker and replace only the model
calls (load_model, speak, release): the stand-in writes a short tone as long as the text would take to say and records
the native request it was given. Everything else (the lowering, takes, guards, files, the protocol) is the plugin's own.
VoxCPM2 on a Mac and Drama 3 are run by the mlx-audio runtime: their stand-ins are adapters (voxcpm2_adapter.py,
drama3_adapter.py: Drama 3's speak_together too, recorded as {"together": [requests], "outs", "batch"}, a tone for
each) that the runtime's own worker runs; serve() below is VoxCPM2's NVIDIA worker with the stand-in model.

Environment:
  VS_STANDIN_LOG      a file each request is appended to, as a JSON line {"req": ..., "out": ...}
  VS_STANDIN_DELAY    seconds to wait after each half second of audio (default 0.005, so a run can be cancelled in mid-item)
  VS_STANDIN_LONG     seeds (comma separated) whose take runs on: 60 s of tone whatever the text
  VS_STANDIN_OOM      a file: a text starting "oom" runs out of memory while that file does not exist (it is made then),
                      so it fails in the first worker and succeeds in the next
A text starting "fail" fails its item; one starting "slow" takes about 3 s, in small steps, so it can be stopped.
"""
import importlib.util
import json
import math
import os
import struct
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
SECONDS_PER_CHAR = 0.06


class Model:
    def __init__(self, name, sample_rate):
        self.name, self.sample_rate = name, sample_rate


def record(obj):
    log = os.environ.get("VS_STANDIN_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def tone(out, seconds, sr, progress):
    """A 240 Hz tone of `seconds` at `sr` into `out`, half a second at a time, reporting progress after each half."""
    period = [struct.pack("<h", int(6000 * math.sin(2 * math.pi * i / (sr / 240.0)))) for i in range(int(sr / 240))]
    cycle = b"".join(period)
    n = int(round(seconds * sr))
    chunk = sr // 2
    delay = float(os.environ.get("VS_STANDIN_DELAY") or 0.005)  # a model takes its time: a run can be cancelled in mid-item
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        done = 0
        while done < n:
            k = min(chunk, n - done)
            data = (cycle * (k // len(period) + 2))[: 2 * k]
            w.writeframes(data)
            done += k
            if delay:
                time.sleep(delay)
            progress(0.1 + 0.85 * done / n, "speaking")
    return n / sr


def said(req):
    """The line's words after any bracketed direction or sound."""
    return str(req.get("text") or "").split("]")[-1].strip()


def act(req, progress):
    """What the line's text asks of the stand-in (after any bracketed direction or sound): "fail..." fails, "oom..."
    runs out of memory once (VS_STANDIN_OOM), "slow..." takes about 3 s, reporting progress (so a cancel stops it)."""
    words = said(req)
    marker = os.environ.get("VS_STANDIN_OOM")
    if words.startswith("oom") and marker and not os.path.exists(marker):
        open(marker, "w").close()
        raise MemoryError("[metal::malloc] Unable to allocate 8912896000 bytes for buffer.")
    if words.startswith("fail"):
        raise RuntimeError("model exploded")
    if words.startswith("slow"):
        for k in range(60):
            time.sleep(0.05)
            progress(0.2 + 0.6 * k / 60, "speaking")


def seconds_of(req):
    long = {int(x) for x in (os.environ.get("VS_STANDIN_LONG") or "").split(",") if x.strip()}
    return 60.0 if int(req.get("seed", 0)) in long else min(40.0, 0.3 + SECONDS_PER_CHAR * len(req["text"]))


def serve(plugin_id, class_name, sample_rate):
    folder = PLUGINS / plugin_id
    sys.path.insert(0, str(folder))  # the plugin's own lowering.py and _vs_worker.py, as when it is started by path
    spec = importlib.util.spec_from_file_location(f"{plugin_id}.worker", folder / "worker.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # as a module the shim can find: its batch_size reads the plugin.toml beside its file
    spec.loader.exec_module(mod)
    base = getattr(mod, class_name)

    class StandIn(base):
        def load_model(self, name):
            record({"load": name})
            return Model(name, sample_rate)

        def speak(self, req, out, progress, info=None):
            record({"req": req, "out": out})
            act(req, progress)
            if info is not None:
                info.update(pieces=1, retries=0)
            return tone(out, seconds_of(req), sample_rate, progress)

        def release(self):
            pass

    StandIn().serve()
