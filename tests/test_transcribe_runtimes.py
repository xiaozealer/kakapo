"""Two transcription runtimes (docs/design/RUNTIMES.md): transcribe.cpp, whose GGUF models are listed from its own
catalog and loaded in-process through its Python bindings, and faster-whisper, Whisper in CTranslate2's format, for
the NVIDIA build only. Hugging Face, the libraries and the GPU are stand-ins here: no model is loaded."""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest import mock

from kakapo import config, hub
from kakapo.runtime import lockfiles
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from tests.test_hub import MAC, SHA, WHISPER, Hub
from tests.test_plugin_setup import HAVE_TOML

TC = "kakapo.transcribe-cpp"
FW = "kakapo.faster-whisper"
LINUX = "linux-x86_64"
V3 = "handy-computer/parakeet-tdt-0.6b-v3-gguf"
QUANTS = ("F32", "F16", "Q8_0", "Q6_K", "Q5_K_M", "Q4_K_M")
PARAKEET = {"id": V3, "sha": SHA, "gated": False, "library_name": "transcribe.cpp", "pipeline_tag": "automatic-speech-recognition",
            "tags": ["transcribe.cpp", "gguf", "license:cc-by-4.0"], "downloads": 980045,
            "siblings": [{"rfilename": f"parakeet-tdt-0.6b-v3-{q}.gguf", "size": s} for q, s in zip(QUANTS, (2_508_435_616, 1_255_869_856, 739_508_576, 1, 1, 1))]
            + [{"rfilename": "README.md", "size": 1}, {"rfilename": "LICENSE", "size": 1}]}


def ct2(rid, downloads=100, config=None, library="ctranslate2"):
    """A Whisper converted for CTranslate2, as Hugging Face's API describes it (its listing gives no config)."""
    return {"id": rid, "sha": SHA, "downloads": downloads, "private": False, "gated": False, "library_name": library,
            "pipeline_tag": "automatic-speech-recognition", "tags": [library, "audio", "automatic-speech-recognition", "license:mit"],
            "config": config or {}, "cardData": {"license": "mit", "language": ["en", "zh", "de"]},
            "siblings": [{"rfilename": f, "size": 480_000_000 if f == "model.bin" else 1000}
                         for f in ("README.md", "config.json", "model.bin", "tokenizer.json", "vocabulary.txt")]}


SYSTRAN = ct2("Systran/faster-whisper-small", downloads=8_810_260)
KOTOBA = ct2("someone/kotoba-asr-v2-faster", config={"alignment_heads": [[1, 2]], "lang_ids": [50259], "suppress_ids": []})


def worker_module(rid, folder, family, **facts):
    """The runtime's worker.py, imported as it is started for a model (its model.json in `folder`)."""
    import importlib.util

    (folder / "model.json").write_text(json.dumps({"family": family, "contract": "transcribe/1", "takes": {}, **facts}))
    rt = rg.BUNDLED / rid
    argv, sys.argv = sys.argv, ["worker.py", "--model", str(folder)]
    sys.path.insert(0, str(rt))
    try:
        spec = importlib.util.spec_from_file_location(f"_{rid.split('.')[1].replace('-', '_')}_worker", rt / "worker.py")
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
    finally:
        sys.argv = argv
        sys.path.remove(str(rt))
    return w


def nothing(f=None, s=None):
    return None


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class TranscribeCppRuntime(unittest.TestCase):
    """transcribe.cpp lists its models: each is one GGUF of a handy-computer/<name>-gguf repository, as its catalog says."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)
        self.rt = hub.Runtime(self.bundled.get(TC))

    def test_it_lists_transcription_models_for_a_mac_and_an_nvidia_gpu(self):
        m = mf.load(rg.BUNDLED / TC)
        self.assertEqual(mf.folder_problems(m, rg.BUNDLED / TC), [])
        self.assertEqual([(x.task, x.contract, x.library, x.listed) for x in m.runtime.search],
                         [("listening", "transcribe/1", "transcribe.cpp", True)])
        self.assertEqual([(v.name, v.backend, v.platforms, v.lock) for v in m.variants],
                         [("metal", "cpu", (MAC,), "locks/all.txt"), ("vulkan", "cuda", (LINUX, "windows-x86_64"), "locks/all.txt")])
        self.assertEqual(self.rt.label, f"transcribe.cpp {m.version}")
        fams = self.rt.families("transcribe/1")
        self.assertGreater(len(fams), 60)
        for k, v in fams.items():  # one file of its repository, which is the model's name
            self.assertTrue(v["ref"] == v["repo"] and v["repo"].startswith("handy-computer/") and v["files"] == [v["path"]], k)
            self.assertTrue(v["path"].endswith(".gguf") and v["arch"], k)
        for arch in ("parakeet", "canary", "qwen3_asr", "whisper", "cohere_asr", "voxtral", "sensevoice", "moonshine", "gigaam", "granite_speech"):
            self.assertIn(arch, {v["arch"] for v in fams.values()})
        self.assertNotIn("silero-vad-v6.2", fams)  # voice activity, diarization, language ID: not transcription
        self.assertNotIn("diar_streaming_sortformer_4spk-v2.1", fams)
        self.assertEqual(fams["parakeet-tdt-0.6b-v3"]["path"], "parakeet-tdt-0.6b-v3-Q8_0.gguf")
        self.assertTrue(fams["parakeet-tdt-0.6b-v3"]["words"])  # its tokens' times
        self.assertFalse(fams["whisper-large-v3"]["words"])  # its segments' only
        self.assertTrue(fams["Voxtral-Small-24B-2507".lower()]["path"].endswith("Q4_K_M.gguf"))  # 24B: the smaller file
        for system in (MAC, LINUX, "windows-x86_64"):
            self.assertIn("transcribe-cpp-native==0.6.0", lockfiles.here((rg.BUNDLED / TC / "locks" / "all.txt").read_text(), system, "3.13"))

    def test_a_search_asks_hugging_face_nothing_for_its_models(self):
        h = Hub(listing=[PARAKEET])  # what another runtime's search may find: transcribe.cpp's repository, as its own row
        rows = hub.search("parakeet tdt 0.6b v3", task="listening", get=h, platform=MAC, registry=self.bundled)
        mine = [r for r in rows if r["runtime"] == TC]
        self.assertEqual([(r["repo"], r["family"], r["runs"]) for r in mine], [(V3, "parakeet-tdt-0.6b-v3", True)])
        self.assertEqual([r["repo"] for r in rows].count(V3), 1)  # not also as mlx-audio's or transformers' refusal
        self.assertEqual(mine[0]["url"], f"{hub.HF}/{V3}")
        page = hub.search(f"https://huggingface.co/{V3}", task="listening", get=Hub(), platform=MAC, registry=self.bundled)
        self.assertEqual([(r["runtime"], r["family"]) for r in page], [(TC, "parakeet-tdt-0.6b-v3")])
        linux = hub.search("parakeet tdt 0.6b v3", task="listening", get=Hub(listing=[]), platform=LINUX, registry=self.bundled)
        self.assertTrue(next(r for r in linux if r["runtime"] == TC)["runs"])  # the NVIDIA build runs it too

    def test_a_model_is_its_one_file_and_runs_in_the_runtimes_environment(self):
        f = hub.inspect(V3, get=Hub(PARAKEET), platform=MAC, task="listening", registry=self.bundled)
        self.assertEqual((f["runtime_id"], f["family"], f["contract"], f["takes"]), (TC, "parakeet-tdt-0.6b-v3", "transcribe/1", {"lang": True, "words": True}))
        self.assertEqual((f["repo"], f["revision"], f["only"], f["path"], f["size_mb"]), (V3, SHA, ["parakeet-tdt-0.6b-v3-Q8_0.gguf"], "parakeet-tdt-0.6b-v3-Q8_0.gguf", 740))
        self.assertEqual((f["licence"], f["licence_answers"]["commercial_use"]), ("CC-BY-4.0", "yes"))
        self.assertEqual(f["languages"], ["en"])  # the studio's two among its 25
        folder = hub.make(f, self.tmp / "plugins" / f["id"])
        m = mf.load(folder)
        self.assertEqual([(v.name, v.backend) for v in m.variants], [("metal", "cpu"), ("vulkan", "cuda")])
        self.assertEqual(m.variants[0].weights[0].only, ("parakeet-tdt-0.6b-v3-Q8_0.gguf",))
        self.assertTrue(m.op("transcribe/1").untimed)
        self.assertEqual(json.loads((folder / "model.json").read_text())["path"], "parakeet-tdt-0.6b-v3-Q8_0.gguf")
        mac = rg.Registry(backend="mlx", platform=MAC, installed=self.tmp / "plugins").get(f["id"])
        self.assertEqual((mac.variant.name, mac.variant.lock), ("metal", "locks/all.txt"))
        self.assertEqual(mac.command("py")[1:], [str(rg.BUNDLED / TC / "worker.py"), "--model", mac.folder])
        nvidia = rg.Registry(backend="cuda", platform=LINUX, installed=self.tmp / "plugins").get(f["id"])
        self.assertEqual((nvidia.variant.name, nvidia.variant.lock), ("vulkan", "locks/all.txt"))

    def test_a_licence_a_program_cannot_answer_is_left_conditional(self):
        fams = self.rt.families("transcribe/1")
        self.assertEqual(fams["canary-1b"]["commercial"], "no")  # CC-BY-NC-4.0
        self.assertNotIn("commercial", fams["sensevoice-small"])  # FunASR's own licence: for a person to read
        j = next(r for r in hub.search("canary-1b", task="listening", get=Hub(listing=[]), platform=MAC, registry=self.bundled) if r["family"] == "canary-1b")
        self.assertTrue(any("does not allow commercial use" in n["en"] for n in j["notes"]))

    def test_the_families_file_is_what_the_script_writes(self):
        scripts = str(rg.BUNDLED.parents[2] / "scripts")
        sys.path.insert(0, scripts)
        self.addCleanup(sys.path.remove, scripts)
        import hub_families_transcribecpp as gen

        from kakapo.runtime.manifest import tomllib

        rec = {"variant": "x-asr", "family": "x", "display_name": "X ASR", "license": {"spdx": "other", "display": "X Licence", "link": "https://x/l"},
               "upstream_repo": "o/x", "published_repo": "handy-computer/x-asr-gguf", "languages": ["en-US", "de-DE"], "max_audio_s": 30.0,
               "capabilities": {"transcribe": {"supported": True}, "timestamps": {"supported": True, "granularities": ["segment", "word"]}},
               "downloads": [{"quant": "F16", "filename": "x-F16.gguf", "size_bytes": 2}, {"quant": "Q8_0", "filename": "x-Q8_0.gguf", "size_bytes": 1}]}
        row = gen.row(rec)
        self.assertEqual((row["path"], row["arch"], row["options"], row["words"], row["times"], row["most_s"], row["lang_codes"]),
                         ("x-Q8_0.gguf", "x", ["language"], True, "word", 30.0, {"en": "en-US", "de": "de-DE"}))
        self.assertNotIn("commercial", row)
        self.assertEqual(tomllib.loads(gen.toml({"x-asr": row}, "9"))["transcribe"]["x-asr"], row)  # written as it reads back
        self.assertIsNone(gen.row({**rec, "role": "vad"}))
        self.assertIsNone(gen.row({**rec, "published_repo": None}))
        written = tomllib.loads((rg.BUNDLED / TC / "families.toml").read_text())
        self.assertEqual(written["version"], mf.load(rg.BUNDLED / TC).version)


def fake_transcribe_cpp(answer, langs=(), max_audio_ms=0):
    """transcribe_cpp as its worker uses it: a Model whose sessions answer `answer(pcm, language, timestamps)`."""
    tc = types.ModuleType("transcribe_cpp")

    class TranscribeError(Exception):
        pass

    class OutputTruncated(TranscribeError):
        partial_result = None

    class Session:
        def __init__(self):
            self.calls, self.cancelled = [], 0

        def run(self, pcm, language=None, timestamps="auto"):
            self.calls.append((len(pcm), language, timestamps))
            return answer(self, pcm, language, timestamps)

        def cancel(self):
            self.cancelled += 1

    class Model:
        arch, backend = "parakeet", "metal"

        def __init__(self, path):
            tc.loaded = path
            self.capabilities = N(languages=tuple(langs), max_audio_ms=max_audio_ms)

        def session(self):
            tc.session = Session()
            return tc.session

    tc.Model, tc.TranscribeError, tc.OutputTruncated = Model, TranscribeError, OutputTruncated
    return tc


def result(text, kind="none", segments=(), words=(), tokens=(), language="en"):
    return N(text=text, language=language, timestamp_kind=kind, segments=tuple(segments), words=tuple(words), tokens=tuple(tokens))


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class TranscribeCppWorker(unittest.TestCase):
    """The worker loads the model's GGUF through the bindings and makes the contract's answer of what the model gives."""

    def load(self, family, answer, langs=(), max_audio_ms=0, seconds=2.0):
        import numpy as np
        import soundfile as sf

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "model").mkdir()
        row = hub.Runtime(rg.load(installed=False).get(TC)).families("transcribe/1")[family]
        w = worker_module(TC, tmp / "model", family, path=row["path"])
        (tmp / "main").mkdir()
        (tmp / "main" / row["path"]).write_bytes(b"GGUF")
        self.tc = fake_transcribe_cpp(answer, langs, max_audio_ms)
        x = w.TranscribeCpp()
        x._weights = {"main": str(tmp / "main")}
        with mock.patch.dict(sys.modules, {"transcribe_cpp": self.tc}):
            got = x.load(x._weights, "", str(tmp), {}, nothing)
        self.assertEqual(self.tc.loaded, str(tmp / "main" / row["path"]))
        self.assertEqual(got["backend"], "metal")
        t = np.linspace(0, seconds, int(16000 * seconds), endpoint=False)
        y = (0.1 * np.sin(2 * np.pi * 220 * t)).astype("float32")
        sf.write(tmp / "in.wav", np.stack([y, y], axis=1), 16000)  # two channels: one is sent
        self.audio = str(tmp / "in.wav")
        return w, x

    def test_tokens_made_words_and_words_made_sentences(self):  # Parakeet's: token times, no segments of its own
        toks = [N(text=" Hel", t0_ms=100, t1_ms=200, word_index=0), N(text="lo", t0_ms=200, t1_ms=400, word_index=0),
                N(text=" there.", t0_ms=500, t1_ms=900, word_index=1), N(text=" Again", t0_ms=1200, t1_ms=1500, word_index=2)]
        w, x = self.load("parakeet-tdt-0.6b-v3", lambda s, pcm, lang, ts: result("Hello there. Again", "token", tokens=toks))
        r = x.run_item("transcribe/1", {"key": "a", "audio": self.audio, "lang": "en"}, {}, nothing)
        self.assertEqual(self.tc.session.calls, [(32000, "en", "auto")])  # 16 kHz, one channel; the hint it takes
        self.assertEqual([(s["id"], s["start"], s["end"], s["text"]) for s in r["segments"]], [("s1", 0.1, 0.9, "Hello there."), ("s2", 1.2, 1.5, "Again")])
        self.assertEqual(r["segments"][0]["words"], [{"start": 0.1, "end": 0.4, "text": "Hello"}, {"start": 0.5, "end": 0.9, "text": "there."}])
        self.assertEqual((r["text"], r["lang"], r["flags"]), ("Hello there. Again", "en", []))

    def test_segments_without_words_say_so(self):  # Whisper's: segment times only
        segs = [N(text=" Hello there.", t0_ms=0, t1_ms=1200), N(text=" Again.", t0_ms=1300, t1_ms=1900)]
        w, x = self.load("whisper-large-v3", lambda s, pcm, lang, ts: result(" Hello there. Again.", "segment", segments=segs, language="en"))
        r = x.run_item("transcribe/1", {"key": "a", "audio": self.audio, "lang": None}, {}, nothing)
        self.assertEqual(self.tc.session.calls[0][1], None)  # no language: it finds it
        self.assertEqual([(s["start"], s["end"], s["text"], s["words"]) for s in r["segments"]], [(0.0, 1.2, "Hello there.", []), (1.3, 1.9, "Again.", [])])
        self.assertEqual((r["lang"], r["flags"]), ("en", ["no_word_times"]))
        r = x.run_item("transcribe/1", {"key": "b", "audio": self.audio, "times": False}, {}, nothing)
        self.assertEqual((r["segments"], r["flags"], r["text"]), ([], ["untimed"], "Hello there. Again."))
        self.assertEqual(self.tc.session.calls[-1][2], "none")

    def test_a_long_recording_goes_in_pieces_at_quiet_places_and_keeps_its_times(self):
        # a model that takes 2 s at once and gives no times (Canary's kind): each piece is one segment, at its place
        w, x = self.load("canary-180m-flash", lambda s, pcm, lang, ts: result(f"part {len(s.calls)}"), max_audio_ms=2000, seconds=5.0)
        r = x.run_item("transcribe/1", {"key": "a", "audio": self.audio, "lang": "de"}, {}, nothing)
        sizes = [c[0] for c in self.tc.session.calls]
        self.assertEqual(sum(sizes), 80000)
        self.assertTrue(len(sizes) >= 3 and all(n <= 0.9 * 2 * 16000 for n in sizes), sizes)
        self.assertEqual([s["text"] for s in r["segments"]], [f"part {i + 1}" for i in range(len(sizes))])
        self.assertEqual(r["segments"][1]["start"], round(sizes[0] / 16000, 3))
        self.assertEqual(r["segments"][-1]["end"], 5.0)
        self.assertEqual(r["text"], " ".join(f"part {i + 1}" for i in range(len(sizes))))
        self.assertEqual(r["flags"], ["no_word_times"])
        self.assertEqual(self.tc.session.calls[0][1], "de")
        y = __import__("numpy").ones(16000 * 5, dtype="float32")
        y[16000 * 1 + 8000:16000 * 1 + 9600] = 0  # a silence 1.5 s in: the first piece ends in it
        self.assertEqual(w.cuts(y, 2.0)[0], (0, 16000 + 8000 + 800))

    def test_the_language_in_the_spelling_the_model_advertises(self):
        w, x = self.load("parakeet-tdt-0.6b-v3", lambda s, pcm, lang, ts: result("Hallo"), langs=("en-US", "de-DE"))
        self.assertEqual((x.hint("de"), x.hint("en"), x.hint("ja")), ("de-DE", "en-US", None))  # one it does not know: it finds it
        self.assertEqual(w.code("en-US"), "en")

    def test_a_cancel_asks_the_library_to_stop(self):
        import threading

        gate = threading.Event()
        w, x = self.load("parakeet-tdt-0.6b-v3", lambda s, pcm, lang, ts: gate.wait(5) and result("late"))
        cancelled = sys.modules[w.WorkerError.__module__].Cancelled
        calls = []

        def progress(f=None, s=None):
            calls.append(s)
            if len(calls) > 2:
                gate.set()
                raise cancelled()

        with self.assertRaises(cancelled):
            x.run_item("transcribe/1", {"key": "a", "audio": self.audio}, {}, progress)
        self.assertEqual(self.tc.session.cancelled, 1)

    def test_a_transcript_the_model_stopped_is_kept_and_flagged(self):
        def stopped(s, pcm, lang, ts):
            e = self.tc.OutputTruncated("out of room")
            e.partial_result = result("as far as it went")
            raise e

        w, x = self.load("qwen3-asr-1.7b", stopped)
        r = x.run_item("transcribe/1", {"key": "a", "audio": self.audio}, {}, nothing)
        self.assertEqual((r["text"], r["flags"]), ("as far as it went", ["cut_short", "no_word_times"]))
        w2, y = self.load("qwen3-asr-1.7b", lambda s, pcm, lang, ts: (_ for _ in ()).throw(self.tc.TranscribeError("unsupported language")))
        with self.assertRaises(w2.WorkerError) as e:
            y.run_item("transcribe/1", {"key": "a", "audio": self.audio}, {}, nothing)
        self.assertIn("unsupported language", str(e.exception))

    def test_a_missing_file_is_said_before_the_library_is_asked(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        w = worker_module(TC, tmp, "whisper-tiny", path="whisper-tiny-Q8_0.gguf")
        x = w.TranscribeCpp()
        (tmp / "main").mkdir()
        x._weights = {"main": str(tmp / "main")}
        with self.assertRaises(w.WorkerError) as e:
            x.load(x._weights, "", str(tmp), {}, nothing)
        self.assertIn("not in its download", str(e.exception))


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class FasterWhisperRuntime(unittest.TestCase):
    """faster-whisper runs CTranslate2's Whisper on an NVIDIA GPU; a Mac is told, in one sentence, what runs it there."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)
        self.rt = hub.Runtime(self.bundled.get(FW))

    def test_it_has_a_build_for_each_system_but_the_mac(self):
        m = mf.load(rg.BUNDLED / FW)
        self.assertEqual(mf.folder_problems(m, rg.BUNDLED / FW), [])
        self.assertEqual([(v.name, v.backend, v.platforms) for v in m.variants],
                         [("cuda", "cuda", (LINUX, "windows-x86_64")), ("cpu", "cpu", (LINUX, "windows-x86_64"))])
        self.assertEqual([(v.name, v.platforms) for x in m.variants if (v := x.released())], [("cuda", (LINUX,))])  # the others have not been heard yet
        self.assertNotIn("nvidia-", (rg.BUNDLED / FW / "locks" / "cpu.txt").read_text())
        self.assertEqual([(x.task, x.library, x.contract, x.listed) for x in m.runtime.search], [("listening", "ctranslate2", "transcribe/1", False)])
        lock = (rg.BUNDLED / FW / "locks" / "cuda.txt").read_text()
        for pin in ("faster-whisper==1.2.1", "ctranslate2==", "nvidia-cublas-cu12==", "nvidia-cudnn-cu12==9."):
            self.assertIn(pin, lock)

    def test_on_a_mac_it_says_what_runs_whisper_there(self):
        j = hub.judge(SYSTRAN, self.rt, platform=MAC, task="listening")
        self.assertFalse(j["runs"])
        self.assertIn("does not run on a Mac", j["why"]["en"])
        self.assertIn("mlx-audio and transformers", j["why"]["en"])
        self.assertIn("mlx-audio", j["why"]["zh"])
        elsewhere = hub.judge(SYSTRAN, self.rt, platform="linux-aarch64", task="listening")["why"]["en"]
        self.assertIn("Available builds", elsewhere)  # what a Mac should use instead is no help there
        self.assertNotIn("mlx-audio", elsewhere)
        rows = hub.search("whisper", task="listening", get=Hub(SYSTRAN, WHISPER), platform=MAC, registry=self.bundled)
        by = {r["repo"]: r for r in rows}
        self.assertEqual((by[WHISPER["id"]]["runs"], by[WHISPER["id"]]["runtime"]), (True, "kakapo.mlx-audio"))
        self.assertEqual((by[SYSTRAN["id"]]["runs"], by[SYSTRAN["id"]]["runtime"]), (False, FW))  # its own sentence, not mlx-audio's
        self.assertIn("does not run on a Mac", by[SYSTRAN["id"]]["why"]["en"])
        with self.assertRaises(hub.HubError) as e:
            hub.inspect(SYSTRAN["id"], get=Hub(SYSTRAN), platform=MAC, task="listening", registry=self.bundled)
        self.assertIn("mlx-audio and transformers", str(e.exception))

    def test_on_linux_a_ctranslate2_whisper_is_added_by_its_name_or_its_config(self):
        j = hub.judge(SYSTRAN, self.rt, platform=LINUX, task="listening")
        self.assertEqual((j["runs"], j["family"]), (True, "whisper"))
        self.assertTrue(hub.judge(ct2("Systran/faster-distil-whisper-large-v3"), self.rt, platform=LINUX, task="listening")["runs"])
        self.assertFalse(hub.judge(ct2("someone/nllb-200-ct2"), self.rt, platform=LINUX, task="listening")["runs"])  # not a Whisper
        self.assertFalse(hub.judge(dict(WHISPER, library_name="mlx"), self.rt, platform=LINUX, task="listening")["runs"])  # MLX weights
        f = hub.inspect(KOTOBA["id"], get=Hub(KOTOBA), platform=LINUX, task="listening", registry=self.bundled)  # its config.json says it
        self.assertEqual((f["runtime_id"], f["family"], f["takes"], f["size_mb"]), (FW, "whisper", {"lang": True, "words": True}, 480))
        folder = hub.make(f, self.tmp / "plugins" / f["id"])
        m = mf.load(folder)
        self.assertEqual([(v.name, v.backend) for v in m.variants], [("cuda", "cuda"), ("cpu", "cpu")])
        self.assertIn("with the time of each word", m.about.en)
        for gpu, build in ((("cuda", "cpu"), "cuda"), (("cpu",), "cpu")):  # with an NVIDIA GPU, and without
            with mock.patch.object(config, "host_backends", return_value=gpu), mock.patch("kakapo.runtime.manifest.current_platform", return_value=LINUX):
                p = rg.Registry(backend="cuda", platform=LINUX, installed=self.tmp / "plugins").get(f["id"])
            self.assertEqual((p.variant.name, p.variant.lock), (build, f"locks/{build}.txt"))
        self.assertEqual(p.command("py")[1:], [str(rg.BUNDLED / FW / "worker.py"), "--model", p.folder])


class FakeWhisper:
    """faster_whisper.WhisperModel as the worker uses it: transcribe() gives its segments one at a time."""

    def __init__(self, segments, language="en"):
        self.segments, self.language, self.calls, self.given = segments, language, [], 0

    def transcribe(self, audio, **kw):
        self.calls.append((len(audio), kw))

        def gen():
            for s in self.segments:
                self.given += 1
                yield s

        return gen(), N(language=self.language)


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class FasterWhisperWorker(unittest.TestCase):
    def setUp(self):
        import numpy as np
        import soundfile as sf

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "model").mkdir()
        self.w = worker_module(FW, self.tmp / "model", "whisper")
        sf.write(self.tmp / "in.wav", np.zeros(44100 * 3, dtype="float32"), 44100)
        self.audio = str(self.tmp / "in.wav")
        words = [N(word=" Hello", start=0.0, end=0.5, probability=0.9), N(word=" there.", start=0.5, end=1.2, probability=0.9)]
        self.segs = [N(start=0.0, end=1.2, text=" Hello there.", words=words), N(start=1.5, end=2.5, text=" Again.", words=[N(word=" Again.", start=1.5, end=2.4)])]

    def test_segments_with_their_words_in_seconds(self):
        x = self.w.FasterWhisper()
        x.model = FakeWhisper(self.segs)
        r = x.run_item("transcribe/1", {"key": "a", "audio": self.audio, "lang": "en"}, {}, nothing)
        n, kw = x.model.calls[0]
        self.assertEqual((n, kw["language"], kw["word_timestamps"]), (48000, "en", True))  # 16 kHz, one channel
        self.assertEqual([(s["id"], s["start"], s["end"], s["text"]) for s in r["segments"]], [("s1", 0.0, 1.2, "Hello there."), ("s2", 1.5, 2.5, "Again.")])
        self.assertEqual(r["segments"][0]["words"], [{"start": 0.0, "end": 0.5, "text": "Hello"}, {"start": 0.5, "end": 1.2, "text": "there."}])
        self.assertEqual((r["text"], r["lang"], r["flags"]), ("Hello there. Again.", "en", []))
        r = x.run_item("transcribe/1", {"key": "b", "audio": self.audio, "words": False, "lang": None}, {}, nothing)
        self.assertEqual((x.model.calls[-1][1]["word_timestamps"], x.model.calls[-1][1]["language"]), (False, None))
        self.assertEqual((r["segments"][0]["words"], r["flags"]), ([], ["words_not_requested"]))
        r = x.run_item("transcribe/1", {"key": "c", "audio": self.audio, "times": False}, {}, nothing)
        self.assertEqual((r["segments"], r["flags"], r["text"]), ([], ["untimed"], "Hello there. Again."))

    def test_a_cancel_stops_between_two_segments(self):
        x = self.w.FasterWhisper()
        x.model = FakeWhisper(self.segs)
        cancelled = sys.modules[self.w.WorkerError.__module__].Cancelled
        calls = []

        def progress(f=None, s=None):
            calls.append(f)
            if len(calls) > 1:
                raise cancelled()

        with self.assertRaises(cancelled):
            x.run_item("transcribe/1", {"key": "a", "audio": self.audio}, {}, progress)
        self.assertEqual(x.model.given, 1)  # the second segment was never decoded

    def test_a_mac_is_refused_at_load(self):
        x = self.w.FasterWhisper()
        with mock.patch.object(sys, "platform", "darwin"), self.assertRaises(self.w.WorkerError) as e:
            x.load({}, "", str(self.tmp), {}, nothing)
        self.assertIn("does not run on a Mac", str(e.exception))

    def test_the_build_says_where_it_runs(self):
        fake = mock.Mock()
        for variant, where in (("cuda", "cuda"), ("cpu", "cpu")):
            x = self.w.FasterWhisper()
            x.variant, x.weights_dir = variant, lambda name: "weights"
            with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(sys.modules, {"faster_whisper": fake}):
                self.assertEqual(x.load({}, "", str(self.tmp), {}, nothing)["device"], where)
            self.assertEqual(fake.WhisperModel.call_args.kwargs["device"], where)

    def test_nvidias_windows_libraries_are_on_the_path(self):
        folder = self.tmp / "site" / "nvidia" / "cublas" / "bin"
        folder.mkdir(parents=True)
        with mock.patch.dict(os.environ, {"PATH": "before"}), mock.patch.object(os, "add_dll_directory", create=True) as add:
            self.assertEqual(self.w.windows_libraries([str(self.tmp / "site")]), [str(folder)])
            self.assertEqual(os.environ["PATH"], os.pathsep.join([str(folder), "before"]))
        add.assert_called_once_with(str(folder))

    def test_nvidias_libraries_are_put_where_the_loader_looks(self):
        site = self.tmp / "site"
        for name in ("cublas", "cudnn"):
            (site / "nvidia" / name / "lib").mkdir(parents=True)
        got = self.w.cuda_library_path({"LD_LIBRARY_PATH": "/opt/x"}, [str(site)])
        self.assertEqual(got.split(":"), [str(site / "nvidia/cublas/lib"), str(site / "nvidia/cudnn/lib"), "/opt/x"])
        self.assertIsNone(self.w.cuda_library_path({"LD_LIBRARY_PATH": got}, [str(site)]))  # already there: not started again
        self.assertIsNone(self.w.cuda_library_path({}, [str(self.tmp / "none")]))


if __name__ == "__main__":
    unittest.main()
