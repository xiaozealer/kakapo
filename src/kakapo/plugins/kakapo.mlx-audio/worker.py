"""The worker of the mlx-audio runtime (docs/design/RUNTIMES.md): speak/1 with any speech model mlx-audio loads, and
transcribe/1 with any transcription model it loads.

Started for one model, with `--model <the model's folder>`: its model.json says which model it is, what it does
(`contract`; speak/1 when it does not say) and what its family takes (a voice clip, the clip's words, a voice of its
own, an instruction, a language code; for transcription a language and word times). What the model's own `generate`
accepts is read from the model when it is loaded, and only that is passed, so a fact the table has wrong costs a
dropped control, not a failed line.

A recording to transcribe: the model's own text, and its pieces with their times as the family gives them (Whisper's
segments with each word's time, Parakeet's sentences with their tokens' times, made into words); a family that gives no
times answers one segment, the whole recording, with the flag "no_word_times", as the contract asks.

A line: the text; the first clip of voice.refs when the model clones (with its words when the model takes them); the
model's own voice otherwise: the one voice.preset names (the studio gives each voice of a chapter one), else the
model's default; direction.style_text as the model's instruction when it takes one; the seed. The audio is
written at the rate the manifest names, resampled when the model makes another.

A line goes through _vs_speech.py (docs/design/ADAPTERS.md): the take loop, retries, the choice of take and clean-up
shared by every model this runtime runs. A bundled plugin's variant run by this runtime is started with
`--model <its folder> --family <family>` and maybe `--adapter <file>`: it has no model.json, so what it takes is read
from its plugin.toml and this runtime's families.toml, and its adapter (a module of plain functions) may replace the
loading, lowering, decoding and assessing that are this file's own (the defaults below).
"""
import importlib.util
import inspect
import json
import os
import sys
from pathlib import Path

import _vs_speech as S
from _vs_worker import Worker, WorkerError, manifest_batches


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("mlx-audio runs a model of its own: start it with --model <the model's folder>.")


def arg(argv, name):
    """The value after `name` in argv, or None."""
    return argv[argv.index(name) + 1] if name in argv[:-1] else None


def manifest_facts(folder: Path, family: str) -> dict:
    """What a bundled plugin's variant run by this runtime takes, as a model.json would say it: its family's row of
    families.toml (by the kind of its first speak/1 or transcribe/1 operation) and that operation's sample rate."""
    import tomllib

    m = tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))
    ops = [o for o in m.get("op") or [] if o.get("contract") in ("speak/1", "transcribe/1")]
    if not ops:
        raise SystemExit(f"{folder / 'plugin.toml'} declares neither speak/1 nor transcribe/1 for the mlx-audio runtime to run.")
    contract = ops[0]["contract"]
    rows = tomllib.loads((Path(__file__).parent / "families.toml").read_text(encoding="utf-8"))
    row = (rows.get(contract.split("/")[0]) or {}).get(family)
    if row is None:
        raise SystemExit(f"mlx-audio's families.toml has no {contract.split('/')[0]} family {family!r}.")
    repo = next((w.get("repo") for v in m.get("variant") or [] if v.get("family") == family for w in v.get("weights") or []
                 if w.get("name", "main") == "main"), "")
    keys = ("clone", "ref_text", "voice", "instruct", "lang", "speed") if contract == "speak/1" else ("lang", "words")
    return {"family": family, "contract": contract, "repo": repo or "", "takes": {k: bool(row.get(k)) for k in keys},
            "langs": dict(row.get("langs", {})), "voice_langs": dict(row.get("voice_langs", {})),
            "default_voice": row.get("default_voice", ""), "sample_rate": int(ops[0].get("sample_rate") or row.get("sample_rate") or 24000),
            "ops": [o.get("contract") for o in m.get("op") or []]}


MODEL = model_folder(sys.argv)
FAMILY, ADAPTER = arg(sys.argv, "--family"), arg(sys.argv, "--adapter")
FACTS = manifest_facts(MODEL, FAMILY) if FAMILY else json.loads((MODEL / "model.json").read_text(encoding="utf-8"))
CONTRACT = FACTS.get("contract") or "speak/1"
OTHER_OPS = [o for o in FACTS.get("ops") or [] if o not in ("speak/1", "transcribe/1")]


def load_adapter(file):
    """The adapter module of a bundled plugin (the registry checked the file is inside its folder), with that folder on
    the path so the adapter can import the files beside it. None without one."""
    if not file:
        return None
    sys.path.insert(0, str(Path(file).parent))
    spec = importlib.util.spec_from_file_location("adapter", file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


class HubSpeech(Worker):
    def _manifest_folder(self):
        """A plugin's variant run by this runtime (--family): its own folder says who it is (plugin, variant, ops) and its
        batches, and failures are located in its files."""
        return str(MODEL) if FAMILY else super()._manifest_folder()

    def batch_size(self, op):
        """The most items an operation is handed at once: the model's plugin.toml says it, not the runtime's beside this
        file (which declares no operation, so every model would get batches of one)."""
        if (MODEL / "plugin.toml").is_file():
            return manifest_batches(str(MODEL)).get(op, 1)
        return super().batch_size(op)

    def load(self, weights, cache, tmp, options, progress):
        if cache:  # a helper model a family fetches by name goes into the studio's model folder, not the home folder's
            os.environ.setdefault("HF_HUB_CACHE", str(cache))
        progress(0.05, "loading")
        espeak()
        try:
            adapter = load_adapter(ADAPTER)
            defaults = {"load_model": self.default_load, "lower": self.default_lower, "speak": self.default_speak}
            self.hooks = S.resolve(adapter, defaults, ops=OTHER_OPS, batch=self.batch_size("speak/1"))
        except ValueError as e:
            raise WorkerError("failed", f"This model's adapter cannot be used: {e}") from None
        self.load_options = dict(options or {})
        if "load_model" in self.hooks.adapted:  # the adapter's own loader: the folder as the host gave it (it says what is missing)
            folder = (weights or {}).get("main")
            if not folder:
                raise WorkerError("invalid", f"The weights (main) of {self.plugin} were not given.")
        else:
            folder = self.weights_dir("main")
        try:
            self.model = self.hooks.load_model(folder)
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}). "
                                        f"The studio's runtime knows its family ({FACTS['family']}) but not that it needs it.") from None
        try:
            sig = inspect.signature(getattr(self.model, "generate", None))  # what the default lowering may give it
            self.takes = {n for n, p in sig.parameters.items() if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
            self.any_kw = any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values())
        except (TypeError, ValueError):
            self.any_kw = True
            self.takes = {k for k, v in {"ref_audio": "clone", "ref_text": "ref_text", "voice": "voice", "instruct": "instruct",
                                         "lang_code": "lang", "speed": "speed", "language": "lang", "word_timestamps": "words"}.items()
                          if FACTS["takes"].get(v)}
        if CONTRACT == "transcribe/1":
            return {"family": FACTS["family"]}
        self.release()
        rate = int(getattr(self.model, "sample_rate", 0) or FACTS["sample_rate"])
        if adapter is None:
            return {"family": FACTS["family"], "sample_rate": rate}
        # The entire load report is hashed into audio request keys. Keep the original worker's settings
        # across migration, including any fixed sampling parameters that are not per-line defaults.
        settings = S.settings_of(self.hooks, self.load_options) if self.hooks.defaults else {}
        return {"model": folder, "backend": "mlx", "sample_rate": rate, **getattr(adapter, "LOAD_SETTINGS", {}), **settings}

    def default_load(self, folder):
        """The family loaded by mlx-audio, by name: the weights' folder is called "main", which the library would take for
        one."""
        if CONTRACT == "transcribe/1":
            from mlx_audio.stt.utils import load
        else:
            from mlx_audio.tts.utils import load
        model = load(folder, model_type=FACTS["family"])
        if hasattr(model, "repo_id") and FACTS.get("repo"):  # where a family that fetches a missing voice by name looks for it
            model.repo_id = FACTS["repo"]
        return model

    def _clip(self, path):
        """The voice clip as the model wants it: its path for a model that reads the file itself, else the samples at
        the model's rate (as mlx-audio's own generate does)."""
        from mlx_audio.tts import generate as G

        if getattr(G, "_model_preserves_ref_audio_paths", lambda m: False)(self.model):
            return path
        return G.load_audio(path, sample_rate=self.model.sample_rate, volume_normalize=getattr(self.model, "model_type", "") == "spark")

    def run_item(self, op, item, options, progress):
        if op.startswith("transcribe"):
            return self.transcribe(item, progress)
        settings = S.settings_of(self.hooks, self.load_options, options)
        try:
            if op in self.hooks.ops:
                return S.op(self.hooks, op, self.model, item, settings, self.path(item["out"]), progress, **self._how())
            return S.line(self.hooks, self.model, item, settings, self.path(item["out"]), progress, **self._how())
        except S.Invalid as e:
            raise WorkerError("invalid", str(e)) from None
        except S.LineFailed as e:
            raise WorkerError("failed", str(e), {"reason": e.reason}) from None

    def run_items(self, op, items, options, progress):
        """Several lines: those of one take share the decode steps when the adapter can (speak_together), a batch at a
        time; the rest as run_item makes them. One result or exception per item."""
        if op != "speak/1":
            return [self._one(op, it, options, progress) for it in items]
        settings = S.settings_of(self.hooks, self.load_options, options)
        batch = max(1, int((options or {}).get("batch") or self.batch_size(op)))
        got = S.lines(self.hooks, self.model, items, settings, batch, progress, stops_run=self._stops_run, **self._how())
        return [WorkerError("invalid", str(x)) if isinstance(x, S.Invalid) else
                WorkerError("failed", str(x), {"reason": x.reason}) if isinstance(x, S.LineFailed) else x for x in got]

    def _one(self, op, item, options, progress):
        try:
            return self.run_item(op, item, options, progress)
        except Exception as ex:  # noqa: BLE001 - one item's failure is its own result
            if self._stops_run(ex):
                raise
            return ex

    def _how(self):
        return {"path": self.path, "release": self.release, "publish": self.publish}

    def release(self):
        import gc

        gc.collect()
        mx = sys.modules.get("mlx.core")
        if mx is not None:
            mx.clear_cache()

    def publish(self, file, item):
        """A chosen take -> the item's output: moved as it is when it is already 16-bit at the manifest's rate, else read,
        resampled to that rate and written as 16-bit; the result's audio facts."""
        import numpy as np
        import soundfile as sf

        want = int(FACTS["sample_rate"])
        info = sf.info(file)
        if info.samplerate == want and info.subtype == "PCM_16" and info.channels == 1:
            out = self.path(item["out"])
            os.replace(file, out)
            return self.audio_facts(out, uri=item["out"])
        audio, rate = sf.read(file, dtype="float32", always_2d=False)
        audio = np.asarray(audio, dtype=np.float32).reshape(-1) if np.ndim(audio) == 1 else np.asarray(audio, dtype=np.float32).mean(axis=1)
        if rate != want:
            from math import gcd

            from scipy.signal import resample_poly

            g = gcd(rate, want)
            audio = resample_poly(audio, want // g, rate // g).astype(np.float32)
        return self.write_audio(item, audio, want)

    def transcribe(self, item, progress):
        import mlx.core as mx
        from _vs_worker import path

        audio = path(item.get("audio") or "")
        if not audio or not os.path.isfile(audio):
            raise WorkerError("invalid", "There is no recording to transcribe.")
        times = item.get("times", True) is not False
        words = times and item.get("words", True) is not False
        kw, flags = {}, []
        if item.get("lang") and "language" in self.takes:
            kw["language"] = item["lang"]
        if words and "word_timestamps" in self.takes:
            kw["word_timestamps"] = True
        progress(0.1, "transcribing")
        try:
            got = self.model.generate(audio, **kw)
            if inspect.isgenerator(got):  # a family that answers in pieces: the last carries the whole
                got = list(got)
                got = got[-1] if got else None
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        finally:
            mx.clear_cache()
        text = str(getattr(got, "text", "") or "").strip()
        lang = getattr(got, "language", None)
        lang = lang if isinstance(lang, str) and 2 <= len(lang) <= 3 and lang.isalpha() else item.get("lang")
        segments = pieces(got) if times else []
        if not times:
            flags.append("untimed")
        elif not segments and text:  # no times of its own: the whole recording, never times made up
            segments = [{"start": 0.0, "end": duration(audio), "text": text, "words": []}]
        if times and words and not any(x["words"] for x in segments):
            flags.append("no_word_times")
        if times and not words:
            flags.append("words_not_requested")
            for x in segments:
                x["words"] = []
        if item.get("speakers"):
            flags.append("speakers_not_labelled")
        segments = [{"id": f"s{i + 1}", "speaker": None, **x} for i, x in enumerate(segments)]
        return {"lang": lang, "segments": segments, "text": text, "flags": flags}

    def default_lower(self, item, settings, *, ref_dur=None):
        """A line -> (SpeechRequest, report): the text; the first clip of voice.refs when the model clones (with its
        words when it takes them); else the voice voice.preset names, the `voice` setting or the family's default;
        direction.style_text as the instruction; the language's code. One take, at the item's seed."""
        text = (item.get("text") or "").strip()
        kw, applied, dropped, native = {"text": text}, [], [], {}
        refs = (item.get("voice") or {}).get("refs") or []
        if refs and "ref_audio" in self.takes:
            kw["ref_audio"] = self._clip(refs[0]["audio"])
            if "ref_text" in self.takes and (refs[0].get("text") or "").strip():
                kw["ref_text"] = refs[0]["text"].strip()
        else:
            if refs:
                dropped.append("voice.refs")
            voice = (item.get("voice") or {}).get("preset") or settings.get("voice") or FACTS.get("default_voice")
            if voice and "voice" in self.takes:
                kw["voice"] = native["voice"] = voice
        d = item.get("direction") or {}
        words = (d.get("style_text") or "").strip()
        if words and "instruct" in self.takes:
            kw["instruct"] = native["instruct"] = words
            applied.append("style_text")
        code = (FACTS.get("langs") or {}).get(item.get("lang") or "")
        vl = FACTS.get("voice_langs") or {}  # a family whose voices' names begin with their language code (Kokoro's bf_emma: "b")
        if code and native.get("voice") and vl.get(native["voice"][:1]) == item.get("lang"):
            code = native["voice"][:1]
        if code and "lang_code" in self.takes:
            kw["lang_code"] = native["lang_code"] = code
        applied.append("takes")
        return S.SpeechRequest(text=text, params=kw, seeds=(int(item.get("seed") or 0),)), \
            {"applied": applied, "approximated": {}, "dropped": dropped, "native": native}

    def default_speak(self, model, request, seed, out, progress):
        """One take: the model's generate with the request's inputs at `seed`, its pieces joined, written to `out` as
        float samples at the rate the model made (publish converts it to the manifest's)."""
        import mlx.core as mx
        import numpy as np
        import soundfile as sf

        unknown = sorted(set(request.params) - self.takes - {"text"}) if not self.any_kw else []
        if unknown:
            raise WorkerError("failed", f"This model's generate does not take {unknown[0]}, which its lowering gave it.")
        mx.random.seed(int(seed))
        progress(0.1, "generating")
        parts, rate = [], 0
        try:
            for r in model.generate(**request.params):
                a = np.asarray(r.audio, dtype=np.float32).reshape(-1)
                if a.size:
                    parts.append(a)
                    rate = int(getattr(r, "sample_rate", 0) or 0) or rate
        except ImportError as e:
            raise WorkerError("failed", f"This model needs a package its environment does not have ({e.name or e}).") from None
        finally:
            mx.clear_cache()
        if not parts:
            raise WorkerError("failed", "The model made no audio for this line.")
        audio = np.concatenate(parts)
        rate = rate or int(getattr(model, "sample_rate", 0) or FACTS["sample_rate"])
        sf.write(out, audio, rate, subtype="FLOAT", format="WAV")
        return S.TakeResult(out, len(audio) / rate)


def espeak():
    """Show phonemizer (Kitten TTS speaks with it) the espeak-ng that espeakng-loader brings into the environment, as
    misaki (Kokoro's) does: a Mac has no espeak-ng of its own. Nothing when either package is not there."""
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
    except ImportError:
        return
    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    EspeakWrapper.set_data_path(espeakng_loader.get_data_path())


def _get(x, key, default=None):
    return x.get(key, default) if isinstance(x, dict) else getattr(x, key, default)


def _time(v) -> float:
    try:
        return max(0.0, round(float(v), 3))
    except (TypeError, ValueError):
        return 0.0


def pieces(got) -> list:
    """The timed pieces of a transcription as the contract has them: [{start, end, text, words}], from the
    segments a family gives (dicts, each perhaps with its words) or its sentences with their tokens (made into words:
    a token that begins with a space, or the first, begins one). [] when it gives no times."""
    out = []
    for seg in _get(got, "segments") or _get(got, "sentences") or []:
        start, end, text = _get(seg, "start"), _get(seg, "end"), str(_get(seg, "text", "") or "").strip()
        if start is None or end is None or not text:
            continue
        words = []
        for w in _get(seg, "words") or []:
            t = str(_get(w, "word", None) or _get(w, "text", "") or "").strip()
            if t and _get(w, "start") is not None and _get(w, "end") is not None:
                words.append({"start": _time(_get(w, "start")), "end": _time(_get(w, "end")), "text": t})
        if not words:
            for tok in _get(seg, "tokens") or []:
                t = str(_get(tok, "text", "") or "")
                if _get(tok, "start") is None or _get(tok, "end") is None or not t.strip():
                    continue
                if not words or t[:1].isspace():
                    words.append({"start": _time(_get(tok, "start")), "end": _time(_get(tok, "end")), "text": t.strip()})
                else:
                    words[-1]["text"] += t.strip()
                    words[-1]["end"] = _time(_get(tok, "end"))
        out.append({"start": _time(start), "end": max(_time(start), _time(end)), "text": text, "words": words})
    return out


def duration(audio) -> float:
    """The recording's length in seconds (0 when it cannot be read)."""
    try:
        import soundfile as sf

        return round(sf.info(audio).duration, 3)
    except Exception:  # noqa: BLE001 - a length is a nicety here
        return 0.0


if __name__ == "__main__":
    HubSpeech().serve()
