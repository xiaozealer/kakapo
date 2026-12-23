"""CosyVoice3 0.5B as speak/1: a line in a cloned voice, in one of the model's three ways.

  instruct       the line has a direction (words, or a mood): the model follows an instruction and hears the clip
  zero-shot      no direction, and the clip comes with its words: the closest voice
  cross-lingual  no direction and no words: the clip alone

The model takes either an instruction or the clip's words, never both, so a directed line does not use the words.
Loading follows mlx-audio-plus 0.1.8 (pinned in locks/): the speech tokenizer is loaded from the folder the studio
hands over, so nothing is fetched while the worker runs.
"""
import os
import random
import re
from pathlib import Path

from _vs_worker import Worker, WorkerError

REPOS = {"main": "mlx-community/Fun-CosyVoice3-0.5B-2512-8bit", "tokenizer": "mlx-community/S3TokenizerV3"}
SR = 24000
SYSTEM = "You are a helpful assistant."  # the prefix the model was trained with
REF_MAX_S = 30.0  # the model's own limit for the voice's clip
PIECE_CHARS = {"zh": 80, "ja": 80, "ko": 80}  # a longer line is spoken a sentence at a time; other languages: 240
GAP_S = 0.2  # silence between the pieces of a long line
MOOD_ZH = {"happy": "开心", "sad": "伤心", "angry": "生气", "fear": "害怕", "surprise": "惊讶", "disgust": "厌恶", "calm": "平静"}
MOOD_EN = {"happy": "happy", "sad": "sad", "angry": "angry", "fear": "frightened", "surprise": "surprised", "disgust": "disgusted", "calm": "calm"}


def weights_folder(given, name):
    """The folder the studio handed over; when it holds no weights (the conformance kit hands over an empty one), the
    copy in this computer's Hugging Face cache. Never the network."""
    if given and (Path(given) / "model.safetensors").is_file():
        return Path(given)
    from huggingface_hub import constants

    repo = Path(constants.HF_HUB_CACHE) / ("models--" + REPOS[name].replace("/", "--")) / "snapshots"
    found = [d for d in (sorted(repo.iterdir()) if repo.is_dir() else []) if (d / "model.safetensors").is_file()]
    if not found:
        raise WorkerError("failed", "The model's weights are not on this computer yet: set the plugin up first.")
    return found[-1]


def instruction(direction, lang):
    """A direction -> (the instruction for the model or None, what was done with each control)."""
    zh = lang == "zh"
    applied, approximated, dropped = [], {}, []
    words = " ".join(str(direction.get("style_text") or "").split())
    mood = direction.get("mood") or {}
    name = mood.get("primary") if isinstance(mood, dict) else None
    text = None
    if words:
        text = f"请用这样的语气说一句话：{words}。" if zh else f"Please say a sentence in this manner: {words}."
        applied.append("style_text")
        if name and name != "neutral":
            dropped.append("mood")  # the words already say how
        if "strength" in direction:
            dropped.append("strength")
    elif name in MOOD_EN:
        level = float(mood.get("intensity", 0.6)) * float(direction.get("strength", 1.0))
        if zh:
            degree = "稍微" if level < 0.35 else "非常" if level > 0.75 else ""
            text = f"请{degree}{MOOD_ZH[name]}地说一句话。"
        else:
            degree = "slightly " if level < 0.35 else "very " if level > 0.75 else ""
            text = f"Please say a sentence in a {degree}{MOOD_EN[name]} tone."
        approximated["mood"] = "an instruction in words"
        if "strength" in direction:
            approximated["strength"] = "the words 'slightly' / 'very'"
        if mood.get("secondary"):
            dropped.append("mood.secondary")
    else:
        dropped += [k for k in ("mood", "strength") if k in direction]
    dropped += [k for k in ("exemplar", "events", "takes", "pitch") if direction.get(k)]
    return text, {"applied": applied, "approximated": approximated, "dropped": dropped}


def pieces(text, lang):
    """A long line cut after its sentences, so each piece is short enough for the model."""
    most = PIECE_CHARS.get(lang, 240)
    if len(text) <= most:
        return [text]
    out, cur = [], ""
    for s in re.findall(r".+?(?:[。！？!?…]+[”’」』）)\"']*|\.(?=\s|$)|$)\s*", text, flags=re.S):
        if cur and len(cur) + len(s) > most:
            out.append(cur.strip())
            cur = ""
        cur += s
    return [p for p in out + [cur.strip()] if p]


class CosyVoice3(Worker):
    def load(self, weights, cache, tmp, options, progress):
        os.environ["HF_HUB_OFFLINE"] = "1"  # nothing is fetched while the worker runs
        main, tok = weights_folder(weights.get("main"), "main"), weights_folder(weights.get("tokenizer"), "tokenizer")
        progress(0.05, "loading the model")
        import mlx.core as mx
        from mlx_audio.codec.models.s3tokenizer import S3TokenizerV3
        from mlx_audio.tts.models.cosyvoice3 import Model, ModelConfig

        model = Model(ModelConfig(model_path=str(main)))
        model._s3_tokenizer = S3TokenizerV3("speech_tokenizer_v3")
        model._s3_tokenizer.load_weights(list(mx.load(str(tok / "model.safetensors")).items()))
        progress(0.4, "loading the model")
        model._ensure_model_loaded()
        model._ensure_tokenizers_loaded()
        mx.eval(model._model.parameters(), model._s3_tokenizer.parameters())
        self.model = model
        return {"model": REPOS["main"], "runtime": "mlx-audio-plus 0.1.8", "sample_rate": SR}

    def run_item(self, op, item, options, progress):
        import mlx.core as mx
        import numpy as np

        text = str(item.get("text") or "").strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        refs = (item.get("voice") or {}).get("refs") or []
        if not refs or not refs[0].get("audio"):
            raise WorkerError("invalid", "CosyVoice3 needs a clip of the voice to speak in.")
        out = self.path(item["out"])
        if not os.path.isdir(os.path.dirname(out)):
            raise WorkerError("failed", "The folder for the line's audio does not exist.")
        lang = item.get("lang") or ("zh" if re.search(r"[一-鿿]", text) else "en")

        # the adapter: the studio's neutral direction -> what this model takes
        instruct, low = instruction(item.get("direction") or {}, lang)
        ref_words = " ".join(str(refs[0].get("text") or "").split())
        if instruct:
            mode, kw = "instruct", {"instruct_text": f"{SYSTEM} {instruct}"}
        elif ref_words:
            mode, kw = "zero-shot", {"ref_text": f"{SYSTEM}<|endofprompt|>{ref_words}"}
        else:
            mode, kw = "cross-lingual", {}

        progress(0.05, "hearing the voice")
        voice = self._clip(self.path(refs[0]["audio"]))
        seed = int(item.get("seed", 0))
        parts = pieces(text, lang)
        audio = []
        for k, piece in enumerate(parts):
            progress(0.1 + 0.8 * k / len(parts), "speaking" if len(parts) == 1 else f"speaking {k + 1}/{len(parts)}")  # a cancel lands here
            random.seed(seed + k)
            np.random.seed(seed + k)
            mx.random.seed(seed + k)
            got = list(self.model.generate(text=piece, ref_audio=voice, stt_model=None, stream=False, verbose=False, **kw))
            y = np.concatenate([np.asarray(r.audio, dtype=np.float32).reshape(-1) for r in got]) if got else np.zeros(0, np.float32)
            if len(y) < SR // 10 or not np.isfinite(y).all():
                raise WorkerError("failed", "The model made no sound for this line.")
            audio.append(np.clip(y, -1.0, 1.0))
            if k + 1 < len(parts):
                audio.append(np.zeros(int(SR * GAP_S), np.float32))
            mx.clear_cache()
        progress(0.95, "writing")
        facts = self.write_audio(item, np.concatenate(audio), SR)  # 16-bit, under a temporary name until complete
        low["native"] = {"mode": mode, "pieces": len(parts), **({"instruct": kw["instruct_text"]} if instruct else {})}
        return {"audio": facts, "lowering": low, "flags": []}

    @staticmethod
    def _clip(file):
        """The voice's clip as the model takes it: mono, 24 kHz, at most 30 s."""
        import numpy as np
        import soundfile as sf
        from scipy.signal import resample_poly

        try:
            x, rate = sf.read(file, dtype="float32", always_2d=True)
        except Exception:
            raise WorkerError("invalid", "The voice's clip could not be read.") from None
        x = x.mean(axis=1)
        if rate != SR:
            g = np.gcd(int(rate), SR)
            x = resample_poly(x, SR // g, int(rate) // g).astype("float32")
        return x[:int(REF_MAX_S * SR)]


if __name__ == "__main__":
    CosyVoice3().serve()
