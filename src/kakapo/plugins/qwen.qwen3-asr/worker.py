"""transcribe/1 with Qwen3-ASR and its forced aligner (qwen_asr.py: the code that ran them in the studio's own
recogniser process before this worker became the only path; nothing of the studio's is imported).

Recogniser loads the aligner only on the first timed piece with speech. Each recording is read as 16 kHz mono (the
shim's read_audio: soundfile, the channels' mean, scipy's resample_poly, as asr.load_audio), cut into pieces of at most
two minutes at quiet moments (pieces), and each piece is transcribed, aligned and cut into clauses after Qwen's
punctuation (clauses), as the studio's own recogniser did. Progress and cancellation also cover the alignment step.

A segment is a clause with the aligner's times. Its words are the aligner's timed units that fall in it: real times,
never spread or guessed; a unit belongs to the segment its middle falls in (or the nearest one).

times = false: the pieces are transcribed and not aligned; segments is [] and the flags say "untimed". text (every
answer) is Qwen's own text, the pieces' texts joined
(nothing between them for Chinese, Japanese and Cantonese, else a space).
"""
import os

from _vs_worker import Worker, report_units

CJK = ("zh", "yue", "ja")


def assign(units, segments):
    """Timed units [(text, start, end)] -> one list of words per segment, each unit in the segment its middle falls in,
    or else the nearest one."""
    out = [[] for _ in segments]
    if not segments:
        return out
    for text, s, e in units:
        if not str(text).strip():
            continue
        mid = (s + e) / 2
        k = min(range(len(segments)), key=lambda i: 0.0 if segments[i]["start"] <= mid <= segments[i]["end"]
                else min(abs(mid - segments[i]["start"]), abs(mid - segments[i]["end"])))
        out[k].append({"start": round(float(s), 3), "end": round(float(e), 3), "text": str(text)})
    return out


class Qwen3ASR(Worker):
    def load(self, weights, cache, tmp, options, progress):
        import qwen_asr

        if weights.get("asr"):  # store = "cache": the repos are in the Hugging Face cache the weights folder is in
            os.environ.setdefault("HF_HUB_CACHE", os.path.dirname(os.path.normpath(weights["asr"])))
        progress(0.1, "loading the recogniser")
        self.rec = qwen_asr.Recogniser(timed=True, backend=self.variant)
        asr_id, align_id = qwen_asr.MODELS[self.variant]
        return {"asr": asr_id, "aligner": align_id, "piece_s": qwen_asr.PIECE_S}

    def run_item(self, op, item, options, progress):
        import qwen_asr as qa

        timed = item.get("times", True) is not False
        want_words = timed and item.get("words", True) is not False
        flags = []
        if item.get("lang"):
            flags.append("lang_hint_ignored")  # the recogniser takes no language; it detects one
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        if timed and not want_words:
            flags.append("words_not_requested")
        y, _ = self.read_audio(item, sr=qa.SR, cut=False)  # as the studio reads it (asr.load_audio)
        spans = qa.recording_spans(y)
        segments, texts, lang, fallback = [], [], None, False
        for k, (a, b) in enumerate(spans):
            report_units(progress, k, len(spans), "chunks", f"listening {k + 1}/{len(spans)}", legacy=k / len(spans))  # raises Cancelled if the studio cancelled
            text, name = self.rec.transcribe(y[a:b])
            if not text:
                continue
            lang = lang or qa.lang_code(name)
            texts.append(text)
            if not timed:
                continue
            progress((k + 0.5) / len(spans), f"aligning {k + 1}/{len(spans)}")
            fallback = fallback or name not in qa.ALIGN_LANGS
            offset = a / qa.SR
            timed_units = self.rec.align(y[a:b], text, name)  # [(unit, start, end)] within the piece
            clauses = qa.clauses(text, timed_units, offset=offset)
            units = [(u, float(s) + offset, float(e) + offset) for u, s, e in timed_units]
            words = assign(units, clauses) if want_words else [[] for _ in clauses]
            for c, w in zip(clauses, words):
                segments.append({"id": f"s{len(segments) + 1}", "start": c["start"], "end": c["end"], "text": c["text"],
                                 "speaker": None, "words": w})
        progress(1.0, "listened")
        text = ("" if lang in CJK else " ").join(texts)  # as the studio's own recogniser joined the pieces
        if not timed:
            flags.append("untimed")
            if not texts:
                flags.append("no_speech")
            return {"lang": lang, "segments": [], "text": text, "flags": flags}
        if fallback and segments:
            flags.append("aligner_language_fallback")  # aligned as Chinese (Recogniser.align), for a language the aligner lacks
        if want_words and lang in CJK and any(seg["words"] for seg in segments):
            flags.append("words_are_characters")
        if not segments:
            flags.append("no_speech")
        return {"lang": lang, "segments": segments, "text": text, "flags": flags}


if __name__ == "__main__":
    Qwen3ASR().serve()
