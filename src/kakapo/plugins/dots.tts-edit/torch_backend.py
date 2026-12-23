"""dots.tts.edit with the makers' own PyTorch runtime (the plugin's cuda variant, in the "edit" environment).

The model (`dots-studio/dots.tts.edit` from the Hugging Face cache, or KAKAPO_DOTS_MODEL) runs as they ship it on an
NVIDIA GPU, in bfloat16; elsewhere it is loaded in float32 and moved whole to the Apple GPU or left on the CPU.
KAKAPO_DOTS_DEVICE and KAKAPO_DOTS_PRECISION (float32 | bfloat16) override both. Their text normalisation
package (WeTextProcessing, which needs pynini) is not installed; the stand-in in dots_stub/ is never called on the
editing path.

One pass of an edit is one request, as mlx_backend.py's (speaker_audio is not used: the makers' runtime always takes
the source's own voice print). Output: the model's rate (48 kHz), 16-bit.
"""
import gc
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


class TorchEditor:
    def __init__(self):
        os.environ.setdefault("TQDM_DISABLE", "1")
        sys.path.insert(0, os.path.join(HERE, "dots_stub"))  # tn: WeTextProcessing stand-in
        import numpy as np
        import soundfile as sf
        import torch
        from dots_tts.data.edit_instruction import resolve_edit_use_xvector
        from dots_tts.edit_runtime import DotsTtsEditRuntime

        # everything an edit uses is imported now: a cancel landing inside a first import would break the module
        self.torch, self.np, self.sf, self.resolve_xvector = torch, np, sf, resolve_edit_use_xvector
        model = os.environ.get("KAKAPO_DOTS_MODEL", "dots-studio/dots.tts.edit")
        device = os.environ.get("KAKAPO_DOTS_DEVICE", "")  # "" = the NVIDIA GPU, else the Apple GPU, else the CPU
        precision = os.environ.get("KAKAPO_DOTS_PRECISION", "")  # "" = bfloat16 on CUDA (the makers' default), else float32
        torch.set_num_threads(os.cpu_count() or 8)
        dev = device or ("cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu")
        precision = precision or ("bfloat16" if dev.startswith("cuda") else "float32")
        self.rt = rt = DotsTtsEditRuntime.from_pretrained(model, precision=precision)
        if dev != rt.device.type and not (dev.startswith("cuda") and rt.device.type == "cuda"):
            rt.device = torch.device(dev)
            rt.model = rt.model.to(rt.device)
        self.release()
        self.settings = {"model": model, "device": dev, "precision": precision, "sample_rate": rt.sample_rate}

    def release(self):
        gc.collect()
        if self.rt.device.type == "mps":
            self.torch.mps.empty_cache()
        elif self.rt.device.type == "cuda":
            self.torch.cuda.empty_cache()

    def edit(self, r, progress):
        """One pass: writes r["out"]; {"dur", "target_text", "use_xvector" (as resolved)}."""
        np, sf, resolve_edit_use_xvector = self.np, self.sf, self.resolve_xvector
        rt = self.rt
        self.torch.manual_seed(int(r.get("seed", 20260414)))
        _, target, _, _ = rt._resolve_edit_transcripts(instruction=r["instruction"], source_text=r.get("source_text"), target_text=None)
        xv = r.get("use_xvector", "auto")
        used = bool(resolve_edit_use_xvector(xv, r["instruction"]))
        progress(0.05)
        res = rt.generate_edit(source_audio_path=r["source"], instruction=r["instruction"], source_text=r.get("source_text") or None,
                               target_text=None, use_xvector=xv, speaker_scale=float(r.get("speaker_scale", 1.5)) if used else 0.0,
                               ode_method=r.get("ode_method") or None, num_steps=int(r.get("num_steps", 32)),
                               guidance_scale=float(r.get("guidance_scale", 1.0)))
        y = np.clip(res["audio"].float().cpu().squeeze().numpy(), -1.0, 1.0)
        tmp = r["out"] + ".part.wav"
        sf.write(tmp, y, res["sample_rate"], subtype="PCM_16")
        os.replace(tmp, r["out"])
        print(f"edit: {r['instruction'][:120]} -> {len(y) / res['sample_rate']:.1f} s", flush=True)
        return {"dur": round(len(y) / res["sample_rate"], 2), "target_text": target, "use_xvector": used}
