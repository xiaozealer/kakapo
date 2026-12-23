"""separate/1 with the vocal Mel-Band RoFormer (roformer_model.py and roformer_mlx.py, this folder's copy of the model
code). Nothing of the studio's is imported: this folder is the whole plugin.

The model is loaded and run by roformer_model (load_separator, vocals: audio-separator with the network in MLX on a
Mac); this file turns an item into windows of 44.1 kHz stereo audio for it and the voice it gives back into stems:
- the input is read whole, mixed down to stereo when it has more than two channels, doubled to stereo when mono, and
  resampled to 44.1 kHz when it is not;
- it is separated in windows of `chunk_s` seconds overlapping by `overlap_s`, cross-faded, with progress after each
  window (a cancel lands there); the run option `window_s` sets the window (0: the whole recording in one go, which the
  studio asks for, so a recording's voice is what the model gives for the whole of it; a cancel then lands only after
  it);
- `speech` is the voice resampled back to the input's rate (mono again for a mono input) and cut or padded to exactly
  the input's frame count; `music` is the input minus `speech`.
Files are 24-bit PCM WAV, written under a temporary name and renamed when complete.
"""
import os
import tempfile
from pathlib import Path

import roformer_model as rm
from _vs_worker import Worker, WorkerError, report_units

MODEL_SR = 44100
MODEL_CHANNELS = 2


def fit(x, n):
    """x [frames, channels] cut or zero-padded to exactly n frames."""
    import numpy as np

    if len(x) >= n:
        return x[:n]
    return np.concatenate([x, np.zeros((n - len(x), x.shape[1]), dtype=x.dtype)])


def resample(x, sr_from, sr_to):
    """x [frames, channels] from one rate to another (polyphase, as asr.load_audio does)."""
    import numpy as np
    from scipy.signal import resample_poly

    if sr_from == sr_to or len(x) == 0:
        return x
    g = np.gcd(int(sr_from), int(sr_to))
    return resample_poly(x, int(sr_to) // g, int(sr_from) // g, axis=0).astype(np.float32)


class MelBandRoformer(Worker):
    chunk_s = 60.0  # one window the model is given at a time (audio-separator chunks it again inside)
    overlap_s = 2.0  # cross-faded between two windows
    min_s = 1.0  # a shorter input is padded with silence for the model, and the padding cut off again
    preload = ("soundfile",)  # before load, not in the first item: a cancel landing inside a first import breaks it

    def load(self, weights, cache, tmp, options, progress):
        main = weights.get("main")  # store = "separator": the host keeps the file in <models>/separator
        if not main or not os.path.exists(main):
            raise WorkerError("failed", f"The model's file {rm.MODEL} is not here: set it up under Models.")
        folder, name = (Path(main), rm.MODEL) if Path(main).is_dir() else (Path(main).parent, Path(main).name)
        self.work = tempfile.mkdtemp(prefix="separate-", dir=tmp or None)
        progress(0.2, "loading the model")
        self.sep, backend = rm.load_separator(folder, self.work, int(options.get("batch", 4)), "mlx" if self.variant == "mlx" else "pytorch", name)
        self._vocals = lambda raw: rm.vocals(self.sep, raw, self.work)
        return {"model": name, "backend": backend, "model_sample_rate": MODEL_SR, "chunk_s": self.chunk_s}

    def separate_chunk(self, x):
        """The model: x float32 [frames, 2] at 44.1 kHz -> the voice, float32 [frames, 2] at 44.1 kHz."""
        import numpy as np
        import soundfile as sf

        fd, raw = tempfile.mkstemp(suffix=".wav", dir=self.work)
        os.close(fd)
        voc = None
        try:
            sf.write(raw, x, MODEL_SR, subtype="FLOAT")
            voc = self._vocals(raw)
            y, sr = sf.read(voc, dtype="float32", always_2d=True)
        finally:
            for f in (raw, voc):
                if f and os.path.exists(f):
                    os.remove(f)
        if sr != MODEL_SR:
            y = resample(y, sr, MODEL_SR)
        if y.shape[1] != MODEL_CHANNELS:
            y = np.repeat(y.mean(axis=1, keepdims=True), MODEL_CHANNELS, axis=1)
        return fit(y, len(x))

    def voice(self, x, progress, window_s=None):
        """The voice of x [frames, 2] at 44.1 kHz, window by window (window_s seconds, default chunk_s; 0: the whole of x
        in one window), cross-faded."""
        import numpy as np

        n = len(x)
        window_s = self.chunk_s if window_s is None else float(window_s)
        size = max(1, n if window_s <= 0 else int(round(window_s * MODEL_SR)))
        ov = min(int(round(self.overlap_s * MODEL_SR)), size // 2)
        step = size - ov
        starts = [0] if n <= size else list(range(0, n - ov, step))
        out = np.zeros_like(x)
        weight = np.zeros((n, 1), dtype=np.float32)
        least = int(self.min_s * MODEL_SR)
        for k, s in enumerate(starts):
            e = min(n, s + size)
            piece = x[s:e]
            y = self.separate_chunk(fit(piece, max(least, len(piece))))[: len(piece)]
            w = np.ones((e - s, 1), dtype=np.float32)
            if k > 0 and ov:
                w[:ov, 0] = (np.arange(ov) + 0.5) / ov
            if k < len(starts) - 1 and ov:
                w[-ov:, 0] = np.minimum(w[-ov:, 0], (ov - np.arange(ov) - 0.5) / ov)
            out[s:e] += y * w
            weight[s:e] += w
            report_units(progress, k + 1, len(starts), "chunks", f"separating {k + 1}/{len(starts)}", legacy=(k + 1) / len(starts) * 0.95)  # raises Cancelled if cancelled
        return out / np.maximum(weight, 1e-8)

    def run_item(self, op, item, options, progress):
        import numpy as np
        import soundfile as sf

        src = self.path(item["audio"])
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The input audio file does not exist.")
        stems = list(item["stems"])
        unknown = [s for s in stems if s not in ("speech", "music")]
        if unknown:
            raise WorkerError("unsupported", f"This model gives only speech and music, not {', '.join(unknown)}.")
        missing = [s for s in stems if not isinstance(item["out"], dict) or s not in item["out"]]
        if missing:
            raise WorkerError("invalid", f"No output path was given for {', '.join(missing)}.")
        try:
            x, sr = sf.read(src, dtype="float32", always_2d=True)
        except Exception as ex:
            raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
        n, flags = len(x), ["music_is_input_minus_speech"]
        if x.shape[1] > MODEL_CHANNELS:
            x = np.stack([x[:, 0::2].mean(axis=1), x[:, 1::2].mean(axis=1)], axis=1)  # even channels left, odd right
            flags.append("downmixed_to_stereo")
        channels = x.shape[1]
        if channels == 1:
            flags.append("mono_doubled_for_model")
        if sr != MODEL_SR:
            flags.append("resampled_for_model")
        if n:
            model_in = resample(np.repeat(x, MODEL_CHANNELS, axis=1) if channels == 1 else x, sr, MODEL_SR)
            speech = fit(resample(self.voice(model_in, progress, options.get("window_s")), MODEL_SR, sr), n)
            if channels == 1:
                speech = speech.mean(axis=1, keepdims=True)
        else:
            speech = np.zeros((0, channels), dtype=np.float32)
        data = {"speech": speech, "music": x - speech}
        parts = {s: self.path(item["out"][s]) + ".part" for s in stems}
        try:
            for s in stems:
                sf.write(parts[s], np.clip(data[s], -1.0, 1.0), sr, subtype="PCM_24", format="WAV")
            progress(1.0, "written")
        except BaseException:  # failed or cancelled: leave no partial files behind
            for p in parts.values():
                if os.path.exists(p):
                    os.remove(p)
            raise
        result = {}
        for s in stems:
            final = parts[s][: -len(".part")]
            os.replace(parts[s], final)
            result[s] = self.audio_facts(final, uri=item["out"][s])
        return {"stems": result, "flags": flags}


if __name__ == "__main__":
    MelBandRoformer().serve()
