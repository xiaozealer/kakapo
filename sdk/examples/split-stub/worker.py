"""separate/1 without a model: the speech stem is a copy of the input, every other stem is silence of the same length.

Shows the separate/1 shape: one output per stem asked for, each with the input's rate, channels and exact frame count,
written 16-bit. The shim's read_audio and write_audio do the reading and writing (numpy and soundfile when they are
installed, else their own WAV reader and writer); each stem is written whole under a temporary name.
"""
from _vs_worker import Worker, WorkerError


class SplitStub(Worker):
    def load(self, weights, cache, tmp, options, progress):
        return {}

    def run_item(self, op, item, options, progress):
        x, sr = self.read_audio(item, mono=False, cut=False)  # frames x channels, as the file has them
        stems = item["stems"]
        missing = [s for s in stems if not isinstance(item["out"], dict) or s not in item["out"]]
        if missing:
            raise WorkerError("invalid", f"No output path was given for {', '.join(missing)}.")
        silence = x * 0 if hasattr(x, "shape") else [[0.0] * len(f) for f in x]
        result = {}
        for k, s in enumerate(stems):
            result[s] = self.write_audio(item, x if s == "speech" else silence, sr, key=("out", s))
            progress((k + 1) / len(stems), "separating")  # raises Cancelled if the studio cancelled
        return {"stems": result}


if __name__ == "__main__":
    SplitStub().serve()
