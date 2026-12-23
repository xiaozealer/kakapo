"""VoxCPM2 on the mlx-audio runtime (docs/design/ADAPTERS.md): what the plugin's mlx-bf16 variant gives the runtime's
worker in place of its defaults. The worker makes the takes, keeps the chosen one and cleans up (_vs_speech.py); this file
loads the model, lowers a line (lowering.py), makes one take, says whether a take ran on, and designs a voice
(design_voice/1). The cuda variant is OpenBMB's own package, in worker.py.

The model is mlx-audio's port of VoxCPM2 (`mlx_audio.tts.models.voxcpm2`) with the published MLX weights
`mlx-community/VoxCPM2-bf16` (full precision, converted from OpenBMB's openbmb/VoxCPM2; OpenBMB publishes no MLX build of
its own). Checked on 2026-11-13 against OpenBMB's own PyTorch package: the same words and voice likeness on three lines,
4.7 to 7.7 GB of GPU memory instead of 12, about twice as fast.

A take is the request lowering.py makes: {"text", "ref" (the voice's clip), "seed", ["instruct" (a few words of how the
line is said; given to the model in brackets before the text)], ["prompt_wav", "prompt_text" (a clip and its words to
continue from)], ["cfg", "steps"]}. Output: 48 kHz, 16-bit (the model's own rate). Guards from the makers' advice
(voxcpm_text.py, in this folder): a long line is spoken a sentence at a time and joined; a piece that runs away is made again
with another seed; silence at the ends is cut. A whole take that still runs on is marked so (assess): with no seeds of its
own to try again, the runtime keeps the first take that does not, else the shortest. The worker's log has a "line:" entry
for every piece: the words in brackets and the text, as the model was given them.
"""
import os
import re

import lowering
import voxcpm_text as VT
from _vs_speech import Assessment, Invalid, LineFailed, SpeechRequest, TakeResult

DEFAULTS = lowering.DEFAULTS
RETRIES = 2  # a piece that runs away is made again with the next seeds, as the official package's retry_badcase
PIECE_GAP_S = 0.25  # silence between the pieces of a long line (the studio's own gaps go between lines)
ACCEPT = Assessment("accept")
RUNAWAY = Assessment("retry", "runaway")


def load_model(model):
    """The model (mlx-audio's VoxCPM2) from a repository or a local folder."""
    from mlx_audio.tts.utils import load

    return load(model)


def lower(item, settings, *, ref_dur=None):
    """A line -> (SpeechRequest, report): lowering.py's request, its seeds (one per take) and its report. A take is
    judged by the text without the sound marker at its start."""
    req, report = lowering.lower(item, settings, ref_dur=ref_dur)
    params = {k: v for k, v in req.items() if k != "seed"}
    return SpeechRequest(text=re.sub(r"^\[[^\]]*\]", "", req["text"]), params=params, seeds=tuple(report["native"]["seeds"])), report


def assess(request, result):
    """A take that runs on far past its words (voxcpm_text.runaway) is marked so; any other is kept."""
    return RUNAWAY if VT.runaway(result.seconds, request.text) else ACCEPT


def speak(model, request, seed, out, progress):
    """One take of a line at `seed` -> `out`."""
    info = {}
    seconds = generate({**request.params, "seed": seed}, out, model, progress, info)
    return TakeResult(out, seconds, info["retries"])


def generate(r, out, model, progress, info=None):
    """One take of a request (a dict as lowering.py makes it, with its seed) -> `out`; returns its seconds. A long line
    is spoken a piece at a time (voxcpm_text.pieces); each piece is cut to its sound (trim_silence) and made again with
    another seed when it runs away (voxcpm_text.runaway). progress(frac, stage); info, a dict given the number of
    "pieces" and of "retries". The scripts that make voices with VoxCPM2 call this too."""
    import mlx.core as mx
    import numpy as np
    import soundfile as sf

    info = {} if info is None else info
    info.update(pieces=0, retries=0)
    words = str(r.get("instruct") or "").strip().strip("()（）")
    kw = {"ref_audio": r["ref"]} if r.get("ref") else {}  # no clip: the words in brackets design the voice (design_voice/1)
    if r.get("prompt_wav"):
        kw.update(prompt_audio=r["prompt_wav"], prompt_text=r.get("prompt_text") or "")
    sr, seed = model.sample_rate, int(r.get("seed", 0))
    parts = VT.pieces(r["text"])
    info["pieces"] = len(parts)
    out_audio = []
    for k, text in enumerate(parts):
        progress(round(0.05 + 0.9 * k / len(parts), 3), f"generating{f' {k + 1}/{len(parts)}' if len(parts) > 1 else ''}")
        for attempt in range(RETRIES + 1):
            mx.random.seed(seed + 1000 * attempt)
            res = next(model.generate(text=text, instruct=words or None, inference_timesteps=int(r.get("steps", 10)), cfg_value=float(r.get("cfg", 2.0)),
                                      max_tokens=min(2000, 50 + 3 * len(text)), **kw))
            y = VT.trim_silence(np.clip(np.array(res.audio, dtype=np.float32).reshape(-1), -1.0, 1.0), sr)
            gone = VT.runaway(len(y) / sr, text)
            print(f"line: ({words}){text[:60]}" if words else f"line: {text[:60]}", f"{len(y) / sr:.1f} s" + (" (runs away: again)" if gone and attempt < RETRIES else ""), flush=True)
            if not gone:
                break
            info["retries"] += attempt < RETRIES
        out_audio.append(y)
        if k + 1 < len(parts):
            out_audio.append(np.zeros(int(sr * PIECE_GAP_S), np.float32))
        mx.clear_cache()
    y = np.concatenate(out_audio) if out_audio else np.zeros(int(sr * 0.1), np.float32)
    sf.write(out, y, sr, subtype="PCM_16")
    return len(y) / sr


# ---------------- design_voice/1
def design(model, item, settings, out, progress):
    """design_voice/1: one take of a new voice from its description, with no clip: the description goes in the brackets
    the model's instructions go in, with `direction.style_text` joined to it (the model has one place for words). A take
    that still runs on past its words after the pieces' own retries is not kept (reason "runaway")."""
    text = str(item.get("text") or "").strip()
    if not text:
        raise Invalid("There is no text to speak.")
    try:
        words, how = lowering.description(item)
    except ValueError as ex:
        raise Invalid(str(ex)) from None
    seed = int(item.get("seed") or 0)
    params = {"text": text, "instruct": words, "steps": settings["steps"], "cfg": settings["cfg"]}
    part = f"{out}.part.wav"  # the extension tells the writer the format
    try:
        result = speak(model, SpeechRequest(text, params, (seed,)), seed, part, progress)
        if VT.runaway(result.seconds, text):
            raise LineFailed("The take ran on far past its words, so it was not kept.", "runaway")
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise
    low = {"applied": [], "approximated": {"style_text": "added to the description: VoxCPM2 has one place for words"} if how else {},
           "dropped": [], "native": {"instruct": words, "seed": seed, "steps": params["steps"], "cfg": params["cfg"]}}
    return result, low, ["retried_runaway"] if result.piece_retries else []


OPS = {"design_voice/1": design}
