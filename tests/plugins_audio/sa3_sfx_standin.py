"""The Stable Audio 3 Small-SFX plugin's worker with a stand-in for the model.

The stand-in makes stereo at 44.1 kHz, about as long as asked (a few frames short, as a decoder may be), a quiet tone
whose pitch comes from the description and the seed, and reports each of its 8 steps. Everything else is the shipped
worker. VS_STANDIN_DELAY: seconds per step.
"""
import os
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("stabilityai.stable-audio-3-sfx")
SR = 44100


def standin_hz(prompt, seed):
    return 200.0 + (zlib.crc32(prompt.encode("utf-8")) + seed) % 400


class StandIn(mod.StableAudioSfx):
    def build(self, folder):
        import numpy as np

        delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))

        def make(prompt, seconds, seed, step):
            for i in range(mod.STEPS):
                if delay:
                    time.sleep(delay)
                step(i + 1, mod.STEPS)
            t = np.arange(max(1, int(SR * seconds) - 7)) / SR
            y = (0.2 * np.sin(2 * np.pi * standin_hz(prompt, seed) * t)).astype(np.float32)
            return np.stack([y, -y], axis=1)

        return make, SR, "cpu"


if __name__ == "__main__":
    StandIn().serve()
