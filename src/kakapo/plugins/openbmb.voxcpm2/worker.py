"""The VoxCPM2 worker of the cuda variant: speak/1 and design_voice/1 over protocol 1 (docs/design/CONTRACTS.md), started
by the studio as `<voxcpm env python> <this folder>/worker.py`. On a Mac (the mlx-bf16 variant) the mlx-audio runtime's
worker runs VoxCPM2 instead, with this folder's adapter.py (docs/design/ADAPTERS.md); the two share lowering.py and
voxcpm_text.py.

design_voice/1 is the model's voice design: no clip, and the description in the brackets its instructions go in. One
take; `direction.style_text` is joined to the description (the model has one place for words). A take that runs on past
its words after the model's own retries is not written (`error.data.reason = "runaway"`).

The direction is lowered here (lowering.py) and the model is OpenBMB's own package (_CudaModel below), with the guards
of voxcpm_text.py: long-text pieces, runaway retries and trimmed silence.

Takes: take k is made with seed + 7919 k (as the host's take k); the first take that does not run on past its words
(voxcpm_text.runaway) is written to `out`, else the shortest.
"""
import os
import re
import wave

import lowering
from _vs_worker import Worker, WorkerError

CUDA_MODEL = "openbmb/VoxCPM2"


class VoxCPM2(Worker):
    # ----- the model: the only part a test replaces with a stand-in
    def load_model(self, model):
        return _CudaModel(model)

    def speak(self, req, out, progress, info):
        """One take of a line -> `out` (a .wav path); its seconds. info is given "pieces" and "retries"."""
        return self.model.speak(req, out, progress, info)

    def release(self):
        _CudaModel.release()

    def sample_rate(self):
        return int(getattr(self.model, "sample_rate", 48000))

    # ----- the protocol's two methods
    def load(self, weights, cache, tmp, options, progress):
        name = weights.get("main") or os.environ.get("KAKAPO_VOXCPM_MODEL") or CUDA_MODEL
        progress(0.05, "loading the model")
        self.model = self.load_model(name)
        self.settings = {k: type(v)(options.get(k, v)) for k, v in lowering.DEFAULTS.items()}
        self.release()
        return {"model": name, "backend": "cuda", "sample_rate": self.sample_rate(), **self.settings}

    def run_item(self, op, item, options, progress):
        out = self.path(item["out"])
        item = _plain_paths(item, self.path)
        settings = {**self.settings, **{k: type(v)(options[k]) for k, v in lowering.DEFAULTS.items() if k in options}}
        if op == "design_voice/1":
            return self.design(item, out, settings, progress)
        refs = (item.get("voice") or {}).get("refs") or []
        try:
            req, low = lowering.lower(item, settings, ref_dur=_seconds(refs[0]["audio"]) if refs and refs[0].get("audio") else None)
        except ValueError as ex:
            raise WorkerError("invalid", str(ex)) from None
        if not str(item.get("text") or "").strip():
            raise WorkerError("invalid", "There is no text to speak.")
        flags = low.pop("flags")
        seeds = low["native"]["seeds"]
        parts, durs, retries = [], [], 0
        try:
            for k, seed in enumerate(seeds):
                part = f"{out}.take{k}.part.wav"  # the extension tells the writer the format
                parts.append(part)
                info = {}

                def step(frac, stage, k=k):
                    progress((k + frac) / len(seeds), stage if len(seeds) == 1 else f"take {k + 1} of {len(seeds)}: {stage}")

                durs.append(self.speak({**req, "seed": seed}, part, step, info))
                retries += int(info.get("retries") or 0)
            chosen = choose(durs, req["text"])
            os.replace(parts[chosen], out)
        finally:
            for p in parts:
                if os.path.exists(p):
                    os.remove(p)
            self.release()
        low["native"]["chosen"] = chosen
        if retries:
            flags.append("retried_runaway")
        return {"audio": self.audio_facts(out, uri=item["out"]), "lowering": low, "flags": flags}

    def design(self, item, out, settings, progress):
        """design_voice/1: one take of a new voice from its description, with no clip."""
        import voxcpm_text

        text = str(item.get("text") or "").strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        try:
            words, how = lowering.description(item)
        except ValueError as ex:
            raise WorkerError("invalid", str(ex)) from None
        seed = int(item.get("seed") or 0)
        req = {"text": text, "instruct": words, "seed": seed, "steps": settings["steps"], "cfg": settings["cfg"]}
        part, info = f"{out}.part.wav", {}  # the extension tells the writer the format
        try:
            dur = self.speak(req, part, progress, info)
            if voxcpm_text.runaway(dur, text):
                raise WorkerError("failed", "The take ran on far past its words, so it was not kept.", {"reason": "runaway"})
            os.replace(part, out)
        finally:
            if os.path.exists(part):
                os.remove(part)
            self.release()
        low = {"applied": [], "approximated": {"style_text": "added to the description: VoxCPM2 has one place for words"} if how else {},
               "dropped": [], "native": {"instruct": words, "seed": seed, "steps": req["steps"], "cfg": req["cfg"]}}
        return {"audio": self.audio_facts(out, uri=item["out"]), "lowering": low, "flags": ["retried_runaway"] if info.get("retries") else []}


def choose(durs, text):
    """The take to keep: the first that does not run on past its words (voxcpm_text.runaway), else the shortest."""
    import voxcpm_text

    words = re.sub(r"^\[[^\]]*\]", "", text)
    for k, d in enumerate(durs):
        if not voxcpm_text.runaway(d, words):
            return k
    return min(range(len(durs)), key=lambda k: durs[k])


def _plain_paths(item, path):
    """The item with its clips as plain paths (they may arrive as file:// URIs)."""
    item = dict(item)
    voice = dict(item.get("voice") or {})
    voice["refs"] = [dict(r, audio=path(r["audio"])) if isinstance(r, dict) and r.get("audio") else r for r in voice.get("refs") or []]
    item["voice"] = voice
    d = item.get("direction")
    if isinstance(d, dict) and isinstance(d.get("exemplar"), dict) and d["exemplar"].get("audio"):
        item["direction"] = dict(d, exemplar=dict(d["exemplar"], audio=path(d["exemplar"]["audio"])))
    return item


def _seconds(file):
    """A clip's length in seconds, or None when it cannot be read."""
    try:
        with wave.open(file, "rb") as w:
            return w.getnframes() / w.getframerate()
    except Exception:
        pass
    try:
        import soundfile

        return soundfile.info(file).duration
    except Exception:
        return None


class _CudaModel:
    """OpenBMB's own VoxCPM2 in PyTorch (the cuda variant), with the guards adapter.py has on MLX: a long line a piece at
    a time, silence at the ends cut."""

    PIECE_GAP_S = 0.25

    def __init__(self, model):
        from voxcpm import VoxCPM

        compile_ = os.environ.get("KAKAPO_VOXCPM_COMPILE", "") not in ("", "0")
        self.tts = VoxCPM.from_pretrained(model, load_denoiser=False, optimize=compile_)
        self.sample_rate = self.tts.tts_model.sample_rate

    @staticmethod
    def release():
        import gc

        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def speak(self, r, out, progress, info):
        import numpy as np
        import soundfile as sf
        import torch
        import voxcpm_text as VT

        words = str(r.get("instruct") or "").strip().strip("()（）")
        kw = {"reference_wav_path": r["ref"]} if r.get("ref") else {}  # no clip: the words in brackets design the voice
        if r.get("prompt_wav"):
            kw.update(prompt_wav_path=r["prompt_wav"], prompt_text=r.get("prompt_text") or "")
        sr, seed = self.sample_rate, int(r.get("seed", 0))
        parts = VT.pieces(r["text"])
        info.update(pieces=len(parts), retries=0)
        audio = []
        for k, text in enumerate(parts):
            progress(round(0.05 + 0.9 * k / len(parts), 3), f"generating{f' {k + 1}/{len(parts)}' if len(parts) > 1 else ''}")
            torch.manual_seed(seed)
            wav = self.tts.generate(text=f"({words}){text}" if words else text, cfg_value=float(r.get("cfg", 2.0)),
                                    inference_timesteps=int(r.get("steps", 10)), retry_badcase=True, **kw)
            y = VT.trim_silence(np.clip(np.asarray(wav, dtype=np.float32).reshape(-1), -1.0, 1.0), sr)
            print(f"line: ({words}){text[:60]}" if words else f"line: {text[:60]}", f"{len(y) / sr:.1f} s", flush=True)
            audio.append(y)
            if k + 1 < len(parts):
                audio.append(np.zeros(int(sr * self.PIECE_GAP_S), np.float32))
        y = np.concatenate(audio) if audio else np.zeros(int(sr * 0.1), np.float32)
        sf.write(out, y, sr, subtype="PCM_16")
        return len(y) / sr


if __name__ == "__main__":
    VoxCPM2().serve()
