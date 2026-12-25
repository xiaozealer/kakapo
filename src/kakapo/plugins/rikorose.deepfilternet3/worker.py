"""enhance/1 with DeepFilterNet 3 (Hendrik Schröter, github.com/Rikorose/DeepFilterNet): noise and hum taken out of
a recording, the voice itself left as it was. Nothing of the studio's is imported: this folder is the whole plugin.

The network is the `deepfilternet` package's own (df.enhance.init_df and df.enhance.enhance, with `deepfilterlib` for
the STFT and the ERB features). Its file I/O module, df.io, imports a part of torchaudio that newer torchaudio releases
no longer have, and this worker reads and writes audio itself, so df.io is replaced with a module that has the three
names df.enhance imports and nothing behind them; torchaudio is not installed at all.

What the worker does with an item:
- the recording is read whole, every channel kept (each channel is cleaned on its own, as one batch);
- it is resampled to 48 kHz, the only rate the model works at, when it is not at that rate already;
- it is cleaned in windows of `chunk_s` seconds that overlap by `overlap_s` and are cross-faded, with progress after
  each window (a cancel lands there); the model's own STFT padding keeps each window exactly as long as it went in;
- the result is resampled back to the input's rate and cut or padded to exactly the input's frame count, then written
  as 24-bit PCM WAV at the input's rate with the input's channels.
Each result's `flags` say what happened: `resampled_for_model` when the input was not at 48 kHz.

`atten_lim_db` per run (0: take out all the noise the model finds; 12: at most 12 dB, so some of the room stays
and the voice stays fuller) and `post_filter` at load time (DeepFilterNet's post-filter: a little more noise out, a little more
risk to soft consonants).
"""
import os
import sys
import types

from _vs_worker import Worker, WorkerError, report_units

MODEL_SR = 48000
NEEDED = ("config.ini", "checkpoints")  # what the DeepFilterNet3 folder holds (models/DeepFilterNet3.zip, unpacked)


def fit(x, n):
    """x [frames, channels] cut or zero-padded to exactly n frames."""
    import numpy as np

    if len(x) >= n:
        return x[:n]
    return np.concatenate([x, np.zeros((n - len(x), x.shape[1]), dtype=x.dtype)])


def resample(x, sr_from, sr_to):
    """x [frames, channels] from one rate to another (polyphase)."""
    import numpy as np
    from scipy.signal import resample_poly

    if sr_from == sr_to or len(x) == 0:
        return x
    g = np.gcd(int(sr_from), int(sr_to))
    return resample_poly(x, int(sr_to) // g, int(sr_from) // g, axis=0).astype(np.float32)


def _without_df_io():
    """df.enhance imports load_audio, resample and save_audio from df.io, which imports torchaudio.backend; the worker
    uses none of them, so df.io becomes a module whose three names say so if anything ever calls them."""
    if "df.io" in sys.modules:
        return

    def unused(*args, **kwargs):
        raise RuntimeError("df.io is not used by the Kakapo worker: it reads and writes audio itself.")

    io = types.ModuleType("df.io")
    io.load_audio = io.resample = io.save_audio = unused
    sys.modules["df.io"] = io


class DeepFilterNet3(Worker):
    chunk_s = 30.0  # one window the model is given at a time
    overlap_s = 1.0  # cross-faded between two windows; the model's recurrent state starts afresh in each window
    preload = ("soundfile",)  # before load, not in the first item: a cancel landing inside a first import breaks it

    def load(self, weights, cache, tmp, options, progress):
        folder = self.weights_dir("main")
        if os.path.isdir(os.path.join(folder, "DeepFilterNet3")):  # set-up unpacks the zip there; --weights may name it
            folder = os.path.join(folder, "DeepFilterNet3")
        missing = [n for n in NEEDED if not os.path.exists(os.path.join(folder, n))]
        if not missing and not os.listdir(os.path.join(folder, "checkpoints")):
            missing = ["the checkpoint in checkpoints/"]
        if missing:
            raise WorkerError("failed", f"The model's files are not all there: {', '.join(missing)} is missing. Set the plugin up again under Models.")
        progress(0.2, "loading the model")
        _without_df_io()
        import torch
        from df.enhance import enhance, init_df
        from df.model import ModelParams

        if utils := sys.modules.get("df.utils"):  # it asks git for its own commit, to log it, and fails where there is no git
            utils.get_git_root = lambda: None

        def no_checkpoint(code=1):  # init_df calls the builtin exit(1) when no checkpoint loads, which also closes stdin
            raise WorkerError("failed", "The model's checkpoint could not be loaded. Set the plugin up again under Models.")

        sys.modules["df.enhance"].exit = no_checkpoint  # a module global is found before the builtin (df.enhance itself is
        # the function, which df/__init__.py imports over the module's name)

        self.atten_lim_db = float(options.get("atten_lim_db") or 0.0)
        self.post_filter = bool(options.get("post_filter", False))
        model, state, _ = init_df(folder, post_filter=self.post_filter, log_level="WARNING", log_file=None)
        self.model_sr = int(ModelParams().sr)
        if self.model_sr != MODEL_SR:
            raise WorkerError("failed", f"This folder holds a model for {self.model_sr} Hz, not DeepFilterNet3's 48 kHz.")

        def denoise(x, atten_lim_db):
            lim = atten_lim_db if atten_lim_db > 0 else None
            with torch.no_grad():
                return enhance(model, state, torch.from_numpy(x), pad=True, atten_lim_db=lim).numpy()

        self._denoise = denoise
        progress(1.0, "ready")
        return {"model": "DeepFilterNet3", "model_sample_rate": MODEL_SR, "atten_lim_db": self.atten_lim_db,
                "post_filter": self.post_filter, "chunk_s": self.chunk_s}

    def denoise_chunk(self, x, atten_lim_db=None):
        """The model: x float32 [channels, frames] at 48 kHz -> the same, cleaned, exactly as long."""
        import numpy as np

        limit = self.atten_lim_db if atten_lim_db is None else atten_lim_db
        y = np.asarray(self._denoise(np.ascontiguousarray(x, dtype=np.float32), limit), dtype=np.float32)
        return y[:, : x.shape[1]] if y.shape[1] >= x.shape[1] else np.pad(y, ((0, 0), (0, x.shape[1] - y.shape[1])))

    def clean(self, x, progress, **settings):
        """x [frames, channels] at 48 kHz, cleaned window by window and cross-faded."""
        import numpy as np

        n = len(x)
        size = max(1, int(round(self.chunk_s * MODEL_SR)))
        ov = min(int(round(self.overlap_s * MODEL_SR)), size // 2)
        step = size - ov
        starts = [0] if n <= size else list(range(0, n - ov, step))
        out = np.zeros_like(x)
        weight = np.zeros((n, 1), dtype=np.float32)
        for k, s in enumerate(starts):
            e = min(n, s + size)
            y = self.denoise_chunk(x[s:e].T, **settings).T
            w = np.ones((e - s, 1), dtype=np.float32)
            if k > 0 and ov:
                w[:ov, 0] = (np.arange(ov) + 0.5) / ov
            if k < len(starts) - 1 and ov:
                w[-ov:, 0] = np.minimum(w[-ov:, 0], (ov - np.arange(ov) - 0.5) / ov)
            out[s:e] += y * w
            weight[s:e] += w
            report_units(progress, k + 1, len(starts), "chunks", f"cleaning {k + 1}/{len(starts)}", legacy=(k + 1) / len(starts) * 0.95)  # raises Cancelled if cancelled
        return out / np.maximum(weight, 1e-8)

    def run_item(self, op, item, options, progress):
        import numpy as np

        if not item.get("out"):
            raise WorkerError("invalid", "No output path was given.")
        x, sr = self.read_audio(item, mono=False, cut=False)  # frames x channels; fails `invalid` when not there or unreadable
        n, flags = len(x), []
        if sr != MODEL_SR:
            flags.append("resampled_for_model")
        if n:
            settings = {"atten_lim_db": options["atten_lim_db"]} if "atten_lim_db" in options else {}
            y = fit(resample(self.clean(resample(x, sr, MODEL_SR), progress, **settings), MODEL_SR, sr), n)
        else:
            y = np.zeros_like(x)
        audio = self.write_audio(item, np.clip(y, -1.0, 1.0), sr, subtype="PCM_24")
        return {"audio": audio, "flags": flags}


if __name__ == "__main__":
    DeepFilterNet3().serve()
