"""The shared Demucs MLX worker. Only the host downloads weights or selects a model."""
import os
import sys
import tomllib
from contextlib import ExitStack
from pathlib import Path

from _vs_worker import Worker, WorkerError, report_units


class Demucs(Worker):
    preload = ("soundfile", "soxr")
    window_s = 30
    overlap_s = 2

    def load(self, weights, cache, tmp, options, progress):
        from demucs_mlx import Separator
        from demucs_mlx.hub import PUBLISHED

        folder = Path(sys.argv[sys.argv.index("--model") + 1])
        manifest = tomllib.loads((folder / "plugin.toml").read_text())
        name = manifest["model"]["family"]
        root = Path(self.weights_dir())
        if name not in PUBLISHED:
            raise WorkerError("unsupported", "The installed Demucs version does not recognize this model.")
        if not all((root / (name + ext)).is_file() for ext in ("_config.json", ".safetensors")):
            raise WorkerError("failed", "Demucs weights are incomplete. Download the model again in My models.")
        os.environ.update(DEMUCS_MLX_CACHE_DIR=str(root), DEMUCS_MLX_NO_DOWNLOAD="1", HF_HUB_OFFLINE="1")
        progress(0.1, "loading model")
        self.separator = Separator(model=name, shifts=0, batch_size=1)
        self.stems = tuple(self.separator.model.sources)
        declared = next(op["stems"] for op in manifest["op"] if op["contract"] == "separate/1")
        if set(declared) != set(self.stems) or len(declared) != len(self.stems):
            raise WorkerError("unsupported", "The model's output tracks differ from its manifest.")
        return {"model": name, "model_sample_rate": self.separator.samplerate, "stems": list(self.stems)}

    def separate(self, audio, rate, stems):
        """Return frames x channels at the original rate for each requested output."""
        import numpy as np
        import soxr

        target = self.separator.samplerate
        mix = soxr.resample(audio, rate, target) if rate != target else audio
        # A final very short clip must still give the model enough samples for its FFT.
        if len(mix) < target:
            mix = np.pad(mix, ((0, target - len(mix)), (0, 0)))
        _, result = self.separator.separate_tensor(np.ascontiguousarray(mix.T))
        for stem in stems:
            out = result[stem].T
            if out.ndim != 2 or out.shape[1] not in (1, 2) or len(out) != len(mix):
                raise WorkerError("failed", "Demucs returned a track with an unexpected shape or duration.")
            if audio.shape[1] == 1:
                out = out.mean(axis=1, keepdims=True)
            if rate != target:
                out = soxr.resample(out, target, rate)
            if len(out) < len(audio):  # compensate for fractional frames after resampling
                out = np.pad(out, ((0, len(audio) - len(out)), (0, 0)))
            if not np.isfinite(out).all():
                raise WorkerError("failed", "Demucs returned invalid samples.")
            yield stem, out[:len(audio)]

    def stream(self, src, writers, progress):
        """Crossfade overlapping windows. Memory and cancellation latency stay bounded for long shows."""
        import numpy as np

        rate = src.samplerate
        size, overlap = self.window_s * rate, self.overlap_s * rate
        fade = np.linspace(0, 1, overlap, dtype=np.float32)[:, None]
        tail = {}
        start = 0
        while start < src.frames:
            src.seek(start)
            audio = src.read(size, dtype="float32", always_2d=True)
            if len(audio) != min(size, src.frames - start):
                raise WorkerError("invalid", "The input ended unexpectedly.")
            if src.channels > 2:
                audio = np.stack((audio[:, ::2].mean(axis=1), audio[:, 1::2].mean(axis=1)), axis=1)
            last = start + len(audio) == src.frames
            count = len(audio) if last else size - overlap
            for stem, out in self.separate(audio, rate, writers):
                if start:
                    writers[stem].write(tail[stem] * (1 - fade) + out[:overlap] * fade)
                writers[stem].write(out[overlap if start else 0:count])
                if not last:
                    tail[stem] = out[count:].copy()
            start += count
            report_units(progress, start, src.frames, "frames", "separating tracks", legacy=start / src.frames)

    def run_item(self, op, item, options, progress):
        import soundfile as sf

        stems = item["stems"]
        if not isinstance(stems, list) or not stems or not all(isinstance(s, str) for s in stems) or len(set(stems)) != len(stems):
            raise WorkerError("invalid", "Choose one or more distinct tracks.")
        if not set(stems) <= set(self.stems):
            raise WorkerError("unsupported", "This model does not produce the selected tracks.")
        with ExitStack() as stack:
            src = stack.enter_context(sf.SoundFile(self.input_path(item)))
            if not src.frames:
                raise WorkerError("invalid", "Choose a nonempty recording.")
            flags = ["downmixed_to_stereo"] if src.channels > 2 else []
            parts = {s: stack.enter_context(self.output(item, ("out", s))) for s in stems}
            writers = {s: stack.enter_context(sf.SoundFile(path, "w", src.samplerate, min(src.channels, 2),
                                                           format="WAV", subtype="PCM_24")) for s, path in parts.items()}
            self.stream(src, writers, progress)
        return {"stems": {s: part.facts for s, part in parts.items()}, "flags": flags}


if __name__ == "__main__":
    Demucs().serve()
