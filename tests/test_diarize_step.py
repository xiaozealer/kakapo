"""kakapo.diarizer.load: `kakapo diarize` and `kakapo speakers` get their turns from the worker of the
Nemotron 3 Diarization plugin (services/steps.py), in the model's shape; with no plugin to make them, the user's sentence
and nothing loaded here. The worker is the shipped worker.py with the stand-in model of tests/plugins_audio (no model
is loaded)."""
import importlib.util
import json
import os
import shutil
import sys
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from kakapo import diarizer
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ROOT / "src" / "kakapo" / "plugins" / "nvidia.nemotron3-diarization"
STANDIN = ROOT / "tests" / "plugins_audio" / "nemotron_diarization_standin.py"
BACKEND = "mlx" if sys.platform == "darwin" else "cuda"  # the variant the shipped worker answers for here
# rounding to do, a zero-length turn, an overlap, and speakers with more and less speech
TURNS = [[0.0, 4.12345, 0], [3.8, 9.5004, 1], [9.6, 10.0, 2], [10.25, 10.25, 1], [11.0, 11.0004, 2]]


def tone(path, secs=12.0, sr=16000):
    y = (0.3 * np.sin(np.arange(int(secs * sr)) * 0.05) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(y.tobytes())
    return str(path)


def _model_code():
    """The plugin's own model code (nemotron_model.py), read from its folder; it imports no model library at the top."""
    spec = importlib.util.spec_from_file_location("nemotron_model_under_test", BUNDLED / "nemotron_model.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


nm = _model_code()


def model(turns, n):
    """What the plugin's Diarizer gives for a model that finds `turns`."""
    d = nm.Diarizer.__new__(nm.Diarizer)
    d._segments = lambda wav: [tuple(t) for t in turns]
    return d("x.wav", n)


class DiarizeStepCase(WorkspaceCase):
    """A "bundled" folder holding the shipped plugin, its worker the stand-in, as the model of the "diarize" row."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "bundled"
        shutil.copytree(BUNDLED, self.root / BUNDLED.name)
        (self.root / BUNDLED.name / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n")
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": BACKEND, "VS_STANDIN_TURNS": json.dumps(TURNS)})
        self.env.start()
        self.reg = rg.Registry(backend=BACKEND, bundled=self.root, installed=False)
        self.assertEqual(self.reg.problems, [])
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.there = mock.patch.object(steps, "installed", return_value=True)
        self.there.start()
        self.wav = tone(Path(self.ws) / "a.wav")

    def tearDown(self):
        self.there.stop()
        self.pool.stop_all()
        steps.use(pool=self.pool)
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()


class ThroughThePlugin(DiarizeStepCase):
    def test_the_worker_gives_the_turns_the_model_gives(self):
        dz = diarizer.load()
        self.assertIsInstance(dz, diarizer.PluginDiarizer)
        self.assertEqual(dz.model_id, BUNDLED.name)  # before the worker has said what it loaded: the plugin
        got = {n: dz(self.wav, n) for n in (None, 0, 1, 2, 3, 8)}
        for n, turns in got.items():
            self.assertEqual(turns, model(TURNS, n), n)
            self.assertTrue(all(isinstance(t, tuple) and isinstance(t[2], str) for t in turns))
        self.assertIn((10.25, 10.25, "1"), got[None])  # a turn of no length is passed on, as the model gives it
        self.assertEqual(sorted({k for _, _, k in got[1]}), ["1", diarizer.EXTRA])  # max_speakers is cap_speakers
        self.assertEqual(diarizer.EXTRA, nm.EXTRA)
        self.assertTrue(steps.loaded("diarize"))
        self.assertEqual(dz.model_id, nm.MODELS[BACKEND])  # the weights the worker reported

    def test_a_count_the_contract_does_not_take_keeps_every_speaker(self):
        dz = diarizer.load()
        self.assertEqual(dz(self.wav, -1), model(TURNS, None))

    def test_a_recording_the_worker_fails_on_raises(self):
        dz = diarizer.load()
        with self.assertRaises(RuntimeError) as cm:
            dz(os.path.join(self.ws, "missing.wav"))
        self.assertIn("does not exist", str(cm.exception))
        self.assertEqual(dz(self.wav, None), model(TURNS, None))  # the worker is still used for the next one

    def test_silence_gives_no_turns(self):
        silent = Path(self.ws) / "silent.wav"
        with wave.open(str(silent), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * 16000)
        self.assertEqual(diarizer.load()(str(silent), 2), [])


class NoPlugin(DiarizeStepCase):
    def not_set_up(self):
        self.there.stop()
        return mock.patch.object(steps, "installed", return_value=False)

    def test_not_set_up_is_the_users_sentence_and_nothing_starts(self):
        with self.not_set_up():
            dz = diarizer.load()
            with self.assertRaises(steps.Unavailable) as cm:
                dz(self.wav, 2)
        self.assertEqual(str(cm.exception), "Finding who speaks when needs Nemotron 3 Diarization, which is not set up here: set it up "
                         "under Models, or choose another plugin for it with `python -m kakapo.services.steps --set diarize=<plugin id>`.")
        self.assertEqual(self.pool.clients, {})

    def test_a_worker_that_cannot_start_is_the_users_sentence_and_stays_so(self):
        (self.root / BUNDLED.name / "worker.py").write_text("raise SystemExit('the model is broken')\n")
        dz = diarizer.load()
        for _ in range(2):
            with self.assertRaises(steps.Unavailable) as cm:
                dz(self.wav, 2)
            self.assertTrue(str(cm.exception).startswith("Finding who speaks when needs Nemotron 3 Diarization, whose worker could not start here ("), str(cm.exception))
            self.assertIn("set it up again under Models", str(cm.exception))
        self.assertIsNone(steps.plugin("diarize"))

    def test_the_diarize_command_ends_with_the_sentence(self):
        from kakapo.pipeline import diarize

        os.makedirs(os.path.join(self.ws, "work"))
        self.write_json("work/episodes_all.json", {"e1": {"wav16k": self.wav, "dur": 12.0}})
        with self.not_set_up(), mock.patch("kakapo.progress.Progress"), self.assertRaises(SystemExit) as cm:
            diarize.main([])
        self.assertTrue(str(cm.exception.code).startswith("error: Finding who speaks when needs "), cm.exception.code)


class CallSites(WorkspaceCase):
    def test_speakers_asks_load(self):
        from kakapo.pipeline import speakers

        heard = []

        def dz(wav, n):
            heard.append(n)
            return [(0.0, 12.0, "x")]

        with mock.patch.object(diarizer, "load", return_value=dz) as load, mock.patch.object(speakers, "join", return_value=13.0), \
                mock.patch.object(speakers.subprocess, "run"), mock.patch.object(speakers.os, "remove"):
            r = speakers.find([__file__], os.path.join(self.ws, "out"), speakers=2, min_s=5.0)
        self.assertEqual((load.call_count, heard, r["heard"]), (1, [2], 1))

    def test_diarize_asks_load_and_reports_its_model(self):
        from kakapo.pipeline import diarize

        os.makedirs(os.path.join(self.ws, "work"))
        os.makedirs(os.path.join(self.ws, "outputs"))
        self.write_json("work/episodes_all.json", {"e1": {"wav16k": "work/e1_16k.wav", "sentences": "outputs/e1_sentences.json", "emb": "outputs/e1_emb.npy", "dur": 20.0}})
        self.write_json("outputs/e1_sentences.json", [{"start": 0.0, "end": 15.0, "emb_idx": 0}])
        np.save(os.path.join(self.ws, "outputs", "e1_emb.npy"), np.ones((1, 4), dtype=np.float32))

        class Dz:
            model_id, backend = "the-model", "mlx"

            def __call__(self, wav, n):
                return [(0.0, 16.0, "0")]

        with mock.patch.object(diarizer, "load", return_value=Dz()) as load, mock.patch("kakapo.progress.Progress"):
            diarize.main(["--speakers", "1"])
        with open(os.path.join(self.ws, "outputs", "e1_diar.json")) as f:
            saved = json.load(f)
        self.assertEqual((load.call_count, saved["model"], saved["speakers_given"], saved["turns"]), (1, "the-model", 1, [[0.0, 16.0, "0"]]))
