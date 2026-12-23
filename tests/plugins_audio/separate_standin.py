"""The Mel-Band RoFormer plugin's worker with a stand-in for the model: the "voice" is half of the input.

Everything else is the shipped worker: reading, channel handling, resampling, windows and cross-fades, cancel between
windows, exact lengths, writing. Small windows here, so a few seconds of audio already take several.
VS_STANDIN_DELAY: seconds the stand-in takes per window (for the cancel tests).
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("kimberleyjensen.mel-band-roformer")


class StandIn(mod.MelBandRoformer):
    chunk_s = 2.0
    overlap_s = 0.25

    def load(self, weights, cache, tmp, options, progress):
        progress(0.5, "loading the stand-in")
        self.delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
        return {"model": "stand-in"}

    def separate_chunk(self, x):
        assert x.ndim == 2 and x.shape[1] == mod.MODEL_CHANNELS, x.shape
        if self.delay:
            time.sleep(self.delay)
        return x * 0.5


if __name__ == "__main__":
    StandIn().serve()
