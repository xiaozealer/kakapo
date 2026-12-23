"""`kakapo plugins try` (runtime/plugin_try.py): one plugin's worker on recordings or on a text, each item's result
in one line. Stand-in plugins only, in a temporary workspace: the score_quality/1 stand-in of test_dev_loop (its worker
says what it was sent), and folders `plugins new` makes, whose workers give stand-in results. An installed plugin's
"environment" is a script that runs this interpreter. No model is loaded and nothing is downloaded."""
import io
import os
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo.runtime import plugins_cli
from kakapo.runtime import scaffold as sc
from kakapo.runtime import setup as su
from tests.helpers import WorkspaceCase
from tests.test_dev_loop import SCORE_TOML, SCORE_WORKER, SHIM

# the stand-in tells what it was handed: 4 for a 32-bit float WAV (2 otherwise), +0.5 at 16 kHz, +0.25 when mono
SAYS_WHAT_IT_GOT = SCORE_WORKER.replace(
    "round(1.0 + len(y) / sr, 3)",
    '{"FLOAT": 4.0}.get(info.subtype, 2.0) + (sr == 16000) * 0.5 + (info.channels == 1) * 0.25')


class Try(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.env_patch = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_DEVICE": "cpu"})
        self.env_patch.start()
        self.elsewhere = Path(self.ws) / "elsewhere"
        self.elsewhere.mkdir()

    def tearDown(self):
        self.env_patch.stop()
        super().tearDown()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = plugins_cli.main(["try", *argv])
        return code, out.getvalue(), err.getvalue()

    def score_folder(self, where, worker=SAYS_WHAT_IT_GOT, measure="trial.snr-1to5"):
        folder = Path(where) / "trial.score"
        (folder / "locks").mkdir(parents=True)
        (folder / "locks/cpu.txt").write_text("")
        (folder / "plugin.toml").write_text(SCORE_TOML.replace("MEASURE", measure))
        (folder / "worker.py").write_text(worker)
        shutil.copy(SHIM, folder / "_vs_worker.py")
        return folder

    def own_env(self, pid="trial.score"):
        env = Path(self.ws) / f"work/envs/{pid}-cpu"
        (env / "bin").mkdir(parents=True)
        py = env / "bin" / "python"
        py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        py.chmod(0o755)
        (env / su.DONE).write_text("")
        return str(py)

    def wav(self, name, secs=0.5, sr=22050, channels=1):
        f = Path(self.ws) / name
        y = (0.3 * np.sin(np.arange(int(secs * sr)) / 7)).astype(np.float32)
        sf.write(str(f), np.stack([y] * channels, 1) if channels > 1 else y, sr, subtype="PCM_16")
        return str(f)

    def test_a_folder_not_installed_runs_with_the_studios_python_and_gets_a_float_wav(self):
        folder = self.score_folder(self.elsewhere)
        a, b = self.wav("a.wav"), self.wav("b.wav", sr=44100, channels=2)
        code, out, err = self.cli(str(folder), a, b)
        self.assertEqual(code, 0, out + err)
        self.assertIn("This runs the plugin's worker on this computer", out)
        self.assertIn("Score stand-in (trial.score, a folder, neither installed nor linked here), score_quality/1", out)
        self.assertIn(f"with {sys.executable} (this Python, the studio's own", out)
        # 32-bit float, 16 kHz, mono: as the studio's quality step sends a clip; the score is said on its scale
        self.assertIn(f"{a}: score 4.750 (on 1 to 5, higher is better; measure trial.snr-1to5); flags FLOAT, 16000", out)
        self.assertIn(f"{b}: score 4.750", out)

    def test_an_installed_plugin_runs_in_its_own_environment_by_id_or_folder(self):
        folder = self.score_folder(Path(self.ws) / "work/plugins")
        py = self.own_env()
        code, out, err = self.cli("trial.score", self.wav("a.wav"))
        self.assertEqual(code, 0, out + err)
        self.assertIn("(trial.score, installed)", out)
        self.assertIn(f"with {py} (trial.score's environment, variant cpu)", out)
        self.assertIn("score 4.750", out)
        # a step would refuse it (its measure is not UTMOS22's): try runs it all the same
        self.assertIn("measure trial.snr-1to5", out)
        # a folder of the same id elsewhere: run with the installed plugin's environment, and it says so
        mine = self.score_folder(self.elsewhere, worker=SCORE_WORKER)
        code, out, _ = self.cli(str(mine), self.wav("b.wav", secs=1.0))
        self.assertEqual(code, 0, out)
        self.assertIn("this folder, with the installed trial.score's environment", out)
        self.assertIn("`plugins try` runs this folder with that plugin's environment and weights", out)
        self.assertIn("score 2.000", out)  # its own worker: 1 + the seconds it hears
        self.assertEqual(folder.name, "trial.score")

    def test_a_failed_item_and_a_worker_that_cannot_start_fail_the_command(self):
        worker = SCORE_WORKER.replace("        info = sf.info", "        raise WorkerError('invalid', 'This clip is too short.', "
                                      "{'reason': 'too_short'})\n        info = sf.info").replace(
            "from _vs_worker import Worker", "from _vs_worker import Worker, WorkerError")
        folder = self.score_folder(self.elsewhere, worker=worker)
        code, out, _ = self.cli(str(folder), self.wav("a.wav"))
        self.assertEqual(code, 1)
        self.assertIn("a.wav: failed: This clip is too short. (invalid, {'reason': 'too_short'})", out)
        (folder / "worker.py").write_text("raise SystemExit('no model here')\n")
        code, out, err = self.cli(str(folder), self.wav("a.wav"))
        self.assertEqual(code, 1)
        self.assertIn("Score stand-in's worker did not answer", err)
        self.assertIn("no model here", err)  # the worker's own stderr

    def test_a_text_is_spoken_and_the_file_written_is_said(self):
        folder = Path(sc.make("me.voice", ["speak/1"], ["cpu"], self.elsewhere / "me.voice"))
        dest = Path(self.ws) / "said" / "hello.wav"
        code, out, err = self.cli(str(folder), "--text", "Hello there.", "--lang", "en", "-o", str(dest))
        self.assertEqual(code, 0, out + err)
        self.assertIn(", speak/1, variant cpu", out)
        self.assertIn(f"'Hello there.': wrote {dest} (", out)
        self.assertIn("Hz, 1 channel)", out)
        self.assertTrue(dest.is_file() and sf.info(str(dest)).frames > 0)
        # with a clip of a voice (voice.refs), handed over as a float WAV too
        code, out, err = self.cli(str(folder), "--text", "Again.", "--ref", self.wav("ref.wav", secs=1.0), "-o", str(dest))
        self.assertEqual(code, 0, out + err)

    def test_sounds_music_and_stems(self):
        for op in ("sfx/1", "music/1"):
            name = "me." + op.split("/")[0]
            folder = Path(sc.make(name, [op], ["cpu"], self.elsewhere / name))
            code, out, err = self.cli(str(folder), "--text", "rain on a roof", "--dur", "1.5")
            self.assertEqual(code, 0, out + err)
            self.assertRegex(out, r"'rain on a roof': wrote \S+\.wav \(1\.50 s, ")
        folder = Path(sc.make("me.split", ["separate/1"], ["cpu"], self.elsewhere / "me.split"))
        stems = Path(self.ws) / "stems"
        a = self.wav("mix.wav", secs=1.0)
        code, out, err = self.cli(str(folder), a, a, "-o", str(stems))
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"{a}: stems written: speech {stems / 'mix-speech.wav'} (1.00 s, 44100 Hz, 2 channels)", out)
        self.assertIn(str(stems / "mix-2-speech.wav"), out)  # the same file twice: its own names

    def test_a_text_is_translated_line_by_line_into_the_language_asked(self):
        folder = Path(sc.make("me.words", ["translate/1"], ["cpu"], self.elsewhere / "me.words"))
        code, out, err = self.cli(str(folder), "--text", "We bake every morning.\n\nThe ovens are hot.", "--to", "zh",
                                  "--lang", "en", "--context", "a bakery")
        self.assertEqual(code, 0, out + err)
        self.assertIn(", translate/1, variant cpu", out)
        # the scaffold's stand-in gives "[<to>] <text>": each line is a segment of its own, blank lines left out
        self.assertIn("'We bake every morning.'...: into zh: s1 '[zh] We bake every morning.'; s2 '[zh] The ovens are hot.'", out)
        code, _, err = self.cli(str(folder), "--text", "Hello.")
        self.assertEqual(code, 2)
        self.assertIn("translate/1 needs --to", err)

    def test_listening_operations_say_their_results_in_a_line(self):
        a = self.wav("a.wav")
        want = {"transcribe/1": "heard 'stand-in words' (en), 1 segment", "diarize/1": "1 turn, 1 speaker: 0.000-",
                "embed_speaker/1": "a vector of ", "emotion/1": "moods "}
        for op, said in want.items():
            name = "me." + op.split("/")[0].replace("_", "-")
            folder = Path(sc.make(name, [op], ["cpu"], self.elsewhere / name))
            code, out, err = self.cli(str(folder), a)
            self.assertEqual(code, 0, out + err)
            self.assertIn(f"{a}: {said}", out)

    def test_what_try_refuses(self):
        folder = self.score_folder(self.elsewhere)
        self.assertEqual(self.cli(str(folder))[0], 2)  # nothing given
        self.assertEqual(self.cli(str(folder), "/no/such.wav")[0], 2)
        code, _, err = self.cli(str(folder), "--text", "hi")
        self.assertEqual(code, 1)
        self.assertIn("no operation that takes a text", err)
        code, _, err = self.cli(str(folder), "--op", "speak/1", self.wav("a.wav"))
        self.assertEqual(code, 1)
        self.assertIn("does not do speak/1", err)
        code, _, err = self.cli("nobody.here", self.wav("a.wav"))
        self.assertEqual(code, 1)
        self.assertIn("No folder or plugin is called 'nobody.here'", err)
        edit = Path(sc.make("me.edit", ["edit_speech/1"], ["cpu"], self.elsewhere / "me.edit"))
        code, _, err = self.cli(str(edit), "--op", "edit_speech/1", self.wav("a.wav"))
        self.assertEqual(code, 1)
        self.assertIn("`plugins try` does not run edit_speech/1 yet", err)
        self.assertIn("plugins check <id or folder> --run", err)

    def test_its_help_says_it_starts_a_real_worker(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            plugins_cli.main(["try", "--help"])
        self.assertIn("STARTS ITS WORKER", out.getvalue())


MODEL_TOML = """
[plugin]
id = "hf.someone-x"
name = "x"
version = "1.0.0"
code_licence = "Apache-2.0"
[about]
en = "x"
zh = "x"
[licence]
weights = "mit"
commercial_use = "yes"
outputs = "unrestricted"
[model]
runtime = "kakapo.mlx-audio"
family = "voxcpm2"
[[variant]]
name = "mlx"
backend = "mlx"
memory_gb = 8
[[variant.weights]]
source = "huggingface"
repo = "someone/x"
size_mb = 10
[[op]]
contract = "speak/1"
languages = ["en"]
sample_rate = 24000
[op.voice]
modes = ["clone"]
"""


class TryAModelOfARuntime(Try):
    """A model added from Hugging Face is data only ([model]): try runs it with its runtime's worker, as the studio does."""

    def test_it_gets_its_runtimes_worker(self):
        from kakapo.runtime import plugin_try as pt
        from kakapo.runtime import registry as rg

        folder = Path(self.ws) / "work/plugins/hf.someone-x"
        folder.mkdir(parents=True)
        folder.joinpath("plugin.toml").write_text(MODEL_TOML)
        seen = {}

        class Pool:
            def run(self, plugin, op, items):
                seen["command"] = plugin.command("py")
                raise RuntimeError("stopped here")

            def close(self, *a, **k):
                pass

            shutdown = stop = stop_all = close

        with mock.patch.object(pt, "start", lambda plugin, how, ws, log: Pool()):
            code, out, err = self.cli("hf.someone-x", "--text", "hello")
        self.assertEqual(seen["command"][:2], ["py", str(rg.BUNDLED / "kakapo.mlx-audio" / "worker.py")], out + err)
