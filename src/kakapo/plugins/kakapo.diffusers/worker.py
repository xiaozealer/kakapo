"""The worker of the diffusers runtime (docs/design/RUNTIMES.md): music and sound-effect models in diffusers' layout,
run by Hugging Face's diffusers library through their own pipelines, on an NVIDIA GPU (CUDA), a Mac's GPU (MPS) or the
CPU, whichever this computer has.

Started for one model, with `--model <the model's folder>`: its model.json says which model it is, what it does
(`contract`: music/1 or sfx/1) and its family (the pipeline class of its model_index.json); families.toml, beside this
file, says what that pipeline takes (the argument its length goes in, whether it sings lyrics, the longest piece).

- music/1: the description as the prompt; the lyrics sung by a family that sings (ACE-Step), in the language of their
  script, else dropped; the length asked, moved inside what the family makes when it is outside
  (lowering.approximated.dur_s; the flag "shortened" when it was too long).
- sfx/1: the description as the prompt, the same way with the length.
"""
import inspect
import json
import os
import re
import sys
from pathlib import Path

from _vs_worker import Worker, WorkerError, read_toml, report_units


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("diffusers runs a model of its own: start it with --model <the model's folder>.")


FACTS = json.loads((model_folder(sys.argv) / "model.json").read_text(encoding="utf-8"))
CONTRACT = FACTS.get("contract") or "music/1"
KIND = CONTRACT.split("/")[0]
FAMILY = FACTS["family"]
ROW = read_toml(Path(__file__).parent / "families.toml").get(KIND, {}).get(FAMILY)


def written_in(text):
    """The language of sung words, by their script (kana: ja, hangul: ko, other Han characters: zh), else en."""
    s = str(text or "")
    if re.search(r"[\u3040-\u30ff]", s):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", s):
        return "ko"
    if re.search(r"[\u4e00-\u9fff\u3400-\u4dbf]", s):
        return "zh"
    return "en"


def device(dtype_name):
    """("cuda" | "mps" | "cpu", the dtype the model runs at there): the family's on a GPU, float32 on the CPU."""
    import torch

    want = getattr(torch, dtype_name or "float32")
    if torch.cuda.is_available():
        return "cuda", want
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps", want
    return "cpu", torch.float32


class Diffusers(Worker):
    def load(self, weights, cache, tmp, options, progress):
        if ROW is None:
            raise WorkerError("failed", f"diffusers {KIND} has no family {FAMILY!r} here.")
        if cache:  # a helper model a pipeline fetches by name goes into the studio's model folder
            os.environ.setdefault("HF_HUB_CACHE", str(cache))
        os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # an operation MPS lacks runs on the CPU, not fails
        progress(0.05, "loading")
        try:
            import diffusers

            brownian_rounded()
            cls = getattr(diffusers, FAMILY)
            self.where, dtype = device(ROW.get("dtype"))
            if os.name == "nt" and self.where == "cpu":  # with no NVIDIA driver, asking PyTorch's CUDA build this ends the process
                import torch

                torch.cuda.is_current_stream_capturing = lambda: False
            self.pipe = cls.from_pretrained(self.weights_dir("main"), torch_dtype=dtype).to(self.where)
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        self.rate = int(self.made_rate() or ROW.get("sample_rate") or FACTS["sample_rate"])
        return {"family": FAMILY, "device": self.where, "sample_rate": self.rate, "most_s": self.most_s()}

    def made_rate(self):
        """The rate the pipeline makes, as its parts' configs say (its own sample_rate, its VAE's, its vocoder's)."""
        p = self.pipe
        for part in (p, getattr(p, "vae", None), getattr(p, "vocoder", None)):
            cfg = getattr(part, "config", None) if part is not p else None
            for v in (getattr(part, "sample_rate", None), getattr(cfg, "sampling_rate", None), getattr(cfg, "sample_rate", None)):
                if isinstance(v, (int, float)) and v > 0:
                    return int(v)
        return None

    def most_s(self) -> float:
        """The longest piece the model makes: Stable Audio's from its transformer's config, else the family's."""
        p, most = self.pipe, float(ROW.get("most_s") or 30.0)
        try:
            if FAMILY == "StableAudioPipeline":
                down = p.vae.hop_length if hasattr(p.vae, "hop_length") else 2048
                most = min(most, p.transformer.config.sample_size * down / p.vae.config.sampling_rate)
        except AttributeError:
            pass
        return most

    def run_item(self, op, item, options, progress):
        import torch

        prompt = (item.get("prompt") or "").strip()
        if not prompt:
            raise WorkerError("invalid", "There is no description.")
        want = float(item.get("dur_s") or 10.0)
        dur = min(max(want, float(ROW.get("least_s") or 0.5)), self.most_s())
        kw = {"prompt": prompt, ROW["duration"]: dur,
              "generator": torch.Generator(device="cpu").manual_seed(int(item.get("seed") or 0))}
        lyrics = (item.get("lyrics") or "").strip() if op.startswith("music") else ""
        sung = bool(lyrics) and bool(ROW.get("lyrics"))
        if ROW.get("lyrics"):
            kw["lyrics"] = lyrics or "[Instrumental]"
            if ROW.get("language"):
                lang = str(item.get("lang") or written_in(lyrics)).split("-")[0]
                kw[ROW["language"]] = lang if lang in ROW.get("lyric_langs", [lang]) else "en"
        steps = options.get("steps")
        if steps:
            kw["num_inference_steps"] = int(steps)

        takes = inspect.signature(self.pipe.__call__).parameters
        n = int(kw.get("num_inference_steps") or getattr(takes.get("num_inference_steps"), "default", 0) or 0)

        def done(i, total=0):
            if n or total:
                report_units(progress, i + 1, total or n, "steps", "generating", legacy=0.1 + 0.85 * min(1.0, (i + 1) / (n or total)))

        if "callback_on_step_end" in takes:  # diffusers' step callback: progress as the steps go
            kw["callback_on_step_end"] = lambda pipe, i, t, d: (done(i, getattr(pipe, "num_timesteps", 0) or 0), d)[1]
        elif "callback" in takes:  # the older one (Stable Audio, AudioLDM)
            kw["callback"], kw["callback_steps"] = (lambda i, t, latents: done(i)), 1
        progress(0.1, "generating")
        try:
            got = self.pipe(**kw)
        finally:
            if self.where == "cuda":
                torch.cuda.empty_cache()
            elif self.where == "mps":
                torch.mps.empty_cache()
        audio = self.write(item, got.audios[0], dur)
        moved = abs(dur - want) > 1e-6  # a length outside what the family makes: made the nearest it makes
        dropped = ["lyrics"] if lyrics and not sung else []
        return {"audio": audio, "flags": ["shortened"] if dur < want else [],
                "lowering": {"applied": ["prompt"] + (["lyrics"] if sung else []) + ([] if moved else ["dur_s"]),
                             "approximated": {"dur_s": round(dur, 3)} if moved else {}, "dropped": dropped, "native": {}}}

    def write(self, item, a, dur_s):
        """One waveform of the pipeline's (a tensor or an array, channels x frames or frames) at the rate the manifest
        names, frames x channels, cut or padded to dur_s."""
        import numpy as np

        a = a.float().cpu().numpy() if hasattr(a, "cpu") else np.asarray(a, dtype=np.float32)
        a = a.reshape(1, -1) if a.ndim == 1 else a.reshape(-1, a.shape[-1])  # channels x frames
        a = (a.T if a.shape[0] <= 2 else a.reshape(-1, 1)).astype(np.float32)  # frames x channels
        want = int(FACTS.get("sample_rate") or self.rate)
        if self.rate != want:
            from math import gcd

            from scipy.signal import resample_poly

            g = gcd(self.rate, want)
            a = resample_poly(a, want // g, self.rate // g, axis=0).astype(np.float32)
        n = int(round(dur_s * want))
        a = a[:n] if len(a) >= n else np.pad(a, ((0, n - len(a)), (0, 0)))
        return self.write_audio(item, a[:, 0] if a.shape[1] == 1 else a, want)


def brownian_rounded():
    """Give torchsde's Brownian tree its times as numbers rounded to 1e-5. The SDE samplers (Stable Audio's scheduler)
    hand it float32 sigmas, so the last step asks for the noise from 0 to 0.30000001 in a tree that starts at 0.3: an
    interval narrower than the tree's tolerance past its start, which it splits forever."""
    from diffusers.schedulers import scheduling_dpmsolver_sde as sde

    tree = getattr(sde, "BatchedBrownianTree", None)
    if tree is None or getattr(tree, "_vs_rounded", False):
        return
    init, call = tree.__init__, tree.__call__
    tree.__init__ = lambda self, x, t0, t1, seed=None, **kw: init(self, x, round(float(t0), 5), round(float(t1), 5), seed, **kw)
    tree.__call__ = lambda self, t0, t1: call(self, round(float(t0), 5), round(float(t1), 5))
    tree._vs_rounded = True

if __name__ == "__main__":
    Diffusers().serve()
