"""VoxCPM2's adapter (plugins/openbmb.voxcpm2/adapter.py) with a fake model and a fake mlx.core: its own code, which the
stand-in tests replace (tests/plugins_speech/voxcpm2_adapter.py), without MLX. A long line is made a piece at a time; a
piece that runs on is made again at seed + 1000, then + 2000, and the take reports how many were; a whole take that
runs on is marked for the runtime to choose by; voice design refuses a take that still runs on and leaves no file."""
import importlib.util
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo.runtime import registry as rg

FOLDER = rg.BUNDLED / "openbmb.voxcpm2"
RUNTIME = rg.BUNDLED / "kakapo.mlx-audio"
sys.path[:0] = [str(FOLDER), str(RUNTIME)]  # lowering.py, voxcpm_text.py and the runtime's _vs_speech.py, as when the runtime loads it
spec = importlib.util.spec_from_file_location("voxcpm2_adapter_own", FOLDER / "adapter.py")
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)
import _vs_speech as S  # noqa: E402  (the module the adapter imported)

RATE = 48000


class FakeModel:
    """Each call's audio: `long_s` seconds for the seeds in `runs_on`, else 1 s of a tone. Notes the seed and the call."""

    sample_rate = RATE

    def __init__(self, runs_on=(), long_s=60.0):
        self.runs_on, self.long_s, self.calls, self.seed = set(runs_on), long_s, [], None

    def generate(self, **kw):
        self.calls.append(dict(kw, seed=self.seed))
        s = self.long_s if self.seed in self.runs_on else 1.0
        t = np.arange(int(RATE * s)) / RATE
        yield types.SimpleNamespace(audio=(0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32))


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.model = FakeModel()
        core = types.ModuleType("mlx.core")
        core.random = types.SimpleNamespace(seed=lambda s: setattr(self.model, "seed", s))
        core.clear_cache = lambda: None
        mlx = types.ModuleType("mlx")
        mlx.core = core
        patch = mock.patch.dict(sys.modules, {"mlx": mlx, "mlx.core": core})
        patch.start()
        self.addCleanup(patch.stop)

    def out(self, name="take.wav"):
        return os.path.join(self.dir, name)

    def request(self, text, **extra):
        item = {"text": text, "seed": 5, "voice": {"refs": [{"audio": "/v.wav", "text": "words"}]}, **extra}
        req, report = A.lower(item, dict(A.DEFAULTS))
        return req, report

    def test_lowering_gives_the_seeds_of_its_takes_and_judges_the_words_without_a_sound(self):
        req, report = self.request("走吧。", direction={"takes": 3, "events": [{"kind": "sigh"}]})
        self.assertEqual(req.seeds, (5, 5 + 7919, 5 + 2 * 7919))
        self.assertEqual(report["native"]["seeds"], list(req.seeds))
        self.assertNotIn("seed", req.params)
        self.assertEqual((req.params["text"], req.text), ("[sigh]走吧。", "走吧。"))

    def test_a_piece_that_runs_on_is_made_again_at_the_next_seed(self):
        a, b = "甲" * 100 + "。", "乙" * 100 + "。"  # two pieces (voxcpm_text.pieces: at most 120 Chinese characters)
        req, report = self.request(a + b)
        self.assertEqual((report["native"]["pieces"], report["flags"]), (2, ["split_long_line"]))
        self.model.runs_on, self.model.long_s = {5}, 200.0  # every piece's first try runs on (over 99 s for 101 characters)
        r = A.speak(self.model, req, 5, self.out(), lambda *_: None)
        self.assertEqual([c["seed"] for c in self.model.calls], [5, 1005, 5, 1005])
        self.assertEqual([c["text"] for c in self.model.calls], [a, a, b, b])
        self.assertEqual(r.piece_retries, 2)
        info = sf.info(r.path)
        self.assertEqual((info.samplerate, info.subtype, info.channels), (RATE, "PCM_16", 1))
        self.assertAlmostEqual(r.seconds, info.frames / RATE)
        self.assertAlmostEqual(r.seconds, 2.0 + A.PIECE_GAP_S, delta=0.15)  # each piece's tone, trimmed, and the gap
        self.assertEqual(S.valid(r), "")

    def test_a_piece_that_still_runs_on_is_kept_after_two_more_seeds(self):
        req, _ = self.request("走吧。")
        self.model.runs_on = {5, 1005, 2005}
        r = A.speak(self.model, req, 5, self.out(), lambda *_: None)
        self.assertEqual([c["seed"] for c in self.model.calls], [5, 1005, 2005])
        self.assertEqual(r.piece_retries, 2)
        self.assertEqual(A.assess(req, r), S.Assessment("retry", "runaway"))  # the runtime keeps the shortest of such takes

    def test_the_request_reaches_the_model_as_lowered(self):
        ex = {"audio": "/other.wav", "text": "它的话。"}
        req, report = self.request("走吧。", direction={"exemplar": ex})
        r = A.speak(self.model, req, 9, self.out(), lambda *_: None)
        call = self.model.calls[0]
        self.assertEqual((call["ref_audio"], call["prompt_audio"], call["prompt_text"], call["instruct"]), ("/v.wav", "/other.wav", "它的话。", None))
        self.assertEqual((call["inference_timesteps"], call["cfg_value"], call["seed"]), (10, 2.0, 9))
        self.assertEqual((report["native"]["continue_from"], r.piece_retries, A.assess(req, r)), ("exemplar", 0, S.Assessment("accept")))

    def test_voice_design_has_no_clip_and_refuses_a_take_that_runs_on(self):
        item = {"text": "走吧。", "seed": 3, "description": "声音低沉。", "direction": {"style_text": "平静"}}
        r, report, flags = A.OPS["design_voice/1"](self.model, item, dict(A.DEFAULTS), self.out("voice.wav"), lambda *_: None)
        call = self.model.calls[-1]
        self.assertNotIn("ref_audio", call)
        self.assertEqual((call["instruct"], call["seed"]), ("声音低沉，平静", 3))
        self.assertEqual((report["native"]["instruct"], flags), ("声音低沉，平静", []))
        self.assertEqual(S.valid(r), "")
        self.model.runs_on = {3, 1003, 2003}
        with self.assertRaises(S.LineFailed) as e:
            A.OPS["design_voice/1"](self.model, item, dict(A.DEFAULTS), self.out("again.wav"), lambda *_: None)
        self.assertEqual(e.exception.reason, "runaway")
        self.assertEqual(sorted(os.listdir(self.dir)), ["voice.wav.part.wav"])  # the refused take is gone
        with self.assertRaises(S.Invalid):
            A.OPS["design_voice/1"](self.model, {"text": "走吧。"}, dict(A.DEFAULTS), self.out("none.wav"), lambda *_: None)


if __name__ == "__main__":
    unittest.main()
