"""The Nemotron 3 Diarization plugin's worker with a stand-in for the model.

The plugin's nemotron_model.Diarizer is replaced by a subclass that loads nothing: it takes its build and repo from the
backend it is given as the real one does, and its _segments gives fixed turns for a file that is not silent (none for a
silent one). The real Diarizer.__call__ (sorting, rounding, cap_speakers) and the shipped worker do the rest.
VS_STANDIN_TURNS: the turns, as JSON [[start, end, speaker], ...] (default: three speakers, two of them overlapping).
VS_STANDIN_RECORD: a file the stand-in appends what it was given to, one JSON line per call (path, rate, channels,
frames). VS_STANDIN_DELAY: seconds per recording.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("nvidia.nemotron3-diarization")
nm = mod.nm

TURNS = [[0.0, 4.12, 0], [3.8, 9.5, 1], [9.6, 10.0, 2]]


class Diarizer(nm.Diarizer):
    def __init__(self, backend):
        self.backend = backend
        self.model_id = nm.MODELS[backend]
        self.turns = json.loads(os.environ.get("VS_STANDIN_TURNS") or "null") or TURNS
        self.delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))

    def _segments(self, wav):
        import soundfile as sf

        y, sr = sf.read(wav, dtype="float32", always_2d=True)
        record = os.environ.get("VS_STANDIN_RECORD")
        if record:
            with open(record, "a", encoding="utf-8") as f:
                f.write(json.dumps({"path": wav, "rate": sr, "channels": y.shape[1], "frames": len(y)}) + "\n")
        if self.delay:
            time.sleep(self.delay)
        if len(y) == 0 or float(abs(y).max()) < 1e-4:
            return []
        return [tuple(t) for t in self.turns]


nm.Diarizer = Diarizer

if __name__ == "__main__":
    mod.Nemotron3Diarization().serve()
