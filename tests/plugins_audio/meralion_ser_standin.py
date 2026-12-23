"""The MERaLiON-SER plugin's worker with a stand-in for its meralion_model.EmotionModel.

The stand-in reads each clip it is given and scores it from its length: "neutral" is the seconds heard divided by 60,
the other six moods share the rest equally, so a result tells how much of the clip the model was given. Everything
else is the shipped worker with the plugin's model code: reading at 16 kHz, the cut at 30 s, flags, cancel.
VS_STANDIN_DELAY: seconds per clip.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("astar.meralion-ser")
mm = mod.mm


class EmotionModel:
    def __init__(self, delay):
        self.delay = delay

    def scores(self, paths, batch=8):
        out = []
        for p in paths:
            if self.delay:
                time.sleep(self.delay)
            heard = len(mm.EmotionModel.load(p)) / mm.SR
            neutral = min(1.0, heard / 60)
            rest = (1 - neutral) / (len(mm.LABELS) - 1)
            out.append({m: round(neutral if m == "neutral" else rest, 3) for m in mm.LABELS})
        return out


class StandIn(mod.MeralionSER):
    def load(self, weights, cache, tmp, options, progress):
        progress(0.5, "loading the stand-in")
        self.model = EmotionModel(float(os.environ.get("VS_STANDIN_DELAY", "0")))
        self.tmp = tmp if tmp and os.path.isdir(tmp) else None
        return {"model": "stand-in"}


if __name__ == "__main__":
    StandIn().serve()
