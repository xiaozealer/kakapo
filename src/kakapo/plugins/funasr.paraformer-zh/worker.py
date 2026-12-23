"""transcribe/1 with FunASR Paraformer-zh and embed_speaker/1 with CAM++ (funasr_models.py loads them as the studio's
direct path did before this worker became the only one). Nothing of the studio's is imported.

The worker loads FunASR at `load`; each network loads the first time an item of its operation comes (the studio asks
some processes only for voiceprints, others only for text), with a progress note.

transcribe/1, timed: the recording is read as 16 kHz mono and cut at quiet moments into pieces of at most `piece_s`
seconds; each piece goes to the model as a file. Paraformer gives text without punctuation and, per token (a Chinese
character, an English word), its own times in milliseconds ("timestamp"). Those are the words. Where the model gives no
token times, or not one per token, the words of that piece are an empty list and the flags say so; times are never
spread or guessed.

transcribe/1, untimed (times = false): the text only, as the studio's line check hears a line (Scorer.transcribe): a
recording of at most `piece_s` seconds goes to the model whole, as the file it is, as the studio's own call gave it
before; a longer one in pieces as above. segments is [] and the flags say "untimed".

text (every answer) is the model's own text: its tokens as it wrote them, with the spaces its tokeniser puts between
Chinese characters taken out (join) and one space kept between two tokens that are not Chinese. Nothing is corrected.

embed_speaker/1: one CAM++ voiceprint, unit length, of the recording or of the part start..end: the 80 filterbanks of
the whole recording, the part's frames picked out of them (as pipeline/transcribe.py does for each sentence), the mean
of CAM++ over 1.5 s windows. A part shorter than one 25 ms frame is too short; one whose samples are all zero is
silent. There is no longest part: the whole part is heard. The parts of one run come through the shim's batch hook
(run_items), up to the manifest's batch at a time: the windows of all of them go to CAM++ together, WINDOWS at a time,
as the studio batched every sentence of a recording before (pipeline/transcribe.py), and each part's vector is the mean of its
own windows, so a vector does not depend on the parts it was made with.
"""
import os
import re
import tempfile

from _vs_worker import Worker, WorkerError, report_units

CJK = re.compile(r"[㐀-鿿豈-﫿]")
WINDOWS = 512  # CAM++ windows per call (as the studio's own batches were: 0.6 ms a window in big batches, 7.9 one per call)


def join(tokens):
    """Tokens -> text: Chinese characters run together, a space between two tokens that are not Chinese."""
    out = ""
    for t in tokens:
        if out and not CJK.search(out[-1]) and not CJK.match(t):
            out += " "
        out += t
    return out


def tokens_of(text, n):
    """Paraformer's text as its n timed tokens, or None when they cannot be matched one to one: split at spaces, or,
    for text written without them, each Chinese character and each run of other letters."""
    spaced = text.split()
    if len(spaced) == n:
        return spaced
    units = re.findall(r"[㐀-鿿豈-﫿]|[^\s㐀-鿿豈-﫿]+", text)
    return units if len(units) == n else None


class ParaformerZh(Worker):
    piece_s = 30.0  # Paraformer hears a piece at a time; without a VAD, long pieces lose words

    def load(self, weights, cache, tmp, options, progress):
        import funasr_models as fm

        if weights.get("main"):  # store = "cache": the repos are in the Hugging Face cache the weights folder is in
            os.environ.setdefault("HF_HUB_CACHE", os.path.dirname(os.path.normpath(weights["main"])))
        progress(0.1, "loading FunASR")
        import funasr  # noqa: F401  (fails here, not on the first item, when the environment lacks it)

        self.mlx = fm.use_mlx(self.variant)
        self.dev = fm.device(self.mlx)
        self.model = self.net = None
        self.net_backend = None
        self._audio = None  # (path, size, mtime, frames of the whole recording): the parts of one recording come in a row
        return {"model": "paraformer-zh", "voiceprint": "cam++", "piece_s": self.piece_s, "device": self.dev,
                "networks": "mlx" if self.mlx else "pytorch"}

    # ----- the networks, each loaded on first use
    def paraformer(self, progress):
        if self.model is None:
            import funasr_models as fm

            progress(0.0, "loading the recogniser")
            self.model = fm.paraformer(self.dev, self.mlx)
        return self.model

    def campplus(self, progress):
        if self.net is None:
            import funasr_models as fm

            progress(0.0, "loading the voiceprint model")
            self.net, self.net_backend = fm.campplus(self.dev, self.mlx)
        return self.net

    def recognise(self, wav):
        """The model on one file -> (text, [[start_ms, end_ms], ...] or None)."""
        r = self.model.generate(input=wav)[0]
        return str(r.get("text") or ""), r.get("timestamp")

    def run_item(self, op, item, options, progress):
        src = self.input_path(item)
        if op == "embed_speaker/1":
            return self.voiceprint(src, item, progress)
        return self.transcribe(src, item, progress)

    def run_items(self, op, items, options, progress):
        """embed_speaker/1, several parts at once (the shim hands them over up to the manifest's batch): each part's
        frames are picked out as for one, then the windows of all of them go to CAM++ together. A part it refuses
        answers with its error; the others are made."""
        if op != "embed_speaker/1":
            return [self.run_item(op, item, options, progress) for item in items]
        net = self.campplus(progress)
        out, parts = [None] * len(items), []
        for k, item in enumerate(items):
            try:
                parts.append((k, self.part(self.input_path(item), item)))
            except WorkerError as ex:
                out[k] = ex
            report_units(progress, k + 1, len(items), "chunks", "reading the parts", legacy=0.5 * (k + 1) / len(items))
        vectors = embed_many(net, [f for _, f in parts], lambda frac: progress(0.5 + 0.5 * frac, "voiceprints"))
        for (k, _), v in zip(parts, vectors):
            out[k] = {"vector": v, "normalised": True, "flags": []}
        return out

    # ----- transcribe/1
    def transcribe(self, src, item, progress):
        import funasr_models as fm
        import numpy as np
        import soundfile as sf

        timed = item.get("times", True) is not False
        want_words = timed and item.get("words", True) is not False
        flags = ["no_punctuation"]
        if item.get("lang") not in (None, "", "zh"):
            flags.append("lang_hint_ignored")  # Paraformer-zh hears Chinese (with English words) only
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        if timed and item.get("words", True) is False:
            flags.append("words_not_requested")
        try:
            dur = sf.info(src).duration
        except Exception as ex:
            raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
        self.paraformer(progress)
        if not timed and dur <= self.piece_s:  # the line check's case: the file as it is, as the studio always heard it
            progress(0.0, "listening")
            text, _ = self.recognise(src)
            text = join(text.split())
            progress(1.0, "listened")
            return {"lang": "zh" if text else None, "segments": [], "text": text,
                    "flags": flags + ["untimed"] + ([] if text else ["no_speech"])}
        y, _ = self.read_audio(item, sr=fm.SR, cut=False)  # as the studio reads it (asr.load_audio)
        hop = int(0.05 * fm.SR)
        energy = np.convolve(y ** 2, np.ones(hop) / hop, mode="same") if len(y) else y
        spans = fm.pieces(len(y), lambda lo, hi: energy[lo:hi], most=self.piece_s) if len(y) else []
        segments, texts, untimed = [], [], False
        fd, wav = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            for k, (a, b) in enumerate(spans):
                report_units(progress, k, len(spans), "chunks", f"listening {k + 1}/{len(spans)}", legacy=k / len(spans))  # raises Cancelled if the studio cancelled
                sf.write(wav, y[a:b], fm.SR, subtype="PCM_16")
                text, stamps = self.recognise(wav)
                if not text.strip():
                    continue
                texts.append(text)
                if not timed:
                    continue
                offset = a / fm.SR
                toks = tokens_of(text, len(stamps)) if isinstance(stamps, list) and stamps else None
                if toks is None:
                    untimed = True
                    segments.append({"start": round(offset, 3), "end": round(b / fm.SR, 3), "text": join(text.split()), "words": []})
                    continue
                words = [{"start": round(offset + s / 1000, 3), "end": round(offset + e / 1000, 3), "text": t}
                         for t, (s, e) in zip(toks, stamps)]
                segments.append({"start": words[0]["start"], "end": words[-1]["end"], "text": join(toks),
                                 "words": words if want_words else []})
        finally:
            os.remove(wav)
        progress(1.0, "listened")
        text = join(" ".join(texts).split())
        if not timed:
            return {"lang": "zh" if text else None, "segments": [], "text": text,
                    "flags": flags + ["untimed"] + ([] if text else ["no_speech"])}
        if untimed:
            flags += ["no_word_times", "segment_times_are_piece_bounds"]
        if not segments:
            flags.append("no_speech")
        out = [{"id": f"s{i + 1}", "start": s["start"], "end": s["end"], "text": s["text"], "speaker": None, "words": s["words"]}
               for i, s in enumerate(segments)]
        return {"lang": "zh" if out else None, "segments": out, "text": text, "flags": flags}

    # ----- embed_speaker/1
    def recording(self, src):
        """(samples, frames) of the whole recording, read once for the parts of it that come one after another."""
        import funasr_models as fm

        st = os.stat(src)
        key = (src, st.st_size, st.st_mtime_ns)
        if self._audio is None or self._audio[0] != key:
            self._audio = None  # the last recording's frames are let go before the next is read
            try:
                y = fm.read_16k(src)
            except Exception as ex:
                raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
            self._audio = (key, y, fm.fbank(y, self.dev))
        return self._audio[1], self._audio[2]

    def part(self, src, item):
        """The filterbank frames of the part start..end of the recording; WorkerError when it is too short or silent."""
        import funasr_models as fm
        import numpy as np

        start, end = item.get("start"), item.get("end")
        if not isinstance(start, (int, float, type(None))) or not isinstance(end, (int, float, type(None))):
            raise WorkerError("invalid", "start and end must be numbers of seconds.")
        y, feats = self.recording(src)
        a, b = fm.span(len(feats), start, end)
        part = y[int(float(start or 0.0) * fm.SR): len(y) if end is None else int(float(end) * fm.SR)]
        dur = round(max(0, b - a) / 100, 3)
        if b - a < 1:
            raise WorkerError("invalid", "The part is too short for a voiceprint.", {"reason": "too_short", "dur": dur})
        if not len(part) or not np.any(part):
            raise WorkerError("invalid", "The part has no sound in it.", {"reason": "silent", "dur": dur})
        return feats[a:b]

    def voiceprint(self, src, item, progress):
        import funasr_models as fm

        net = self.campplus(progress)
        f = self.part(src, item)
        progress(0.5, "voiceprint")
        return {"vector": fm.embed(net, f), "normalised": True, "flags": []}


def embed_many(net, parts, progress=None, windows=WINDOWS):
    """funasr_models.embed of each part's frames [T, 80], with the windows of all the parts through CAM++ together,
    `windows` at a time: each part's windows (1.5 s, 0.75 s apart; a part shorter than one repeated to fill it), each
    window's mean taken off, the mean of its own windows' outputs, made unit length. progress(frac) between calls."""
    import funasr_models as fm
    import numpy as np
    import torch

    if not parts:
        return []
    with torch.inference_mode():
        stacks = []
        for f in parts:
            if len(f) < fm.WIN:
                f = f.repeat((fm.WIN + len(f) - 1) // len(f), 1)[:fm.WIN]
            stacks.append(torch.stack([f[s:s + fm.WIN] for s in range(0, len(f) - fm.WIN + 1, fm.HOP)]))
        w = torch.cat(stacks)
        w = w - w.mean(1, keepdim=True)
        outs = []
        for k in range(0, len(w), windows):
            outs.append(net(w[k:k + windows]))
            if progress:
                progress(min(len(w), k + windows) / len(w))
        e = torch.cat(outs)
        vectors, at = [], 0
        for s in stacks:
            v = e[at:at + len(s)].mean(0).cpu().numpy()
            at += len(s)
            vectors.append(v / (np.linalg.norm(v) + 1e-9))
    return vectors


if __name__ == "__main__":
    ParaformerZh().serve()
