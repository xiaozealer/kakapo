"""Offline MLX inference for the checked Kakapo MOSS-Audio 4B export.

Reference architecture and processor: OpenMOSS-Team/MOSS-Audio, revision
66326e6e0db34f036c86a76ba005efa4830c69dd. MLX layout, single-clip inference.
No independent text model or task-specific adapter. Audio is lazy and is
released with the text model in llm_builtin's existing serial worker.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

REVISION = "3d06de33e750be89cf13630274d90fcee81d128f"
START = "<|im_start|>system\nYou are a helpful assistant.<|im_end|>\n<|im_start|>user\n"
END = "<|im_end|>\n<|im_start|>assistant\n"
QUESTION = (
    "Listen to the delivery of this line. Judge the sound of the voice, ignoring the meaning. "
    "Which emotion is audible? A = joyful, B = sad, C = angry, D = neutral. "
    "Reply with exactly one letter. Script: "
)
MATCH = (
    "Compare the spoken words with the script. Ignore punctuation, emotion and volume. "
    "A = the words match, B = at least one word differs. Reply with exactly one letter. Script: "
)
BED = (
    "Listen for other people talking in the background, apart from the main speaker. Ignore room noise. In "
    "which part is there background conversation? A = neither half, B = first half only, C = second half "
    "only, D = both halves. Reply with exactly one letter."
)
DIRECT = (
    "Does the actual vocal emotion match the requested performance? Judge the sound, even when the words "
    "suggest a different emotion. Consider the emotional tone only, not the choice of words, volume or "
    "pace. A = matches, B = conflicts, C = unclear or no specific emotion. Reply with one letter.\n"
)
BOS, AUDIO, EOS = 151669, 151654, 151670
MAX_SEC = 30


def metadata(folder):
    if not folder:
        return None
    try:
        tag = json.loads((Path(folder) / "config.json").read_text()).get("kakapo_moss")
        if not isinstance(tag, dict) or (tag.get("repo") != "OpenMOSS-Team/MOSS-Audio-4B-Instruct"
                or tag["revision"] != REVISION or tag["version"] != 1 or tag["merged_projections"] not in (0, 108)):
            raise ValueError("Unrecognized MOSS version")
        if not all(isinstance(tag.get(key), str) and len(tag[key]) == 64 for key in ("encoder_sha", "language_sha")):
            return None
        files = [Path(folder) / name for name in ("model.safetensors", "audio/model.safetensors")]
        if (Path(folder) / "audio").is_symlink() or any(p.is_symlink() or not p.is_file() for p in files):
            return None
        return tag
    except (OSError, KeyError, AttributeError, TypeError, ValueError):
        return None


def verify(folder, tag, *, audio=False):
    from kakapo.director_profile import _digest

    path = Path(folder) / ("audio/model.safetensors" if audio else "model.safetensors")
    if path.is_symlink() or not path.is_file():
        raise ValueError("The local Director 4B model is incomplete")
    st = path.stat()
    checksum = _digest(path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    if checksum != tag["encoder_sha" if audio else "language_sha"]:
        raise ValueError("Director 4B checkpoint does not match its export")


def clean(text):
    # Quoted script is content, including when it spells a control token.
    return str(text).replace("<|", "<\u200b|").replace("|>", "|\u200b>")


def waveform(audio, sr):
    """Mono float PCM. Reject missing, corrupt, silent or unreasonably long material."""
    x = np.asarray(audio)
    if x.ndim == 2 and 1 <= x.shape[1] <= 8:
        x = x.astype(np.float32).mean(axis=1)
    if x.ndim != 1 or not 8000 <= sr <= 192000 or not 0.32 * sr <= len(x) <= MAX_SEC * sr:
        raise ValueError("Select one spoken line lasting 0.32 to 30 seconds")
    x = x.astype(np.float32)
    if not np.isfinite(x).all() or np.max(np.abs(x)) > 2.0 or np.std(x) < 0.0003:
        raise ValueError("Missing or unusable speech waveform")
    if sr == 16000:
        return x
    try:
        from scipy.signal import resample_poly
    except ImportError:
        from kakapo.project.mixdown import resample

        return resample(x[:, None], sr, 16000)[:, 0]
    g = math.gcd(sr, 16000)
    return resample_poly(x, 16000 // g, sr // g).astype(np.float32)


def audio_ids(n):
    ids = [BOS]
    for i in range(n):
        ids.append(AUDIO)
        if (i + 1) % 25 == 0:
            ids.extend(15 + int(s) for s in str(2 * ((i + 1) // 25)))
    ids.append(EOS)
    return ids


class Tower:
    def __init__(self, path):
        import mlx.core as mx
        from transformers.models.whisper.feature_extraction_whisper import WhisperFeatureExtractor

        self.extract = WhisperFeatureExtractor(feature_size=128, sampling_rate=16000, hop_length=160, n_fft=400)
        self.weights = mx.load(str(path / "audio/model.safetensors"))
        mx.eval(self.weights)

    def encode(self, samples):
        """Three strided convolutions, 32 Whisper blocks, four gated projections."""
        import mlx.core as mx
        import mlx.nn as nn

        w = self.weights
        used = set()
        mel = self.extract._np_extract_fbank_features(samples[None, :], device="cpu")[0]
        mel = mx.array(mel).astype(mx.bfloat16)
        frames = mel.shape[1]
        n = (frames + 399) // 400
        width = min(frames, 400)
        chunks = mx.pad(mel, [(0, 0), (0, n * width - frames)]).reshape(128, n, width).transpose(1, 0, 2)
        x = chunks[..., None]

        def weight(key):
            used.add(key)
            return w[key]

        def proj(scope, x):
            y = x @ weight(scope + ".weight").T
            return y + weight(scope + ".bias") if scope + ".bias" in w else y

        def norm(scope, x):
            return mx.fast.layer_norm(x, weight(scope + ".weight"), weight(scope + ".bias"), 1e-5)

        def gated(scope, x):
            return proj(scope + ".down_proj", nn.silu(proj(scope + ".gate_proj", x)) * proj(scope + ".up_proj", x))

        for i in (1, 2, 3):
            k = f"audio_encoder.conv{i}"
            x = nn.gelu(mx.conv2d(x, weight(k + ".weight"), stride=2, padding=1) + weight(k + ".bias"))
        steps = x.shape[2]
        valid = (frames + 7) // 8
        x = proj("audio_encoder.stem_proj", x.transpose(0, 2, 3, 1).reshape(n, steps, -1))
        times = mx.exp((-math.log(10000) / 639) * mx.arange(640, dtype=mx.float32)).astype(x.dtype)
        phase = mx.arange(steps).astype(x.dtype)[:, None] * times[None, :]
        x = x + mx.concatenate([mx.sin(phase), mx.cos(phase)], axis=-1)[None]
        mask = mx.arange(n * steps).reshape(n, 1, 1, steps) < valid
        collect = []
        for i in range(32):
            root = f"audio_encoder.layers.{i}."
            h = norm(root + "self_attn_layer_norm", x)
            q, k, v = [
                proj(root + "self_attn." + part + "_proj", h).reshape(n, steps, 20, 64).transpose(0, 2, 1, 3)
                for part in "qkv"
            ]
            logits = (q * 0.125) @ k.transpose(0, 1, 3, 2)
            a = mx.softmax(mx.where(mask, logits, mx.array(-1e30, dtype=logits.dtype)), axis=-1, precise=True)
            y = (a @ v).transpose(0, 2, 1, 3).reshape(n, steps, 1280)
            x = x + proj(root + "self_attn.out_proj", y)
            y = norm(root + "final_layer_norm", x)
            x = x + proj(root + "fc2", nn.gelu(proj(root + "fc1", y)))
            if i in (8, 16, 24):
                collect.append(x.reshape(-1, 1280)[:valid])
        x = norm("audio_encoder.layer_norm", x).reshape(-1, 1280)[:valid]
        result = [gated("audio_adapter", x)]
        result.extend(gated(f"deepstack_audio_merger_list.{i}", v) for i, v in enumerate(collect))
        if used != set(w) or len(result) != 4:
            raise ValueError("Incomplete audio tower mapping")
        mx.eval(result)
        return result


def logits(model, tokenizer, text, encoded, letters):
    """Single answer token, with no style instruction in the audible delivery pass."""
    import mlx.core as mx
    try:
        from mlx_lm.layers.attention import create_attention_mask
    except ImportError:  # MLX-LM 0.32.2
        from mlx_lm.models.base import create_attention_mask

    def encode(s):
        return tokenizer.encode(s, add_special_tokens=False)

    prefix = encode(START)
    block = audio_ids(encoded[0].shape[0])
    loc = mx.array([j + len(prefix) for j, v in enumerate(block) if v == AUDIO])
    ids = prefix + block + encode("\n" + clean(text) + END)
    if len(ids) > 1536:
        raise ValueError("Use a shorter script or brief")
    h = model.model.embed_tokens(mx.array([ids]))
    h[0, loc, :] = encoded[0].astype(h.dtype)
    mask = create_attention_mask(h)
    for i, layer in enumerate(model.model.layers):
        h = layer(h, mask, None)
        if i < 3:
            h[0, loc, :] = h[0, loc, :] + encoded[i + 1].astype(h.dtype)
    final = model.model.norm(h[:, -1:, :])
    options = [encode(s) for s in letters]
    if not all(len(t) == 1 for t in options):
        raise ValueError("Unexpected tokenizer")
    scores = model.lm_head(final)[0, 0, mx.array([t[0] for t in options])].astype(mx.float32)
    result = scores.tolist()
    if not all(math.isfinite(v) for v in result):
        raise ValueError("Invalid model output")
    return result
