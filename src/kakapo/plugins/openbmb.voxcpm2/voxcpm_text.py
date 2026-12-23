"""Text and length rules for VoxCPM2 (this plugin's lowering.py, worker.py and adapter.py import it from this folder;
Breeze TTS 2's plugin keeps a copy of runaway and trim_silence, breeze_text.py), kept free of the model so they can be
tested anywhere.

From the makers and their users:
- long input distorts ("文本太长了确实会有失真的问题"; from about 300 Chinese characters or 20 s): a long line is spoken
  a sentence at a time from the same clip and joined (pieces());
- the official package regenerates a line whose audio is far too long for its text (`retry_badcase`, audio patches
  over text tokens above 6); the MLX port has no such guard: runaway() is that rule, with the length of the text in
  characters in place of tokens.
"""
import re

PIECE_ZH, PIECE_EN = 120, 260  # longest piece in characters (Chinese text, other text); about 25 to 30 s of speech
PATCH_S = 0.16  # seconds of audio per step of the model (6.25 steps a second)
RATIO_LIMIT = 6.0  # the official package's threshold (audio steps per text token)


def chinese(text):
    return bool(re.search(r"[⺀-鿿豈-﫿]", text))


def pieces(text):
    """The line cut at sentence ends into pieces no longer than PIECE_ZH / PIECE_EN characters (a line that fits is
    one piece; a sentence longer than the limit is cut at its last comma before the limit, else at the limit)."""
    text = " ".join(str(text).split())
    limit = PIECE_ZH if chinese(text) else PIECE_EN
    if len(text) <= limit:
        return [text] if text else []
    sents = [s for s in re.findall(r".+?(?:[。！？!?…；;]+[”」』\"')）]*\s*|\.(?:\s+|$)|$)", text) if s.strip()]
    out, cur = [], ""
    for s in sents:
        while len(s) > limit:  # one sentence over the limit: cut at a comma, else hard
            cut = max(s.rfind(c, 0, limit) for c in "，,、：:")
            cut = cut + 1 if cut > limit // 3 else limit
            out.extend([x for x in (cur, s[:cut]) if x.strip()])
            cur, s = "", s[cut:]
        if len(cur) + len(s) > limit:
            out.append(cur)
            cur = ""
        cur += s
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out if p.strip()]


def runaway(seconds, text):
    """True when the audio is far too long for its text: more than RATIO_LIMIT steps of audio per text unit (a Chinese
    character, or about four letters of other text, which is what a token of the model's tokenizer roughly covers)."""
    units = len(re.sub(r"\s", "", text)) if chinese(text) else max(1, len(text) / 4)
    return seconds / PATCH_S > RATIO_LIMIT * max(units, 1) + 10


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
