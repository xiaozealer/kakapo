"""music/1 with ACE-Step 1.5 (turbo), with the ace-step library itself (PyTorch on the Apple GPU, its DiT and VAE in
MLX where the library has them, its 5 Hz language model in MLX).

The weights are the Hugging Face repo ACE-Music/Ace-Step1.5 as the studio downloaded it (weights["main"]): one folder
per part (acestep-v15-turbo, vae, Qwen3-Embedding-0.6B, acestep-5Hz-lm-1.7B), the layout the library calls its
checkpoints folder. The library never downloads here: HF_HUB_OFFLINE is set before it is imported, and it is given a
checkpoints folder of this plugin's cache that mirrors the downloaded one (the large files linked, the small ones
copied), because the library rewrites the model's own Python files in its checkpoints folder when they differ from its
own copies, and the downloaded folder must stay as it was downloaded.

What the model does with an item: the description is its caption, the lyrics are sung (none: an instrumental), and the
length is asked for as it is; the language model first plans the piece (tempo, key, structure, a fuller caption), then
the turbo DiT uses 8 steps by default. The model makes between 10 and 600 seconds: a shorter piece is made 10 s long and
cut, with a short fade, and the result says so. Its own plan is reported under lowering.native.

The model is built by `build`; everything else is this file's own, and the tests run it with a stand-in for `build`
(tests/plugins_audio/ace_step_standin.py).
"""
import math
import os
import re
import shutil
import threading

from _vs_worker import Worker, WorkerError

SR = 48000           # the model's VAE
LEAST_S, MAX_S = 10.0, 600.0   # what the model makes
FADE_S = 0.05        # the fade at the end of a piece cut shorter than the model makes
DIT, LM = "acestep-v15-turbo", "acestep-5Hz-lm-1.7B"
PARTS = (DIT, "vae", "Qwen3-Embedding-0.6B", LM)
LINKED = (".safetensors", ".pt", ".bin")   # large files: linked into the cache, never copied
STEPS, SHIFT = 8, 3.0  # the turbo model's own settings (docs/en/INFERENCE.md)


# Keep the worker interface narrow even when called outside Studio. In particular, callers
# cannot pass through paths, change the task or replace the prompt via GenerationParams.
PLANNER_OPTIONS = ("bpm", "keyscale", "thinking", "use_cot_caption", "use_cot_metas", "use_cot_language",
                   "lm_temperature", "lm_cfg_scale", "lm_top_k", "lm_top_p")


def generation_options(options, lyrics):
    params = {key: options[key] for key in PLANNER_OPTIONS if key in options}
    if meter := options.get("timesignature"):
        params["timesignature"] = meter.split("/")[0]
    if "steps" in options:
        params["inference_steps"] = options["steps"]
    if "shift" in options:
        params["shift"] = options["shift"]
    lang = None
    if lyrics:
        lang = options.get("vocal_language")
        if lang:
            # The planner's automatic detection otherwise replaces the supplied language.
            params["use_cot_language"] = False
        else:
            lang = written_in(lyrics)
    return lang, params


def written_in(text):
    """The language of sung words, by their script (kana: ja, hangul: ko, other Han characters: zh), else en."""
    s = str(text or "")
    if re.search(r"[぀-ヿ]", s):
        return "ja"
    if re.search(r"[가-힯]", s):
        return "ko"
    if re.search(r"[一-鿿㐀-䶿]", s):
        return "zh"
    return "en"


def asked(item):
    """The item's description, lyrics, length and seed, checked: (prompt, lyrics or None, seconds, seed)."""
    prompt = item.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise WorkerError("invalid", "Describe the music to make.")
    if not item.get("out"):
        raise WorkerError("invalid", "The item does not say where to write the music.")
    try:
        dur = float(item.get("dur_s"))
    except (TypeError, ValueError):
        raise WorkerError("invalid", "Say how long the music should be, in seconds.") from None
    if not dur > 0 or math.isinf(dur):
        raise WorkerError("invalid", "Say how long the music should be, in seconds.")
    if dur > MAX_S:
        raise WorkerError("invalid", f"ACE-Step makes at most {MAX_S:.0f} seconds of music at once; ask for {MAX_S:.0f} seconds or less.",
                          {"reason": "too_long", "most_s": MAX_S})
    lyrics = item.get("lyrics")
    lyrics = lyrics.strip() if isinstance(lyrics, str) and lyrics.strip() else None
    seed = item.get("seed")
    seed = int(seed) if isinstance(seed, (int, float)) and not isinstance(seed, bool) else 0
    return prompt.strip(), lyrics, dur, seed % (2 ** 31)


def link(a, b):
    """b becomes the file a without taking its space again: a symbolic link, or, where the system refuses one (Windows,
    for an ordinary user), a second name of the same file; a copy when the two are on different disks."""
    for how in (os.symlink, os.link):
        try:
            return how(a, b)
        except OSError:
            pass
    shutil.copyfile(a, b)


def mirror(src, dst):
    """dst becomes a folder of the files of src: large weight files linked, everything else copied (so the library may
    rewrite them). Files already there and the same size are kept."""
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for name in files:
            if name.startswith("."):
                continue
            a, b = os.path.realpath(os.path.join(root, name)), os.path.join(dst, rel, name)
            if name.endswith(LINKED):
                if os.path.exists(b) and (os.path.samefile(a, b) or not os.path.islink(b) and os.path.getsize(b) == os.path.getsize(a)):
                    continue
                if os.path.lexists(b):
                    os.remove(b)
                link(a, b)
            elif not (os.path.isfile(b) and not os.path.islink(b) and os.path.getsize(b) == os.path.getsize(a)):
                if os.path.lexists(b):
                    os.remove(b)
                shutil.copyfile(a, b)
    return dst


class AceStep(Worker):
    def load(self, weights, cache, tmp, options, progress):
        os.environ["HF_HUB_OFFLINE"] = "1"         # the weights are in the folder; a download would be an error
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        folder = self.weights_dir("main")
        for part in PARTS:
            if not os.path.isdir(os.path.join(folder, part)):
                raise WorkerError("failed", f"The model's files are not all there: {part} is missing. Set the model up again under Models.")
        progress(0.05, "preparing ACE-Step's folder")
        checkpoints = mirror(folder, os.path.join(cache or tmp, "checkpoints"))
        progress(0.1, "loading ACE-Step")
        self.make, info = self.build(checkpoints, progress)
        progress(1.0, "ready")
        return {"sample_rate": SR, "steps": STEPS, "shift": SHIFT, "least_s": LEAST_S, "most_s": MAX_S, **info}

    def build(self, checkpoints, progress):
        """The model as (make, settings); make(prompt, lyrics, lang, seconds, seed, step) -> (float32 samples (frames,
        channels), sample rate, the model's own plan); step(fraction) reports how far it is, on this thread."""
        os.environ["ACESTEP_CHECKPOINTS_DIR"] = checkpoints   # where the library looks for its parts
        import platform

        import torch
        from acestep.handler import AceStepHandler
        from acestep.inference import GenerationConfig, GenerationParams, generate_music
        from acestep.llm_inference import LLMHandler

        mac = platform.system() == "Darwin" and platform.machine() == "arm64"
        dit, lm = AceStepHandler(), LLMHandler()
        status, ok = dit.initialize_service(project_root=os.path.dirname(checkpoints), config_path=DIT, device="auto")
        if not ok:
            raise WorkerError("failed", "ACE-Step's music model did not load: " + str(status).strip().splitlines()[0][:300])
        progress(0.6, "loading ACE-Step's planner")
        backend = "mlx" if mac else "pt"
        status, ok = lm.initialize(checkpoint_dir=checkpoints, lm_model_path=LM, backend=backend, device="auto")
        if not ok:
            raise WorkerError("failed", "ACE-Step's planner did not load: " + str(status).strip().splitlines()[0][:300])
        main = threading.main_thread()

        def make(prompt, lyrics, lang, seconds, seed, step, **params):
            def told(value, desc=None, **_):  # the library reports from its own threads too: only this thread says so
                if threading.current_thread() is main:
                    try:
                        step(float(value))
                    except (TypeError, ValueError):
                        pass

            params.setdefault("inference_steps", STEPS)
            params.setdefault("shift", SHIFT)
            params.setdefault("thinking", True)
            params = GenerationParams(caption=prompt[:512], lyrics=lyrics or "[Instrumental]", instrumental=lyrics is None,
                                      vocal_language=lang if lyrics else "unknown", duration=float(seconds), seed=seed, **params)
            config = GenerationConfig(batch_size=1, use_random_seed=False, seeds=[seed], audio_format="wav")
            result = generate_music(dit, lm, params, config, save_dir=None, progress=told)
            if not result.success or not result.audios or result.audios[0].get("tensor") is None:
                raise WorkerError("failed", "ACE-Step made no music: " + str(result.error or result.status_message or "no reason given")[:300])
            got = result.audios[0]
            x = got["tensor"]
            x = (x.float().cpu().numpy() if isinstance(x, torch.Tensor) else x).T   # [channels, samples] -> frames x channels
            meta = (result.extra_outputs or {}).get("lm_metadata") or {}
            plan = {k: meta[k] for k in ("bpm", "keyscale", "timesignature", "caption", "vocal_language") if isinstance(meta, dict) and meta.get(k) not in (None, "")}
            return x, int(got.get("sample_rate") or SR), plan

        return make, {"device": str(dit.device), "planner": backend}

    def run_item(self, op, item, options, progress):
        prompt, lyrics, dur, seed = asked(item)
        made = max(dur, LEAST_S)
        lang, params = generation_options(options, lyrics)
        progress(0.02, "making the music")

        def step(fraction):  # raises Cancelled when the studio cancels
            progress(0.02 + 0.93 * min(max(fraction, 0.0), 1.0), "making the music")

        import numpy as np

        y, sr, plan = self.make(prompt, lyrics, lang, made, seed, step, **params)
        y = np.asarray(y, dtype=np.float32)
        if y.ndim == 1:
            y = y[:, None]
        frames = max(1, int(round(dur * sr)))
        if len(y) < frames:
            y = np.concatenate([y, np.zeros((frames - len(y), y.shape[1]), dtype=np.float32)])
        approximated = {}
        if made > dur:  # made at the model's shortest, then cut: a short fade so it does not end in a click
            y = y[:frames].copy()
            n = min(frames, max(1, int(FADE_S * sr)))
            y[-n:] *= np.linspace(1.0, 0.0, n, dtype=np.float32)[:, None]
            approximated["dur_s"] = f"made {made:.0f} s, the model's shortest, and cut to {dur:g} s"
        y = np.clip(np.nan_to_num(y[:frames]), -1.0, 1.0)
        progress(0.97, "writing")
        applied = ["prompt", "lyrics"] if lyrics else ["prompt"]
        if "dur_s" not in approximated:
            applied.append("dur_s")
        native = {"caption": prompt[:512], "lyrics": lyrics or "[Instrumental]", "instrumental": lyrics is None,
                  "duration": made, "steps": params.pop("inference_steps", STEPS), "shift": SHIFT, **params,
                  "seed": seed, **({"vocal_language": lang} if lang else {}),
                  **({"plan": plan} if plan else {})}
        return {"audio": self.write_audio(item, y, sr),
                "lowering": {"applied": applied, "approximated": approximated, "dropped": [], "native": native},
                "flags": []}


if __name__ == "__main__":
    AceStep().serve()
