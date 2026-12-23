"""The Paraformer-zh plugin's worker with stand-ins for FunASR's AutoModel and the CAM++ network.

The stand-in answers each piece (a 16 kHz file) as AutoModel.generate does: {"text": tokens separated by spaces,
"timestamp": [[start_ms, end_ms], ...] one per token}, the tokens spread over the piece. The CAM++ stand-in (net) turns
each 1.5 s window of filterbanks into 192 numbers (their mean, spread and peak). Everything else is the shipped worker,
its filterbanks and windows included.
VS_STANDIN_TIMES: "yes" (default), "none" (no timestamp key) or "short" (fewer times than tokens).
VS_STANDIN_DELAY: seconds per piece.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("funasr.paraformer-zh")
TOKENS = ["你", "好", "这", "是", "test", "一", "个"]


class AutoModel:
    def __init__(self, times, delay):
        self.times, self.delay = times, delay

    def generate(self, input):
        import soundfile as sf

        if self.delay:
            time.sleep(self.delay)
        y, sr = sf.read(input, dtype="float32")
        if len(y) == 0 or float(abs(y).max()) < 1e-4:
            return [{"key": "x", "text": ""}]
        ms = len(y) / sr * 1000
        step = ms / len(TOKENS)
        r = {"key": "x", "text": " ".join(TOKENS)}
        if self.times == "yes":
            r["timestamp"] = [[int(i * step), int((i + 0.8) * step)] for i in range(len(TOKENS))]
        elif self.times == "short":
            r["timestamp"] = [[0, 100]]
        return [r]


def net(w):
    """The CAM++ stand-in: windows [n, 150, 80] -> [n, 192]."""
    import torch

    return torch.cat([w.mean(1), w.std(1), w.amax(1)[:, :32]], dim=1)


class StandIn(mod.ParaformerZh):
    def load(self, weights, cache, tmp, options, progress):
        progress(0.5, "loading the stand-in")
        self.model = AutoModel(os.environ.get("VS_STANDIN_TIMES", "yes"), float(os.environ.get("VS_STANDIN_DELAY", "0")))
        self.net, self.net_backend, self.mlx, self.dev, self._audio = net, "stand-in", False, "cpu", None
        return {"model": "stand-in"}


if __name__ == "__main__":
    StandIn().serve()
