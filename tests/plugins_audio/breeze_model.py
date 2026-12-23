"""A stand-in for mlx-audio's Breeze TTS 2 model (what mlx_audio.tts.utils.load_model returns), shared by the plugin's
stand-in adapter (breeze_adapter.py) and a fake mlx_audio package the legacy worker is run with (tests/test_design_plugin.py).

A take is a tone whose length follows the text (0.25 s a Chinese character, 0.07 s a letter of other text) with silence
at both ends, so the workers' trim and runaway rules apply to it as to a real take; its pitch follows the seed, the
instruction, the clip and the sampling, so another request makes another take. A text with "RUNAWAY" in it runs on for
two minutes. VS_STANDIN_DELAY: seconds per tenth of a take (a cancel lands between them); VS_STANDIN_LOG: a file each
call is appended to as one JSON line (what the model was given).
"""
import json
import os
import re
import time
import zlib


class Piece:
    def __init__(self, audio):
        self.audio = audio


class Model:
    sample_rate = 24000

    def __init__(self, folder, delay=None):
        self.folder = folder
        self.delay = float(os.environ.get("VS_STANDIN_DELAY", "0")) if delay is None else delay

    def generate(self, text, instruct=None, ref_audio=None, ref_text=None, cfg_scale=1.0, seed=0, max_tokens=0, split_pattern=None, **sampling):
        import numpy as np

        call = {"text": text, "instruct": instruct, "ref_audio": ref_audio, "ref_text": ref_text, "cfg": cfg_scale, "seed": seed,
                "max_tokens": max_tokens, "split_pattern": split_pattern, **sampling}
        log = os.environ.get("VS_STANDIN_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps(call, ensure_ascii=False) + "\n")
        secs = 120.0 if "RUNAWAY" in text else (0.25 * len(re.findall(r"[一-鿿]", text)) or 0.07 * len(text))
        sr = self.sample_rate
        freq = 120.0 + zlib.crc32(json.dumps(call, sort_keys=True, ensure_ascii=False).encode()) % 200
        pad = np.zeros(int(0.3 * sr), np.float32)
        yield Piece(pad)
        n = int(secs * sr)
        for k in range(10):
            if self.delay:
                time.sleep(self.delay)
            t = np.arange(k * n // 10, (k + 1) * n // 10) / sr
            yield Piece((0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32))
        yield Piece(pad)
