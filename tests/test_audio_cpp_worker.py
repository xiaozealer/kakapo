"""Exercise the bundled audio.cpp worker without downloading models or launching its server."""
import base64
import io
import json
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from kakapo.runtime.registry import BUNDLED


class WorkerFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = str(self.root / "source.wav")
        self.target = str(self.root / "target.wav")
        sf.write(self.src, np.full(16000, 0.1), 16000)
        sf.write(self.target, np.full(24000, 0.2), 24000)
        self.item = {"audio": self.src, "out": str(self.root / "result.wav"), "voice": {"refs": [{"audio": self.target}]}}

    def worker(self, family, op="convert_voice/1", frames=24960, table=None):
        folder = BUNDLED / "kakapo.audio-cpp"
        facts = {"contract": op, "family": family, "sample_rate": 44100 if op == "convert_voice/1" else 24000}
        (self.root / "model.json").write_text(json.dumps(facts))
        script = folder / "worker.py"
        if table:
            script = Path(shutil.copyfile(script, self.root / "worker.py"))
            (self.root / "families.toml").write_text(table)
        with patch.object(sys, "path", [str(folder), *sys.path]), patch.object(sys, "argv", ["worker", "--model", str(self.root)]), patch.dict(sys.modules):
            sys.modules.pop("_vs_worker", None)
            w = runpy.run_path(str(script))
        self.error = w["WorkerError"]
        worker = w["AudioCpp"]()
        buf = io.BytesIO()
        sf.write(buf, np.full(frames, 0.3), 24000, format="WAV")
        worker.run = Mock(return_value={"audio": base64.b64encode(buf.getvalue()).decode()})
        self.run_item = lambda: worker.run_item(op, self.item, {}, Mock())
        return worker


class Singing(WorkerFixture):
    @unittest.skipIf(sys.platform == "win32", "POSIX server signals")
    def test_supervisor_reaps_a_server_that_defers_sigterm(self):
        worker = self.worker("vevo2")
        supervise = worker.start.__globals__["SUPERVISE"]
        # The real server can defer shutdown until the current inference ends.
        server = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  "print('ready', flush=True); time.sleep(8)")
        with subprocess.Popen([sys.executable, "-c", supervise, sys.executable, "-c", server],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as supervisor:
            self.assertEqual(supervisor.stdout.readline().strip(), b"ready")
            supervisor.stdin.close()
            self.assertEqual(supervisor.wait(timeout=4), (-signal.SIGKILL) % 256)

    def test_svc_uses_distinct_source_and_reference_and_aligns_frames(self):
        app = self.worker("vevo2")
        result = self.run_item()
        req = app.run.call_args.args[0]
        self.assertEqual(req["audio"], str(Path(self.src).resolve()))
        self.assertEqual(req["voice_ref"], {"type": "path", "path": str(Path(self.target).resolve())})
        self.assertEqual(req["options"]["route"], "style_preserved_svc")
        self.assertIs(req["options"]["use_pitch_shift"], False)
        self.assertEqual(result["audio"]["dur"], 1)
        self.assertEqual(sf.info(self.item["out"]).frames, 44100)
        self.item["pitch_shift"] = 1
        self.run_item()
        options = app.run.call_args.args[0]["options"]
        self.assertEqual(options["source_shift_steps"], 1)
        self.assertIs(options["use_pitch_shift"], True)
        app = self.worker("future", table="[convert_voice.future]")
        with self.assertRaisesRegex(self.error, "cannot change pitch"):
            self.run_item()
        app.run.assert_not_called()

    def test_pitch_option_comes_from_family_and_duration_mismatch_fails(self):
        self.item["pitch_shift"] = -2
        for family, key in (("soulx_singer", "pitch_shift"), ("seed_vc", "semitone_shift")):
            app = self.worker(family, frames=12000)
            with self.assertRaisesRegex(self.error, "duration"):
                self.run_item()
            self.assertEqual(app.run.call_args.args[0]["options"][key], -2)
        self.assertFalse(Path(self.item["out"]).exists())

    def test_pitch_limits_follow_the_runtime_spec(self):
        app = self.worker("unseen", table="""[convert_voice.unseen]
pitch_as = "semitone_shift"
pitch_min = -1
pitch_max = 3
""")
        self.item["pitch_shift"] = 0.5
        self.run_item()
        self.assertEqual(app.run.call_args.args[0]["options"]["semitone_shift"], 0.5)
        for value in (-2, 4, float("nan")):
            self.item["pitch_shift"] = value
            with self.assertRaises(self.error):
                self.run_item()
        app.run.assert_called_once()

    def test_silent_selection_does_not_submit_inference_or_create_a_take(self):
        for family, seconds in (("vevo2", 10), ("soulx_singer", 49), ("seed_vc", 22), ("future", 25)):
            with self.subTest(family=family):
                app = self.worker(family, table="[convert_voice.future]" if family == "future" else None)
                app.tmp = self.root
                x = np.zeros(seconds * 16000)
                x[::16000] = .0008
                sf.write(self.src, x, 16000)
                with self.assertRaisesRegex(self.error, "Choose a section"):
                    self.run_item()
                app.run.assert_not_called()
                self.assertFalse(Path(self.item["out"]).exists())

    def test_new_family_skips_instrumental_break_and_outro_without_losing_sync(self):
        app = self.worker("future", table="[convert_voice.future]")
        app.tmp = self.root
        rate = 44100
        x = np.zeros(rate * 87 + 17, dtype="float32")
        x[rate:3 * rate] = .1
        x[30 * rate:30 * rate + 16] = .0009
        x[48 * rate:50 * rate] = .2
        sf.write(self.src, x, rate, subtype="FLOAT")
        app.run.side_effect = lambda req, progress: {"audio": base64.b64encode(Path(req["audio"]).read_bytes()).decode()}
        self.run_item()
        self.assertEqual(app.run.call_count, 2)
        y, sr = sf.read(self.item["out"])
        self.assertEqual(sr, rate)
        x[30 * rate:30 * rate + 16] = 0
        np.testing.assert_allclose(y, x, atol=1e-7)

    def test_direct_singing_requires_one_reference_and_no_source(self):
        app = self.worker("vevo2_text_to_singing", "speak/1")
        self.item.pop("audio")
        self.item["text"] = "A song"
        self.run_item()
        req = app.run.call_args.args[0]
        self.assertEqual(req["text"], "A song")
        self.assertEqual(req["options"]["route"], "text_to_singing")
        self.assertNotIn("audio", req)
        for count in (2, 0):
            self.item["voice"]["refs"] = [{"audio": self.target}] * count
            with self.assertRaisesRegex(self.error, "target voice"):
                self.run_item()
        app.run.assert_called_once()


class WholeSong(WorkerFixture):
    def setUp(self):
        super().setUp()
        self.app = self.worker("future", table='[convert_voice.future]\ntask="svc"\npitch_as="pitch_shift"\npitch_integer=true')
        self.app.tmp = self.root
        self.app.spec = {"options": {"request": [{"name": "audio_chunk_duration_sec", "type": "float"}]}}
        self.samples = np.full(44100 * 46, .2, dtype="float32")
        self.samples[44100 * 5:44100 * 8] = 0
        sf.write(self.src, self.samples, 44100, subtype="FLOAT")
        self.item["pitch_shift"] = -3

    @staticmethod
    def echo(req, progress):
        return {"audio": base64.b64encode(Path(req["audio"]).read_bytes()).decode()}

    def test_one_native_request_for_a_future_runtime(self):
        self.app.run.side_effect = self.echo
        lowering = self.run_item()["lowering"]
        self.app.run.assert_called_once()
        req = self.app.run.call_args.args[0]
        self.assertEqual(req["audio"], str(Path(self.src).resolve()))
        self.assertEqual(req["options"], {"audio_chunk_duration_sec": 22, "pitch_shift": -3})
        self.assertEqual(lowering["processing"], "single_request")
        np.testing.assert_allclose(sf.read(self.item["out"])[0], self.samples, atol=1e-6)

    def test_capacity_fallback_reuses_one_shift_and_omits_native_window_settings(self):
        def answer(req, progress):
            if "audio_chunk_duration_sec" in req["options"]:
                raise self.error("invalid", "Input is too long")
            return self.echo(req, progress)

        self.app.run.side_effect = answer
        result = self.run_item()
        self.assertEqual(result["lowering"]["processing"], "studio_windows")
        self.assertGreater(self.app.run.call_count, 2)
        for call in self.app.run.call_args_list[1:]:
            self.assertEqual(call.args[0]["options"], {"pitch_shift": -3})
        np.testing.assert_allclose(sf.read(self.item["out"])[0], self.samples, atol=1e-6)

    def test_offline_runtime_can_manage_its_own_windows_without_options(self):
        self.app.spec = {"tasks": ["svc"], "modes": ["offline"]}
        self.assertTrue(self.app.whole_request(269))
        self.assertFalse(self.app.whole_request(3600))
        self.app.run.side_effect = self.echo
        self.run_item()
        self.app.run.assert_called_once()
        self.assertEqual(self.app.run.call_args.args[0]["options"], {"pitch_shift": -3})

    def test_cancel_during_capacity_failure_never_starts_fallback(self):
        class Cancelled(Exception):
            pass

        def progress(*args):
            if self.app.run.called:
                raise Cancelled()

        self.app.run.side_effect = self.error("failed", "Input too long")
        with self.assertRaises(Cancelled):
            self.app.convert(self.item, progress)
        self.app.run.assert_called_once()
        self.assertFalse(Path(self.item["out"]).exists())

    def test_bad_reference_is_not_retried(self):
        self.app.run.side_effect = self.error("invalid", "Missing voice reference")
        with self.assertRaisesRegex(self.error, "Missing voice"):
            self.run_item()
        self.app.run.assert_called_once()

    def test_clock_corrects_accumulating_lag_but_leaves_unrelated_audio_alone(self):
        from scipy.signal import resample_poly

        rng = np.random.default_rng(19)
        vocal = np.repeat(rng.uniform(.02, .4, 800), 800).astype("float32")[:, None]
        delayed = np.pad(resample_poly(vocal, 1001, 1000, axis=0), ((160, 0), (0, 0)))
        fixed = self.app.align_clock(vocal, 8000, delayed, 8000)
        self.assertLess(abs(len(fixed) - len(vocal)), 80)
        n = min(len(fixed), len(vocal))
        self.assertLess(np.mean(abs(fixed[:n] - vocal[:n])), .01)  # within one 10 ms envelope bin
        for other in (vocal, vocal[::-1], np.zeros_like(vocal)):
            self.assertIs(self.app.align_clock(vocal, 8000, other, 8000), other)

    def test_retry_is_local_and_only_used_if_the_phrase_recovers(self):
        # Real rests and a brief dip should not trigger additional requests.
        damaged = self.samples.copy()
        damaged[44100:2 * 44100] = 0
        damaged[18 * 44100:21 * 44100] = 0
        path = self.root / "loss.wav"
        sf.write(path, damaged, 44100, subtype="FLOAT")

        def answer(req, progress):
            if req["audio"] == str(Path(self.src).resolve()):
                return self.echo({"audio": path}, progress)
            self.assertEqual(req["options"], {"pitch_shift": -3})
            self.assertLess(sf.info(req["audio"]).duration, 11)
            self.assertEqual(req["voice_ref"]["path"], str(Path(self.target).resolve()))
            if not recover:
                info = sf.info(req["audio"])
                sf.write(req["audio"], np.zeros(info.frames), info.samplerate)
            return self.echo(req, progress)

        self.app.run.side_effect = answer
        for recover in (False, True):
            self.app.run.reset_mock()
            result = self.run_item()["lowering"]
            self.assertEqual(self.app.run.call_count, 2)
            self.assertEqual(result["processing"], "whole_with_retries")
            self.assertEqual([r["used"] for r in result["phrase_retries"]], [recover])
            y, sr = sf.read(self.item["out"])
            self.assertEqual(len(y), len(damaged))
            np.testing.assert_allclose(y[:16 * sr], damaged[:16 * sr], atol=1e-6)
            np.testing.assert_allclose(y[18 * sr:21 * sr], .2 if recover else 0, atol=1e-6)
            np.testing.assert_allclose(y[23 * sr:], damaged[23 * sr:], atol=1e-6)
