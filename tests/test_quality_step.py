"""The quality score (UTMOS22) made only by its plugin's worker (speech_models.load_utmos), with the shipped plugin
folder run by its stand-in worker (tests/plugins_audio/utmos22_standin.py) or stand-ins for steps.plugin/steps.run. The
stand-in scores the samples it is given, so a score that reaches a caller through the worker must be its number for
the clip's own samples. When no plugin can make the step here, the job fails with the user's sentence
(speech_models.Unready). No model is loaded."""
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import speech_models
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from kakapo.speech_models import Unready
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "src" / "kakapo" / "plugins" / "sarulab.utmos22-strong"
STANDIN = ROOT / "tests" / "plugins_audio" / "utmos22_standin.py"


def standin_score(y):
    """The stand-in model (tests/plugins_audio/utmos22_standin.py)."""
    return 1.0 + len(y) / 16000 / 10 + (float(np.abs(y).max()) if len(y) else 0.0)


def heard(path):
    return speech_models.Scorer._load(path)


def clip(path, secs=3.0, sr=22050, amp=0.4):
    t = np.arange(int(secs * sr)) / sr
    sf.write(str(path), (amp * np.sin(2 * np.pi * 180 * t)).astype(np.float32), sr, subtype="PCM_16")
    return str(path)


class Case(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_DEVICE": "cpu", "TORCH_HOME": os.path.join(self.ws, "torch")})
        self.env.start()
        self.a, self.b = clip(Path(self.ws) / "a.wav", 3.0), clip(Path(self.ws) / "b.wav", 7.5, amp=0.2)

    def tearDown(self):
        self.env.stop()
        super().tearDown()


class WithTheStandInWorker(Case):
    """The shipped plugin folder as the bundled "quality" row, its worker the stand-in, through the pool; the model's
    code and checkpoint in the hub cache the studio gives its workers (TORCH_HOME)."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "bundled"
        shutil.copytree(PLUGIN, self.root / PLUGIN.name)
        (self.root / PLUGIN.name / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n")
        hub = Path(self.ws) / "torch" / "hub"
        (hub / "tarepan_SpeechMOS_v1.2.0").mkdir(parents=True)
        (hub / "tarepan_SpeechMOS_v1.2.0" / "hubconf.py").write_text("")
        (hub / "checkpoints").mkdir()
        (hub / "checkpoints" / "utmos22_strong_step7459_v1.pt").write_bytes(b"")
        self.hub = hub
        self.reg = rg.Registry(backend="mlx", bundled=self.root, installed=False)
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
        super().tearDown()

    def test_the_worker_scores_the_clips_own_samples_and_stays_loaded(self):
        utmos, where = speech_models.load_utmos()
        self.assertIsInstance(utmos, speech_models.PluginUTMOS)
        self.assertIn("UTMOS22", where)
        for y in (heard(self.a), heard(self.b), (np.random.default_rng(3).standard_normal(5000) * 0.3).astype(np.float32)):
            self.assertEqual(utmos(y), standin_score(y))
        self.assertEqual(self.pool.stats(steps.plugin("quality"))["loads"], 1)  # the worker stayed loaded between clips
        self.assertEqual(list(Path(self.ws).glob("utmos-*.wav")), [])

    def test_the_scorer_of_added_voices_and_designed_takes_goes_to_the_worker(self):
        """pipeline/addvoice.py asks Scorer.utmos for 16 kHz samples, casting/design.py Scorer.mos for a file."""
        s = speech_models.Scorer(asr=False)
        self.assertEqual(s.utmos(heard(self.a)), standin_score(heard(self.a)))
        self.assertEqual(s.mos(self.b), standin_score(heard(self.b)))
        self.assertIsInstance(s.utmos, speech_models.PluginUTMOS)

    def test_the_bank_gets_its_quality_from_the_worker(self):
        from kakapo.pipeline import quality

        os.chdir(self.ws)
        bank = {"v": [{"audio": self.a, "dur": 3.0}, {"audio": self.b, "dur": 7.5}]}
        self.write_json("clone/bank/bank.json", bank)
        with mock.patch.object(quality.config, "enter_workspace"):
            quality.main([])
        got = [r["quality"] for r in json.load(open(os.path.join(self.ws, "clone/bank/bank.json")))["v"]]
        self.assertEqual(got, [round(standin_score(heard(self.a)), 3), round(standin_score(heard(self.b)), 3)])

    def test_raw_turns_get_their_quality_from_the_worker(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("needs ffmpeg")
        from kakapo.pipeline import voices

        turns = [{"id": "t1", "start": 0.5, "dur": 1.5, "src": self.b}, {"id": "t2", "start": 2.0, "dur": 4.0, "src": self.b}]
        got = voices.raw_quality(turns)
        self.assertEqual(len(got), 2)
        self.assertEqual(self.pool.stats(steps.plugin("quality"))["loads"], 1)

    def test_without_the_model_in_the_hub_cache_the_job_fails_with_the_users_sentence(self):
        from kakapo.pipeline import quality

        shutil.rmtree(self.hub / "checkpoints")
        utmos, _ = speech_models.load_utmos()  # the worker finds the checkpoint missing when it loads
        with self.assertRaises(Unready) as cm:
            utmos(heard(self.a))
        said = steps.sentence("quality")  # the plugin's worker could not load: the sentence names it and what to do
        self.assertEqual(str(cm.exception), said)
        self.assertTrue(said.startswith(f"Scoring recording quality needs {steps.candidate('quality').name}, whose worker could not start here ("), said)
        self.assertIsNone(steps.plugin("quality"))
        self.assertIn("utmos22_strong_step7459_v1.pt", steps.why_not("quality"))
        with self.assertRaises(Unready):
            speech_models.load_utmos()  # not asked again
        self.pool.stop_all()
        os.chdir(self.ws)
        self.write_json("clone/bank/bank.json", {"v": [{"audio": self.a, "dur": 3.0}]})
        with mock.patch.object(quality.config, "enter_workspace"):
            with self.assertRaises(SystemExit) as cm:
                quality.main([])
        self.assertEqual(str(cm.exception), "error: " + said)
        self.assertEqual(self.pool.clients, {})

    def test_a_worker_that_cannot_start_is_the_users_sentence(self):
        (self.root / PLUGIN.name / "worker.py").write_text("import sys\nsys.exit(3)\n")
        utmos, _ = speech_models.load_utmos()
        with self.assertRaises(Unready) as cm:
            utmos(heard(self.b))
        self.assertEqual(str(cm.exception), steps.sentence("quality"))
        self.assertIn("whose worker could not start here", str(cm.exception))


class WithStandInSteps(Case):
    def test_the_clip_goes_over_as_its_own_samples_and_the_score_comes_back_unchanged(self):
        p, seen = SimpleNamespace(name="UTMOS22"), []
        y = (np.random.default_rng(5).standard_normal(8000) * 0.5).astype(np.float32)

        def run(step, items, plugin_=None):
            self.assertEqual((step, plugin_, [i["key"] for i in items]), ("quality", p, ["0"]))
            back, sr = sf.read(items[0]["audio"], dtype="float32")
            seen.append(items[0]["audio"])
            self.assertEqual((sr, back.tobytes()), (16000, y.tobytes()))
            return [{"ok": True, "key": "0", "score": 3.1415926535}]

        with mock.patch.object(steps, "plugin", return_value=p), mock.patch.object(steps, "run", side_effect=run):
            utmos, _ = speech_models.load_utmos()
            self.assertEqual(utmos(y), 3.1415926535)
        self.assertFalse(os.path.exists(seen[0]))  # the hand-over file is gone

    def test_unavailable_is_the_users_sentence_on_every_clip(self):
        said = "Scoring recording quality needs UTMOS22, whose worker could not start here (no): ..."
        with mock.patch.object(steps, "plugin", return_value=SimpleNamespace(name="UTMOS22")), mock.patch.object(steps, "run", side_effect=steps.Unavailable(said)):
            utmos, _ = speech_models.load_utmos()
            for wav in (self.a, self.b):
                with self.assertRaises(Unready) as cm:
                    utmos(heard(wav))
                self.assertEqual(str(cm.exception), said)  # steps.Unavailable's sentence, as it is

    def test_no_plugin_is_the_users_sentence(self):
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="not installed")):
            with self.assertRaises(Unready):
                speech_models.load_utmos()
            with self.assertRaises(Unready):
                speech_models.Scorer(asr=False).mos(self.a)

    def test_a_failed_item_raises_as_the_model_does(self):
        got = [{"ok": False, "key": "0", "error": {"code": "invalid", "message": "The recording is too short to score.", "data": {"reason": "too_short"}}}]
        with mock.patch.object(steps, "plugin", return_value=SimpleNamespace(name="UTMOS22")), mock.patch.object(steps, "run", return_value=got):
            with self.assertRaises(RuntimeError) as cm:
                speech_models.load_utmos()[0](np.zeros(100, dtype=np.float32))
        self.assertEqual(str(cm.exception), "The recording is too short to score. (invalid)")
        self.assertNotIsInstance(cm.exception, Unready)
