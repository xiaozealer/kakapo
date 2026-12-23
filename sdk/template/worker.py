"""The template's worker: speak/1 as a test tone whose length follows the text. Standard library only (wave, math).

Copy this folder, rename the plugin in plugin.toml, and replace the two methods with your model. What a real model
does differently is marked REAL MODEL below. Who the worker is (plugin, variant, ops) comes from plugin.toml: the
class need not say it.
"""
import math
import random
import struct
import wave

from _vs_worker import Worker, WorkerError

SECONDS_PER_CHAR = 0.06  # roughly how long a character takes to say
CHUNK_S = 0.5  # made a piece at a time, reporting progress (and so noticing a cancel) after each piece


class Tone(Worker):
    def load(self, weights, cache, tmp, options, progress):
        # REAL MODEL: import the heavy libraries here, not at the top of the file, so describe is quick; load from
        # weights["main"] (a resolved folder the studio passes; never download here); call progress(frac, stage).
        self.sample_rate = 16000
        progress(1.0, "ready")
        return {"sample_rate": self.sample_rate}

    def run_item(self, op, item, options, progress):
        text = item["text"].strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        direction = item.get("direction") or {}
        strength = float(direction.get("strength", 0.5))  # honoured: how deep the tremolo is
        takes = int(direction.get("takes", 1))  # honoured: make this many takes, keep the best
        seed = int(item.get("seed", 0))
        dur = min(120.0, 0.3 + SECONDS_PER_CHAR * len(text))

        # REAL MODEL: the adapter lives here. Turn the neutral item into what your model takes (refs, instruction words,
        # tags), generate, and say in `lowering` what you did with each control.
        best = None
        for t in range(takes):
            rng = random.Random(seed + t)
            freq = 180.0 + rng.random() * 120.0
            score = abs(freq - 220.0)  # a stand-in for a real critic: prefer takes near 220 Hz
            if best is None or score < best[0]:
                best = (score, t, freq)
            progress(0.05 * (t + 1) / takes, "choosing a take")
        _, chosen, freq = best

        # REAL MODEL with samples in hand: facts = self.write_audio(item, samples, sample_rate)
        with self.output(item) as part:  # written under a temporary name, renamed when the block ends, removed if it fails
            self._tone(part, dur, freq, strength, progress)

        dropped = [k for k in ("style_text", "mood", "exemplar", "events") if direction.get(k)]
        return {
            "audio": part.facts,
            "lowering": {
                "applied": [k for k in ("strength", "takes") if k in direction],
                "approximated": {},
                "dropped": dropped,  # the shim would add these anyway; listing them is clearer
                "native": {"freq_hz": round(freq, 1), "tremolo_depth": round(0.5 * strength, 3), "takes": takes, "chosen": chosen},
            },
            "flags": [],
        }

    def _tone(self, file, dur, freq, strength, progress):
        sr = self.sample_rate
        n = int(round(dur * sr))
        depth = 0.5 * max(0.0, min(1.0, strength))
        chunk = int(CHUNK_S * sr)
        with wave.open(file, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            for start in range(0, n, chunk):
                stop = min(n, start + chunk)
                frames = bytearray()
                for i in range(start, stop):
                    t = i / sr
                    env = min(1.0, t / 0.02, (n - i) / sr / 0.02)  # 20 ms fades, no clicks
                    amp = 0.3 * env * (1.0 - depth + depth * 0.5 * (1 + math.sin(2 * math.pi * 5.0 * t)))
                    frames += struct.pack("<h", int(32767 * amp * math.sin(2 * math.pi * freq * t)))
                w.writeframes(bytes(frames))
                progress(0.05 + 0.95 * stop / n, "speaking")  # raises Cancelled if the studio cancelled


if __name__ == "__main__":
    Tone().serve()
