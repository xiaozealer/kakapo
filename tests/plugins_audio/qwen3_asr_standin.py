"""The Qwen3-ASR plugin's worker with a stand-in recogniser and aligner.

The stand-in hears a fixed text in every piece that is not silent and times its units evenly over the piece, as the
aligner's (unit, start, end) items. Everything else is the shipped worker with its qwen_asr: reading at 16 kHz,
pieces, clauses, words, flags, cancel between pieces.
VS_STANDIN_LANG: "en" (default) or "zh". VS_STANDIN_DELAY: seconds per piece.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("qwen.qwen3-asr")
TEXTS = {"en": ("Hello there, this is a test. Is it working? Yes.", "English"), "zh": ("你好，这是一个测试。它能用吗？能。", "Chinese")}


class Recogniser:
    def __init__(self, lang, delay):
        self.text, self.name = TEXTS[lang]
        self.delay = delay

    def transcribe(self, y):
        if self.delay:
            time.sleep(self.delay)
        if len(y) == 0 or float(abs(y).max()) < 1e-4:
            return "", None
        return self.text, self.name

    def align(self, y, text, language):
        import qwen_asr  # the plugin's own (its folder is first on sys.path)

        units = [m.group() for m in qwen_asr.UNIT.finditer(text)]
        dur = len(y) / qwen_asr.SR
        step = dur / max(1, len(units))
        return [(u, i * step, (i + 0.8) * step) for i, u in enumerate(units)]


class StandIn(mod.Qwen3ASR):
    def load(self, weights, cache, tmp, options, progress):
        progress(0.5, "loading the stand-in")
        self.rec = Recogniser(os.environ.get("VS_STANDIN_LANG", "en"), float(os.environ.get("VS_STANDIN_DELAY", "0")))
        return {"asr": "stand-in"}


if __name__ == "__main__":
    StandIn().serve()
