"""Speech recognition: the texts of the voice bank's clips and of designed takes (untimed), and the timed sentences of
whole recordings (`transcribe` for audiobooks, `addvoice` for uploaded voices). Qwen3-ASR-1.7B with
Qwen3-ForcedAligner-0.6B (Alibaba Qwen, Apache-2.0), made by the "asr" step's plugin worker (services/steps.py; by
default plugins/qwen.qwen3-asr, whose qwen_asr.py loads and runs the models): it stays loaded between files and between
calls. No model is loaded in this process; when no plugin can make the step here, transcribe() raises
speech_models.Unready (the user's sentence).

Why Qwen3-ASR (docs/VERIFIED.md): on 150 random audiobook clips scored against the printed book its character error rate
was 8.1% against Paraformer-zh's 10.1% (difference -2.0, 95% range -2.7 to -1.3); on 100 English read sentences its word
error rate was 2.0% against Whisper large-v3-turbo's 2.6% (the model the studio used before), in half the time. It is NOT
the judge of generated speech: like every newer recogniser tried, it writes what a sentence should say more often than
Paraformer does, so it hides more speech-model misreadings (speech_models.Scorer keeps Paraformer).

Timed sentences: the worker cuts each recording into pieces of at most 2 minutes at quiet moments, transcribes each, has
the aligner time every character or word, and cuts the text into clauses after each punctuation mark Qwen wrote (its
segments). On 14 audiobook episodes Qwen's marks put clause breaks where the printed book has them better than
Paraformer's text with CT-Punc (break F1 93.7 against 82.1), the breaks sit on real pauses, and the aligner's character
times are within 0.3 s of Paraformer's for 95% of characters; a 21-minute episode takes about 46 s on an M3 Max.
Untimed text is asked with times = false, and only of a plugin whose [[op]] promises untimed answers in the model's own
words (untimed, own_text): the worker then skips the aligner and gives Qwen's own text.

Each file's line (from_result): {"path", "text", "lang"} (lang: an ISO code such as zh or en, from the model's own
language detection); timed, also "sentences": [{"start", "end", "text", "ts"}] (seconds) and "secs"; or {"path", "error"}.
"""
import difflib
import os
import re

SR = 16000
_W = r"[^\W_㐀-鿿豈-﫿]"  # a letter or digit that is not a CJK character
WORDCHAR = re.compile(r"\w")  # a character with a time of its own (FunASR's per-character timestamps counted these)
UNIT = re.compile(rf"[㐀-鿿豈-﫿]|{_W}+(?:'{_W}+)*")  # what the aligner times: a CJK character, or a word
CJKISH = re.compile("[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")  # a CJK character or a full-width mark (joined())


def char_times(text, words, start, end):
    """A segment's text and its words (the aligner's timed units) -> "ts": a [start, end] for every word character (each
    Chinese character, each letter of a word, as FunASR's per-character timestamps were), a character no unit timed
    taking its neighbour's (the segment's own times when none is timed)."""
    units = [(m.group(), m.start()) for m in UNIT.finditer(text)]
    sm = difflib.SequenceMatcher(None, [u.lower() for u, _ in units], [str(w["text"]).lower() for w in words], autojunk=False)
    char_time = {}
    for blk in sm.get_matching_blocks():
        for j in range(blk.size):
            u, pos = units[blk.a + j]
            w = words[blk.b + j]
            for k in range(pos, pos + len(u)):
                char_time[k] = (float(w["start"]), float(w["end"]))
    chars = [char_time.get(i) for i, ch in enumerate(text) if WORDCHAR.match(ch)]
    known = [t for t in chars if t]
    ts, last = [], known[0] if known else (start, end)
    for t in chars:
        last = t or last
        ts.append([round(last[0], 3), round(last[1], 3)])
    return ts


def from_result(path, r, secs, timed=True):
    """One transcribe/1 result of the plugin's worker -> the line for that file: timed {"path", "text", "lang",
    "sentences", "secs"}, untimed {"path", "text", "lang"}; or {"path", "error"} for a failed item. A sentence is a
    segment (one of the worker's clauses) with its start, end and text; "ts" is built from its words (char_times). "text"
    is the result's own text, Qwen's (the worker's [[op]] promises it: own_text). Without one
    (a worker that does not give it) a timed text is the segments' texts joined (joined()), which can differ in the
    spaces between clauses (a mark with no space after it in an English text, 3.5 or U.S.; an English word after a
    Chinese mark) and lose a piece no word of which was timed; no caller of timed results reads it
    (pipeline/transcribe.py and pipeline/addvoice.py use the sentences, "lang" and "secs"). An untimed answer without
    text is an error."""
    if not r.get("ok"):
        e = r.get("error") or {}
        return {"path": path, "error": f"{e.get('code') or 'failed'}: {e.get('message') or 'no answer'}"}
    lang = r.get("lang")
    own = r.get("text") if isinstance(r.get("text"), str) else None
    if not timed:
        return {"path": path, "text": own, "lang": lang} if own is not None else {"path": path, "error": "failed: the recogniser gave no text"}
    sents = [{"start": s["start"], "end": s["end"], "text": s["text"], "ts": char_times(s["text"], s.get("words") or [], s["start"], s["end"])}
             for s in r.get("segments") or []]
    text = own if own is not None else joined([s["text"] for s in sents], lang)
    return {"path": path, "text": text, "lang": lang, "sentences": sents, "secs": round(secs, 1)}


def joined(texts, lang):
    """Segment texts -> one text: "" between them for Chinese, Japanese and Cantonese, else a space, except where both
    sides are Chinese characters or full-width marks (a Chinese sentence inside an English recording)."""
    if lang in ("zh", "yue", "ja") or not texts:
        return "".join(texts)
    out = texts[0]
    for t in texts[1:]:
        out += ("" if out and t and CJKISH.match(out[-1]) and CJKISH.match(t[0]) else " ") + t
    return out


def needs(timed):
    """What a call asks of the "asr" step's [[op]] beyond the step's own needs: untimed text in the model's own words
    (the step needs neither for timed sentences, so steps.NEEDS does not ask them)."""
    return () if timed else ("untimed", "own_text")


def transcribe(paths, on_result=None, timed=False):
    """Transcribe audio files on the "asr" step's plugin worker, one file per run -> {absolute path: {"text", "lang"}
    (with timed=True also "sentences" and "secs") or {"error"}}. on_result(n_done, result) is called as each file is done.
    A file the worker failed on is an error line; the next run starts the worker again. Raises speech_models.Unready
    when no plugin makes the step here or its worker cannot start (the files done so far were given to on_result), and
    protocol.Cancelled when the run was cancelled."""
    import time

    from kakapo.runtime import protocol
    from kakapo.speech_models import Unready, plugin_for, run_step

    paths = [os.path.abspath(p) for p in paths]
    if not paths:
        return {}
    p = plugin_for("asr", needs(timed))

    def loads():  # (how many times the worker loaded its model, how long the last load took)
        try:
            from kakapo.runtime.pool import slot_of
            from kakapo.services import steps

            c = steps.pool().clients.get(slot_of(p))
            return (c.stats.get("loads", 0), float(c.stats.get("load_s") or 0.0)) if c is not None else (0, 0.0)
        except Exception:
            return 0, 0.0

    res = {}
    for path in paths:
        before = loads()[0]
        t0 = time.time()
        try:
            item = {"key": path, "audio": path, "words": True} if timed else {"key": path, "audio": path, "times": False}
            r = run_step("asr", [item], plugin_=p)[0]
        except (protocol.Cancelled, Unready):
            raise
        except (RuntimeError, protocol.WorkerError) as ex:  # the worker failed on this file: the next run starts it again
            r = {"ok": False, "error": {"code": "failed", "message": f"{type(ex).__name__}: {ex}"}}
        secs, (after, load_s) = time.time() - t0, loads()
        if after > before:  # "secs" is the file's own time (the model's load is not counted)
            secs = max(0.0, secs - load_s)
        res[path] = x = from_result(path, r, secs, timed)
        if on_result:
            on_result(len(res), x)
    return res


def sentences(paths, on_result=None):
    """Timed sentences of whole recordings -> one list [{"start", "end", "text"}] per path, in order. Raises
    RuntimeError naming the first file that failed (speech_models.Unready when no plugin makes the step here)."""
    res = transcribe(paths, on_result=on_result, timed=True)
    out = []
    for p in paths:
        r = res.get(os.path.abspath(p))
        if r is None or "error" in r:
            raise RuntimeError(f"speech recognition failed on {p}: {(r or {}).get('error', 'no answer')}")
        out.append(r["sentences"])
    return out


def load_audio(path):
    """Mono float32 at 16 kHz (soundfile and scipy, in both builds' environments)."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    y, sr = sf.read(path, dtype="float32", always_2d=True)
    y = y.mean(axis=1)
    if sr != SR:
        g = np.gcd(int(sr), SR)
        y = resample_poly(y, SR // g, int(sr) // g).astype(np.float32)
    return y
