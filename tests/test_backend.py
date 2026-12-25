"""The two builds of the models (config.backend): which one runs here, what the catalogue offers for each, the CUDA
environments and downloads, the workers the engines start, and the installer's platform checks. No GPU is needed."""
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import pytest

from kakapo import config, models
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "kakapo"


class BackendCase(WorkspaceCase):
    backend = "cuda"

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": self.backend, "HF_HUB_CACHE": os.path.join(self.ws, "hf")})
        self.env.start()
        for name in ("KAKAPO_EDIT_BACKEND", "KAKAPO_PIPELINE_BACKEND", "KAKAPO_VOXCPM_PYTHON", "KAKAPO_SPEECH_PYTHON",
                     "KAKAPO_INDEXTTS_DIR", "KAKAPO_CUDA_WEIGHTS", "KAKAPO_SPEECH_WEIGHTS", "KAKAPO_DOTS_PYTHON"):
            os.environ.pop(name, None)

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def touch(self, rel, size=0):
        p = Path(self.ws) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\0" * size)
        return p


class ChoiceTest(BackendCase):
    def test_apple_silicon_gets_mlx_and_everything_else_cuda(self):
        os.environ.pop("KAKAPO_BACKEND")
        with mock.patch.object(config, "apple_silicon", return_value=True):
            self.assertEqual(config.backend(), "mlx")
        with mock.patch.object(config, "apple_silicon", return_value=False):
            self.assertEqual(config.backend(), "cuda")
        with mock.patch.object(config.sys, "platform", "linux"), mock.patch.object(config.platform, "machine", return_value="x86_64"):
            self.assertFalse(config.apple_silicon())
        with mock.patch.object(config.sys, "platform", "darwin"), mock.patch.object(config.platform, "machine", return_value="arm64"):
            self.assertTrue(config.apple_silicon())

    def test_the_env_var_overrides_and_is_checked(self):
        for value, want in (("CUDA", "cuda"), (" mlx ", "mlx")):
            os.environ["KAKAPO_BACKEND"] = value
            self.assertEqual(config.backend(), want)
        os.environ["KAKAPO_BACKEND"] = "rocm"
        with self.assertRaises(SystemExit):
            config.backend()

    def test_the_backend_sets_the_defaults_of_the_other_choices(self):
        for backend, pipeline, venv in (("mlx", "mlx", "work/runtimes/voxcpm-mlx-py313"), ("cuda", "pytorch", "work/runtimes/voxcpm-cuda-py313")):
            os.environ["KAKAPO_BACKEND"] = backend
            self.assertEqual(config.pipeline_backend(), pipeline)
            self.assertEqual(config.voxcpm_python(), os.path.join(self.ws, venv, "bin/python"))
        os.environ["KAKAPO_PIPELINE_BACKEND"] = "mlx"
        self.assertEqual(config.pipeline_backend(), "mlx")  # the specific setting still wins

    def test_nvidia_gpus_from_nvidia_smi(self):
        config.nvidia_gpus.cache_clear()
        self.addCleanup(config.nvidia_gpus.cache_clear)
        with mock.patch.object(config.shutil, "which", return_value=None):
            self.assertEqual(config.nvidia_gpus(), ())
        config.nvidia_gpus.cache_clear()
        out = "NVIDIA GeForce RTX 4090, 24564, 580.95.05\nNVIDIA A10, 23028, 580.95.05\nnot a gpu line\n"
        with mock.patch.object(config.shutil, "which", return_value="/usr/bin/nvidia-smi"), \
                mock.patch.object(config.subprocess, "run", return_value=types.SimpleNamespace(stdout=out)):
            got = config.nvidia_gpus()
        self.assertEqual(got[0], {"name": "NVIDIA GeForce RTX 4090", "vram_gb": 24.0, "driver": "580.95.05"})
        self.assertEqual(len(got), 2)


@pytest.mark.usefixtures("optional_speech_catalogue")
class CatalogueTest(BackendCase):
    def test_each_backend_offers_one_build_of_every_model_under_the_same_ids(self):
        mlx, cuda = models.entries("mlx"), models.entries("cuda")
        for group in (mlx, cuda):
            ids = [m["id"] for m in group]
            self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([m["id"] for m in mlx if not m.get("only")], [m["id"] for m in cuda])  # Drama 3 and Breeze TTS 2 are Mac only
        self.assertEqual([m["id"] for m in mlx if m.get("only")], ["drama3", "breeze-tts-2"])  # and Breeze TTS 2 (voice design)
        self.assertEqual({m["id"] for m in models.catalogue()}, {m["id"] for m in cuda})
        self.assertEqual(models.BY_ID["indextts-2.0"]["weights"][1], "IndexTeam/IndexTTS-2")
        os.environ["KAKAPO_BACKEND"] = "mlx"
        self.assertEqual(models.BY_ID["indextts-2.0"]["weights"][1], "zealerx/IndexTTS-2-mlx")
        self.assertNotIn("indextts-2.5", models.BY_ID)  # dropped: VoxCPM2 is the default
        self.assertIn("voxcpm2", models.BY_ID)

    def test_the_cuda_builds_are_the_makers_own_weights(self):
        by = {m["id"]: m for m in models.entries("cuda")}
        self.assertEqual(by["indextts-2.0"]["weights"][:2], ("dir", "IndexTeam/IndexTTS-2"))
        self.assertEqual(by["voxcpm2"]["weights"], ("cache", ["openbmb/VoxCPM2"]))
        self.assertEqual(by["dots-edit"]["weights"], ("cache", ["dots-studio/dots.tts.edit"]))
        self.assertEqual(by["indextts-2.0"]["licence"], "bilibili")
        self.assertFalse(by["indextts-2.0"].get("default"))
        self.assertNotIn("accept", by["indextts-2.0"])  # its licence is shown, never asked to be accepted
        self.assertEqual([i for i, m in by.items() if m.get("default")], ["voxcpm2", "director-0.8b"])  # the speech model and the chat model to start with
        for m in by.values():
            self.assertIn(m["licence"], models.LICENCES)
            self.assertGreater(m["memory_gb"], 0)

    def test_status_says_vram_and_whether_it_was_measured(self):
        s = next(x for x in models.catalogue() if x["id"] == "indextts-2.0")
        self.assertEqual((s["backend"], s["source"]), ("cuda", "IndexTeam/IndexTTS-2"))
        self.assertIn("measured", s)
        self.assertFalse(s["installed"])


@pytest.mark.usefixtures("optional_speech_catalogue")
class EnvironmentTest(BackendCase):
    def test_every_environment_has_its_pinned_list(self):
        for backend, envs in models.ENVS_BY_BACKEND.items():
            self.assertEqual(set(envs), {"main", "speech", "voxcpm", "edit", "separate"} | ({"pipeline"} if backend == "cuda" else set()), backend)
            for name, (_, _, pinned, _) in envs.items():
                self.assertTrue((ROOT / "requirements" / pinned).exists(), f"{backend}/{name}: {pinned}")
        from kakapo.runtime import registry as rg

        for m in models.CATALOGUE:
            if not m["env"]:  # a variant run by a runtime: the environment of the runtime's lock (docs/design/ADAPTERS.md)
                self.assertTrue(rg.load(backend=m["backend"], installed=False).get(m["plugin"]).variant.runtime, m["id"])
                continue
            self.assertIn(m["env"], models.ENVS_BY_BACKEND[m.get("backend") or "cuda"])

    def test_the_linux_lists_have_no_macos_packages_and_the_gpu_ones_have_cuda_torch(self):
        for name, (_, _, pinned, _) in models.ENVS_BY_BACKEND["cuda"].items():
            lines = [x.split("==")[0].strip().lower() for x in (ROOT / "requirements" / pinned).read_text().splitlines() if x and not x.startswith("#")]
            self.assertFalse({"mlx", "mlx-metal", "mlx-lm", "mlx-audio"} & set(lines), pinned)
            self.assertIn("torch", lines, pinned)
            if name in ("speech", "voxcpm", "edit"):  # the same CUDA 12.8 PyTorch, so uv keeps one copy
                self.assertIn("torch==2.8.0", (ROOT / "requirements" / pinned).read_text().replace(" ", ""), pinned)

    def test_cuda_speech_installs_the_official_code_without_dependencies(self):
        with mock.patch.object(models, "uv", return_value="/bin/uv"):
            cmds = models.env_commands("speech")
        self.assertIn("transformers==4.52.1", cmds[1][2])  # index-tts's own lock
        self.assertNotIn("+cu128", cmds[1][2])
        self.assertEqual(cmds[-2][-2], "--no-deps")
        self.assertRegex(cmds[-2][-1], r"^indextts @ https://github\.com/index-tts/index-tts/archive/[0-9a-f]{40}\.zip$")  # pinned to a commit
        self.assertEqual(cmds[-1][-3:], ["--no-deps", "--reinstall", str(models.package_folder("kakapo-indextts"))])  # then the workers' package
        self.assertEqual(cmds[0][-1], str(Path(models.env_python("speech")).parents[1]))
        with mock.patch.object(models, "uv", return_value="/bin/uv"):
            self.assertRegex(models.env_commands("edit")[-1][-1], r"^dots\.tts @ https://github\.com/[\w./-]+/archive/[0-9a-f]{40}\.zip$")
            self.assertIn("voxcpm==2.0.3", models.env_commands("voxcpm")[1][2])
            self.assertEqual({models.envs()[e][2].name for e in ("main", "pipeline")}, {"pipeline-cuda.txt"})  # one list: the installer's and the runtime's
        # each is the lock file of a bundled plugin that runs there
        self.assertEqual({models.envs()[e][2].name for e in ("speech", "voxcpm", "edit")}, {"speech-cuda.txt", "voxcpm-cuda.txt", "edit-cuda.txt"})


@pytest.mark.usefixtures("optional_speech_catalogue")
class IndexDownloadTest(BackendCase):
    def test_the_download_runs_in_the_speech_environment(self):
        m = models.BY_ID["indextts-2.0"]
        cmd = models.download_command(m)
        self.assertEqual(cmd[0], models.env_python("speech"))
        self.assertEqual(cmd[1:4], ["-m", "vs_indextts.download", "IndexTeam/IndexTTS-2"])
        self.assertEqual(cmd[4:], [str(config.cuda_weights_dir("2.0")), str(config.cuda_weights_dir("hf_cache"))])

    def test_scripted_download_is_ready_only_after_the_worker_succeeds(self):
        from kakapo.runtime import registry, setup

        plugin = registry.load(installed=False).get("indexteam.indextts2")
        target = config.cuda_weights_dir("2.0")
        self.assertEqual(setup.weights_paths(plugin, self.ws)["helpers"], str(target.with_name("hf_cache")))

        def incomplete(cmd, stop):
            target.mkdir(parents=True, exist_ok=True)
            (target / "config.json").touch()
            raise RuntimeError("helper download interrupted")

        with mock.patch.object(setup, "env_ready", return_value=True), mock.patch.object(setup, "package_ready", return_value=True):
            with self.assertRaisesRegex(setup.SetupError, "helper download interrupted"):
                setup.set_up(plugin, self.ws, run=incomplete, verify=False, share=False)
            self.assertFalse((target / models.DONE_MARK).exists())
            self.assertFalse(models.weights_ready(models.BY_ID["indextts-2.0"]))
            setup.set_up(plugin, self.ws, run=lambda cmd, stop: None, verify=False, share=False)
            self.assertTrue((target / models.DONE_MARK).exists())
            self.assertTrue(models.weights_ready(models.BY_ID["indextts-2.0"]))

    def test_ready_once_marked_and_the_helpers_go_with_it(self):
        m20 = models.BY_ID["indextts-2.0"]
        self.touch("work/models/speech_cuda/2.0/gpt.pth", 1000)
        self.touch("work/models/speech_cuda/hf_cache/w2v-bert-2.0/model.safetensors", 5000)
        self.assertFalse(models.weights_ready(m20))
        self.assertEqual(models._bytes_on_disk(m20), 6000)  # the helpers count towards the download
        self.touch("work/models/speech_cuda/2.0/" + models.DONE_MARK)
        self.assertTrue(models.weights_ready(m20))
        models.remove(m20)
        self.assertFalse((Path(self.ws) / "work/models/speech_cuda/2.0").exists())
        self.assertFalse((Path(self.ws) / "work/models/speech_cuda/hf_cache").exists())  # no other version needs them


class WorkerTest(BackendCase):
    def test_the_workers_compile(self):
        for rel in ("plugins/openbmb.voxcpm2/worker.py", "plugins/dots.tts-edit/torch_backend.py"):  # their CUDA code  # IndexTTS's: external/kakapo-indextts/tests
            py_compile.compile(str(SRC / rel), doraise=True, cfile=os.path.join(self.ws, "x.pyc"))


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallerTest(unittest.TestCase):
    """scripts/install.sh decides what it can install before it downloads anything."""

    def run_as(self, system, machine, extra_path=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "uname").write_text(f'#!/bin/sh\n[ "$1" = -m ] && echo {machine} || echo {system}\n')
            os.chmod(Path(d) / "uname", 0o755)
            path = os.pathsep.join([d, *(extra_path or []), "/usr/bin", "/bin"])
            return subprocess.run(["bash", str(ROOT / "scripts/install.sh")], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                                  env={"PATH": path, "HOME": d, "KAKAPO_HOME": os.path.join(d, "vs")}, start_new_session=True)

    def test_the_script_parses(self):
        # A newer Bash on PATH can mask syntax errors in the system shell used by the shebang.
        shells = {Path(shutil.which("bash")).resolve()}
        if Path("/bin/bash").is_file():
            shells.add(Path("/bin/bash").resolve())
        for shell in sorted(shells):
            for name in ("install.sh", "launch.sh", "make_app.sh"):
                with self.subTest(shell=str(shell), script=name):
                    subprocess.run([str(shell), "-n", str(ROOT / "scripts" / name)], check=True)

    def test_launch_says_what_to_do(self):
        launch = str(ROOT / "scripts/launch.sh")
        env = {**os.environ, "KAKAPO_PORT": "1", "KAKAPO_NO_BROWSER": "1"}  # nothing answers on port 1
        status = subprocess.run(["bash", launch, "status"], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(status.returncode, 0)
        self.assertIn("not running", status.stdout)
        self.assertIn("launch.sh start", status.stdout)
        wrong = subprocess.run(["bash", launch, "nonsense"], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(wrong.returncode, 2)
        self.assertIn("start|stop|restart|fresh|status|log", wrong.stdout)

    def test_unsupported_platforms_are_told_so(self):
        for system, machine in (("Darwin", "x86_64"), ("Linux", "aarch64"), ("MINGW64_NT-10.0", "x86_64")):
            r = self.run_as(system, machine)
            self.assertEqual(r.returncode, 1, (system, machine))
            self.assertIn("Apple silicon", r.stdout)
            self.assertIn("NVIDIA GPU", r.stdout)

    def test_linux_without_an_nvidia_gpu_asks_first(self):
        if shutil.which("nvidia-smi"):
            self.skipTest("this machine has nvidia-smi")
        r = self.run_as("Linux", "x86_64")
        self.assertEqual(r.returncode, 1)  # no terminal to answer the question: no install
        self.assertIn("No NVIDIA GPU was found", r.stdout)

    def test_an_old_driver_is_named(self):
        with tempfile.TemporaryDirectory() as d:
            smi = Path(d) / "nvidia-smi"
            smi.write_text("#!/bin/sh\necho 'NVIDIA GeForce RTX 3090, 24576 MiB, 535.104.05'\n")
            os.chmod(smi, 0o755)
            # stop right after the GPU check: a uv that fails, so nothing is downloaded
            (Path(d) / "uv").write_text("#!/bin/sh\nexit 7\n")
            (Path(d) / "curl").write_text("#!/bin/sh\nexit 7\n")
            os.chmod(Path(d) / "uv", 0o755)
            os.chmod(Path(d) / "curl", 0o755)
            r = self.run_as("Linux", "x86_64", [d])
        self.assertIn("NVIDIA GPU: NVIDIA GeForce RTX 3090", r.stdout)
        self.assertIn("driver 535 is older than 580", r.stdout)
        self.assertNotEqual(r.returncode, 0)

    def linux(self, *, manager=None, have=("cc", "ps", "uv", "curl", "tar"), answer=None, works=True):
        """Run the installer as Linux with only these tools on PATH, up to uv (a stand-in that fails, so nothing is
        downloaded). answer: typed on a terminal; None: no terminal. Returns the output, the exit code and what the
        package manager was asked for."""
        with tempfile.TemporaryDirectory() as d:
            tools, log = Path(d) / "bin", Path(d) / "asked.txt"
            tools.mkdir()
            for name in ("bash", "sh", "awk", "cut", "dirname", "env", "grep", "head", "id", "cat"):
                (tools / name).symlink_to(shutil.which(name))
            stand_ins = {"uname": '[ "$1" = -m ] && echo x86_64 || echo Linux', "nvidia-smi": "echo 'Test GPU, 24576 MiB, 580.1'",
                         "sudo": 'exec "$@"', **{name: "exit 7" for name in have}}
            if manager:
                stand_ins[manager] = f'echo "{manager} $*" >> "{log}"; exit {0 if works else 1}'
            for name, body in stand_ins.items():
                (tools / name).write_text(f"#!/bin/sh\n{body}\n")
                (tools / name).chmod(0o755)
            command = [str(tools / "bash"), str(ROOT / "scripts/install.sh")]
            if answer is not None:  # a terminal of its own, so the script's /dev/tty is this one and not the developer's
                command = [sys.executable, "-c", "import os, pty, sys; sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))", *command]
            r = subprocess.run(command, capture_output=True, text=True, timeout=60, start_new_session=True,
                               env={"PATH": str(tools), "HOME": d},
                               **({"stdin": subprocess.DEVNULL} if answer is None else {"input": answer}))
            return r.stdout, r.returncode, log.read_text().splitlines() if log.exists() else []

    def test_a_missing_compiler_is_named_for_the_distribution(self):
        for manager, command in (("apt-get", "sudo apt-get install build-essential"),
                                 ("dnf", "sudo dnf install gcc gcc-c++ make"),
                                 ("yum", "sudo yum install gcc gcc-c++ make"),
                                 (None, "gcc g++ make, from your distribution's package manager")):
            with self.subTest(manager=manager):
                out, _, asked = self.linux(manager=manager, have=("ps", "uv"))
                self.assertIn("No C compiler was found", out)
                self.assertIn(command, out)
                self.assertEqual(asked, [])  # nobody said yes
                self.assertIn("The install stopped at: Setting up", out)  # optional: the install went on to uv

    def test_the_build_tools_are_installed_on_a_yes(self):
        for manager, expected in (("apt-get", ["apt-get update -qq", "apt-get install -y -qq build-essential"]),
                                  ("dnf", ["dnf install -y -q gcc gcc-c++ make"]),
                                  ("yum", ["yum install -y -q gcc gcc-c++ make"])):
            with self.subTest(manager=manager):
                out, _, asked = self.linux(manager=manager, have=("ps", "uv"), answer="y\n")
                self.assertEqual(asked, expected, out)

    def test_a_failed_build_tools_install_does_not_stop_the_rest(self):
        out, _, asked = self.linux(manager="dnf", have=("ps", "uv"), answer="y\n", works=False)
        self.assertEqual(asked, ["dnf install -y -q gcc gcc-c++ make"], out)
        self.assertIn("the rest of the install continues", out)
        self.assertIn("The install stopped at: Setting up", out)

    def test_missing_download_tools_stop_the_install_with_the_command(self):
        out, code, _ = self.linux(manager="dnf", have=("cc", "ps"))
        self.assertEqual(code, 1)
        self.assertIn("sudo dnf install curl tar", out)
        self.assertNotIn("Installing uv", out)

    def test_a_missing_ps_is_mentioned(self):
        self.assertIn("sudo dnf install procps-ng", self.linux(manager="dnf", have=("cc", "uv"))[0])
        self.assertNotIn("procps", self.linux(manager="dnf")[0])


if __name__ == "__main__":
    unittest.main()
