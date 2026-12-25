"""The worker of the transformers runtime (docs/design/RUNTIMES.md): models with PyTorch weights, run by Hugging Face's
transformers library through its own pipelines, on an NVIDIA GPU (CUDA), a Mac's GPU (MPS) or the CPU, whichever this
computer has.

Started for one model, with `--model <the model's folder>`: its model.json says which model it is, what it does
(`contract`) and its family (the model_type of its config.json).

- transcribe/1: the automatic-speech-recognition pipeline. Word times where the family gives them (Whisper and the
  CTC families: wav2vec2, HuBERT, WavLM, ...), made into segments at the end of each sentence; else the pipeline's own
  pieces with their times; else the whole recording as one segment with the flag "no_word_times". The families in
  PROMPTED (Qwen3-ASR, Canary, Cohere's Transcribe 2.0) are asked as their processor writes their prompt, a window of the
  recording at a time: a segment for each window, with its times, and the flag "no_word_times".
- speak/1: the text-to-speech pipeline, in the model's own voice (VITS, MMS-TTS, Bark, FastSpeech2).
- music/1: the text-to-audio pipeline (MusicGen): as many tokens as the length asked, up to what the model makes.
"""
import json
import os
import re
import sys
from pathlib import Path

from _vs_worker import Worker, WorkerError, path, report_units


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("transformers runs a model of its own: start it with --model <the model's folder>.")


def only_its_folder():
    """For a model the user keeps elsewhere (runtime/external.py starts its worker with KAKAPO_IN_PLACE): from its load
    on, nothing here connects to anything or writes into the model's folder, whichever library asks. It keeps an honest
    library from going to the network or leaving files there. It is no sandbox."""
    folders = set()
    changes = {"os.remove": 1, "os.rmdir": 1, "os.mkdir": 1, "os.chmod": 1, "os.chown": 1, "os.truncate": 1, "os.utime": 1, "os.rename": 2, "os.link": 2, "os.symlink": 2}

    def inside(p):
        if not isinstance(p, (str, bytes, os.PathLike)):
            return False
        p = os.path.normcase(os.path.realpath(os.fsdecode(p)))
        return any(p == f or p.startswith(f + os.sep) for f in folders)

    def hook(event, args):
        if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname"):
            if event == "socket.connect" and isinstance(args[1], (str, bytes)):  # a socket of this computer's own, by its file
                return
            raise PermissionError("This model is used offline: a connection was refused.")
        if event == "open" and folders:
            mode, flags = args[1], args[2]
            writes = any(c in mode for c in "wax+") if isinstance(mode, str) else bool((flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            if writes and inside(args[0]):
                raise PermissionError("The model's folder is only read: a change to it was refused.")
        elif event in changes and folders and any(inside(p) for p in args[:changes[event]]):
            raise PermissionError("The model's folder is only read: a change to it was refused.")

    sys.addaudithook(hook)
    return folders


IN_PLACE = only_its_folder() if os.environ.get("KAKAPO_IN_PLACE") == "1" else None
FACTS = json.loads((model_folder(sys.argv) / "model.json").read_text(encoding="utf-8"))
CONTRACT = FACTS.get("contract") or "speak/1"
TASK = {"transcribe/1": "automatic-speech-recognition", "speak/1": "text-to-speech", "music/1": "text-to-audio"}
SENTENCE_END = re.compile(r"[.?!。？！…]$")
MUSIC_MOST_S = 30.0  # MusicGen was trained on 30 s pieces
# the families transcribed by the prompt their own processor writes (the pipeline gives them none), by the argument it
# takes the recording's language as, and whether the model hears the language itself when it is not given
# (scripts/hub_families_transformers.py lets these run: each was run on a tiny model of its family, docs/PLUGINS.md)
PROMPTED = {"qwen3_asr": ("language", True), "cohere_asr_v2": ("language", True), "canary": ("source_language", False)}
WINDOW_S = 30.0  # what each of them hears at once (Qwen3-ASR's and Canary's feature extractors take 30 s, Cohere's 35 s)
MOST_TOKENS = 448  # written for 30 s of speech, with room to spare


def device():
    """("cuda" | "mps" | "cpu", the dtype the model runs at there)."""
    import torch

    if torch.cuda.is_available():
        return "cuda", torch.float16
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps", torch.float32  # half precision on a Mac's GPU still fails for some layers
    return "cpu", torch.float32


class Transformers(Worker):
    def load(self, weights, cache, tmp, options, progress):
        if cache:  # a helper model a family fetches by name goes into the studio's model folder, not the home folder's
            os.environ.setdefault("HF_HUB_CACHE", str(cache))
        os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # an operation MPS lacks runs on the CPU, not fails
        # a repo's pytorch_model.bin is a pickle: torch.load takes tensors only, even where a caller asks for more
        os.environ.pop("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", None)
        os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
        only = {}
        if IN_PLACE is not None:  # the user's own folder: its files alone, as data
            folder = self.weights_dir("main")
            IN_PLACE.update(os.path.normcase(p) for p in (os.path.abspath(folder), os.path.realpath(folder)))
            only = {"trust_remote_code": False, "model_kwargs": {"use_safetensors": True}}
        espeak()
        progress(0.05, "loading")
        try:
            from transformers import pipeline

            self.where, dtype = device()
            if os.name == "nt" and self.where == "cpu":  # with no NVIDIA driver, asking PyTorch's CUDA build this ends the process
                import torch

                torch.cuda.is_current_stream_capturing = lambda: False
            if FACTS["family"] in PROMPTED and CONTRACT == "transcribe/1":
                from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

                self.pipe = None
                self.proc = AutoProcessor.from_pretrained(self.weights_dir("main"))
                self.model = AutoModelForSpeechSeq2Seq.from_pretrained(self.weights_dir("main"), dtype=dtype).to(self.where).eval()
            else:
                self.pipe = pipeline(TASK[CONTRACT], model=self.weights_dir("main"), device=self.where, dtype=dtype, **only)
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        return {"family": FACTS["family"], "device": self.where}

    def run_item(self, op, item, options, progress):
        import torch

        torch.manual_seed(int(item.get("seed") or 0))
        try:
            if op.startswith("transcribe"):
                return self.transcribe(item, progress)
            if op.startswith("music"):
                return self.music(item, progress)
            return self.speak(item, progress)
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        finally:
            if self.where == "cuda":
                torch.cuda.empty_cache()
            elif self.where == "mps":
                torch.mps.empty_cache()

    # ----- transcribe/1
    def transcribe(self, item, progress):
        audio = path(item.get("audio") or "")
        if not audio or not os.path.isfile(audio):
            raise WorkerError("invalid", "There is no recording to transcribe.")
        times = item.get("times", True) is not False
        words = times and item.get("words", True) is not False
        if self.pipe is None:
            return self.prompted(item, audio, times, words, progress)
        samples, rate = read_mono(audio, int(getattr(self.pipe.feature_extractor, "sampling_rate", 16000) or 16000))
        kw, flags = {"chunk_length_s": 30}, []
        # an English-only Whisper refuses to be told any language, English too
        english_only = getattr(getattr(self.pipe.model, "generation_config", None), "is_multilingual", None) is False
        if item.get("lang") and FACTS["takes"].get("lang") and not (english_only and item["lang"] == "en"):
            kw["generate_kwargs"] = {"language": item["lang"]}
        progress(0.1, "transcribing")
        # word times, else the pipeline's own pieces, else none: a family that cannot time words says so by refusing
        tries = ((["word"] if words else []) + ([True] if not words else [])) if times else []
        got, stamps, last = None, None, None
        for stamps in [*tries, None]:
            try:  # a fresh input each time: the pipeline takes the keys out of the one it is given
                got = self.pipe({"raw": samples, "sampling_rate": rate}, **({"return_timestamps": stamps} if stamps else {}), **kw)
                break
            except (ValueError, TypeError, NotImplementedError) as e:
                last = e
        if got is None:
            raise WorkerError("failed", f"The model could not transcribe this recording ({str(last).strip()[:200]}).")
        text = str(got.get("text") or "").strip()
        chunks = [c for c in got.get("chunks") or [] if c.get("timestamp") and None not in c["timestamp"][:2]]
        segments = []
        if times and chunks:
            if stamps == "word":
                segments = sentences([{"start": t(c["timestamp"][0]), "end": t(c["timestamp"][1]), "text": c["text"].strip()}
                                      for c in chunks if c["text"].strip()])
            else:
                segments = [{"start": t(c["timestamp"][0]), "end": t(c["timestamp"][1]), "text": c["text"].strip(), "words": []}
                            for c in chunks if c["text"].strip()]
        if not times:
            flags.append("untimed")
        elif not segments and text:  # no times of its own: the whole recording, never times made up
            segments = [{"start": 0.0, "end": round(len(samples) / rate, 3), "text": text, "words": []}]
        if words and not any(x["words"] for x in segments) and times:
            flags.append("no_word_times")
        if times and not words:
            flags.append("words_not_requested")
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        segments = [{"id": f"s{i + 1}", "speaker": None, **x} for i, x in enumerate(segments)]
        return {"lang": item.get("lang"), "segments": segments, "text": text, "flags": flags}

    def prompted(self, item, audio, times, words, progress):
        """transcribe/1 of a family in PROMPTED: the recording a window at a time, each asked with the prompt the
        model's processor writes (the language when given), a segment for each window that has words."""
        key, hears = PROMPTED[FACTS["family"]]
        lang = item.get("lang") or None
        if lang is None and not hears:
            raise WorkerError("invalid", "This model is not able to tell which language is spoken: choose the recording's language.")
        samples, rate = read_mono(audio, int(getattr(self.proc.feature_extractor, "sampling_rate", 16000) or 16000))
        step, segments = int(WINDOW_S * rate), []
        n = max(1, -(-len(samples) // step))
        progress(0.1, "transcribing")
        for i in range(n):
            part = samples[i * step:(i + 1) * step]
            if len(part) >= rate // 10 or not i:  # a last scrap of a tenth of a second is not asked
                text = self.ask(part, rate, key, lang)
                if text:
                    segments.append({"start": t(i * step / rate), "end": t(min(len(samples), (i + 1) * step) / rate), "text": text, "words": []})
            report_units(progress, i + 1, n, "chunks", "transcribing", legacy=0.1 + 0.85 * (i + 1) / n)
        joiner = "" if re.search(r"[぀-ヿ㐀-鿿]", "".join(x["text"] for x in segments)) else " "
        text = joiner.join(x["text"] for x in segments)
        flags = (["no_word_times"] if words else []) + (["untimed"] if not times else []) + (["words_not_requested"] if times and not words else [])
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        segments = [{"id": f"s{i + 1}", "speaker": None, **x} for i, x in enumerate(segments)] if times else []
        return {"lang": lang, "segments": segments, "text": text, "flags": flags}

    def ask(self, part, rate, key, lang) -> str:
        """What the model writes for one window of the recording, without its prompt and its special tokens."""
        import inspect

        import torch

        inputs = self.proc.apply_transcription_request(audio=part, **{key: lang})  # None: it hears the language itself
        inputs.pop("audio_chunk_index", None)  # a window is one piece for every family here
        inputs = inputs.to(self.where).to(self.model.dtype)  # the features at the model's precision; the token ids as they are
        with torch.inference_mode():
            out = self.model.generate(**inputs, max_new_tokens=MOST_TOKENS, do_sample=False)
        prompt = inputs.get("decoder_input_ids" if self.model.config.is_encoder_decoder else "input_ids")
        if prompt is not None and out.shape[1] >= prompt.shape[1] and torch.equal(out[:, :prompt.shape[1]].to(prompt.device), prompt):
            out = out[:, prompt.shape[1]:]
        # Qwen3-ASR writes "language <name><asr_text>" before the words when it is not told the language
        kw = {"return_format": "transcription_only"} if "return_format" in inspect.signature(self.proc.decode).parameters else {"skip_special_tokens": True}
        return " ".join(x for x in (str(self.proc.decode(row, **kw)).strip() for row in out) if x)

    # ----- speak/1
    def speak(self, item, progress):
        text = (item.get("text") or "").strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        dropped = [k for k in ("voice.refs",) if (item.get("voice") or {}).get("refs")]
        if ((item.get("direction") or {}).get("style_text") or "").strip():
            dropped.append("style_text")
        progress(0.1, "generating")
        got = self.pipe(text)
        audio = self.write(item, got)
        return {"audio": audio, "lowering": {"applied": [], "approximated": {}, "dropped": dropped, "native": {}}, "flags": []}

    # ----- music/1
    def music(self, item, progress):
        prompt = (item.get("prompt") or "").strip()
        if not prompt:
            raise WorkerError("invalid", "There is no description of the music.")
        want = float(item.get("dur_s") or 10.0)
        dur = min(want, MUSIC_MOST_S)
        enc = getattr(self.pipe.model.config, "audio_encoder", None)
        frame_rate = float(getattr(enc, "frame_rate", 0) or 50)
        progress(0.1, "generating")
        got = self.pipe(prompt, forward_params={"do_sample": True, "max_new_tokens": max(1, int(dur * frame_rate))})
        audio = self.write(item, got, dur_s=dur)
        approximated = {"dur_s": dur} if dur < want else {}
        dropped = ["lyrics"] if (item.get("lyrics") or "").strip() else []
        return {"audio": audio, "lowering": {"applied": ["prompt"] + ([] if approximated else ["dur_s"]),
                                             "approximated": approximated, "dropped": dropped, "native": {}},
                "flags": ["shortened"] if approximated else []}

    def write(self, item, got, dur_s=None):
        """The pipeline's audio at the rate the manifest names (resampled when the model makes another), frames x
        channels, cut or padded to dur_s when given."""
        import numpy as np

        a = np.asarray(got["audio"], dtype=np.float32)
        a = a.reshape(1, -1) if a.ndim == 1 else a.reshape(-1, a.shape[-1])  # channels x frames
        a = a.T if a.shape[0] <= 2 else a.reshape(-1, 1)  # frames x channels
        rate, want = int(got.get("sampling_rate") or FACTS["sample_rate"]), int(FACTS["sample_rate"])
        if rate != want:
            from math import gcd

            from scipy.signal import resample_poly

            g = gcd(rate, want)
            a = resample_poly(a, want // g, rate // g, axis=0).astype(np.float32)
        if dur_s is not None:
            n = int(round(dur_s * want))
            a = a[:n] if len(a) >= n else np.pad(a, ((0, n - len(a)), (0, 0)))
        return self.write_audio(item, a[:, 0] if a.shape[1] == 1 else a, want)


def espeak():
    """Point phonemizer at the espeak-ng library its wheel brings (a VITS tokenizer that phonemizes needs it), so
    nothing has to be installed on the system."""
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
    except ImportError:
        return
    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    if hasattr(EspeakWrapper, "set_data_path"):
        EspeakWrapper.set_data_path(espeakng_loader.get_data_path())


def t(v) -> float:
    try:
        return max(0.0, round(float(v), 3))
    except (TypeError, ValueError):
        return 0.0


def sentences(words) -> list:
    """Timed words made into segments, one per sentence (a word that ends in . ? ! 。 ends one)."""
    out, cur = [], []
    for w in words:
        cur.append(w)
        if SENTENCE_END.search(w["text"]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    joined = [(" " if not re.search(r"[぀-ヿ㐀-鿿]", "".join(x["text"] for x in s)) else "") for s in out]
    return [{"start": s[0]["start"], "end": max(s[-1]["end"], s[0]["start"]), "text": j.join(x["text"] for x in s), "words": s}
            for s, j in zip(out, joined)]


def read_mono(audio, rate):
    """The recording as mono float32 samples at `rate` (what the model's feature extractor hears)."""
    import numpy as np
    import soundfile as sf

    a, sr = sf.read(audio, dtype="float32", always_2d=True)
    a = a.mean(axis=1)
    if sr != rate:
        from math import gcd

        from scipy.signal import resample_poly

        g = gcd(sr, rate)
        a = resample_poly(a, rate // g, sr // g).astype(np.float32)
    return a, rate


if __name__ == "__main__":
    Transformers().serve()
