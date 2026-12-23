"""Music removal through the worker of the plugin that answers the "separate" step (separate/1): Add Voice's files
(pipeline/addvoice.remove_music, separate.separate_files) and an audiobook bank's turns (`kakapo separate
--bank_only`, separate.separate_turns), and the user's sentence when no plugin can make it. No model: steps.plugin /
steps.run are stood in for."""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import librosa
import numpy as np
import soundfile as sf

from kakapo.pipeline import addvoice
from kakapo.pipeline import separate as sep
from kakapo.runtime import protocol
from kakapo.services import steps
from tests.helpers import WorkspaceCase

sys.path.insert(0, str(Path(__file__).resolve().parent / "plugins_audio"))
from _common import plugin_worker  # noqa: E402

PLUGIN = SimpleNamespace(id="kimberleyjensen.mel-band-roformer")  # what steps.plugin("separate") gives


class Worker:
    """Stands in for steps.run("separate", ...): the "voice" is half of the 44.1 kHz stereo input, written as the worker
    writes it (24-bit WAV at the input's rate); `fail` answers a failed item instead."""

    def __init__(self, fail=None):
        self.calls, self.fail, self.inputs = [], fail, []

    def __call__(self, step, items, options=None, plugin_=None, **kw):
        self.calls.append((step, items, options, plugin_))
        out = []
        for it in items:
            info = sf.info(it["audio"])
            self.inputs.append((info.samplerate, info.channels, info.subtype))
            if self.fail:
                out.append({"ok": False, "key": it["key"], "error": {"code": "failed", "message": self.fail}})
                continue
            x, sr = sf.read(it["audio"], dtype="float32", always_2d=True)
            sf.write(it["out"]["speech"], 0.5 * x, sr, subtype="PCM_24")
            out.append({"ok": True, "key": it["key"], "stems": {"speech": {"uri": it["out"]["speech"], "sample_rate": sr, "channels": x.shape[1], "dur": len(x) / sr}}})
        return out


def not_set_up():
    """No plugin removes music here: the bundled one is not set up (the real steps.run says so)."""
    steps.refresh()
    return mock.patch.object(steps, "installed", return_value=False)


class RemoveMusicTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.inputs = []
        for name, sr, ch in (("take.wav", 48000, 2), ("talk.flac", 22050, 1)):
            t = np.arange(int(1.3 * sr)) / sr
            y = 0.3 * np.sin(2 * np.pi * 220 * t)
            self.inputs.append(os.path.join(self.ws, name))
            sf.write(self.inputs[-1], np.stack([y] * ch, axis=1), sr)
        self.out_dir = os.path.join(self.ws, "clean")

    def tearDown(self):
        steps.refresh()
        super().tearDown()

    def test_the_worker_makes_the_files(self):
        w, told = Worker(), []
        with mock.patch.object(steps, "run", w):
            out = addvoice.remove_music(self.inputs, self.out_dir, lambda k, n: told.append((k, n)))
        self.assertEqual(out, [os.path.join(self.out_dir, "take.wav"), os.path.join(self.out_dir, "talk.wav")])
        self.assertEqual(told, [(1, 2), (2, 2)])  # after every file
        self.assertEqual(sorted(os.listdir(self.out_dir)), ["take.wav", "talk.wav"])  # no temporary files left
        self.assertEqual(len(w.calls), 2)  # one file per run
        for (step, items, options, p), f in zip(w.calls, self.inputs):
            stem = os.path.splitext(os.path.basename(f))[0]
            self.assertEqual((step, options, items[0]["stems"], items[0]["key"]), ("separate", {"window_s": 0}, ["speech"], stem))
        self.assertEqual(w.inputs, [(44100, 2, "PCM_16")] * 2)  # what the model is given: ffmpeg's 44.1 kHz stereo
        for f, o in zip(self.inputs, out):
            # the same steps on the same voice: separate.model_input, then save_32k_mono of the voice
            raw, voc, ref = (os.path.join(self.ws, x) for x in ("raw.wav", "voc.wav", "ref.wav"))
            sep.model_input(f, raw)
            x, sr = sf.read(raw, dtype="float32")
            sf.write(voc, 0.5 * x, sr, subtype="PCM_24")
            sep.save_32k_mono(voc, ref)
            got, want = sf.read(o), sf.read(ref)
            self.assertEqual((got[1], sf.info(o).channels, sf.info(o).subtype), (32000, 1, "PCM_16"))
            np.testing.assert_array_equal(got[0], want[0])

    def test_no_plugin_is_the_users_sentence_and_leaves_nothing(self):
        with not_set_up(), mock.patch.object(steps, "pool", side_effect=AssertionError("a worker was started")):
            with self.assertRaises(steps.Unavailable) as cm:
                addvoice.remove_music(self.inputs, self.out_dir)
        said = str(cm.exception)
        self.assertTrue(said.startswith("Removing background music needs "), said)
        self.assertIn("under Models, or choose", said)
        self.assertTrue(said.endswith("--set separate=<plugin id>`."), said)
        self.assertEqual(os.listdir(self.out_dir), [])

    def test_the_add_voice_command_ends_with_the_sentence(self):
        printed = []
        with not_set_up(), mock.patch.object(addvoice.config, "enter_workspace"), \
                mock.patch("builtins.print", lambda *a, **kw: printed.append(" ".join(map(str, a)))), \
                mock.patch.object(addvoice, "recognise", side_effect=AssertionError("went on")):
            code = addvoice.main(["--name", "老周", "--clean", self.inputs[0]])
        self.assertEqual(code, 2)
        self.assertTrue(printed[-1].startswith("error: Removing background music needs "), printed)

    def test_a_failed_item_fails_the_files(self):
        with mock.patch.object(steps, "run", Worker(fail="out of memory")), \
                self.assertRaisesRegex(RuntimeError, "music removal failed: take: out of memory"):
            addvoice.remove_music(self.inputs, self.out_dir)
        self.assertEqual(os.listdir(self.out_dir), [])  # neither the 44.1 kHz copy nor a vocals file is left

    def test_a_worker_error_fails_the_files(self):
        def broken(*a, **kw):
            raise protocol.Failed("the model crashed")

        with mock.patch.object(steps, "run", broken), self.assertRaisesRegex(RuntimeError, "music removal failed: .*the model crashed"):
            addvoice.remove_music(self.inputs, self.out_dir)


class BankTurnsTest(WorkspaceCase):
    """`kakapo separate --bank_only`: the turns of the selection that can become bank clips, through the worker."""

    def setUp(self):
        super().setUp()
        os.chdir(self.ws)
        sr = 44100
        t = np.arange(int(20 * sr)) / sr
        self.src = os.path.join(self.ws, "ep.wav")
        sf.write(self.src, np.stack([0.3 * np.sin(2 * np.pi * 220 * t), 0.2 * np.sin(2 * np.pi * 330 * t)], axis=1), sr)
        self.turns = [{"id": f"ep_{k:02d}", "src": self.src, "start": 0.4 + 1.5 * k, "dur": 1.0 + 0.1 * k, "bank": k % 4 != 3} for k in range(12)]
        self.write_json("work/sel/selection.json", self.turns)

    def tearDown(self):
        steps.refresh()
        super().tearDown()

    def run_it(self, *argv):
        with mock.patch.object(sep.config, "enter_workspace"), mock.patch.object(sep, "Progress"):
            sep.main(list(argv))

    def test_the_bank_turns_are_made_by_the_worker_in_batches(self):
        w = Worker()
        with mock.patch.object(steps, "plugin", return_value=PLUGIN), mock.patch.object(steps, "run", w):
            self.run_it("--bank_only")
        bank = [t for t in self.turns if t["bank"]]
        self.assertEqual(sorted(os.listdir("work/sel/clean")), [t["id"] + ".wav" for t in bank])
        self.assertEqual(os.listdir("work/sel/tmp"), [])  # the cuts and voices are gone
        self.assertEqual([len(items) for _, items, _, _ in w.calls], [sep.BATCH, len(bank) - sep.BATCH])  # turns per run
        self.assertTrue(all(c[0] == "separate" and c[2] == {"window_s": 0} and c[3] is PLUGIN for c in w.calls))
        self.assertEqual(set(w.inputs), {(44100, 2, "PCM_16")})
        raw, voc = os.path.join(self.ws, "raw.wav"), os.path.join(self.ws, "voc.wav")
        for t in bank:
            # the turn with PAD around it, halved by the stand-in, read at 32 kHz mono, the padding trimmed
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t['start'] - sep.PAD:.3f}", "-t",
                            f"{t['dur'] + 2 * sep.PAD:.3f}", "-i", self.src, "-ar", "44100", "-ac", "2", raw], check=True)
            x, sr = sf.read(raw, dtype="float32")
            sf.write(voc, 0.5 * x, sr, subtype="PCM_24")
            y, sr = librosa.load(voc, sr=32000, mono=True)
            want = y[int(sep.PAD * sr): int((sep.PAD + t["dur"]) * sr)]
            got, rate = sf.read(f"work/sel/clean/{t['id']}.wav", dtype="float32")
            self.assertEqual(rate, 32000)
            np.testing.assert_allclose(got, want, atol=2 ** -14)  # the 16-bit file: within one step
        w2 = Worker()
        with mock.patch.object(steps, "plugin", return_value=PLUGIN), mock.patch.object(steps, "run", w2):
            self.run_it("--bank_only")  # done turns are skipped
        self.assertEqual(w2.calls, [])

    def test_no_plugin_ends_the_command_with_the_sentence_before_anything_is_cut(self):
        with not_set_up(), self.assertRaises(SystemExit) as cm:
            self.run_it("--bank_only")
        self.assertTrue(str(cm.exception.code).startswith("error: Removing background music needs "), cm.exception.code)
        self.assertEqual(os.listdir("work/sel/tmp"), [])

    def test_a_failed_turn_fails_the_step(self):
        with mock.patch.object(steps, "plugin", return_value=PLUGIN), mock.patch.object(steps, "run", Worker(fail="broken")), \
                self.assertRaisesRegex(RuntimeError, "music removal failed: ep_00: broken"):
            self.run_it("--bank_only")


class WindowTest(WorkspaceCase):
    """The worker's run option window_s: 0 gives the model the whole recording at once (what the studio asks for)."""

    def windows(self, options, seconds=5.0):
        mod = plugin_worker("kimberleyjensen.mel-band-roformer")
        sizes = []

        class Counting(mod.MelBandRoformer):
            chunk_s, overlap_s = 2.0, 0.25

            def separate_chunk(self, x):
                sizes.append(len(x))
                return x * 0.5

        w = Counting()
        src, out = os.path.join(self.ws, "in.wav"), os.path.join(self.ws, "speech.wav")
        x = (0.2 * np.sin(np.arange(int(seconds * 44100)) * 0.01)).astype(np.float32)
        sf.write(src, np.stack([x, x], axis=1), 44100, subtype="FLOAT")
        w.path = lambda p: p
        w.audio_facts = lambda path, uri=None: {"uri": uri, "sample_rate": sf.info(path).samplerate, "channels": sf.info(path).channels, "dur": sf.info(path).duration}
        r = w.run_item("separate/1", {"key": "k", "audio": src, "stems": ["speech"], "out": {"speech": out}}, options, lambda *a: None)
        y, _ = sf.read(out, dtype="float32")
        return sizes, r, y, x

    def test_window_0_is_one_window_of_the_whole_recording(self):
        sizes, r, y, x = self.windows({"window_s": 0})
        self.assertEqual(sizes, [len(x)])
        self.assertEqual(r["stems"]["speech"]["sample_rate"], 44100)
        np.testing.assert_allclose(y[:, 0], 0.5 * x, atol=2 ** -22)

    def test_the_default_is_the_workers_windows(self):
        sizes, _, _, x = self.windows({})
        self.assertGreater(len(sizes), 2)
        self.assertEqual(max(sizes), 2 * 44100)
