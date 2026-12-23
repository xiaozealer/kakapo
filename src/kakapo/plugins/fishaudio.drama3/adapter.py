"""Fish Audio Drama 3 on the mlx-audio runtime: what is Drama 3's own when the runtime's worker makes its lines
(docs/design/ADAPTERS.md). The runtime (plugins/kakapo.mlx-audio: _vs_speech.py) runs the takes, the retries, the
choice of take, the batches and the clean-up; this adapter gives it Drama 3's loader, its lowering (lowering.py, the
direction written in its text: drama3_text.py), one take (speak), several lines sharing the model's steps
(speak_together: drama3_batch.py) and its guard against a take that goes on talking (assess). The registry starts the
runtime's worker with `--adapter` naming this file, with this folder on the path.

The guard: Drama 3 can go on talking after a line's words until its length limit (about 47 s); a take over three times
the length its words need (and 8 s more) is made again alone with another seed (+ 104729 k, RETRY_OFFSETS), up to twice,
and the shortest is kept if all ran on (flag retried_runaway). Take k is made with seed + 7919 k (lowering.py).

The model is mlx-audio's port of Drama 3 (`mlx_audio.tts.models.fish_drama3`) with weights converted from
fishaudio/drama-3 by mlx-audio's converter (4-bit routed experts, 8-bit dense layers and audio tower). Checked on
2026-11-29 on an M3 Max: 24 GB loaded, about 1.85x real time after the first line; Whisper and Paraformer heard every
word of four test lines. Peak: 26.5 GB with MLX's cache capped (below).

A line is the request lowering.py makes: {"text" (with the line's direction already written in: drama3_text.py),
"ref" (the voice's clip), "ref_text" (its words), "more_refs" (optional: more clips of the voice, [{"ref", "ref_text"},
...]), "seed"}. Several lines can share the model's steps (speak_together, drama3_batch.py). Output: 44.1 kHz, 16-bit
(the codec's own rate). Long text is chunked by mlx-audio (the makers' rule: about 300 bytes, each chunk sees the first
and the previous one), and a direction stays in the chunk of the words it is for (drama3_text.cues_with_words: alone in a
chunk it made the model say the clip's words before the line); silence at the ends is cut.
"""
import re
import sys

import drama3_text
import lowering
from _vs_speech import Assessment, SpeechRequest, TakeResult

# MLX keeps freed buffers for reuse. Uncapped, they took the worker from 23 GB to 29-33 GB while making lines; capped at
# 1 GB it peaks at 25-26.5 GB, as fast (2026-12-02, M3 Max: 1-5 clips, one line and 8 at once; docs/VERIFIED.md).
CACHE_LIMIT_MB = 1024
DEFAULTS = lowering.DEFAULTS  # the settings a line is lowered with (refs: clips per line)
RETRY_OFFSETS = (104729, 2 * 104729)  # a take that went on talking: again with these added to its seed
CHARS_PER_S = 4.3  # an audiobook's pace (books.audio_minutes)


def too_long(text):
    """Seconds past which a take of `text` went on talking: three times what its words need, and 8 s more."""
    need = len(re.sub(r"[\W_]", "", drama3_text.CUE.sub("", text))) / CHARS_PER_S
    return max(3 * need, need + 8)


def lower(item, settings, *, ref_dur=None):
    """(SpeechRequest, report) of a line: lowering.py's request (its params: text, ref, ref_text, more_refs) and its
    takes' seeds."""
    req, report = lowering.lower(item, settings)
    return SpeechRequest(text=req["text"], params=req, seeds=tuple(report["native"]["seeds"])), report


def assess(request, result):
    if result.seconds > too_long(request.text):
        print(f"Drama 3 went on talking ({result.seconds:.1f} s): another take", flush=True)
        return Assessment("retry", reason="runaway")
    return Assessment("accept")


def trim_silence(y, sr, floor_db=-45.0, pad_s=0.05):
    """The audio without its leading and trailing silence (below floor_db of the loudest 20 ms), keeping pad_s on each side."""
    import numpy as np

    n = max(1, int(sr * 0.02))
    frames = len(y) // n
    if frames < 3:
        return y
    rms = np.sqrt(np.mean(np.square(y[:frames * n].reshape(frames, n)), axis=1)) + 1e-9
    db = 20 * np.log10(rms / rms.max())
    on = np.flatnonzero(db > floor_db)
    if not len(on):
        return y
    a, b = max(0, on[0] * n - int(sr * pad_s)), min(len(y), (on[-1] + 1) * n + int(sr * pad_s))
    return y[a:b]


def load_model(model):
    """The model (mlx-audio's Drama 3) from its folder, with MLX's cache capped and a direction kept in the chunk of the
    words it is for (drama3_text.keep_cues_with_words)."""
    import mlx.core as mx
    from mlx_audio.tts.utils import load_model as load

    model = load(model)
    mx.set_cache_limit(CACHE_LIMIT_MB * 2**20)
    if not drama3_text.keep_cues_with_words(sys.modules.get(type(model).__module__)):  # the module whose generate() splits the text
        print("warning: this mlx-audio splits long text in another way: a direction may be given to Drama 3 on its own "
              "(drama3_text.py, cues_with_words)", flush=True)
    return model


def speak(model, request, seed, out, progress):
    """One take of a line at `seed` -> `out` (16-bit at the codec's rate, silence at the ends cut). progress(frac, stage)."""
    import mlx.core as mx
    import numpy as np
    import soundfile as sf

    r = request.params
    mx.random.seed(int(seed))
    progress(0.05, "generating")
    refs = [r] + list(r.get("more_refs") or [])  # Drama 3 sees each as "[Reference n]", in this order
    parts = [np.array(x.audio, dtype=np.float32).reshape(-1)
             for x in model.generate(r["text"], ref_audio=[x["ref"] for x in refs], ref_text=[str(x.get("ref_text") or "").strip() for x in refs])]
    sr = model.sample_rate
    y = trim_silence(np.clip(np.concatenate(parts), -1.0, 1.0), sr) if parts else np.zeros(int(sr * 0.1), np.float32)
    print(f"line: {r['text'][:80]}", f"{len(y) / sr:.1f} s", flush=True)
    sf.write(out, y, sr, subtype="PCM_16")
    mx.clear_cache()
    return TakeResult(out, len(y) / sr)


def speak_together(model, requests, seeds, outs, batch, progress):
    """Several lines (one take each, at `seeds`) -> `outs`, `batch` at a time (drama3_batch: their frames share the
    model's steps). progress(frac, stage)."""
    import drama3_batch
    import numpy as np
    import soundfile as sf

    sr, made = model.sample_rate, []
    reqs = [{**q.params, "seed": int(s)} for q, s in zip(requests, seeds)]
    for k in range(0, len(reqs), batch):
        group = reqs[k:k + batch]
        progress(round(0.05 + 0.9 * k / len(reqs), 3), f"generating lines {k + 1}-{k + len(group)} of {len(reqs)}")
        lines = [{"text": r["text"], "seed": r["seed"],
                  "refs": [(x["ref"], str(x.get("ref_text") or "").strip()) for x in [r] + list(r.get("more_refs") or [])]} for r in group]
        for r, y, out in zip(group, drama3_batch.generate_lines(model, lines), outs[k:k + batch]):
            y = trim_silence(np.clip(y, -1.0, 1.0), sr) if len(y) else np.zeros(int(sr * 0.1), np.float32)
            print(f"line: {r['text'][:80]}", f"{len(y) / sr:.1f} s", flush=True)
            sf.write(out, y, sr, subtype="PCM_16")
            made.append(TakeResult(out, len(y) / sr))
    return made
