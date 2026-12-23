"""A speak/1 worker that breaks the protocol in exactly three ways, so the conformance kit's findings can be tested.

1. stdout_clean: it writes a line of plain text into the protocol stream while loading.
2. describe_matches_manifest: describe names version 0.9.0 while plugin.toml says 1.0.0.
3. dropped: it answers a control it does not support (events) with an error instead of listing it as dropped.

Everything else is done right, so these are the only findings. Do not copy this folder; copy sdk/template.
"""
import os
import time
import wave

from _vs_worker import Worker, WorkerError


class Broken(Worker):
    plugin = "example.broken@0.9.0"  # BROKEN (2): plugin.toml says version 1.0.0
    variant = "cpu"
    ops = ["speak/1"]

    def load(self, weights, cache, tmp, options, progress):
        self._out.write("Loading weights... done\n")  # BROKEN (1): plain text on the protocol stream
        self._out.flush()
        return {"sample_rate": 16000}

    def run_item(self, op, item, options, progress):
        direction = item.get("direction") or {}
        if direction.get("events"):  # BROKEN (3): an unsupported control must be dropped, never an error
            raise WorkerError("unsupported", "This model cannot make sighs or laughs.")
        out = self.path(item["out"])
        n = int(16000 * (0.3 + 0.06 * len(item["text"])))
        chunk = 8000
        with wave.open(out + ".part", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            for start in range(0, n, chunk):
                w.writeframes(b"\0\0" * (min(n, start + chunk) - start))
                time.sleep(0.005)
                progress(min(n, start + chunk) / n, "speaking")
        os.replace(out + ".part", out)
        return {"audio": self.audio_facts(out, uri=item["out"]), "lowering": {"applied": [], "dropped": []}}


if __name__ == "__main__":
    Broken().serve()
