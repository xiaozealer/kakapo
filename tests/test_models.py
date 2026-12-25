"""The studio's own models (the bundled plugins of the Models sheet): what counts as installed, installing one
(plugin set-up: the environment, then the weights), what the sheet's routes say."""
import importlib.util
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

from kakapo import config, models
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from tests.helpers import WorkspaceCase, speech_engine


@pytest.mark.usefixtures("optional_speech_catalogue")
class CatalogueCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.ws, "hf")
        # the cuda builds: test_backend.py. HF_HOME: the cache every program shares is never this computer's real one
        self.env = mock.patch.dict(os.environ, {"HF_HUB_CACHE": self.cache, "KAKAPO_BACKEND": "mlx", "HF_HOME": os.path.join(self.ws, "hf-home")})
        self.env.start()
        for name in ("KAKAPO_SPEECH_WEIGHTS", "KAKAPO_SPEECH_PYTHON", "KAKAPO_INDEXTTS_DIR", "KAKAPO_VOXCPM_PYTHON"):
            os.environ.pop(name, None)

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def touch(self, rel, size=0):
        p = Path(self.ws) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"\0" * size)
        return p

    def cached(self, repo, size=2_000_000):
        folder = Path(self.cache) / ("models--" + repo.replace("/", "--"))
        (folder / "snapshots/abc").mkdir(parents=True, exist_ok=True)
        (folder / "blobs").mkdir(exist_ok=True)
        with open(folder / "snapshots/abc/model.bin", "wb") as f:
            f.write(b"\0" * size)
        return folder

    def state(self, mid):
        return next(s for s in models.catalogue() if s["id"] == mid)

    def plugin(self, mid):
        """The bundled plugin behind a model's short id."""
        return rg.load(workspace=self.ws).get(models.BY_ID[mid]["plugin"])


class InstalledTest(CatalogueCase):
    def test_an_empty_workspace_has_nothing_installed(self):
        got = {s["id"]: s["installed"] for s in models.catalogue()}
        self.assertEqual(set(got), {m["id"] for m in models.entries()})
        self.assertFalse(any(got.values()))

    def test_speech_weights_count_once_complete_and_the_environment_exists(self):
        self.touch("work/models/speech_mlx/2.0/manifest.json")
        self.touch("work/models/speech_mlx/2.0/.cache/huggingface/download/gpt.safetensors.incomplete")  # a download still under way
        self.assertFalse(self.state("indextts-2.0")["weights_ready"])
        self.touch("work/models/speech_mlx/2.0/" + models.DONE_MARK)
        self.assertTrue(self.state("indextts-2.0")["weights_ready"])
        self.assertFalse(self.state("indextts-2.0")["installed"])  # no speech environment yet
        self.touch("work/runtimes/speech-mlx-py313/bin/python")
        self.assertEqual((self.state("indextts-2.0")["installed"], self.state("indextts-2.0")["package_ready"]), (False, False))  # no IndexTTS package in it
        self.touch("work/runtimes/speech-mlx-py313/lib/python3.13/site-packages/kakapo_indextts-0.4.0.dist-info/METADATA")
        self.touch("work/runtimes/speech-mlx-py313/lib/python3.13/site-packages/vs_indextts/speak_worker.py")
        self.assertFalse(self.state("indextts-2.0")["installed"])  # missing the text front end
        with mock.patch.object(models.text_modules, "ready", return_value=True):
            self.assertTrue(self.state("indextts-2.0")["installed"])

    def test_a_source_checkout_does_not_inject_worker_code_into_every_process(self):
        src = models.package_folder("kakapo-indextts") / "src"
        self.assertTrue((src / "vs_indextts" / "speak_worker.py").is_file())
        self.assertNotIn(str(src), config.child_env().get("PYTHONPATH", "").split(os.pathsep))
        self.assertFalse(self.state("indextts-2.0")["package_ready"])

    def test_weights_converted_here_count_without_a_mark(self):
        self.touch("work/models/speech_mlx/2.0/manifest.json")
        self.assertTrue(self.state("indextts-2.0")["weights_ready"])

    def test_cached_repos_need_every_repo_and_nothing_half_written(self):
        self.cached("MERaLiON/MERaLiON-SER-v1")
        self.assertTrue(self.state("emotion")["weights_ready"])  # filled by the library before the studio could download
        blob = self.cached("MERaLiON/MERaLiON-SER-v1") / "blobs/x.incomplete"
        blob.touch()
        self.assertFalse(self.state("emotion")["weights_ready"])
        blob.unlink()
        self.cached("funasr/paraformer-zh")
        self.assertFalse(self.state("recognition")["weights_ready"])  # one of its two repos is missing
        for repo in ("funasr/campplus",):
            self.cached(repo)
        self.assertTrue(self.state("recognition")["weights_ready"])

    def test_a_download_started_here_counts_only_when_it_finished(self):
        self.cached("MERaLiON/MERaLiON-SER-v1")
        self.write_json("studio/custom/models.json", {"started": ["MERaLiON/MERaLiON-SER-v1"]})
        self.assertFalse(self.state("emotion")["weights_ready"])
        self.write_json("studio/custom/models.json", {"started": ["MERaLiON/MERaLiON-SER-v1"], "done": ["MERaLiON/MERaLiON-SER-v1"]})
        self.assertTrue(self.state("emotion")["weights_ready"])


class EnvironmentTest(CatalogueCase):
    def test_commands_use_the_pinned_list_without_editable_lines(self):
        with mock.patch.object(models, "uv", return_value="/bin/uv"):
            cmds = models.env_commands("edit")
        self.assertEqual(cmds[0][:4], ["/bin/uv", "venv", "--allow-existing", "--python"])
        self.assertEqual(cmds[1][0], "write")
        self.assertNotIn("-e git+", cmds[1][2])
        self.assertIn("mlx==", cmds[1][2])
        self.assertRegex(cmds[-2][-1], r"^dots_tts_mlx @ https://github\.com/sb1992/dots-tts-mlx/archive/[0-9a-f]{40}\.zip$")
        self.assertEqual(cmds[-2][-3:-1], [config.dots_mlx_python(), "--no-deps"])
        self.assertEqual(cmds[-1], [config.dots_mlx_python(), "-I", models.text_modules.__file__, "edit"])

    def test_the_pins_belong_to_the_shared_runtime(self):
        version, python, lock, extra = models.env_table("mlx")["voxcpm"]
        self.assertEqual((version, python(), extra), ("3.13", config.voxcpm_python(), []))
        self.assertEqual(lock.parent.name, "locks")
        self.assertEqual(lock, models.LOCKS / "voxcpm-mlx.txt")
        self.assertEqual(models.env_table("mlx")["main"][2], models.REPO / "requirements" / "pipeline-py313.txt")  # the studio's own
        self.assertEqual(self.plugin("diarize").variant.env, "voxcpm")
        with mock.patch.object(models, "uv", return_value="/bin/uv"):
            cmds = models.env_commands("voxcpm")
        own = [x for x in lock.read_text().splitlines() if x.strip() and not x.startswith("#")]
        self.assertEqual((cmds[0][3:5], cmds[1][2].splitlines()), (["--python", "3.13"], own))
        self.assertIn("mlx==", cmds[1][2])

    def test_the_speech_environment_installs_the_indextts_package_last(self):
        with mock.patch.object(models, "uv", return_value="/bin/uv"):
            cmds = models.env_commands("speech")
            self.assertNotIn(str(models.package_folder("kakapo-indextts")), sum(models.env_commands("voxcpm"), []))
        self.assertEqual(cmds[-1], ["/bin/uv", "pip", "install", "--python", models.env_python("speech"), "--no-deps", "--reinstall", str(models.package_folder("kakapo-indextts"))])
        self.assertTrue((models.package_folder("kakapo-indextts") / "pyproject.toml").exists())

    def test_an_environment_without_the_package_gets_it_before_the_download(self):
        speech_python = Path(models.env_python("speech"))
        speech_python.parent.mkdir(parents=True)
        speech_python.touch()  # set up before IndexTTS was a package of its own
        self.assertFalse(self.state("indextts-2.0")["package_ready"])
        self.assertFalse(su.state(self.plugin("indextts-2.0"), self.ws)["environment"]["ready"])
        SetUpTest.set_up(self, "indextts-2.0", [sys.executable, "-c", "pass"])
        self.assertTrue(self.state("indextts-2.0")["package_ready"])

    def test_the_apps_own_uv_comes_first(self):
        name = "uv.exe" if os.name == "nt" else "uv"
        python = self.touch(f"app/runtime/{'python.exe' if os.name == 'nt' else 'python3'}")
        with mock.patch.dict(os.environ, {"KAKAPO_UV": ""}), mock.patch.object(models.sys, "executable", str(python)), \
                mock.patch.object(models.shutil, "which", return_value=str(self.touch("bin/another-uv"))):
            self.assertTrue(models.uv().endswith("another-uv"))
            own = self.touch(f"app/runtime/{name}")
            self.assertEqual(models.uv(), str(own))

    def test_without_uv_the_message_says_what_to_run(self):
        with mock.patch.object(models, "uv", return_value=""), self.assertRaisesRegex(RuntimeError, "install.sh"):
            models.env_commands("speech")


class SetUpTest(CatalogueCase):
    """Installing a model of the sheet is setting up its plugin: its environment is made from the plugin's lock when it
    is missing, its package is added, its weights are downloaded to where the studio keeps them."""

    def set_up(self, mid, download, share=False, **kw):
        speech_python = Path(models.env_python("speech"))
        make_env = [[sys.executable, "-c", f"import os; os.makedirs({str(speech_python.parent)!r}, exist_ok=True); open({str(speech_python)!r}, 'w').close()"]]
        dist = speech_python.parents[1] / "lib/python3.13/site-packages/kakapo_indextts-0.4.0.dist-info"
        install_package = [sys.executable, "-c", f"from pathlib import Path; p = Path({str(dist)!r}); p.mkdir(parents=True); "
                           "w = p.parent / 'vs_indextts/speak_worker.py'; w.parent.mkdir(); w.touch()"]
        p = self.plugin(mid)
        self.enterContext(mock.patch.object(models.text_modules, "ready", return_value=True))
        with mock.patch.object(models, "env_commands", return_value=make_env), mock.patch.object(models, "download_command", return_value=download), \
                mock.patch.object(models, "package_commands", return_value=[install_package]), mock.patch.object(models, "uv", return_value="/bin/uv"):
            return su.set_up(p, self.ws, verify=False, share=share, **kw)

    def test_install_sets_up_the_environment_then_downloads(self):
        target = config.speech_weights_dir("2.0")
        code = f"import os; os.makedirs({str(target)!r}, exist_ok=True); open({str(target / 'manifest.json')!r}, 'w').close(); open({str(target / models.DONE_MARK)!r}, 'w').close()"
        stages = []
        shared = mock.Mock()
        r = self.set_up("indextts-2.0", [sys.executable, "-c", code], progress=lambda frac, stage: stages.append(stage), share=shared)
        shared.assert_called_once_with(Path(models.env_python("speech")).parents[1], Path(self.ws))
        self.assertTrue(r["state"]["ready"])
        self.assertTrue(self.state("indextts-2.0")["installed"])
        self.assertTrue(os.path.exists(models.env_python("speech")))  # where the studio's own code looks for it
        self.assertLess(stages.index("making its environment"), stages.index("downloading"))
        self.assertEqual(su.state(self.plugin("indextts-2.0"), self.ws)["next"]["en"], "IndexTTS 2.0 is ready to use.")

    def test_nothing_is_asked_to_be_accepted_first(self):
        # its licence once had to be accepted here; now it is only shown, as other local model tools do
        self.assertNotIn("accepted", self.state("indextts-2.0"))
        with self.assertRaisesRegex(su.SetupError, "Downloading the weights of IndexTTS 2.0 failed"):  # past any licence step
            self.set_up("indextts-2.0", [sys.executable, "-c", "import sys; sys.exit(3)"])
        self.assertTrue(os.path.exists(models.env_python("speech")))  # its environment was made
        self.assertNotIn("accepted", models._record())  # and nothing is recorded

    def test_a_failed_download_says_why(self):
        with self.assertRaisesRegex(su.SetupError, "Downloading the weights of IndexTTS 2.0 failed: no network"):
            self.set_up("indextts-2.0", [sys.executable, "-c", "import sys; print('no network'); sys.exit(3)"])
        self.assertFalse(self.state("indextts-2.0")["installed"])

    def test_an_environment_that_fails_half_way_is_not_left_looking_ready(self):
        speech = Path(models.env_python("speech")).parents[1]
        half = [[sys.executable, "-c", f"import os; os.makedirs({str(speech / 'bin')!r}); open({str(speech / 'bin/python')!r}, 'w').close()"],
                [sys.executable, "-c", "import sys; print('no matching distribution'); sys.exit(1)"]]
        p = self.plugin("indextts-2.0")
        with mock.patch.object(models, "env_commands", return_value=half), mock.patch.object(models, "uv", return_value="/bin/uv"), \
                self.assertRaisesRegex(su.SetupError, "Making the environment of IndexTTS 2.0 failed: no matching distribution"):
            su.set_up(p, self.ws, verify=False, share=False)
        self.assertFalse(speech.exists())

    def test_an_environment_that_was_there_is_used_as_it_is_and_never_removed(self):
        self.enterContext(mock.patch.object(models.text_modules, "ready", return_value=True))
        py = Path(models.env_python("speech"))
        py.parent.mkdir(parents=True)
        py.touch()
        self.touch("work/runtimes/speech-mlx-py313/lib/python3.13/site-packages/kakapo_indextts-0.4.0.dist-info/METADATA")
        self.touch("work/runtimes/speech-mlx-py313/lib/python3.13/site-packages/vs_indextts/speak_worker.py")
        target = config.speech_weights_dir("2.0")
        code = f"import os; os.makedirs({str(target)!r}, exist_ok=True); open({str(target / models.DONE_MARK)!r}, 'w').close()"
        p = self.plugin("indextts-2.0")
        with mock.patch.object(models, "env_commands", side_effect=AssertionError("the environment is there")), \
                mock.patch.object(models, "download_command", return_value=[sys.executable, "-c", code]):
            su.set_up(p, self.ws, verify=False, share=False)
        self.assertTrue(self.state("indextts-2.0")["installed"])
        gone = su.remove(p, self.ws)
        self.assertEqual(gone, [str(target)])
        self.assertTrue(py.exists())  # other models and the studio's own steps run in it
        self.assertFalse(self.state("indextts-2.0")["weights_ready"])

    def test_stop(self):
        p = self.plugin("indextts-2.0")
        started, stop = time.time(), []
        with mock.patch.object(su, "package_ready", return_value=True), mock.patch.object(su, "env_ready", return_value=True), \
                mock.patch.object(models, "download_command", return_value=[sys.executable, "-c", "import time; time.sleep(30)"]), \
                self.assertRaises(su.Stopped):
            su.set_up(p, self.ws, verify=False, share=False, should_stop=lambda: time.time() - started > 0.5 or bool(stop))
        self.assertLess(time.time() - started, 10)

    def test_a_plugin_the_user_added_never_makes_the_studios_environment(self):
        import dataclasses

        p = dataclasses.replace(self.plugin("asr"), source="installed")  # a plugin of the studio's voxcpm environment
        self.assertFalse(su.makes_env(p))
        with mock.patch.object(models, "env_commands", side_effect=AssertionError("not its to make")), self.assertRaisesRegex(su.SetupError, "voxcpm environment, which is not set up"):
            su.set_up(p, self.ws, verify=False, share=False)

    def test_a_repo_kept_in_a_folder_is_filled_from_a_copy_on_this_computer(self):
        shared = Path(os.environ["HF_HOME"]) / "hub/models--zealerx--kakapo-director-0.8b"
        (shared / "snapshots/abc").mkdir(parents=True)
        (shared / "blobs").mkdir()
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            (shared / "snapshots/abc" / name).write_bytes(b"x" * 10)
        ran = []
        p = self.plugin("director-0.8b")
        st = su.state(p, self.ws)
        self.assertEqual(st["weights"][0]["on_computer"], "found")  # the shared cache says nothing about being whole
        folder = config.llm_download_dir("director-0.8b")
        code = f"open({str(folder / models.DONE_MARK)!r}, 'w').close()"

        def run(cmd, stop):
            ran.append(cmd)
            self.assertTrue((folder / "config.json").exists())  # the copy came first; the download completes the folder
            self.assertFalse(models.weights_ready(models.BY_ID["director-0.8b"]))  # and half-way it does not count
            su.run_command([sys.executable, "-c", code], stop)

        r = su.set_up(p, self.ws, verify=False, share=False, run=run)
        self.assertEqual(len(ran), 1)
        self.assertEqual((r["weights"]["main"]["where"], r["weights"]["main"]["complete"]), ("shared", False))
        self.assertTrue(self.state("director-0.8b")["installed"])


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"), "needs fastapi and httpx")
class SetupApiTest(CatalogueCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": []})
        self.engine = speech_engine(self)
        self.saved = {k: os.environ.get(k) for k in ("KAKAPO_LLM_URL", "KAKAPO_LLM_ID")}
        self.client = TestClient(server.create_app(self.engine, line_checker=None))

    def tearDown(self):
        self.client.close()
        self.engine.close()
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        super().tearDown()

    def test_the_sheets_list_is_the_plugins_and_has_no_licence_to_accept(self):
        d = self.client.get("/api/setup").json()
        self.assertEqual((d["backend"], d["gpus"]), ("mlx", list(config.nvidia_gpus())))
        self.assertNotIn("models", d)  # the list is GET /api/plugins: every model is a plugin
        rows = {x["short"]: x for x in sorted(self.client.get("/api/plugins").json()["plugins"], key=lambda x: x["order"] or 0) if x["short"]}
        # every model of the sheet; `order` is the sheet's order
        self.assertEqual(list(rows), [m["id"] for m in models.entries()])
        self.assertEqual(list(rows).index("quality"), list(rows).index("emotion") + 1)
        # UTMOS22's files are named by address and size (store = "torch_hub"): not set up until set-up fetched and checked them
        q = rows["quality"]
        self.assertEqual((q["id"], q["task"], q["state"]["installed"], q["variant"]["download_mb"]), ("sarulab.utmos22-strong", "listening", False, 411.1))
        x = rows["indextts-2.0"]
        self.assertEqual((x["id"], x["task"], x["speech"], x["state"]["installed"]), ("indexteam.indextts2", "speech", "2.0", False))
        self.assertNotIn("licence", x["state"])
        self.assertNotIn("acceptance", x["licence"])
        self.assertEqual((rows["voxcpm2"]["default"], rows["drama3"]["default"]), (models.default_speech() == "voxcpm2", models.default_speech() == "drama3"))
        self.assertEqual((rows["director-0.8b"]["default"], rows["director-0.8b"]["chat"]["in_use"]), (True, False))
        self.assertIn(self.client.post("/api/plugins/indexteam.indextts2/accept").status_code, (404, 405))  # no such step
        for gone in ("/api/setup/install", "/api/setup/stop"):
            self.assertIn(self.client.post(gone, json={"id": "indextts-2.0"}).status_code, (404, 405), gone)

    def test_the_model_in_use_is_not_removed(self):
        self.touch("work/models/speech_mlx/2.0/" + models.DONE_MARK)
        self.engine.version = "2.0"
        r = self.client.delete("/api/plugins/indexteam.indextts2")
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "it is the speech model in use: choose another one under Models first"))
        self.engine.version = "voxcpm2"
        r = self.client.delete("/api/plugins/indexteam.indextts2")
        self.assertEqual((r.status_code, r.json()["kept"]), (200, "listed"))
        self.assertFalse((Path(self.ws) / "work/models/speech_mlx/2.0").exists())
        self.assertIn("indextts-2.0", [x["short"] for x in self.client.get("/api/plugins").json()["plugins"]])


class ChatModelTest(CatalogueCase):
    """The studio's two chat models: downloads of the catalogue, each into a folder of its own where chat models are looked for."""

    def setUp(self):
        super().setUp()
        os.environ.pop("KAKAPO_LLM_PATH", None)  # as installed: no chat model chosen

    def downloaded(self, mid):
        folder = config.llm_download_dir(mid)
        for name in ("config.json", "tokenizer.json", "model.safetensors", models.DONE_MARK):
            self.touch(os.path.relpath(folder / name, self.ws))
        return folder.resolve()

    def test_both_are_listed_for_every_backend_and_the_small_one_is_suggested(self):
        for backend in ("mlx", "cuda"):
            chat = {m["id"]: m for m in models.entries(backend) if m["task"] == "llm"}
            self.assertEqual(sorted(chat), ["director-0.8b", "director-2b"], backend)
        self.assertEqual([(m["weights"][0], m["weights"][1]) for m in chat.values()],
                         [("dir", "zealerx/kakapo-director-0.8b"), ("dir", "zealerx/kakapo-director-2b")])
        self.assertEqual((self.state("director-0.8b")["default"], self.state("director-2b")["default"]), (True, False))
        self.assertEqual(self.state("director-0.8b")["licence"], "Apache-2.0")
        self.assertLess(chat["director-0.8b"]["mb"], chat["director-2b"]["mb"])
        self.assertTrue(all(m["measured"] for m in chat.values()))

    def test_each_downloads_into_its_own_folder_where_chat_models_are_looked_for(self):
        cmd = models.download_command(models.BY_ID["director-0.8b"])
        self.assertEqual(cmd[-2:], ["zealerx/kakapo-director-0.8b", str(config.llm_dir() / "kakapo-director-0.8b")])
        self.assertIn("snapshot_download", cmd[2])
        self.assertIn(models.DONE_MARK, cmd[2])  # written last: a stopped download does not count
        self.assertEqual(config.llm_download_dir("director-2b").parent, config.llm_dir())

    def test_one_models_files_of_a_repository_of_many(self):
        """A weights entry's `only` (audio.cpp's models: a folder of audio-cpp/audio.cpp-gguf): those files alone."""
        import json
        import subprocess
        import tempfile

        out = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, out, True)
        (out / "huggingface_hub").mkdir()
        (out / "huggingface_hub" / "__init__.py").write_text(  # records what it is asked for, downloads nothing
            "import json, os\ndef snapshot_download(repo, local_dir, ignore_patterns=None, allow_patterns=None):\n"
            "    os.makedirs(local_dir, exist_ok=True)\n"
            "    json.dump([repo, ignore_patterns, allow_patterns], open(os.path.join(local_dir, 'asked.json'), 'w'))\n")
        cmd = models.download_command({"weights": ("dir", "o/r", lambda: out / "w", ["*.bin"], ["K-GGUF/k.gguf"])})
        subprocess.run([sys.executable, *cmd[1:]], check=True, env={**os.environ, "PYTHONPATH": str(out)})
        self.assertEqual(json.loads((out / "w" / "asked.json").read_text()), ["o/r", ["*.bin"], ["K-GGUF/k.gguf"]])
        self.assertTrue((out / "w" / models.DONE_MARK).exists())

    def test_a_download_counts_once_complete_and_is_then_the_chat_model(self):
        folder = config.llm_download_dir("director-0.8b")
        self.touch(os.path.relpath(folder / "config.json", self.ws))
        self.touch(os.path.relpath(folder / ".cache/huggingface/download/model.safetensors.incomplete", self.ws))  # still under way
        s = self.state("director-0.8b")
        self.assertEqual((s["weights_ready"], s["in_use"], config.llm_path()), (False, False, None))
        small = self.downloaded("director-0.8b")
        s = self.state("director-0.8b")
        self.assertEqual((s["installed"], s["in_use"], s["folder"], config.llm_path()), (True, True, str(small), small))  # the only one: used
        large = self.downloaded("director-2b")
        with mock.patch.dict(os.environ, {"KAKAPO_LLM_PATH": str(small)}):  # the one chosen stays the chat model
            self.assertEqual((self.state("director-0.8b")["in_use"], self.state("director-2b")["in_use"]), (True, False))
        self.assertEqual(config.llm_folders(), [small, large])

    def test_a_model_kept_elsewhere_can_be_linked_into_the_folder(self):
        kept = Path(self.ws) / "elsewhere/director-v9"
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            self.touch(os.path.relpath(kept / name, self.ws))
        config.llm_dir().mkdir(parents=True)
        here = config.llm_dir().resolve() / "kakapo-director-0.8b"
        os.symlink(kept, here)
        s = self.state("director-0.8b")
        self.assertEqual((config.llm_folders(), config.llm_path(), s["installed"], s["in_use"], s["folder"]), ([here], here, True, True, str(here)))

    def test_install_downloads_and_remove_deletes_the_folder(self):
        folder = config.llm_download_dir("director-0.8b")
        code = (f"import os; os.makedirs({str(folder)!r}, exist_ok=True); "
                + "; ".join(f"open({str(folder / n)!r}, 'w').close()" for n in ("config.json", "tokenizer.json", "model.safetensors", models.DONE_MARK)))
        p = self.plugin("director-0.8b")
        with mock.patch.object(models, "download_command", return_value=[sys.executable, "-c", code]):
            r = su.set_up(p, self.ws, verify=False, share=False)  # Apache-2.0: nothing to accept
        self.assertTrue(r["state"]["ready"])
        self.assertTrue(self.state("director-0.8b")["installed"])
        self.assertEqual(su.remove(p, self.ws), [str(folder)])
        self.assertEqual((folder.exists(), self.state("director-0.8b")["installed"], config.llm_path()), (False, False, None))

    def test_the_command_line_lists_them(self):
        import contextlib
        import io

        self.downloaded("director-0.8b")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            models.main([])
        text = out.getvalue()
        self.assertRegex(text, r"director-0\.8b\s+2\.2 GB\s+2\.6 GB memory\s+in use")
        self.assertRegex(text, r"director-2b\s+5\.5 GB")
        self.assertIn("Chat model: kakapo-director-0.8b", text)


class OneFolderTest(WorkspaceCase):
    """Every model is kept in one folder, and models kept in the earlier places are brought into it."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.ws) / "home"
        env = mock.patch.dict(os.environ, {"HF_HOME": str(self.home / "huggingface"), "XDG_CACHE_HOME": str(self.home / "cache"), "KAKAPO_BACKEND": "mlx"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("KAKAPO_SPEECH_WEIGHTS", "KAKAPO_CUDA_WEIGHTS"):
            os.environ.pop(name, None)

    def put(self, rel, size=1):
        p = Path(self.ws) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\0" * size)
        return p

    def test_every_kind_of_model_has_its_place_in_it(self):
        root = Path(self.ws).resolve() / "work/models"
        self.assertEqual(config.models_dir(), root)
        self.assertEqual((config.speech_weights_dir("2.0"), config.drama3_weights_dir(), config.dots_mlx_weights()),
                         (root / "speech_mlx/2.0", root / "speech_mlx/drama3", root / "speech_mlx/dots_edit"))
        self.assertEqual((config.cuda_weights_dir("2.0"), config.llm_dir(), config.separator_dir(), config.hub_dir(), config.torch_dir()),
                         (root / "speech_cuda/2.0", root / "chat", root / "separator", root / "hub", root / "torch"))
        self.assertEqual(models.cache_folder("MERaLiON/MERaLiON-SER-v1"), root / "hub/models--MERaLiON--MERaLiON-SER-v1")
        for m in models.CATALOGUE:  # every download of the catalogue lands inside it
            if m["weights"][0] in ("dir",):
                self.assertTrue(Path(m["weights"][2]()).is_relative_to(root), m["id"])
        with mock.patch.dict(os.environ, {"KAKAPO_MODELS": "/elsewhere/models"}):
            self.assertEqual((config.llm_dir(), config.hub_dir()), (Path("/elsewhere/models/chat"), Path("/elsewhere/models/hub")))

    def test_processes_the_studio_starts_use_the_same_folder(self):
        root = Path(self.ws).resolve() / "work/models"
        env = config.child_env()
        self.assertEqual((env["KAKAPO_MODELS"], env["HF_HUB_CACHE"], env["TORCH_HOME"]), (str(root), str(root / "hub"), str(root / "torch")))
        with mock.patch.dict(os.environ, {"HF_HUB_CACHE": "/my/own/cache"}):  # what the user set is kept
            config.use_models_dir()
            self.assertEqual((os.environ["HF_HUB_CACHE"], config.hub_dir(), os.environ["KAKAPO_MODELS"]), ("/my/own/cache", Path("/my/own/cache"), str(root)))

    def test_models_in_the_earlier_places_are_brought_in(self):
        self.put("work/speech_mlx/drama3/config.json")
        self.put("work/speech_mlx/2.0/manifest.json")
        self.put("work/sep_models/model.ckpt")
        self.put("work/llm/my-model/config.json")
        self.put("work/models/chat/kept/config.json")  # already there: left as it is
        shared = self.home / "huggingface/hub"
        self.put(os.path.relpath(shared / "models--MERaLiON--MERaLiON-SER-v1/blobs/abc", self.ws), 2_000_000)
        snap = shared / "models--MERaLiON--MERaLiON-SER-v1/snapshots/rev"
        snap.mkdir(parents=True)
        os.symlink("../../blobs/abc", snap / "model.safetensors")
        # a large file kept in the cache's own store beside the repos, as newer huggingface_hub versions do
        self.put(os.path.relpath(shared / "blobs/de/def", self.ws), 3_000_000)
        os.symlink("../../blobs/de/def", shared / "models--MERaLiON--MERaLiON-SER-v1/blobs/big")
        os.symlink("../../blobs/big", snap / "decoder.safetensors")
        self.put(os.path.relpath(shared / "models--funasr--paraformer-zh/blobs/x.incomplete", self.ws))  # a download under way: not taken
        (shared / "models--funasr--paraformer-zh/snapshots/rev").mkdir(parents=True)
        self.put(os.path.relpath(shared / "models--someone--else/snapshots/rev/model.bin", self.ws))  # not the studio's
        self.put(os.path.relpath(self.home / "cache/torch/hub/checkpoints/utmos22_strong_step7459_v1.pt", self.ws))
        log = []
        got = models.centralize(log=log.append)
        root = config.models_dir()
        for rel in ("speech_mlx/drama3/config.json", "speech_mlx/2.0/manifest.json", "separator/model.ckpt", "chat/my-model/config.json", "chat/kept/config.json",
                    "hub/models--MERaLiON--MERaLiON-SER-v1/snapshots/rev/model.safetensors", "torch/hub/checkpoints/utmos22_strong_step7459_v1.pt"):
            self.assertTrue((root / rel).exists(), rel)
        self.assertFalse(any((Path(self.ws) / old).exists() for old in ("work/speech_mlx", "work/sep_models", "work/llm")))
        self.assertTrue((shared / "models--MERaLiON--MERaLiON-SER-v1/blobs/abc").exists())  # the shared cache is as it was
        self.assertFalse((root / "hub/models--funasr--paraformer-zh").exists() or (root / "hub/models--someone--else").exists())
        big = root / "hub/models--MERaLiON--MERaLiON-SER-v1/snapshots/rev/decoder.safetensors"
        self.assertEqual((big.exists(), big.stat().st_size), (True, 3_000_000))  # the file itself came along, not a link out of the folder
        if sys.platform == "darwin":  # elsewhere the whole folder is a link to the shared cache's
            self.assertFalse((root / "hub/models--MERaLiON--MERaLiON-SER-v1/blobs/big").is_symlink())
        self.assertTrue(models._cached("MERaLiON/MERaLiON-SER-v1"))
        self.assertEqual((len(got), len(log)), (6, 1))
        self.assertIn(str(root), log[0])
        self.assertEqual(models.centralize(log=log.append), [])  # nothing more to bring in
        self.assertEqual(len(log), 1)

    def test_a_folder_the_user_placed_elsewhere_is_left_alone(self):
        self.put("work/speech_mlx/drama3/config.json")
        self.put("elsewhere/sep/model.ckpt")
        os.symlink(Path(self.ws) / "elsewhere/sep", Path(self.ws) / "work/sep_models")
        with mock.patch.dict(os.environ, {"KAKAPO_SPEECH_WEIGHTS": os.path.join(self.ws, "work/speech_mlx")}):
            self.assertEqual(models.centralize(log=lambda m: None), [])
            self.assertEqual(config.drama3_weights_dir(), Path(self.ws) / "work/speech_mlx/drama3")
        self.assertTrue((Path(self.ws) / "work/speech_mlx/drama3/config.json").exists() and (Path(self.ws) / "work/sep_models").is_symlink())

    def test_entering_the_workspace_brings_them_in_and_points_the_libraries_there(self):
        self.put("work/llm/my-model/config.json")
        with mock.patch("builtins.print"):
            config.enter_workspace()
        root = config.models_dir()
        self.assertTrue((root / "chat/my-model/config.json").exists())
        self.assertEqual((os.environ["HF_HUB_CACHE"], os.environ["TORCH_HOME"], os.environ["KAKAPO_MODELS"]), (str(root / "hub"), str(root / "torch"), str(root)))


class RoomTest(CatalogueCase):
    def test_fit_to_the_memory_there_is(self):
        self.assertEqual(models.fit(20, 33.6), "fits")
        self.assertEqual(models.fit(8, 7), "tight")
        self.assertEqual(models.fit(20, 11.2), "too_large")
        with mock.patch.object(models, "memory_gb", return_value=16.0):
            room = models.llm_room()
        self.assertEqual((room["where"], room["room_gb"]), ("mac", 11.2))

    def test_on_nvidia_the_room_is_the_gpus_memory(self):
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "cuda"}), \
                mock.patch.object(models.config, "nvidia_gpus", return_value=({"name": "RTX 4060", "vram_gb": 8.0, "driver": "580"},)):
            room = models.llm_room()
        self.assertEqual((room["where"], room["room_gb"]), ("gpu", 7.0))
