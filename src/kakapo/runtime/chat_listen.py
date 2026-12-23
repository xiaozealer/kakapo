"""Listening in a chat model's worker: score a few lettered questions about one clip, with the audio the model was
trained to hear (docs/design/RUNTIME_MANAGER.md, "The audio Reviewer").

Runs in the environment of one runtime version, and listens only through code that is already there:

- "adapter" (first): Studio's verified audio adapter (moss_audio, MOSS-Audio), the same code Studio's own process runs,
  with the text model the worker loaded. Chosen by the checkpoint's verified export tag.
- "library": the environment's own multimodal library (MLX-VLM) when its implementation of this model_type loads the
  checkpoint's audio tower: the library's processor turns the clip into the model's features and prompt, and its
  model answers. Chosen by capability (the config declares `audio_config`, the loaded model has an audio tower), never
  by a model's name. No decoder of Studio's own.

Anything else is "unsupported": an adapter model then listens in Studio's own process (the bundled fallback), any
other keeps the Reviewer's listening where it worked or reports it missing.
Nothing here downloads, and every model is read offline from its folder."""
from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import numpy as np

RATE = 16000
MIN_SEC, MAX_SEC = 0.32, 30
MAX_CHECKS, MAX_TEXT, MAX_LETTERS = 6, 4000, 8


class Unsupported(Exception):
    """This environment cannot listen to this model."""


# ------------------------------------------------------------------------------------------------- the request

def samples(path):
    """The clip a host wrote for one request: mono float32 PCM at 16 kHz, 0.32 to 30 s, finite and audible."""
    x = np.load(Path(path), allow_pickle=False)
    if x.dtype != np.float32 or x.ndim != 1 or not MIN_SEC * RATE <= len(x) <= MAX_SEC * RATE:
        raise ValueError("The clip is not 0.32 to 30 seconds of mono 16 kHz audio.")
    if not np.isfinite(x).all() or float(np.max(np.abs(x))) > 2.0 or float(np.std(x)) < 0.0003:
        raise ValueError("The clip is silent or unusable.")
    return x


def checks(raw):
    """{key: (question, letters)}: a few questions, each answered with one of a few single letters."""
    if not isinstance(raw, dict) or not 1 <= len(raw) <= MAX_CHECKS:
        raise ValueError("Ask one to six questions.")
    out = {}
    for key, pair in raw.items():
        if not (isinstance(key, str) and isinstance(pair, (list, tuple)) and len(pair) == 2):
            raise ValueError("A question is a text and its answer letters.")
        text, letters = pair
        if not (isinstance(text, str) and 0 < len(text) <= MAX_TEXT and isinstance(letters, str)
                and 2 <= len(letters) <= MAX_LETTERS and letters.isascii() and letters.isalpha()
                and len(set(letters)) == len(letters)):
            raise ValueError("A question needs a short text and two to eight distinct letters.")
        out[key] = (text, letters)
    return out


def probe_clip():
    """One second of a synthetic voiced sound: enough for a capability check, never a judgement of anything."""
    t = np.arange(RATE, dtype=np.float32) / RATE
    pitch = 140 + 30 * np.sin(2 * np.pi * 3 * t)
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    voice = sum(np.sin(k * phase) / k for k in range(1, 6)) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t) ** 2)
    return (0.1 * voice).astype(np.float32)


PROBE_CHECK = {"probe": ("Is this sound a human voice? A = yes, B = no. Reply with exactly one letter.", "AB")}


def valid_scores(scores, asked):
    """Each question got one finite score per letter."""
    return (isinstance(scores, dict) and set(scores) == set(asked)
            and all(isinstance(scores[k], list) and len(scores[k]) == len(asked[k][1])
                    and all(isinstance(v, (int, float)) and math.isfinite(v) for v in scores[k]) for k in asked))


# ------------------------------------------------------------------------------------------------- routes

def declares_audio(folder):
    """Whether the checkpoint says it hears: Studio's verified adapter export, or a config with an audio tower."""
    from kakapo import moss_audio

    if moss_audio.metadata(folder) is not None:
        return True
    try:
        cfg = json.loads((Path(folder) / "config.json").read_text())
    except (OSError, ValueError):
        return False
    return isinstance(cfg, dict) and isinstance(cfg.get("audio_config"), dict) and bool(cfg["audio_config"])


def route(folder):
    """How this environment would listen to the model: "adapter", "library", or None."""
    from kakapo import moss_audio

    if moss_audio.metadata(folder) is not None:
        return "adapter"
    if declares_audio(folder) and importlib.util.find_spec("mlx_vlm") is not None:
        return "library"
    return None


class Listening:
    """Reuse the verified adapter with its worker. Release the library’s second model after each request."""

    def __init__(self, folder, state):
        self.folder, self.state = Path(folder), state

    def __call__(self, clip, asked, checkpoint):
        how = route(self.folder)
        if how == "adapter":
            return self._adapter(clip, asked, checkpoint), how
        if how == "library":
            return self._library(clip, asked, checkpoint), how
        raise Unsupported("This runtime version has no audio input for this model.")

    def _adapter(self, clip, asked, checkpoint):
        from kakapo import moss_audio

        tag = moss_audio.metadata(self.folder)
        moss_audio.verify(self.folder, tag)
        moss_audio.verify(self.folder, tag, audio=True)
        model, tokenizer = self.state.get("model"), self.state.get("tokenizer")
        if model is None or tokenizer is None or not hasattr(getattr(model, "model", None), "embed_tokens"):
            raise Unsupported("The adapter needs the model loaded by MLX-LM.")
        tower = self.state.get("audio_encoder")
        if tower is None:  # kept with the model, as in Studio's process (the worker's unload drops both)
            try:
                tower = moss_audio.Tower(self.folder)
            except ImportError as exc:
                raise Unsupported(f"The adapter's feature extractor is not installed here: {exc}") from None
            self.state["audio_encoder"] = tower
        try:
            encoded = tower.encode(clip)
            out = {}
            for key, (text, letters) in asked.items():
                checkpoint()
                out[key] = moss_audio.logits(model, tokenizer, text, encoded, letters)
            return out
        finally:
            _release()

    def _library(self, clip, asked, checkpoint):
        try:
            from mlx_vlm.prompt_utils import apply_chat_template
            from mlx_vlm.utils import load, prepare_inputs
        except ImportError as exc:
            raise Unsupported(f"MLX-VLM here cannot prepare audio: {exc}") from None
        checkpoint()
        try:
            model, processor = load(str(self.folder))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise Unsupported(f"MLX-VLM here cannot load this model's audio: {exc}") from None
        try:
            if _audio_tower(model) is None:
                raise Unsupported("MLX-VLM here loads this model without its audio tower.")
            tokenizer = getattr(processor, "tokenizer", processor)
            out = {}
            for key, (text, letters) in asked.items():
                checkpoint()
                prompt = apply_chat_template(processor, model.config, text, num_audios=1)
                inputs = prepare_inputs(processor, audio=[clip], prompts=prompt)
                if not any(k in inputs for k in ("input_features", "audio_features", "audio_values")):
                    raise Unsupported("MLX-VLM here prepares no audio features for this model.")
                ids = inputs.pop("input_ids")
                mask = inputs.pop("attention_mask", None)
                pixels = inputs.pop("pixel_values", None)
                logits = _last_logits(model(ids, pixel_values=pixels, mask=mask, **inputs))
                out[key] = _letters(logits, tokenizer, letters)
            return out
        finally:
            del model
            _release()


def _audio_tower(model):
    for owner in (model, getattr(model, "model", None)):
        if owner is not None and getattr(owner, "audio_tower", None) is not None:
            return owner.audio_tower
    return None


def _last_logits(output):
    logits = getattr(output, "logits", output)
    return logits[0, -1]


def _letters(logits, tokenizer, letters):
    import mlx.core as mx

    ids = [tokenizer.encode(letter, add_special_tokens=False) for letter in letters]
    if not all(len(t) == 1 for t in ids):
        raise Unsupported("The tokenizer does not spell the answer letters as single tokens.")
    scores = logits[mx.array([t[0] for t in ids])].astype(mx.float32).tolist()
    if not all(math.isfinite(v) for v in scores):
        raise ValueError("The model answered with invalid scores.")
    return scores


def _release():
    try:
        import mlx.core as mx

        mx.clear_cache()
    except ImportError:
        pass
