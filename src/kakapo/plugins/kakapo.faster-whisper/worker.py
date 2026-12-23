"""The worker of the faster-whisper runtime (docs/design/RUNTIMES.md): Whisper models in CTranslate2's format, run by
faster-whisper on an NVIDIA GPU (the studio's NVIDIA build; it refuses a Mac, where mlx-audio and transformers run
Whisper on the GPU).

Started for one model, with `--model <the model's folder>`: its model.json says which model it is; its download is the
repository as published (model.bin, config.json, the tokenizer), which WhisperModel loads as a folder.

- transcribe/1: the recording at 16 kHz, one channel; the language when one is given, else Whisper finds it; each
  word's time when words are asked for (word_timestamps). Each of Whisper's segments is a segment, with its words, in
  seconds from the start of the recording. faster-whisper decodes one segment at a time, so a cancel stops it at the
  next one.

CTranslate2's CUDA build loads cuBLAS and cuDNN by name. They come as NVIDIA's wheels in this environment, and the
loader reads LD_LIBRARY_PATH only as a program starts, so the worker starts itself again once with their folders on it.
"""
import glob
import json
import os
import sys
from pathlib import Path

from _vs_worker import Worker, WorkerError, report_units


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("faster-whisper runs a model of its own: start it with --model <the model's folder>.")


FACTS = json.loads((model_folder(sys.argv) / "model.json").read_text(encoding="utf-8"))
HEARS_AT = 16000  # what Whisper hears
NOT_ON_A_MAC = ("faster-whisper runs on Linux with an NVIDIA GPU only. On a Mac, add an MLX or PyTorch copy of this "
                "Whisper model instead: mlx-audio and transformers run it on the Mac's GPU.")
LIBS = ("cublas", "cudnn", "cuda_nvrtc")  # the nvidia/<name>/lib folders CTranslate2's CUDA build loads from


class FasterWhisper(Worker):
    model = None

    def load(self, weights, cache, tmp, options, progress):
        if sys.platform == "darwin":
            raise WorkerError("failed", NOT_ON_A_MAC)
        progress(0.05, "loading")
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        try:
            # "default": the precision the model was converted at (Systran's: float16; an int8 copy stays int8)
            self.model = WhisperModel(self.weights_dir("main"), device="cuda", compute_type="default")
        except (RuntimeError, ValueError, OSError) as e:
            raise WorkerError("failed", f"faster-whisper could not load the model on the NVIDIA GPU: {str(e).strip()[:300]}") from None
        return {"family": FACTS.get("family", "whisper"), "device": "cuda"}

    def run_item(self, op, item, options, progress):
        return self.transcribe(item, progress)

    def transcribe(self, item, progress):
        y, _ = self.read_audio(item, sr=HEARS_AT)
        dur = len(y) / HEARS_AT
        times = item.get("times", True) is not False
        want_words = times and item.get("words", True) is not False
        progress(0.1, "listening")
        try:
            pieces, info = self.model.transcribe(y, language=item.get("lang") or None, word_timestamps=want_words,
                                                 vad_filter=False, beam_size=5)
            segs, texts = [], []
            for s in pieces:  # decoded as they are asked for: the progress (and a cancel) between two
                report_units(progress, min(dur, float(s.end)), dur, "seconds", "listening", legacy=min(0.99, 0.1 + 0.9 * float(s.end) / dur) if dur else None)
                text = (s.text or "").strip()
                if not text:
                    continue
                texts.append(s.text)
                words = [{"start": t(w.start), "end": max(t(w.end), t(w.start)), "text": w.word.strip()}
                         for w in (s.words or []) if (w.word or "").strip()] if want_words else []
                segs.append({"start": t(s.start), "end": max(t(s.end), t(s.start)), "text": text, "words": words})
        except (RuntimeError, ValueError) as e:
            raise WorkerError("failed", f"faster-whisper could not transcribe this recording: {str(e).strip()[:300]}") from None
        flags = []
        if not times:
            flags.append("untimed")
            segs = []
        elif not want_words:
            flags.append("words_not_requested")
        elif not any(s["words"] for s in segs):
            flags.append("no_word_times")
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        segs = [{"id": f"s{i + 1}", "speaker": None, **s} for i, s in enumerate(segs)]
        return {"lang": getattr(info, "language", None) or item.get("lang"), "segments": segs, "text": "".join(texts).strip(), "flags": flags}


def t(v) -> float:
    try:
        return max(0.0, round(float(v), 3))
    except (TypeError, ValueError):
        return 0.0


def cuda_library_path(env=None, paths=None) -> str | None:
    """LD_LIBRARY_PATH with the folders of NVIDIA's wheels in this environment (site-packages/nvidia/<lib>/lib) put
    first, or None when they are on it already or there are none."""
    env = os.environ if env is None else env
    found = []
    for base in paths if paths is not None else sys.path:
        for name in LIBS:
            found += [d for d in sorted(glob.glob(os.path.join(base, "nvidia", name, "lib"))) if os.path.isdir(d) and d not in found]
    have = [x for x in (env.get("LD_LIBRARY_PATH") or "").split(os.pathsep) if x]
    if not found or all(d in have for d in found):
        return None
    return os.pathsep.join(found + [x for x in have if x not in found])


if __name__ == "__main__":
    if sys.platform.startswith("linux") and not os.environ.get("VS_FASTER_WHISPER_LIBS"):
        lp = cuda_library_path()
        if lp:  # once: start again with the libraries' folders where the loader looks
            os.execve(sys.executable, [sys.executable, *sys.argv], {**os.environ, "LD_LIBRARY_PATH": lp, "VS_FASTER_WHISPER_LIBS": "1"})
    FasterWhisper().serve()
