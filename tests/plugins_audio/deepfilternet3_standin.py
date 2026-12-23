"""The DeepFilterNet 3 plugin's worker with a stand-in for the model: "cleaning" a window halves it.

Everything else is the shipped worker: reading every channel, resampling to 48 kHz and back, windows and cross-fades,
cancel between windows, exact lengths, writing 24-bit WAV at the input's rate. Small windows here, so a few seconds of
audio already take several. VS_STANDIN_DELAY: seconds the stand-in takes per window (for the cancel tests).
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("rikorose.deepfilternet3")


class StandIn(mod.DeepFilterNet3):
    chunk_s = 2.0
    overlap_s = 0.25

    def load(self, weights, cache, tmp, options, progress):
        progress(0.5, "loading the stand-in")
        self.delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
        self.windows = []
        return {"model": "stand-in", "model_sample_rate": mod.MODEL_SR}

    def denoise_chunk(self, x):
        assert x.ndim == 2 and x.shape[0] <= 8, x.shape  # channels x frames
        self.windows.append(x.shape[1])
        if self.delay:
            time.sleep(self.delay)
        return x * 0.5


if __name__ == "__main__":
    StandIn().serve()
