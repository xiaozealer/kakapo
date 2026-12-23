"""The worker of the transcribe.cpp runtime (docs/design/RUNTIMES.md): the transcription models transcribe.cpp publishes
as GGUF files, loaded in this process through its Python bindings (transcribe_cpp, a ctypes binding of its native
library, which comes as a wheel), on a Mac's GPU (Metal), else on Vulkan or the CPU, whichever is best here.

Started for one model, with `--model <the model's folder>`: its model.json says which model it is (`family`, a table
of families.toml beside this file) and where in its download the GGUF is (`path`).

- transcribe/1: the recording at 16 kHz, one channel (the library does not resample); the language as a hint when
  the model takes one (in the spelling it advertises: "en-US" for "en" where it names locales), else it finds the
  language itself. A recording longer than the model takes at once (its max_audio_ms, else the families file's
  `most_s`) is sent in pieces cut at the quietest tenth of a second before the limit, their times moved to where each
  piece starts. Times as the model gives them, finest first: its words (or its tokens made into words), made into
  sentences where it gives no segments of its own; its segments; else each piece as one segment, with the flag
  `no_word_times`. Times are never made up.

A cancel asks the library to stop (Session.cancel: it stops at its next chunk or decoding step).
"""
import json
import re
import sys
import threading
from pathlib import Path

from _vs_worker import Worker, WorkerError, read_toml


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("transcribe.cpp runs a model of its own: start it with --model <the model's folder>.")


FACTS = json.loads((model_folder(sys.argv) / "model.json").read_text(encoding="utf-8"))
FAMILY = FACTS["family"]
ROW = read_toml(Path(__file__).parent / "families.toml").get("transcribe", {}).get(FAMILY)
HEARS_AT = 16000  # what every transcribe.cpp model hears, and all the library takes
SPARE = 0.9  # a piece of a long recording is at most this part of the longest the model takes
QUIET_S = 5.0  # a piece ends in the quietest tenth of a second of the last this many seconds before its limit
SENTENCE_END = re.compile(r"[.?!。？！…]$")
CJK = re.compile(r"[぀-ヿ㐀-鿿가-힣]")


class TranscribeCpp(Worker):
    model = session = None

    def load(self, weights, cache, tmp, options, progress):
        if ROW is None:
            raise WorkerError("failed", f"transcribe.cpp has no model {FAMILY!r} here.")
        gguf = Path(self.weights_dir("main")) / (FACTS.get("path") or ROW["path"])
        if not gguf.is_file():
            raise WorkerError("failed", f"The model's file ({gguf.name}) is not in its download: set it up again under Models.")
        progress(0.05, "loading")
        try:
            import transcribe_cpp
        except ImportError:
            raise WorkerError("failed", "transcribe.cpp's library is not in this model's environment: set it up again under Models.") from None
        self.tc = transcribe_cpp
        try:
            self.model = transcribe_cpp.Model(str(gguf))
            self.session = self.model.session()
            caps = self.model.capabilities
        except transcribe_cpp.TranscribeError as e:
            raise WorkerError("failed", f"transcribe.cpp could not load the model: {e}") from None
        self.langs = list(caps.languages or ROW.get("langs") or [])
        self.most_s = (caps.max_audio_ms or 0) / 1000 or float(ROW.get("most_s") or 0)
        return {"family": FAMILY, "arch": self.model.arch, "backend": self.model.backend}

    def run_item(self, op, item, options, progress):
        return self.transcribe(item, progress)

    def hint(self, lang):
        """The model's spelling of the language spoken, when it takes a hint and knows that language, else None (it
        finds the language itself)."""
        if not lang or "language" not in (ROW.get("options") or []):
            return None
        codes = ROW.get("lang_codes") or {}
        if lang in codes:
            return codes[lang]
        if lang in self.langs or not self.langs:
            return lang
        return next((x for x in self.langs if x.split("-")[0].lower() == lang.lower()), None)

    def run(self, pcm, lang, times, progress, done):
        """One run of the library in a thread, the item's progress (and a cancel) checked while it works. A transcript
        the model stopped (it ran out of room, or began repeating itself) is kept as far as it went, flagged."""
        got = {}

        def go():
            try:
                got["r"] = self.session.run(pcm, language=lang, timestamps="auto" if times else "none")
            except BaseException as e:  # noqa: BLE001 - raised again below, in the worker's thread
                got["e"] = e

        t = threading.Thread(target=go, daemon=True)
        t.start()
        try:
            while t.is_alive():
                progress(done, "listening")  # raises Cancelled when the run was cancelled
                t.join(0.25)
        except BaseException:
            self.session.cancel()  # it stops at its next step
            t.join(30)
            raise
        e = got.get("e")
        if e is None:
            return got["r"], []
        part = getattr(e, "partial_result", None)
        if isinstance(e, self.tc.OutputTruncated) and part is not None:
            return part, ["cut_short"]
        if isinstance(e, self.tc.TranscribeError):
            raise WorkerError("failed", f"transcribe.cpp could not transcribe this recording: {e}")
        raise e

    def transcribe(self, item, progress):
        y, _ = self.read_audio(item, sr=HEARS_AT)
        times = item.get("times", True) is not False
        want_words = times and item.get("words", True) is not False
        lang = self.hint(item.get("lang"))
        pieces = cuts(y, self.most_s)
        progress(0.1, "listening")
        texts, segs, flags, heard = [], [], [], None
        for i, (a, b) in enumerate(pieces):
            r, more = self.run(y[a:b], lang, times, progress, 0.1 + 0.9 * i / len(pieces))
            flags += [f for f in more if f not in flags]
            off, end = a / HEARS_AT, b / HEARS_AT
            text = (r.text or "").strip()
            if text:
                texts.append(text)
            heard = heard or code(r.language)
            if times:
                segs += timed(r, off, end)
        text = joined(texts)
        if not times:
            flags.append("untimed")
            segs = []
        else:
            if want_words and not any(s["words"] for s in segs):
                flags.append("no_word_times")
            if not want_words:
                flags.append("words_not_requested")
                segs = [{**s, "words": []} for s in segs]
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        segs = [{"id": f"s{i + 1}", "speaker": None, **s} for i, s in enumerate(segs)]
        return {"lang": heard or item.get("lang"), "segments": segs, "text": text, "flags": flags}


def code(lang):
    """A language the model said, as the studio writes it ("en" for "en-US"), else None."""
    lang = (lang or "").strip()
    base = lang.split("-")[0].lower()
    return base if re.fullmatch(r"[a-z]{2,3}", base) else None


def ms(v, off) -> float:
    return round(off + max(0, int(v)) / 1000, 3)


def words_of(r, off) -> list:
    """The result's timed words, from `off` seconds: its words, else its tokens made into words (a token that starts
    with a space starts one, as do the tokens of each word_index)."""
    out = [{"start": ms(w.t0_ms, off), "end": ms(w.t1_ms, off), "text": w.text.strip()} for w in r.words or () if (w.text or "").strip()]
    if out or not r.tokens:
        return out
    groups, key = [], object()
    for t in r.tokens:
        txt = t.text or ""
        k = t.word_index if getattr(t, "word_index", -1) is not None and t.word_index >= 0 else None
        new = (k != key) if k is not None else (txt.startswith((" ", "▁")) or not groups)
        if new:
            groups.append([])
        groups[-1].append(t)
        key = k
    for g in groups:
        txt = "".join(t.text or "" for t in g).replace("▁", " ").strip()
        if txt:
            out.append({"start": ms(g[0].t0_ms, off), "end": ms(g[-1].t1_ms, off), "text": txt})
    return out


def timed(r, off, end) -> list:
    """The pieces of one run's result with their times, from `off` seconds (where its piece starts): its segments with
    their words; its words made into sentences; else the piece as one segment ([] when it heard nothing)."""
    kind = getattr(r, "timestamp_kind", "none")
    words = words_of(r, off) if kind in ("word", "token") else []
    segs = []
    if kind in ("segment", "word", "token"):
        for s in r.segments or ():
            text = (s.text or "").strip()
            if not text or s.t1_ms < s.t0_ms:
                continue
            a, b = ms(s.t0_ms, off), ms(s.t1_ms, off)
            mine = [w for w in words if a <= w["start"] < b + 1e-6]
            segs.append({"start": a, "end": max(b, a), "text": text, "words": mine})
    if not segs and words:
        segs = sentences(words)
    if not segs and (r.text or "").strip():
        segs = [{"start": round(off, 3), "end": round(end, 3), "text": r.text.strip(), "words": []}]
    return segs


def joined(texts) -> str:
    """The pieces' text as one: with a space between them, none in Chinese, Japanese or Korean."""
    out = ""
    for t in texts:
        out += ("" if not out or (CJK.search(out[-1]) and CJK.search(t[:1])) else " ") + t
    return out


def sentences(words) -> list:
    """Timed words made into segments, one per sentence (a word that ends in . ? ! 。 ？ ！ … ends one)."""
    out, cur = [], []
    for w in words:
        cur.append(w)
        if SENTENCE_END.search(w["text"]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"start": s[0]["start"], "end": max(s[-1]["end"], s[0]["start"]),
             "text": ("" if CJK.search("".join(x["text"] for x in s)) else " ").join(x["text"] for x in s), "words": s} for s in out]


def cuts(y, most_s, rate=HEARS_AT) -> list:
    """[(start, end)] samples of the pieces a recording is sent in: the whole of it when the model takes it at once,
    else pieces of at most SPARE of its limit, each ending in the quietest tenth of a second of the last QUIET_S
    seconds before that."""
    import numpy as np

    n = len(y)
    if not most_s or n <= most_s * rate:
        return [(0, n)]
    cap = int(most_s * SPARE * rate)
    hop = rate // 10
    look = max(hop, int(min(QUIET_S, most_s * SPARE / 2) * rate) // hop * hop)
    out, a = [], 0
    while n - a > cap:
        lo = a + cap - look
        frames = np.asarray(y[lo:lo + look], dtype=np.float32).reshape(-1, hop)
        cut = lo + int(np.argmin((frames ** 2).mean(axis=1))) * hop + hop // 2
        out.append((a, cut))
        a = cut
    out.append((a, n))
    return out


if __name__ == "__main__":
    TranscribeCpp().serve()
