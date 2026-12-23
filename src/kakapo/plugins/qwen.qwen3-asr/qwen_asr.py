"""Qwen3-ASR and its forced aligner: Recogniser, pieces, clauses and lang_code (and the constants they use), formerly
the studio's own recogniser process (kakapo/asr.py), now only here: this plugin's worker imports nothing of the
studio's. The worker reads a recording with the shim's read_audio (as asr.load_audio). The models are the backend's
defaults (MODELS).
"""
import difflib
import re
import threading

MODELS = {"mlx": ("mlx-community/Qwen3-ASR-1.7B-bf16", "mlx-community/Qwen3-ForcedAligner-0.6B-bf16"),
          "cuda": ("Qwen/Qwen3-ASR-1.7B-hf", "Qwen/Qwen3-ForcedAligner-0.6B-hf")}
LANG_CODES = {"chinese": "zh", "english": "en", "cantonese": "yue", "japanese": "ja", "korean": "ko", "french": "fr",
              "german": "de", "spanish": "es", "russian": "ru", "italian": "it", "portuguese": "pt", "arabic": "ar"}
ALIGN_LANGS = {"Chinese", "Cantonese", "English", "German", "Spanish", "French", "Italian", "Portuguese", "Russian", "Korean", "Japanese"}
PIECE_S = 120.0  # longest piece transcribed and aligned at once (the aligner is made for up to about 5 minutes)
SR = 16000
MARKS = set("，。？！、；：…,.?!;:")  # a clause ends after one of these
CLOSERS = set("”’」』）)】》\"'")  # stay with the clause they close
_W = r"[^\W_㐀-鿿豈-﫿]"  # a letter or digit that is not a CJK character
WORDCHAR = re.compile(r"\w")  # a character with a time of its own (FunASR's per-character timestamps counted these)
UNIT = re.compile(rf"[㐀-鿿豈-﫿]|{_W}+(?:'{_W}+)*")  # what the aligner times: a CJK character, or a word


def lang_code(name):
    """The model's language name -> an ISO code where one is known ("Chinese" -> "zh"); None stays None."""
    if not name:
        return None
    if isinstance(name, (list, tuple)):
        name = name[0] if name else None
        if not name:
            return None
    n = str(name).strip()
    if n.lower() in ("", "none", "null"):  # no speech: the model names no language
        return None
    return LANG_CODES.get(n.lower(), n.lower() if len(n) <= 3 else n)


def pieces(n, energy_at, most=PIECE_S, sr=SR):
    """Cut n samples into pieces of at most `most` seconds: each cut at the quietest 50 ms within 3 s of an even cut.
    energy_at(lo, hi) -> the 50 ms energies of samples lo..hi (one value per sample). Returns [(start, end)] samples."""
    k = max(1, int(-(-n // int(most * sr))))
    cuts = []
    for j in range(1, k):
        c = n * j // k
        lo, hi = max(0, c - 3 * sr), min(n, c + 3 * sr)
        e = energy_at(lo, hi)
        cuts.append(lo + int(min(range(len(e)), key=e.__getitem__)) if len(e) else c)
    return list(zip([0] + cuts, cuts + [n]))


def recording_spans(y):
    """Evaluate the 50 ms energy only where a split can fall. No recording-length envelope."""
    import numpy as np

    if not len(y):
        return []
    hop = int(0.05 * SR)
    weights = np.ones(hop) / hop

    def energy(lo, hi):
        # Match convolve(..., mode="same") even for the even-length kernel.
        a = lo - hop // 2
        b = hi + (hop - 1) // 2
        window = y[max(0, a):b]
        if a < 0 or b > len(y):
            window = np.pad(window, (max(0, -a), max(0, b - len(y))))
        return np.convolve(window ** 2, weights, mode="valid")

    return pieces(len(y), energy)


def clauses(text, items, offset=0.0):
    """Qwen's text and the aligner's timed units [(unit, start, end)] -> [{"start", "end", "text", "ts"}], one per clause.
    A clause ends after a punctuation mark (closing quotes stay with it); its times are those of its first and last
    timed unit. Units are matched to the text in order (by content, so a unit the aligner dropped or changed costs only
    its own time). A clause with no timed unit joins the one before it (or, at the start, the one after).
    "ts": a (start, end) for every word character of the clause (\\w: each Chinese character, each letter of a word,
    as FunASR's per-character timestamps were), a character the aligner did not time taking its neighbour's."""
    units = [(m.group(), m.start()) for m in UNIT.finditer(text)]
    sm = difflib.SequenceMatcher(None, [u.lower() for u, _ in units], [str(x[0]).lower() for x in items], autojunk=False)
    times, char_time = {}, {}
    for blk in sm.get_matching_blocks():
        for j in range(blk.size):
            u, pos = units[blk.a + j]
            _, s, e = items[blk.b + j]
            times[pos] = (float(s) + offset, float(e) + offset)
            for k in range(pos, pos + len(u)):
                char_time[k] = times[pos]
    out, cur, i = [], {"text": "", "t": [], "chars": []}, 0
    while i < len(text):
        ch = text[i]
        if i in times:
            cur["t"].append(times[i])
        if WORDCHAR.match(ch):
            cur["chars"].append(char_time.get(i))
        cur["text"] += ch
        i += 1
        if ch in MARKS:
            while i < len(text) and (text[i] in MARKS or text[i] in CLOSERS):  # "！”" or "？！" end together
                cur["text"] += text[i]
                i += 1
            out.append(cur)
            cur = {"text": "", "t": [], "chars": []}
    if cur["text"].strip():
        out.append(cur)
    merged = []
    for c in out:
        if not c["t"] and merged:
            merged[-1]["text"] += c["text"]
            merged[-1]["chars"] += c["chars"]
        elif merged and not merged[-1]["t"]:
            m = merged.pop()
            c["text"], c["chars"] = m["text"] + c["text"], m["chars"] + c["chars"]
            merged.append(c)
        else:
            merged.append(c)
    res = []
    for c in merged:
        if not c["t"] or not c["text"].strip():
            continue
        known = [t for t in c["chars"] if t]
        ts, last = [], known[0] if known else c["t"][0]
        for t in c["chars"]:
            last = t or last
            ts.append([round(last[0], 3), round(last[1], 3)])
        res.append({"start": round(c["t"][0][0], 3), "end": round(c["t"][-1][1], 3), "text": c["text"].strip(), "ts": ts})
    return res


class Recogniser:
    """Load Qwen3-ASR once. With timed=True the first align() also loads a reusable forced aligner.
    transcribe(audio) -> (text, the model's language name); align(audio, text, language) -> [(unit, start, end)]."""

    def __init__(self, timed=False, backend="mlx"):
        self.backend = backend
        asr_id, align_id = MODELS[backend]
        self._align_id = align_id if timed else None
        self._align_lock = threading.Lock()
        self.aligner = None
        if self.backend == "mlx":
            from mlx_audio.stt import load

            self.model = load(asr_id)
        else:
            import torch
            from transformers import AutoModelForMultimodalLM, AutoProcessor

            self.device = "cuda" if torch.cuda.is_available() else "cpu"
            self.dtype = torch.bfloat16 if self.device == "cuda" else torch.float32
            self.processor = AutoProcessor.from_pretrained(asr_id)
            self.model = AutoModelForMultimodalLM.from_pretrained(asr_id, dtype=self.dtype).to(self.device).eval()

    def _ensure_aligner(self):
        """A failed load leaves transcription usable and the next timed call free to retry."""
        with self._align_lock:
            if self.aligner is not None:
                return
            if self._align_id is None:
                raise RuntimeError("Alignment requires a recogniser with timed=True.")
            if self.backend == "mlx":
                from mlx_audio.stt import load

                self.aligner = load(self._align_id)
            else:
                from transformers import AutoModelForTokenClassification, AutoProcessor

                processor = AutoProcessor.from_pretrained(self._align_id)
                aligner = AutoModelForTokenClassification.from_pretrained(self._align_id, dtype=self.dtype).to(self.device).eval()
                self.align_processor, self.aligner = processor, aligner

    def transcribe(self, y):
        if self.backend == "mlx":
            r = self.model.generate(y)
            r = r[0] if isinstance(r, list) else r
            name = r.language[0] if isinstance(getattr(r, "language", None), (list, tuple)) and r.language else getattr(r, "language", None)
            return (r.text or "").strip(), name
        import torch

        inputs = self.processor.apply_transcription_request(audio=y).to(self.model.device, self.model.dtype)
        with torch.inference_mode():
            out = self.model.generate(**inputs, max_new_tokens=2048)
        parsed = self.processor.decode(out[:, inputs["input_ids"].shape[1]:], return_format="parsed")[0]
        return (parsed.get("transcription") or "").strip(), parsed.get("language")

    def align(self, y, text, language):
        self._ensure_aligner()
        language = language if language in ALIGN_LANGS else "Chinese"
        if self.backend == "mlx":
            return [(it.text, it.start_time, it.end_time) for it in self.aligner.generate(y, text=text, language=language).items]
        import torch

        inputs, words = self.align_processor.prepare_forced_aligner_inputs(audio=y, transcript=text, language=language)
        inputs = inputs.to(self.aligner.device, self.aligner.dtype)
        with torch.inference_mode():
            logits = self.aligner(**inputs).logits
        stamps = self.align_processor.decode_forced_alignment(logits=logits, input_ids=inputs["input_ids"], word_lists=words,
                                                               timestamp_token_id=self.aligner.config.timestamp_token_id)[0]
        return [(t["text"], t["start_time"], t["end_time"]) for t in stamps]
