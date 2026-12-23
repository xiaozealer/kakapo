"""Breeze TTS 2 on the mlx-audio runtime (docs/design/ADAPTERS.md): what the plugin's mlx-bf16 variant gives the runtime's
worker in place of its defaults. The worker runs the line and cleans up (_vs_speech.py); this file loads the model,
lowers a line, makes one take and designs a voice.

- design_voice/1: one take of a new voice from its description. Breeze has one instruction for who speaks and how, so
  the take's style_text is joined to the description (one space between them, none in Chinese), as the studio's
  designer joined them before this worker, and lowering says so.
- speak/1: a clip of a voice from one clip of it and that clip's words (clone mode), said as style_text asks: the
  designer's calm clips (no style_text) and mood clips (how to say it, in words). Breeze is not a narrator here: the
  studio keeps it for designing voices, whose lines are then spoken by the speech model in use.

The adapter only makes takes. It does not hear, score or choose them: the studio does (casting/design.py). One take per
item; a take that runs on far past its words (breeze_text.runaway) is not kept: the item fails with reason "runaway".
Breeze's own controls travel in direction.x["breezeblue.breeze-tts2"]: cfg (default 4 with an instruction, 1 without),
temperature and top_k (the makers' sampling when left out); the run's options give them for every item.

The model is mlx-audio's port (mlx_audio.tts.models.breeze_tts) of the published MLX weights at full precision (bf16),
called as the studio's legacy worker called it (the takes were the same, sample for sample, before that worker was
removed), from the weights folder the studio gives it. Output: 24 kHz (the model's own rate), 16-bit, silence at the
ends cut. Nothing here imports the studio.
"""
import os

import breeze_text as BT
from _vs_speech import Invalid, LineFailed, SpeechRequest, TakeResult

PLUGIN_ID = "breezeblue.breeze-tts2"
# sampling as the makers' own inference code (breeze-tts infer.py / api.py): temperature 0.9, top-k 50, repetition 1.1
SAMPLING = {"temperature": 0.9, "top_k": 50, "top_p": 1.0, "repetition_penalty": 1.1}
LOAD_SETTINGS = SAMPLING  # keep the original worker's fixed sampling settings in the audio cache key
MAX_FRAMES = 1500  # 12.5 frames a second: two minutes
X = {"cfg": float, "temperature": float, "top_k": int}  # direction.x[PLUGIN_ID]: the controls [op.x] declares
JOINED = ("zh", "ja", "yue")  # languages whose description and style are joined with no space


def instruction(description, style, lang):
    """Breeze's one instruction from a description and how the take is said."""
    d, s = str(description or "").strip(), str(style or "").strip()
    if not s:
        return d
    sep = "" if str(lang or "").split("-")[0] in JOINED else " "
    return d + sep + s if d else s


def load_model(folder):
    from mlx_audio.tts.utils import load_model

    return load_model(folder)


def controls(direction):
    """direction.x[PLUGIN_ID] as typed values; an unknown control is left out, a wrong value is invalid."""
    x = ((direction.get("x") or {}).get(PLUGIN_ID) or {}) if isinstance(direction.get("x"), dict) else {}
    out = {}
    for k, kind in X.items():
        if x.get(k) is None:
            continue
        try:
            out[k] = kind(x[k])
        except (TypeError, ValueError):
            raise Invalid(f"direction.x[{PLUGIN_ID!r}].{k} must be a number.") from None
    return out


def request(item, settings, instruct, ref, ref_text, low):
    """The take's SpeechRequest from its instruction and clip, with Breeze's controls: the item's direction.x over the
    run's settings; low (the report) is given the native values."""
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    text = str(item.get("text") or "")
    instruct = instruct or None
    x = controls(d)
    if x:
        low["applied"].append("x")
    x = {**{k: settings[k] for k in X if k in settings}, **x}
    cfg = x.get("cfg", 4.0 if instruct else 1.0)
    sampling = {**SAMPLING, **{k: x[k] for k in ("temperature", "top_k") if k in x}}
    seed = int(item.get("seed") or 0)
    low["native"] = {"instruct": instruct, "cfg": cfg, "seed": seed, **({"ref": ref} if ref else {}),
                     **{k: sampling[k] for k in ("temperature", "top_k")}}
    params = {"text": text.strip(), "instruct": instruct, "ref": ref, "ref_text": ref_text, "cfg": cfg, "sampling": sampling}
    return SpeechRequest(text=text, params=params, seeds=(seed,))


def lower(item, settings, *, ref_dur=None):
    """speak/1, clone mode only: the voice's first clip and its words, style_text as the instruction. One take."""
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    style = str(d.get("style_text") or "").strip()
    refs = (item.get("voice") or {}).get("refs") or []
    first = refs[0] if refs and isinstance(refs[0], dict) else {}
    if not first.get("audio"):
        raise Invalid("Breeze TTS 2 speaks only in a voice it is given: the item needs a clip of the voice (voice.refs).")
    ref, ref_text = first["audio"], str(first.get("text") or "").strip()
    if not ref_text:
        raise Invalid("Breeze TTS 2 needs the words of the voice's clip (voice.refs[0].text).")
    low = {"applied": ["style_text"] if style else [], "approximated": {}, "dropped": [], "native": {}}
    return request(item, settings, style, ref, ref_text, low), low


def speak(model, req, seed, out, progress):
    """One take -> `out`, its ends trimmed (16-bit WAV). A take that runs on past its words is refused (reason
    "runaway"): Breeze has no other take to choose instead."""
    import numpy as np
    import soundfile as sf

    p = req.params
    progress(0.0, "making the take")
    parts = [np.array(x.audio, dtype=np.float32).reshape(-1) for x in model.generate(
        p["text"], instruct=p["instruct"], ref_audio=p["ref"], ref_text=p["ref_text"], cfg_scale=p["cfg"], seed=seed,
        max_tokens=MAX_FRAMES, split_pattern=None, **p["sampling"])]
    y = np.concatenate(parts) if parts else np.zeros(0, np.float32)
    sr = int(getattr(model, "sample_rate", 24000))
    y = BT.trim_silence(np.clip(y, -1.0, 1.0), sr) if len(y) else y
    if not len(y) or BT.runaway(len(y) / sr, req.text):
        raise LineFailed("The take ran on far past its words, so it was not kept.", "runaway")
    sf.write(out, y, sr, subtype="PCM_16")
    instruct = p["instruct"]
    print(f"take: {'[' + instruct[:60] + '] ' if instruct else ''}{'(clone) ' if p['ref'] else ''}{p['text'][:60]} {len(y) / sr:.1f} s", flush=True)
    return TakeResult(out, len(y) / sr)


def design(model, item, settings, out, progress):
    """design_voice/1: one take of a new voice from its description (and style_text, joined to it), with no clip."""
    if not str(item.get("text") or "").strip():
        raise Invalid("There is no text to say.")
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    style = str(d.get("style_text") or "").strip()
    low = {"applied": [], "approximated": {}, "dropped": [], "native": {}}
    if style:
        low["approximated"]["style_text"] = "joined to the description: Breeze takes one instruction"
    req = request(item, settings, instruction(item.get("description"), style, item.get("lang")), None, None, low)
    part = f"{out}.part.wav"  # the extension tells the writer the format
    try:
        return speak(model, req, req.seeds[0], part, progress), low, []
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise


OPS = {"design_voice/1": design}
