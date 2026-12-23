"""sfx/1 with MOSS-SoundEffect v2.0 (OpenMOSS), in MLX on Apple silicon through moss-sfx-mlx.

The model is loaded from the folder the studio downloaded (weights["main"]: mlx-community/MOSS-SoundEffect-v2.0-bf16 as
it is: mlx/dit.safetensors, mlx/vae.safetensors, the Qwen3-1.7B text encoder in text_encoder/ and its tokenizer in
tokenizer/), never from the Hugging Face Hub: HF_HUB_OFFLINE is set before the libraries are imported, and the folder
is handed to the pipeline by path.

What the model does with an item: the description (English or Chinese) with " duration: N.Ns" appended, as the model
was trained; it always makes 30 s and the pipeline cuts that to the length asked, in tenths of a second, so the worker
asks for the length rounded up to a tenth and cuts it to the item's own. 100 steps with classifier-free guidance 4.0,
the model's defaults; each step is one call to `progress`, so the studio's bar moves and a cancel lands between steps.
The model makes mono at 48 kHz. Its random numbers are MLX's: the same seed gives the same sound here, not the sound
the PyTorch original gives for that seed.

The model is built by `build`; everything else (the item's checks, the length, writing the file) is this file's own,
and the tests run it with a stand-in for `build` (tests/plugins_audio/moss_sfx_standin.py).
"""
import math
import os

from _vs_worker import Worker, WorkerError, report_units

SR = 48000          # the model's DAC decoder
MAX_S = 30.0        # the model's whole latent: it never makes more at once
STEPS = 100         # the model card's and the port's default
CFG = 4.0
SUFFIX = " duration: {:.1f}s"   # what the pipeline appends to the description (append_duration_suffix)
NEEDS = ("model_index.json", "mlx/dit.safetensors", "mlx/vae.safetensors", "text_encoder/config.json",
         "tokenizer/tokenizer.json")


def asked(item):
    """The item's description, length and seed, checked: (prompt, seconds, seed). Fails the item `invalid` with a
    sentence a user can read."""
    prompt = item.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise WorkerError("invalid", "Describe the sound to make.")
    if not item.get("out"):
        raise WorkerError("invalid", "The item does not say where to write the sound.")
    try:
        dur = float(item.get("dur_s"))
    except (TypeError, ValueError):
        raise WorkerError("invalid", "Say how long the sound should be, in seconds.") from None
    if not dur > 0 or math.isinf(dur):
        raise WorkerError("invalid", "Say how long the sound should be, in seconds.")
    if dur > MAX_S:
        raise WorkerError("invalid", f"MOSS-SoundEffect makes at most {MAX_S:.0f} seconds of sound at once; ask for {MAX_S:.0f} seconds or less.",
                          {"reason": "too_long", "most_s": MAX_S})
    seed = item.get("seed")
    seed = int(seed) if isinstance(seed, (int, float)) and not isinstance(seed, bool) else 0
    return prompt.strip(), dur, seed % (2 ** 32)


def tenths(dur):
    """The length the pipeline is asked for: `dur` rounded up to a tenth of a second (it cuts to tenths), at least 0.1."""
    return min(MAX_S, max(0.1, math.ceil(round(dur * 10, 6)) / 10))


class MossSoundEffect(Worker):
    def load(self, weights, cache, tmp, options, progress):
        os.environ["HF_HUB_OFFLINE"] = "1"         # the weights are in the folder; a download would be an error
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        folder = self.weights_dir("main")
        for name in NEEDS:
            if not os.path.exists(os.path.join(folder, name)):
                raise WorkerError("failed", f"The model's files are not all there: {name} is missing. Set the model up again under Models.")
        progress(0.1, "loading MOSS-SoundEffect")
        self.make = self.build(folder)
        progress(1.0, "ready")
        return {"sample_rate": SR, "steps": STEPS, "cfg_scale": CFG, "most_s": MAX_S}

    def build(self, folder):
        """The model as a function: (prompt, seconds, seed, step) -> float32 samples (frames,) at SR, `seconds` long
        (a tenth of a second at most); step(i, n) is called after each of the n steps."""
        import mlx.core as mx
        import numpy as np
        from moss_sfx_mlx.pipeline_mlx import MossSoundEffectPipeline

        pipe = MossSoundEffectPipeline.from_pretrained(folder)
        if int(pipe.sample_rate) != SR:
            raise WorkerError("failed", f"The model makes sound at {pipe.sample_rate} Hz; this plugin expects {SR} Hz.")

        def make(prompt, seconds, seed, step, *, steps=STEPS, cfg_scale=CFG):
            def progress_bar(it):  # the pipeline's progress bar: one value per step
                n = len(it)
                for i in it:
                    yield i
                    step(i + 1, n)

            audio = pipe(prompt=prompt, seconds=seconds, num_inference_steps=steps, cfg_scale=cfg_scale, seed=seed,
                         progress_bar_cmd=progress_bar)
            mx.eval(audio)
            return np.asarray(audio[0, 0], dtype=np.float32)

        return make

    def run_item(self, op, item, options, progress):
        prompt, dur, seed = asked(item)
        seconds = tenths(dur)
        progress(0.02, "making the sound")

        def step(i, n):  # raises Cancelled between two steps when the studio cancels
            report_units(progress, i, n, "steps", "making the sound", legacy=0.02 + 0.93 * i / n)

        import numpy as np

        settings = {key: options[key] for key in ("steps", "cfg_scale") if key in options}
        y = np.asarray(self.make(prompt, seconds, seed, step, **settings), dtype=np.float32).reshape(-1)
        frames = max(1, int(round(dur * SR)))
        if len(y) < frames:  # never longer than asked; shorter only by the pipeline's rounding
            y = np.concatenate([y, np.zeros(frames - len(y), dtype=np.float32)])
        y = np.clip(np.nan_to_num(y[:frames]), -1.0, 1.0)
        progress(0.97, "writing")
        return {"audio": self.write_audio(item, y, SR),
                "lowering": {"applied": ["prompt", "dur_s", "seed"], "approximated": {}, "dropped": [],
                             "native": {"prompt": prompt + SUFFIX.format(seconds), "seconds": seconds, "steps": STEPS,
                                        "cfg_scale": CFG, **settings, "seed": seed}},
                "flags": []}


if __name__ == "__main__":
    MossSoundEffect().serve()
