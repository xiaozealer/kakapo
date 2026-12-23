"""The ACE-Step 1.5 plugin's worker with a stand-in for the model.

The stand-in makes stereo at 48 kHz exactly as long as asked (it is asked for at least 10 s, as the model is), a quiet
tone whose pitch comes from the description and the seed, louder when there are lyrics, and reports its progress in
ten steps, some of them from another thread as the library does. Its "plan" names what it was given. Everything else is
the shipped worker: the weights' check, the checkpoints folder it mirrors, the item's checks, the length and the cut.
VS_STANDIN_DELAY: seconds per step.
"""
import os
import sys
import threading
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("acestep.ace-step-1.5")


def standin_hz(prompt, seed):
    return 200.0 + (zlib.crc32(prompt.encode("utf-8")) + seed) % 400


class StandIn(mod.AceStep):
    def build(self, checkpoints, progress):
        import numpy as np

        delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
        self.checkpoints = checkpoints

        def make(prompt, lyrics, lang, seconds, seed, step):
            assert seconds >= mod.LEAST_S, seconds
            t = threading.Thread(target=step, args=(0.5,))  # the library's timer thread: not passed on
            t.start()
            t.join()
            for i in range(10):
                if delay:
                    time.sleep(delay)
                step((i + 1) / 10)
            n = int(round(mod.SR * seconds))
            y = ((0.3 if lyrics else 0.2) * np.sin(2 * np.pi * standin_hz(prompt, seed) * np.arange(n) / mod.SR)).astype(np.float32)
            return np.stack([y, y], axis=0).T, mod.SR, {"caption": prompt, "vocal_language": lang or "unknown", "bpm": 90}

        return make, {"device": "cpu", "planner": "stand-in"}


if __name__ == "__main__":
    StandIn().serve()
