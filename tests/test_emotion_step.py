"""The mood scores of the voice bank and added voices made by MERaLiON-SER's plugin worker (emotion.scorer), with the
shipped plugin folder run by its stand-in worker (tests/plugins_audio/meralion_ser_standin.py) or stand-ins for
steps.plugin/steps.run; with no plugin to make them, the user's sentence. No model is loaded."""
import json
import os
import shutil
import sys
import wave
from pathlib import Path
from unittest import mock

from kakapo import emotion, speech_models
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "src" / "kakapo" / "plugins" / "astar.meralion-ser"
STANDIN = ROOT / "tests" / "plugins_audio" / "meralion_ser_standin.py"


def tone(path, secs=3.0, sr=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\1\0" * int(secs * sr))
    return str(path)


def standin_scores(secs):
    """What the stand-in worker gives a clip of `secs` seconds (heard up to 30 s)."""
    neutral = min(1.0, min(secs, 30) / 60)
    return {m: round(neutral if m == "neutral" else (1 - neutral) / 6, 3) for m in emotion.LABELS}


class Case(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_DEVICE": "cpu"})
        self.env.start()
        self.a, self.b = tone(Path(self.ws) / "a.wav", 3.0), tone(Path(self.ws) / "b.wav", 12.0)

    def tearDown(self):
        self.env.stop()
        super().tearDown()


class WithTheStandInWorker(Case):
    """The shipped plugin folder as the bundled "emotion" row, its worker the stand-in, through the pool."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "bundled"
        shutil.copytree(PLUGIN, self.root / PLUGIN.name)
        (self.root / PLUGIN.name / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n")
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

    def test_the_worker_scores_the_clips_and_nothing_is_loaded_here(self):
        long = tone(Path(self.ws) / "long.wav", 40.0)
        sc = emotion.scorer()
        self.assertIsInstance(sc, emotion.PluginScorer)
        got = sc.scores([self.a, self.b, long], batch=8)
        self.assertEqual(got, [standin_scores(3.0), standin_scores(12.0), standin_scores(40.0)])  # a long clip: its first 30 s
        self.assertEqual([list(x) for x in got], [emotion.LABELS] * 3)
        self.assertEqual(sc.score(self.a), standin_scores(3.0))
        self.assertNotIn("meralion_model", sys.modules)  # the model's code is the plugin's, imported by its worker only
        self.assertEqual(self.pool.stats(steps.plugin("emotion"))["loads"], 1)  # the worker stayed loaded for the second call

    def test_a_clip_the_worker_cannot_read_raises_naming_it(self):
        sc = emotion.scorer()
        gone = str(Path(self.ws) / "nothing.wav")
        with self.assertRaises(RuntimeError) as cm:
            sc.scores([self.a, gone])
        self.assertIn(gone, str(cm.exception))
        self.assertIn("(invalid)", str(cm.exception))

    def test_the_scorer_of_speech_models_and_moods_go_to_the_worker(self):
        s = speech_models.Scorer(asr=False)
        self.assertEqual(s.emotions(self.b), standin_scores(12.0))
        self.assertIsInstance(s.emotion, emotion.PluginScorer)
        from kakapo.pipeline import moods

        os.chdir(self.ws)
        self.write_json("clone/bank/bank.json", {"v": [{"audio": self.a}, {"audio": self.b}]})
        with mock.patch.object(moods.config, "enter_workspace"):
            moods.main([])
        bank = json.load(open(os.path.join(self.ws, "clone/bank/bank.json")))
        self.assertEqual([r["emotion_scores"] for r in bank["v"]], [standin_scores(3.0), standin_scores(12.0)])
        self.assertEqual({r["emotion_model"] for r in bank["v"]}, {emotion.NAME})

    def test_the_device_asked_for_is_the_workers_own(self):
        self.assertIsInstance(emotion.scorer("mps"), emotion.PluginScorer)
        self.assertEqual(emotion.scorer("mps").scores([self.a]), [standin_scores(3.0)])

    def test_not_set_up_is_the_users_sentence_and_nothing_starts(self):
        self.there.stop()
        with mock.patch.object(steps, "installed", return_value=False):
            sc = emotion.scorer()
            with self.assertRaises(steps.Unavailable) as cm:
                sc.scores([self.a])
            self.assertEqual(sc.scores([]), [])
        self.assertEqual(str(cm.exception), "Scoring the moods of clips needs MERaLiON-SER, which is not set up here: set it up under "
                         "Models, or choose another plugin for it with `python -m kakapo.services.steps --set emotion=<plugin id>`.")
        self.assertEqual(self.pool.clients, {})

    def test_a_worker_that_cannot_start_is_the_users_sentence_and_stays_so(self):
        (self.root / PLUGIN.name / "worker.py").write_text("import sys\nsys.exit(3)\n")
        sc = emotion.scorer()
        self.assertIsInstance(sc, emotion.PluginScorer)
        for _ in range(2):
            with self.assertRaises(steps.Unavailable) as cm:
                sc.scores([self.a, self.b])
            self.assertTrue(str(cm.exception).startswith("Scoring the moods of clips needs MERaLiON-SER, whose worker could not start here ("))
        self.assertIsNone(steps.plugin("emotion"))

    def test_the_moods_command_ends_with_the_sentence(self):
        from kakapo.pipeline import moods

        os.chdir(self.ws)
        self.write_json("clone/bank/bank.json", {"v": [{"audio": self.a}]})
        self.there.stop()
        with mock.patch.object(steps, "installed", return_value=False), mock.patch.object(moods.config, "enter_workspace"), \
                self.assertRaises(SystemExit) as cm:
            moods.main([])
        self.assertTrue(str(cm.exception.code).startswith("error: Scoring the moods of clips needs MERaLiON-SER, "), cm.exception.code)


class WithStandInSteps(Case):
    def test_the_results_are_mapped_in_order_and_rounded(self):
        p = object()
        got = [{"ok": True, "key": "0", "scores": {m: 0.12345 for m in emotion.LABELS}, "flags": []},
               {"ok": True, "key": "1", "scores": {m: 1 / 7 for m in reversed(emotion.LABELS)}, "flags": ["truncated"]}]
        with mock.patch.object(steps, "plugin", return_value=p), mock.patch.object(steps, "run", return_value=got) as run:
            sc = emotion.scorer()
            self.assertEqual(sc.scores([self.a, "rel.wav"]), [{m: 0.123 for m in emotion.LABELS}, {m: 0.143 for m in emotion.LABELS}])
        self.assertEqual(run.call_args.args, ("emotion", [{"key": "0", "audio": self.a}, {"key": "1", "audio": os.path.abspath("rel.wav")}]))
        self.assertIs(run.call_args.kwargs["plugin_"], p)

    def test_unavailable_reaches_the_caller(self):
        with mock.patch.object(steps, "plugin", return_value=object()), mock.patch.object(steps, "run", side_effect=steps.Unavailable("the sentence")):
            with self.assertRaises(steps.Unavailable) as cm:
                emotion.scorer().scores([self.a])
        self.assertEqual(str(cm.exception), "the sentence")

    def test_a_failed_item_without_a_message_still_raises(self):
        got = [{"ok": False, "key": None, "error": {"code": "failed", "message": ""}}]
        with mock.patch.object(steps, "plugin", return_value=object()), mock.patch.object(steps, "run", return_value=got):
            with self.assertRaises(RuntimeError) as cm:
                emotion.scorer().score(self.a)
        self.assertIn("could not score it (failed)", str(cm.exception))
