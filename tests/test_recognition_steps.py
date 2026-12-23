"""The line check's recogniser, voiceprints and untimed text made only by the recognition plugins' workers
(services/steps.py, the "judge", "voiceprint" and "asr" steps): Paraformer-zh and CAM++ in plugins/funasr.paraformer-zh,
Qwen3-ASR in plugins/qwen.qwen3-asr. Each caller asks the plugin whose manifest promises the step; when there is none
or its worker cannot start, the job fails with the user's sentence (speech_models.Unready). The shipped Paraformer
worker runs with its stand-in model (tests/plugins_audio/paraformer_standin.py); no model is loaded."""
import ast
import importlib.util
import math
import os
import shutil
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import asr, speech_models
from kakapo.pipeline import bank
from kakapo.pipeline import transcribe as tr
from kakapo.runtime import manifest as mf
from kakapo.runtime import protocol
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from kakapo.speech_models import Unready
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
PARAFORMER, QWEN = PLUGINS / "funasr.paraformer-zh", PLUGINS / "qwen.qwen3-asr"
STANDIN = ROOT / "tests" / "plugins_audio" / "paraformer_standin.py"


def module(folder, name):
    """A module of a plugin folder, loaded by path (its folder first on sys.path, as the worker runs)."""
    sys.path.insert(0, str(folder))
    try:
        spec = importlib.util.spec_from_file_location("vs_plugin_" + folder.name.replace(".", "_").replace("-", "_") + "_" + name, folder / f"{name}.py")
        mod = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(folder))


def tone(path, secs=3.0, sr=16000, amp=0.3, freq=220.0):
    t = np.arange(int(secs * sr)) / sr
    sf.write(str(path), (amp * np.sin(2 * math.pi * freq * t) * (1 + 0.5 * np.sin(2 * math.pi * 1.3 * t))).astype(np.float32), sr,
             subtype="PCM_16")
    return str(path)


def net(w):
    """The stand-in CAM++ of paraformer_standin.py (windows [n, 150, 80] -> [n, 192])."""
    import torch

    return torch.cat([w.mean(1), w.std(1), w.amax(1)[:, :32]], dim=1)


class Plugin:
    """What steps.plugin gives, as far as the callers look at it."""

    def __init__(self, untimed=True, own_text=True, id="funasr.paraformer-zh", name="Paraformer-zh, CAM++"):
        self.id, self.name = id, name
        self.manifest = mock.Mock()
        self.manifest.op.return_value = mf.Op(contract="transcribe/1", untimed=untimed, own_text=own_text) if untimed is not None else None


def said(step):
    """What nowhere()'s steps.sentence says for a step."""
    return f"{steps.JOBS[step]} needs a model that is set up here, and none is: ..."


def nowhere():
    """steps as it is with no plugin for any step: plugin() None, run() never called, sentence() said()."""
    return mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), run=mock.Mock(side_effect=AssertionError("run")),
                               why_not=mock.Mock(return_value="not installed"), sentence=mock.Mock(side_effect=lambda step, needs=(): said(step)))


# ----- the plugin folders stand alone

def test_nothing_in_the_two_plugin_folders_imports_kakapo():
    for folder in (PARAFORMER, QWEN):
        files = sorted(folder.glob("*.py"))
        assert {"worker.py", "_vs_worker.py"} <= {f.name for f in files}
        for f in files:
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                assert not any(n == "kakapo" or n.startswith("kakapo.") for n in names), (f, names)
            assert "sys.path.insert(0, str(Path(__file__).resolve().parents[3]))" not in f.read_text(encoding="utf-8"), f


def test_the_plugins_read_audio_and_cut_words_as_the_studio_does():
    """The studio keeps what turns a worker's answer into its sentences (asr.char_times): the plugins' audio reading (the
    shim's read_audio, which both workers call) and word pattern must not drift from it."""
    import tempfile

    qa = module(QWEN, "qwen_asr")
    fm = module(PARAFORMER, "funasr_models")
    shim = module(QWEN, "_vs_worker")
    folder = Path(tempfile.mkdtemp())
    try:
        rng = np.random.RandomState(1)
        for rate, channels, subtype in ((44100, 2, "PCM_16"), (48000, 1, "FLOAT"), (16000, 1, "PCM_24"), (22050, 3, "PCM_16")):
            f = folder / f"{rate}-{channels}-{subtype}.wav"
            sf.write(str(f), (rng.rand(rate // 3, channels) - 0.5).astype(np.float32), rate, subtype=subtype)
            got, sr = shim.Worker().read_audio({"audio": str(f)}, sr=qa.SR, cut=False)
            want = asr.load_audio(str(f))
            assert sr == asr.SR and got.dtype == want.dtype and np.array_equal(got, want), f.name  # sample for sample
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert qa.SR == asr.SR == fm.SR
    assert qa.UNIT.pattern == asr.UNIT.pattern and qa.WORDCHAR.pattern == asr.WORDCHAR.pattern


def test_no_core_copy_of_the_models_is_left():
    for gone in ("kakapo.mlx_models.paraformer", "kakapo.mlx_models.utmos", "kakapo.mlx_models.ssl", "kakapo.tts.breeze_worker"):
        assert importlib.util.find_spec(gone) is None, gone
    for name in ("Recogniser", "recognise", "step_plugin", "command", "pieces", "clauses", "MODELS"):
        assert not hasattr(asr, name), name
    for name in ("direct_utmos", "patch_paraformer_for_mps"):
        assert not hasattr(speech_models, name), name


# ----- the line check: Scorer.transcribe

class Judge(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.wav = tone(Path(self.ws) / "line.wav", 2.0)
        self.worker = module(PARAFORMER, "worker")

    def test_the_worker_hears_the_line(self):
        raw = "你 好 hello world 这 是 test 一 个"
        runs = []

        def run(step, items, **kw):
            runs.append((step, items, kw.get("plugin_")))
            return [{"ok": True, "key": items[0]["key"], "lang": "zh", "segments": [], "flags": ["untimed"],
                     "text": self.worker.join(raw.split())}]  # what the worker answers for the model's raw text

        p = Plugin()
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=p), run=run):
            got = speech_models.Scorer().transcribe(self.wav)
        self.assertEqual(runs, [("judge", [{"key": "1", "audio": self.wav, "lang": "zh", "times": False}], p)])
        self.assertEqual(got, "你好helloworld这是test一个")  # spaces taken out, as the direct call's text had none
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=p),
                                 run=lambda step, items, **kw: [{"ok": True, "key": "1", "lang": None, "segments": [], "text": "", "flags": ["no_speech"]}]):
            self.assertEqual(speech_models.Scorer().transcribe(self.wav), "")  # nothing heard: an empty line, as before

    def test_no_plugin_or_a_worker_that_cannot_start_is_the_users_sentence(self):
        with nowhere():
            with self.assertRaises(Unready) as cm:
                speech_models.Scorer().transcribe(self.wav)
        self.assertEqual(str(cm.exception), said("judge"))  # steps.sentence's, for the plugin chosen for the step
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=steps.Unavailable("no env"))):
            with self.assertRaises(Unready) as cm:
                speech_models.Scorer().transcribe(self.wav)
        self.assertEqual(str(cm.exception), "no env")  # steps.Unavailable's sentence, as it is
        self.assertTrue(issubclass(Unready, RuntimeError))  # books.Runner logs "line check failed" and keeps the line

    def test_a_failed_run_or_item_is_raised_and_nothing_runs_here(self):
        for failure in (protocol.WorkerError("the worker stopped"), protocol.Cancelled("stopped"), RuntimeError("answered 0 of 1 items")):
            with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=failure)):
                with self.assertRaises(type(failure)):
                    speech_models.Scorer().transcribe(self.wav)
        bad = {"ok": False, "key": "1", "error": {"code": "invalid", "message": "The input audio could not be read."}}
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(return_value=[bad])):
            with self.assertRaisesRegex(RuntimeError, r"line\.wav could not be heard: The input audio could not be read\. \(invalid\)"):
                speech_models.Scorer().transcribe(self.wav)

    def test_no_speech_recognition_asks_nothing(self):
        never = mock.Mock(side_effect=AssertionError("asked"))
        with mock.patch.multiple(steps, plugin=never, run=never):
            with self.assertRaisesRegex(RuntimeError, "asr=False"):
                speech_models.Scorer(asr=False).transcribe(self.wav)

    def test_the_studio_checks_lines_only_when_a_plugin_makes_the_step(self):
        from kakapo.studio import server

        with mock.patch.object(steps, "plugin", return_value=Plugin()):
            self.assertIsInstance(server.default_checker(), speech_models.Scorer)
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="Paraformer-zh is not installed")):
            self.assertIsNone(server.default_checker())  # FunASR and its weights here or not: the check is the plugin's only
        with mock.patch.object(steps, "plugin", side_effect=ValueError("bad manifest")):
            self.assertIsNone(server.default_checker())
        with mock.patch.dict(os.environ, {"KAKAPO_CHECK_LINES": "0"}), mock.patch.object(steps, "plugin", return_value=Plugin()):
            self.assertIsNone(server.default_checker())


# ----- the voice bank's clip check

class BankClips(WorkspaceCase):
    def test_the_worker_hears_the_clips_in_batches_and_leaves_out_what_it_did_not_answer(self):
        wavs = [f"/clips/{i}.wav" for i in range(5)]
        runs = []

        def run(step, items, **kw):
            runs.append([i["audio"] for i in items])
            assert all(i["times"] is False and i["lang"] == "zh" for i in items)
            return [{"ok": True, "key": i["key"], "lang": "zh", "segments": [], "text": "第 " + i["key"]} if not i["audio"].endswith("1.wav")
                    else {"ok": False, "key": i["key"], "error": {"code": "invalid", "message": "unreadable"}} for i in items]

        done = []
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=run):
            got = bank.heard(wavs, done.append, batch=2)
        self.assertEqual(runs, [wavs[:2], wavs[2:4], wavs[4:]])
        self.assertEqual(got, {w: "第 " + str(i) for i, w in enumerate(wavs) if i != 1})  # the refused clip is left out
        self.assertEqual(done, [2, 4, 5])

    def test_no_plugin_is_the_users_sentence_and_a_failed_run_is_raised(self):
        wavs = ["/clips/0.wav"]
        with nowhere():
            with self.assertRaisesRegex(Unready, "^" + said("judge").replace(".", r"\.") + "$"):
                bank.heard(wavs)
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=steps.Unavailable("x"))):
            with self.assertRaises(Unready):
                bank.heard(wavs)
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=protocol.WorkerError("stopped"))):
            with self.assertRaises(protocol.WorkerError):
                bank.heard(wavs)

    def test_the_kept_clips_are_the_same_on_the_worker_text_and_the_models_raw_text(self):
        join = module(PARAFORMER, "worker").join
        orig = "我们走吧，天快黑了。"
        for raw in ("我 们 走 吧 天 快 黑 了", "嗯 嗯 我 们 走 吧 天 快 黑 了", "走 吧", "ok 我 们 走 吧 天 快 黑 了 yes"):
            self.assertEqual(bank.agreement(orig, join(raw.split())), bank.agreement(orig, raw))


# ----- voiceprints: Scorer.emb and every sentence of an audiobook

class Voiceprints(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.fm = module(PARAFORMER, "funasr_models")
        self.wav = tone(Path(self.ws) / "clip.wav", 4.0, sr=24000)

    def worker_vector(self, path, start=None, end=None):
        """The worker's vector for a part (funasr_models, as the worker computes it, with the stand-in CAM++)."""
        y = self.fm.read_16k(path)
        f = self.fm.fbank(y, "cpu")
        a, b = self.fm.span(len(f), start, end)
        return self.fm.embed(net, f[a:b])

    def test_emb_asks_the_worker(self):
        v = self.worker_vector(self.wav)
        p = Plugin()
        run = mock.Mock(return_value=[{"ok": True, "key": "1", "vector": [float(x) for x in v], "dim": 192, "normalised": True}])
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=p), run=run):
            got = speech_models.Scorer(asr=False).emb(self.wav)
        run.assert_called_once_with("voiceprint", [{"key": "1", "audio": self.wav}], plugin_=p)
        self.assertEqual(got.dtype, np.float32)
        np.testing.assert_array_equal(got, v)

    def test_a_refused_clip_is_an_error_never_a_vector_made_here(self):
        silent = {"ok": False, "key": "1", "error": {"code": "invalid", "message": "The part has no sound in it.", "data": {"reason": "silent"}}}
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(return_value=[silent])):
            with self.assertRaisesRegex(RuntimeError, r"no voice print of clip\.wav: The part has no sound in it\. \(invalid\)"):
                speech_models.Scorer(asr=False).emb(self.wav)
        with nowhere():
            with self.assertRaises(Unready) as cm:
                speech_models.Scorer(asr=False).emb(self.wav)
        self.assertEqual(str(cm.exception), said("voiceprint"))
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=steps.Unavailable("x"))):
            with self.assertRaises(Unready):
                speech_models.Scorer(asr=False).emb(self.wav)
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=protocol.Cancelled("stopped"))):
            with self.assertRaises(protocol.Cancelled):
                speech_models.Scorer(asr=False).emb(self.wav)

    def test_a_vector_not_said_to_be_unit_length_is_made_so(self):
        run = mock.Mock(return_value=[{"ok": True, "key": "1", "vector": [3.0, 4.0], "dim": 2, "normalised": False}])
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=run):
            np.testing.assert_allclose(speech_models.Scorer(asr=False).emb(self.wav), [0.6, 0.8], rtol=1e-6)

    def test_an_audiobooks_sentences_are_one_run_and_a_refused_one_is_none(self):
        path = tone(Path(self.ws) / "episode.wav", 12.0)
        sents = [(0.0, 2.5), (3.0, 7.75), (-0.1, 0.9), (9.0, 12.4)]
        sent_items = []

        def run(step, items, **kw):
            sent_items.extend(items)
            return [{"ok": True, "key": i["key"], "vector": [float(x) for x in self.worker_vector(i["audio"], i["start"], i["end"])],
                     "dim": 192, "normalised": True} if i["key"] != "1" else
                    {"ok": False, "key": "1", "error": {"code": "invalid", "message": "silent", "data": {"reason": "silent"}}} for i in items]

        vp = tr.Voiceprints()
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=run):
            rows, made = vp.of(path, sents)
        self.assertEqual(made, "plugin funasr.paraformer-zh")
        self.assertEqual([(i["start"], i["end"]) for i in sent_items], [(max(0.0, s), e) for s, e in sents])
        self.assertIsNone(rows[1])
        for r, (s, e) in zip([rows[0], rows[2], rows[3]], [sents[0], sents[2], sents[3]]):
            self.assertEqual(r.dtype, np.float32)
            np.testing.assert_allclose(r, self.worker_vector(path, max(0.0, s), e), atol=1e-6)
        self.assertEqual(vp.space(), tr.SPACE)
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=steps.Unavailable("x"))):
            with self.assertRaises(Unready):
                tr.Voiceprints().of(path, sents)
        with nowhere():
            with self.assertRaises(Unready):
                tr.Voiceprints().of(path, sents)

    def test_a_refused_sentence_gets_no_embedding_and_the_rest_are_written(self):
        path = tone(Path(self.ws) / "episode.wav", 8.0)
        recognised = {"sentences": [{"start": 0.0, "end": 2.0, "text": "一"}, {"start": 2.0, "end": 2.3, "text": "二"},
                                    {"start": 2.5, "end": 5.0, "text": "三"}, {"start": 5.0, "end": 8.0, "text": "四"}],
                      "secs": 1.0, "by": "qwen.qwen3-asr", "lang": "zh"}

        def run(step, items, **kw):  # the third sentence (key "1": the short one is never asked) is refused
            return [{"ok": True, "key": i["key"], "vector": [float(x) for x in self.worker_vector(i["audio"], i["start"], i["end"])],
                     "dim": 192, "normalised": True} if i["key"] != "1" else
                    {"ok": False, "key": "1", "error": {"code": "invalid", "message": "silent", "data": {"reason": "silent"}}} for i in items]

        out = os.path.join(self.ws, "ep")
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=run):
            report = tr.transcribe(tr.Voiceprints(), path, out, "cpu", recognised)
        import json

        got = json.load(open(out + "_sentences.json", encoding="utf-8"))
        self.assertEqual([s.get("emb_idx") for s in got], [0, None, None, 1])
        self.assertEqual(np.load(out + "_emb.npy").shape, (2, 192))
        self.assertEqual((report["asr"], report["campplus_backend"], report["space"]), ("qwen.qwen3-asr", "plugin funasr.paraformer-zh", tr.SPACE))


# ----- untimed text of Qwen3-ASR (kakapo.asr)

class Untimed(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.paths = ["/tmp/aaaa.wav", "/tmp/broken.wav"]

    def test_untimed_text_comes_from_a_worker_that_promises_it(self):
        runs = []

        def run(step, items, **kw):
            runs.append(items)
            if "broken" in items[0]["audio"]:
                return [{"ok": False, "key": None, "error": {"code": "invalid", "message": "The input audio could not be read."}}]
            return [{"ok": True, "key": items[0]["key"], "lang": "en", "segments": [], "text": "It rose 3.5 percent.", "flags": ["untimed"]}]

        seen = []
        ask = mock.Mock(return_value=Plugin(id="qwen.qwen3-asr"))
        with mock.patch.multiple(steps, plugin=ask, run=run):
            res = asr.transcribe(self.paths, on_result=lambda n, x: seen.append(n))
        ask.assert_called_once_with("asr", needs=("untimed", "own_text"))
        self.assertEqual(runs, [[{"key": p, "audio": p, "times": False}] for p in self.paths])
        self.assertEqual(res[self.paths[0]], {"path": self.paths[0], "text": "It rose 3.5 percent.", "lang": "en"})  # Qwen's own text
        self.assertEqual(res[self.paths[1]], {"path": self.paths[1], "error": "invalid: The input audio could not be read."})
        self.assertEqual(seen, [1, 2])

    def test_what_a_call_asks_of_the_step(self):
        # the facts are checked by steps (tests/test_steps.py PerCall): asr only says what this call needs
        self.assertEqual(asr.needs(False), ("untimed", "own_text"))
        self.assertEqual(asr.needs(True), ())

    def test_no_plugin_that_promises_untimed_text_is_the_users_sentence(self):
        with nowhere():
            with self.assertRaises(Unready) as cm:
                asr.transcribe(self.paths)
        self.assertEqual(str(cm.exception), said("asr"))
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=mock.Mock(side_effect=steps.Unavailable("no env"))):
            with self.assertRaises(Unready):
                asr.transcribe(self.paths)

    def test_an_untimed_answer_without_text_is_an_error_and_a_timed_one_takes_the_models_own_text(self):
        self.assertIn("error", asr.from_result("/a.wav", {"ok": True, "key": "k", "lang": "zh", "segments": []}, 0.0, timed=False))
        seg = {"id": "s1", "start": 0.0, "end": 1.0, "text": "3.5 percent.", "speaker": None, "words": []}
        got = asr.from_result("/a.wav", {"ok": True, "key": "k", "lang": "en", "segments": [seg], "text": "It rose 3.5 percent."}, 0.0)
        self.assertEqual(got["text"], "It rose 3.5 percent.")


# ----- the shipped worker, through the pool, as the "recognition" row

class ThroughThePool(WorkspaceCase):
    """The shipped plugin folder as the bundled "recognition" row, its worker the stand-in (no model), through the pool:
    both steps on one worker."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_DEVICE": "cpu"})
        self.env.start()
        root = Path(self.ws) / "bundled"
        shutil.copytree(PARAFORMER, root / PARAFORMER.name)
        (root / PARAFORMER.name / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n")
        self.reg = rg.Registry(backend="mlx", bundled=root, installed=False)
        self.assertEqual(self.reg.problems, [])
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.there = mock.patch.object(steps, "installed", return_value=True)
        self.there.start()

    def tearDown(self):
        self.there.stop()
        self.pool.stop_all()
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()

    def test_studio_reuses_the_review_worker_and_keeps_the_steps_pool_independent(self):
        from kakapo.studio import server

        host = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        self.addCleanup(host.stop_all)
        wav = tone(Path(self.ws) / "line.wav", 2.0, sr=24000)
        with mock.patch.dict(os.environ, KAKAPO_CHECK_LINES="1"):
            checker = server.default_checker(host)
        self.assertFalse(host.clients)
        self.assertEqual(checker.transcribe(wav), "你好这是test一个")
        plugin = steps.plugin("judge")
        worker = host.client(plugin)
        # Review asks for a speaker reference and a readback on that same plugin.
        heard = host.run(plugin, "transcribe/1", [{"key": "listen-0", "audio": wav, "times": False}])
        self.assertTrue(heard["items"][0]["ok"])
        self.assertTrue(host.run(plugin, "embed_speaker/1", [{"key": "ref", "audio": wav}])["items"][0]["ok"])
        self.assertEqual(checker.transcribe(wav), "你好这是test一个")
        self.assertIs(host.client(plugin), worker)
        self.assertEqual(host.stats(plugin)["loads"], 1)
        self.assertIs(steps.pool(), self.pool)
        self.assertFalse(self.pool.clients)
        self.assertTrue(steps.loaded("judge"))
        steps.stop()
        self.assertTrue(worker.loaded)  # Only Studio closes the host pool.

    def test_the_line_check_and_the_voiceprint_share_one_worker_and_nothing_loads_here(self):
        wav = tone(Path(self.ws) / "line.wav", 2.0, sr=24000)
        silent = tone(Path(self.ws) / "silent.wav", 1.0, amp=0.0)
        s = speech_models.Scorer()
        self.assertEqual(s.transcribe(wav), "你好这是test一个")  # the stand-in's tokens, spaces taken out
        fm = module(PARAFORMER, "funasr_models")
        np.testing.assert_allclose(s.emb(wav), fm.embed(net, fm.fbank(fm.read_16k(wav), "cpu")), atol=1e-7)
        with self.assertRaisesRegex(RuntimeError, r"no voice print of silent\.wav: .*\(invalid\)"):
            s.emb(silent)  # a vector is never made up
        self.assertEqual(steps.plugin("judge").id, steps.plugin("voiceprint").id)
        self.assertEqual(len(self.pool.clients), 1)
        self.assertEqual(self.pool.stats(steps.plugin("judge"))["loads"], 1)
        self.assertTrue(steps.loaded("judge") and steps.loaded("voiceprint"))

    def test_the_worker_answers_parts_and_refuses_what_it_cannot_embed(self):
        ep = tone(Path(self.ws) / "episode.wav", 6.0)
        silent = tone(Path(self.ws) / "silent.wav", 1.0, amp=0.0)
        got = steps.run("voiceprint", [{"key": "a", "audio": ep, "start": 1.0, "end": 3.5}, {"key": "b", "audio": ep, "start": 5.9999, "end": 6.0},
                                       {"key": "c", "audio": silent}, {"key": "d", "audio": ep, "start": 0, "end": None}])
        a, b, c, d = got
        self.assertTrue(a["ok"] and a["normalised"] and a["dim"] == len(a["vector"]) == 192)
        self.assertEqual((b["error"]["code"], b["error"]["data"]["reason"]), ("invalid", "too_short"))
        self.assertEqual((c["error"]["code"], c["error"]["data"]["reason"]), ("invalid", "silent"))
        fm = module(PARAFORMER, "funasr_models")
        f = fm.fbank(fm.read_16k(ep), "cpu")
        np.testing.assert_allclose(a["vector"], fm.embed(net, f[100:350]), atol=1e-7)
        np.testing.assert_allclose(d["vector"], fm.embed(net, f), atol=1e-7)
        heard = steps.run("judge", [{"key": "t", "audio": ep, "times": False}, {"key": "s", "audio": silent, "times": False}])
        self.assertEqual((heard[0]["text"], heard[0]["segments"], heard[0]["flags"]), ("你好这是test一个", [], ["no_punctuation", "untimed"]))
        self.assertEqual((heard[1]["text"], heard[1]["lang"]), ("", None))
        self.assertIn("no_speech", heard[1]["flags"])
        timed = steps.run("judge", [{"key": "t", "audio": ep}])[0]
        self.assertEqual((timed["text"], len(timed["segments"])), ("你好这是test一个", 1))
