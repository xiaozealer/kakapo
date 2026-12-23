"""The MOSS-SoundEffect 2.0 plugin's worker with a stand-in for the model.

The stand-in "model" makes the length it is asked for (in tenths of a second, as the pipeline does) of a quiet tone
whose pitch comes from the description and the seed, so a result tells what the model was given; it reports each of
its 100 steps. Everything else is the shipped worker: the weights' check, the item's checks, the length, the file.
VS_STANDIN_DELAY: seconds per step (for the cancel tests).
"""
import os
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("openmoss.moss-soundeffect-2")


def standin_hz(prompt, seed):
    return 200.0 + (zlib.crc32(prompt.encode("utf-8")) + seed) % 400


class StandIn(mod.MossSoundEffect):
    def build(self, folder):
        import numpy as np

        delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
        self.asked = []

        def make(prompt, seconds, seed, step):
            self.asked.append((prompt, seconds, seed))
            for i in range(mod.STEPS):
                if delay:
                    time.sleep(delay)
                step(i + 1, mod.STEPS)
            t = np.arange(int(mod.SR * seconds)) / mod.SR
            return (0.2 * np.sin(2 * np.pi * standin_hz(prompt, seed) * t)).astype(np.float32)

        return make


if __name__ == "__main__":
    StandIn().serve()
