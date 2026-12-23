"""dots.tts.edit in MLX on the Apple GPU (the plugin's mlx variant, in the "edit" environment). No PyTorch.

The released editing model (studio-dots-ai's dots.tts.edit, Apache-2.0, revision bef1e97), converted once by
dots_mlx/convert.py to the folder load is given as its `main` weights (the studio keeps it in
<speech weights>/dots_edit) and run by dots_mlx/model.py. In float32 (the default, as the PyTorch release runs it) an
edit with the same noise matches the PyTorch release's; KAKAPO_DOTS_MLX_DTYPE=bfloat16 computes in bf16 (less
memory, a different take of the same edit).

One pass of an edit is one request: {"source" (wav), "instruction" (the tagged line, lowering.py), "source_text", "out",
"seed", "use_xvector" ("auto" | true | false), "speaker_scale", "num_steps", "guidance_scale", "ode_method",
["speaker_audio": recordings of the voice whose mean voice print speaker guidance uses instead of the source's]}.
Output: 48 kHz (the model's rate), 16-bit.
"""
import gc
import os

CACHE_LIMIT_MB = 1024  # MLX keeps freed buffers for reuse; the sequences grow every patch, so without a cap the cache grows by gigabytes
CONVERT = "convert them: <dots environment python> -I <this plugin's folder>/dots_mlx/convert.py"


class MlxEditor:
    def __init__(self, weights):
        import mlx.core as mx
        import numpy as np
        import soundfile as sf
        from dots_mlx import model as dm

        # everything an edit uses is imported now: a cancel landing inside a first import would break the module
        self.mx, self.dm, self.np, self.sf = mx, dm, np, sf
        self.dtype = {"bfloat16": mx.bfloat16, "bf16": mx.bfloat16}.get(os.environ.get("KAKAPO_DOTS_MLX_DTYPE", "").lower(), mx.float32)
        mx.set_cache_limit(CACHE_LIMIT_MB * 2**20)
        if not weights or not os.path.exists(os.path.join(weights, "core.safetensors")):
            raise FileNotFoundError(f"the MLX editing weights are missing: {weights} ({CONVERT})")
        self.model = dm.EditModel.load(weights, dtype=self.dtype)
        self.model.materialize()
        self.release()
        self.settings = {"model": "dots-studio/dots.tts.edit@bef1e97", "backend": "mlx", "weights": weights,
                         "dtype": "float32" if self.dtype == mx.float32 else "bfloat16", "sample_rate": dm.SAMPLE_RATE}

    def release(self):
        gc.collect()
        self.mx.clear_cache()

    def edit(self, r, progress):
        """One pass: writes r["out"]; {"dur", "target_text" (the words the model was asked to say), "use_xvector" (as
        resolved)}. progress(frac) is called as the patches are made (it raises when the edit is stopped)."""
        mx, dm, np, sf = self.mx, self.dm, self.np, self.sf
        mx.random.seed(int(r.get("seed", 20260414)))
        mx.reset_peak_memory()  # the run's memory report then gives this pass's peak
        inputs = self.model.prepare(r["source"], r["instruction"], r.get("source_text") or None, r.get("use_xvector", "auto"))
        used = inputs["use_xvector"]
        # the target's length is not known until the model ends it; expect the source's patches scaled by the text lengths
        expected = max(4, inputs["n_src"] * len(inputs["target_text"]) / max(1, len(inputs["source_text"])))
        progress(0.05)

        def each(n):
            if n % 4 == 0:
                progress(min(0.95, 0.05 + 0.9 * n / expected))

        y, _ = self.model.edit(inputs, num_steps=int(r.get("num_steps", 32)), guidance_scale=float(r.get("guidance_scale", 1.0)),
                               speaker_scale=float(r.get("speaker_scale", 1.5)) if used else 0.0, ode_method=r.get("ode_method") or "euler",
                               progress=each, speaker_audio=r.get("speaker_audio") or None)
        y = np.clip(y, -1.0, 1.0)
        tmp = r["out"] + ".part.wav"
        sf.write(tmp, y, dm.SAMPLE_RATE, subtype="PCM_16")
        os.replace(tmp, r["out"])
        print(f"edit: {r['instruction'][:120]} -> {len(y) / dm.SAMPLE_RATE:.1f} s", flush=True)
        return {"dur": round(len(y) / dm.SAMPLE_RATE, 2), "target_text": inputs["target_text"], "use_xvector": used}
