"""The UTMOS22 plugin's worker with a stand-in for the model.

The stand-in scores the 16 kHz mono samples it is given from their length and loudness: 1 + seconds / 10 + the largest
absolute sample, so a result tells how much of the clip was heard and that its samples arrived unchanged. Everything
else is the shipped worker: finding the code and checkpoint in the hub cache, reading the clip, the shortest clip,
flags, cancel. VS_STANDIN_DELAY: seconds per clip.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("sarulab.utmos22-strong")


def standin_score(y):
    import numpy as np

    return 1.0 + len(y) / 16000 / 10 + (float(np.abs(y).max()) if len(y) else 0.0)


class StandIn(mod.UTMOS22):
    def build(self, hub, dev):
        delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))

        def score(y):
            if delay:
                time.sleep(delay)
            return standin_score(y)

        return score


if __name__ == "__main__":
    StandIn().serve()
