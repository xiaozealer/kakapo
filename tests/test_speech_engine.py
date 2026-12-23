"""The studio's speech engine (tts/engine.py) and the worker of the speech model in use: every line is made by a speak/1
plugin's worker (here IndexTTS 2.0's, its model replaced by a stand-in: tests/plugins_speech). Lifetime, the cache,
gain, errors, stop and progress; the service's own tests are in test_speak_service.py."""
import os
import threading
import time
import unittest
from unittest import mock

from kakapo.tts import engine as te
from kakapo.tts.engine import Cancelled
from tests.helpers import WorkspaceCase, clip, speech_engine


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_for(cond, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


class SpeechEngineTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"V": [clip("a")]})

    def engine(self, start=True, version="2.0"):
        e = speech_engine(self, version, start=start)
        e.direction = 1.0  # the direction as it is asked (the studio's strength has its own tests: test_degree)
        return e

    def pid(self, eng):
        c = eng.speech._client(eng.plugin())
        return c.proc.pid if c is not None and c.proc is not None else None

    def in_thread(self, eng, text, job="j1"):
        box = {}

        def run():
            try:
                box["out"] = eng.synth(text, "V", job=job)
            except BaseException as ex:
                box["err"] = ex

        t = threading.Thread(target=run)
        t.start()
        return t, box

    def test_several_lines_go_to_the_worker_in_one_run_and_land_in_the_same_cache(self):
        eng = self.engine(start=False)
        alone = eng.synth("第一句。", "V")
        got = eng.synth_many([{"text": "第一句。", "voice": "V"}, {"text": "第二句。", "voice": "V"}, {"text": "第三句。", "voice": "V"},
                              {"text": "第二句。", "voice": "V"}])
        self.assertEqual([r["cached"] for r in got], [True, False, False, False])  # the first was already there
        self.assertEqual((got[0]["path"], got[1]["path"]), (alone["path"], got[3]["path"]))
        self.assertTrue(all(os.path.exists(r["path"]) and r["dur"] > 0 for r in got))
        self.assertEqual(eng.status()["generations"], 3)  # 1 alone + 2 new lines in one run (the repeated line once)
        self.assertEqual(eng.synth("第三句。", "V")["path"], got[2]["path"])  # the same cache entry as line by line
        self.assertTrue(all(r["cached"] for r in eng.synth_many([{"text": "第二句。", "voice": "V"}, {"text": "第三句。", "voice": "V"}])))
        with self.assertRaises(ValueError):
            eng.synth_many([{"text": "fail now", "voice": "V"}, {"text": "第四句。", "voice": "V"}])
        self.assertFalse(eng.synth_many([{"text": "第五句。", "voice": "V"}])[0]["cached"])

    def test_nothing_is_loaded_until_the_first_line_needs_it(self):
        eng = self.engine(start=False)
        self.assertEqual((eng.loaded, self.pid(eng), eng.status()["loads"], eng.status()["loaded"]), (False, None, 0, False))
        first = eng.synth("第一句。", "V")
        self.assertEqual((first["cached"], eng.loaded, eng.status()["loads"]), (False, True, 1))
        lazy_again = self.engine(start=False)  # a line already in the cache never loads the model
        self.assertTrue(lazy_again.synth("第一句。", "V")["cached"])
        self.assertEqual((lazy_again.loaded, lazy_again.status()["loads"]), (False, 0))
        self.assertFalse(lazy_again.cancel())

    def test_loudness_is_applied_to_the_made_audio_without_the_model(self):
        import numpy as np
        import soundfile as sf

        eng = self.engine()
        plain = eng.synth("今天真好。", "V")
        n = eng.status()["generations"]
        sf.write(plain["path"], 0.5 * np.sin(np.linspace(0, 600, 22050)), 22050, subtype="PCM_16")  # the stand-in writes silence
        louder = eng.synth("今天真好。", "V", gain_db=3.0)
        self.assertEqual((eng.status()["generations"], louder["cached"]), (n, True))  # the same take, made louder: no new line
        a, b = sf.read(plain["path"])[0], sf.read(louder["path"])[0]
        self.assertAlmostEqual(float(np.abs(b).max() / np.abs(a).max()), 10 ** (3 / 20), places=2)
        loudest = sf.read(eng.synth("今天真好。", "V", gain_db=12.0)["path"])[0]
        self.assertLessEqual(float(np.abs(loudest).max()), 0.98)  # never past the peak limit
        self.assertNotEqual(plain["path"], louder["path"])
        many = eng.synth_many([{"text": "今天真好。", "voice": "V", "gain_db": -3.0}, {"text": "今天真好。", "voice": "V"}])
        self.assertEqual((eng.status()["generations"], [m["cached"] for m in many]), (n, [True, True]))

    def test_english_lines_are_marked_as_english(self):
        self.assertEqual([te.language(t) for t in ("Hello there, Dora.", "你好。", "Alice 王来了。", "12345", "")], ["EN", "ZH", "ZH", "ZH", "ZH"])
        eng = self.engine()
        self.assertNotEqual(eng.synth("Hello there.", "V")["path"], eng.synth("你好。", "V")["path"])

    def test_unknown_voice_and_worker_errors_are_reported(self):
        eng = self.engine()
        with self.assertRaises(ValueError):
            eng.synth("你好。", "nobody")
        with self.assertRaisesRegex(ValueError, "model exploded"):
            eng.synth("fail now", "V")
        self.assertTrue(eng.loaded)  # a failed line does not take the model down
        self.assertFalse(eng.synth("之后还能用。", "V")["cached"])

    def test_progress_is_visible_while_a_line_is_made(self):
        eng = self.engine()
        t, box = self.in_thread(eng, "slow line", job="line-7")
        self.assertTrue(wait_for(lambda: eng.progress and eng.progress["frac"] > 0.2, 15))
        self.assertEqual(eng.progress["job"], "line-7")
        self.assertTrue(eng.status()["busy"])
        t.join(15)
        self.assertIn("out", box)
        self.assertIsNone(eng.progress)
        self.assertFalse(eng.status()["busy"])

    def test_cancel_stops_the_line_and_keeps_the_model_loaded(self):
        eng = self.engine()
        pid = self.pid(eng)
        self.assertFalse(eng.cancel())  # nothing is being made
        t, box = self.in_thread(eng, "slow line to stop")
        self.assertTrue(wait_for(lambda: eng.progress and eng.progress["frac"] > 0.2, 15))
        t0 = time.time()
        self.assertTrue(eng.cancel())
        t.join(5)
        self.assertIsInstance(box.get("err"), Cancelled)
        self.assertLess(time.time() - t0, 2.5)  # stopped at once, not after the 3 s the line would take
        self.assertEqual((eng.loaded, self.pid(eng), eng.status()["cancelled"]), (True, pid, 1))
        self.assertFalse(eng.synth("下一句正常。", "V")["cached"])  # the same worker serves the next line

    def test_stop_unload_and_restart_never_leave_a_process_behind(self):
        eng = self.engine()
        first = self.pid(eng)
        self.assertIsNotNone(first)
        eng.unload()
        self.assertTrue(wait_for(lambda: not alive(first)))
        self.assertEqual((eng.loaded, eng.status()["gpu_mb"]), (False, None))
        eng.synth("重新加载。", "V")
        second = self.pid(eng)
        self.assertNotEqual(second, first)
        eng.close()
        self.assertTrue(wait_for(lambda: not alive(second)))

    def test_a_dead_worker_is_replaced_on_the_next_line(self):
        eng = self.engine()
        c = eng.speech._client(eng.plugin())
        c.proc.kill()
        c.proc.wait()
        self.assertFalse(eng.synth("换一个进程。", "V")["cached"])
        self.assertEqual(eng.status()["loads"], 2)

    def test_the_usual_level_is_measured_once_per_voice_clip_and_model(self):
        """A volume target on a model that does not steer itself (VoxCPM2) is a gain against the voice's usual level:
        three plain sentences, made and measured once, then remembered (the key names the model in use)."""
        eng = self.engine(version="voxcpm2")
        measured = []

        def fake(path):
            measured.append(path)
            return {"f0": 200.0, "level": -20.0}

        with mock.patch.object(te, "measure", fake):
            r = eng.synth_target("走吧。", "V", volume=3.0)
            self.assertEqual((r["reached"]["via"], r["reached"]["volume_target"]), ("gain", 3.0))
            n = len(measured)
            self.assertEqual(n, len(te.USUAL_TEXTS["ZH"]) + 2)  # the usual sentences, the line and its gained copy
            eng.synth_target("再走吧。", "V", volume=-2.0)
            self.assertEqual(len(measured), n + 2)  # only the new line: the usual level is remembered
            with self.assertRaisesRegex(ValueError, "no pitch input"):
                eng.synth_target("走吧。", "V", pitch=10)
        u = eng.usual("V", "a", "ZH")
        self.assertEqual((round(u["f0"], 6), u["level"]), (200.0, -20.0))
        eng.set_version("drama3")
        with mock.patch.object(te, "measure", fake):
            self.assertEqual(eng.usual("V", "a", "ZH")["level"], -20.0)
        self.assertEqual(len(measured), n + 2 + len(te.USUAL_TEXTS["ZH"]))  # another model: its own usual level


if __name__ == "__main__":
    unittest.main()
