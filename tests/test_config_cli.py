import contextlib
import io
import json
import os
import unittest

import pytest

from kakapo import cli, config
from kakapo.progress import Progress
from tests.helpers import WorkspaceCase


class ConfigTest(WorkspaceCase):
    def test_workspace_comes_from_the_environment(self):
        self.assertEqual(str(config.workspace()), self.ws)
        self.assertEqual(str(config.enter_workspace()), self.ws)
        self.assertEqual(os.path.realpath(os.getcwd()), self.ws)

    def test_missing_workspace_is_a_clear_error(self):
        os.environ["KAKAPO_WORKSPACE"] = os.path.join(self.ws, "does-not-exist")
        with self.assertRaises(SystemExit):
            config.enter_workspace()

    def test_defaults_follow_the_workspace_and_can_be_overridden(self):
        from unittest.mock import patch

        with patch.dict(os.environ, KAKAPO_BACKEND="cuda", KAKAPO_SPEECH_PYTHON=""):
            self.assertEqual(config.worker_python("speech"), os.path.join(self.ws, "work/runtimes/speech-cuda-py313/bin/python"))
            os.environ["KAKAPO_SPEECH_PYTHON"] = "/other/python"
            self.assertEqual(config.worker_python("speech"), "/other/python")

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_the_speech_model_to_start_with(self):
        """Read from the narrators' manifests and set-up state: the one last chosen while it narrates here, else the first
        set up in [catalogue] order, else this computer's default."""
        from unittest import mock

        from kakapo import models
        from kakapo.runtime import setup

        os.environ.pop("KAKAPO_SPEECH", None)
        ready = set()

        def state(plugin, workspace=None):
            return {"ready": plugin.id in ready}

        with mock.patch.object(setup, "state", state):
            with mock.patch.object(models, "default_speech", return_value="voxcpm2"):
                self.assertEqual(config.speech_model(), "voxcpm2")  # nothing set up: this computer's default, for the setup sheet
            with mock.patch.object(models, "default_speech", return_value="drama3"):
                self.assertEqual(config.speech_model(), "drama3")
            ready.add("indexteam.indextts2")
            self.assertEqual(config.speech_model(), "2.0")  # only IndexTTS 2.0 set up
            ready.add("openbmb.voxcpm2")
            self.assertEqual(config.speech_model(), "voxcpm2")  # the first in [catalogue] order
            if config.backend() == "mlx":  # The local server build requires an explicit choice
                ready.add("fishaudio.drama3")
                self.assertEqual(config.speech_model(), "drama3")
                ready.discard("fishaudio.drama3")
            with mock.patch.dict(os.environ, {"KAKAPO_SPEECH": "2.0"}):
                self.assertEqual(config.speech_model(), "2.0")  # the one last chosen
            with mock.patch.dict(os.environ, {"KAKAPO_SPEECH": "2.5"}):
                self.assertEqual(config.speech_model(), "voxcpm2")  # dropped: not offered any more

    def test_pipeline_backend(self):
        from unittest import mock

        os.environ.pop("KAKAPO_PIPELINE_BACKEND", None)
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"}):
            self.assertEqual(config.pipeline_backend(), "mlx")
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "cuda"}):
            self.assertEqual(config.pipeline_backend(), "pytorch")
        os.environ["KAKAPO_PIPELINE_BACKEND"] = "PyTorch"
        try:
            self.assertEqual(config.pipeline_backend(), "pytorch")
            os.environ["KAKAPO_PIPELINE_BACKEND"] = "cuda"
            with self.assertRaises(SystemExit):
                config.pipeline_backend()
        finally:
            del os.environ["KAKAPO_PIPELINE_BACKEND"]

    def test_converted_speech_weights_live_in_the_workspace_per_version(self):
        self.assertEqual(str(config.speech_weights_dir("2.5")), os.path.join(self.ws, "work/models/speech_mlx/2.5"))
        os.environ["KAKAPO_SPEECH_WEIGHTS"] = "/somewhere/else"
        try:
            self.assertEqual(str(config.speech_weights_dir("2.0")), "/somewhere/else/2.0")
        finally:
            del os.environ["KAKAPO_SPEECH_WEIGHTS"]

    def test_child_processes_can_import_the_package(self):
        env = config.child_env()
        self.assertIn(str(config.PACKAGE_PARENT), env["PYTHONPATH"].split(os.pathsep))
        self.assertEqual(env["KAKAPO_WORKSPACE"], self.ws)

    def test_progress_file_is_written_into_the_workspace(self):
        pr = Progress("unit", "Title", "sub", [("a", 10), ("b", 5)])
        pr.start("a")
        pr.update("a", 0.5, 5, "half")
        pr.done("a")
        pr.finish()
        with open(os.path.join(self.ws, "work/progress/unit.json")) as f:
            d = json.load(f)
        self.assertEqual([s["status"] for s in d["stages"]], ["done", "pending"])
        self.assertIn("finished", d)
        self.assertTrue(os.path.exists(os.path.join(self.ws, "work/progress/latest.json")))


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_help_lists_every_command(self):
        code, out, _ = self.run_cli("--help")
        self.assertEqual(code, 0)
        for name in cli.COMMANDS:
            self.assertIn(name, out)

    def test_unknown_command_fails(self):
        code, _, err = self.run_cli("no-such-command")
        self.assertEqual(code, 2)
        self.assertIn("unknown command", err)


if __name__ == "__main__":
    unittest.main()
