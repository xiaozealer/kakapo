"""sfx/1 with Stable Audio 3 Small-SFX (Stability AI), with Stability's own stable-audio-3 library (PyTorch), on the
Mac's GPU (MPS) or the CPU.

The model is loaded from the folder the studio downloaded (weights["main"]: the Hugging Face repo
stabilityai/stable-audio-3-small-sfx as it is, with its T5Gemma text encoder in the subfolder t5gemma-b-b-ul2), never
from the Hub: stable_audio_3's from_pretrained only takes a model name and downloads, so `build` makes the model the
way it does, from that folder, and points the text encoder at the subfolder. HF_HUB_OFFLINE is set before the
libraries are imported.

What the model does with an item: the description (English) and the length; 8 steps without guidance, the
post-trained model's own settings; the sampler calls `progress` after each step, so the studio's bar moves and a
cancel lands between steps. It makes 44.1 kHz stereo, at most 120 s at once.

The model is built by `build`; everything else is this file's own, and the tests run it with a stand-in for `build`
(tests/plugins_audio/sa3_sfx_standin.py). A first version of this worker was written as an outside author would, on
2026-12-07, and run with the real weights (4.0 s of sound in 11.4 s on an M3 Max, 3.2 GB at its peak).
"""
import json
import math
import os

from _vs_worker import Worker, WorkerError, report_units

STEPS = 8          # the post-trained model's own; more does not help (the library's docs)
CFG = 1.0
MAX_S = 120.0      # the longest the small models make (the library's sample_size)
TEXT_ENCODER = "t5gemma-b-b-ul2"


def asked(item):
    """The item's description, length and seed, checked: (prompt, seconds, seed)."""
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
        raise WorkerError("invalid", f"Stable Audio 3 Small-SFX makes at most {MAX_S:.0f} seconds of sound at once; ask for {MAX_S:.0f} seconds or less.",
                          {"reason": "too_long", "most_s": MAX_S})
    seed = item.get("seed")
    seed = int(seed) if isinstance(seed, (int, float)) and not isinstance(seed, bool) else 0
    return prompt.strip(), dur, seed % 99999   # the library's own range of seeds


def point_text_encoder_at(config, folder):
    """Every T5Gemma conditioner in the model config loads from `folder` instead of the Hugging Face Hub; how many."""
    found = 0
    if isinstance(config, dict):
        if config.get("type") == "t5gemma" and isinstance(config.get("config"), dict):
            c = config["config"]
            c["model_path"] = folder
            c.pop("repo_id", None)
            c.pop("subfolder", None)
            found += 1
        for v in config.values():
            found += point_text_encoder_at(v, folder)
    elif isinstance(config, list):
        for v in config:
            found += point_text_encoder_at(v, folder)
    return found


class StableAudioSfx(Worker):
    def load(self, weights, cache, tmp, options, progress):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        folder = self.weights_dir("main")
        for name in ("model_config.json", "model.safetensors", TEXT_ENCODER):
            if not os.path.exists(os.path.join(folder, name)):
                raise WorkerError("failed", f"The model's files are not all there: {name} is missing. Set the model up again under Models.")
        progress(0.05, "loading Stable Audio 3")
        self.make, self.sample_rate, self.device = self.build(folder)
        progress(1.0, "ready")
        return {"sample_rate": self.sample_rate, "device": self.device, "steps": STEPS, "most_s": MAX_S}

    def build(self, folder):
        """The model as (make, sample rate, device); make(prompt, seconds, seed, step) -> float32 samples
        (frames, channels); step(i, n) is called after each of the n steps."""
        import torch
        from stable_audio_3.loading_utils import load_diffusion_cond
        from stable_audio_3.model import StableAudioModel

        with open(os.path.join(folder, "model_config.json")) as f:
            config = json.load(f)
        if not point_text_encoder_at(config, os.path.join(folder, TEXT_ENCODER)):
            raise WorkerError("failed", "The model's config names no text encoder this plugin knows how to load from its folder.")
        device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
        half = device == "cuda"  # as from_pretrained: full precision without CUDA
        net = load_diffusion_cond(config, os.path.join(folder, "model.safetensors"), device=device, model_half=half)
        net.use_lora, net.lora_names = False, []
        model = StableAudioModel(net, config, device, half)

        def make(prompt, seconds, seed, step, *, steps=STEPS):
            audio = model.generate(prompt=prompt, duration=seconds, steps=steps, cfg_scale=CFG, seed=seed,
                                   callback=lambda info: step(int(info["i"]) + 1, steps))
            return audio[0].float().cpu().numpy().T  # (frames, channels)

        return make, int(net.sample_rate), device

    def run_item(self, op, item, options, progress):
        prompt, dur, seed = asked(item)
        progress(0.05, "making the sound")

        def step(i, n):  # raises Cancelled between two steps when the studio cancels
            report_units(progress, min(i, n), n, "steps", "making the sound", legacy=0.05 + 0.85 * min(i, n) / n)

        import numpy as np

        settings = {"steps": options["steps"]} if "steps" in options else {}
        y = np.asarray(self.make(prompt, dur, seed, step, **settings), dtype=np.float32)
        if y.ndim == 1:
            y = y[:, None]
        progress(0.95, "writing")  # the steps are done; decoding to audio was the rest
        frames = max(1, int(round(dur * self.sample_rate)))
        if len(y) < frames:
            y = np.concatenate([y, np.zeros((frames - len(y), y.shape[1]), dtype=np.float32)])
        y = np.clip(np.nan_to_num(y[:frames]), -1.0, 1.0)
        return {"audio": self.write_audio(item, y, self.sample_rate),
                "lowering": {"applied": ["prompt", "dur_s", "seed"], "approximated": {}, "dropped": [],
                             "native": {"steps": STEPS, **settings, "cfg_scale": CFG, "seed": seed, "device": self.device}},
                "flags": []}


if __name__ == "__main__":
    StableAudioSfx().serve()
