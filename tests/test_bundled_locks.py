"""Keep download targets and package pins stable across the runtime migration.
The snapshot predates the shared locks, versioned paths and script downloaders.
"""
import hashlib
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

from kakapo import models
from kakapo.runtime import chat_runtimes
from kakapo.runtime import registry as rg
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parents[1]
BEFORE = json.loads((Path(__file__).parent / "data" / "catalogue_before_plugins.json").read_text(encoding="utf-8"))
SETTINGS = ("KAKAPO_MODELS", "KAKAPO_SPEECH_WEIGHTS", "KAKAPO_CUDA_WEIGHTS", "KAKAPO_SPEECH_PYTHON", "KAKAPO_VOXCPM_PYTHON",
            "KAKAPO_PIPELINE_PYTHON", "KAKAPO_SEPARATE_PYTHON", "KAKAPO_DOTS_PYTHON", "KAKAPO_DOTS_MLX_PYTHON", "KAKAPO_LLM_DIR",
            "KAKAPO_INDEXTTS_DIR", "HF_HUB_CACHE")
# what a manifest's description says now where it was reworded after that day, and why
REWORDED = {("asr", "about"): ("Hears recordings in Chinese, English and 28 other languages, with punctuation and the time of every word: the "
                               "sentences of uploaded voices and audiobooks, and the words of a project's clips."),  # Edit Audio is gone (2026-12-07)
            ("voxcpm2", "about"): "Clones voices for Chinese or English narration. In our tests it rarely followed mood instructions.",  # the chooser reports fit for this computer
            ("voxcpm2", "about_zh"): "用克隆的声音朗读中文或英文。实测中，它很少按指定的情绪朗读。",
            ("drama3", "env"): "",  # run by the mlx-audio runtime, in the environment of its lock (2026-12-19, docs/design/ADAPTERS.md)
            ("drama3", "about"): ("Speaks the lines in a cloned voice in Chinese, English and many other languages, following the director's "
                                 "description of each delivery and sounds such as sighs."),  # external servers manage their own memory
            ("drama3", "about_zh"): "用克隆的声音朗读句子，支持中文、英文和许多其他语言，按导演对每句演绎的描述来说，也能发出叹气等声音。",
            ("mlx", "voxcpm2", "env"): "",  # on a Mac too (its NVIDIA build keeps the voxcpm environment)
            ("breeze-tts-2", "env"): "",  # and Breeze TTS 2 (Mac only)
            # their own runtime where the app's Python has no PyTorch, from the installer's list (2026-12-25)
            **{("cuda", x, "env"): "pipeline" for x in ("recognition", "emotion", "director-0.8b", "director-2b")}}
# rows the catalogue gained since that day: the quality scorer, whose files set-up now fetches by address (store = "torch_hub")
ADDED = {"quality"}


def pins(path) -> list:
    return sorted(x.strip() for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith(("#", "-e ")))


@pytest.mark.usefixtures("optional_speech_catalogue")
class Before(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.uv = Path(self.ws) / "uv-stand-in"  # a file that is there: the commands are compared, never run
        self.uv.write_text("")
        self.env = mock.patch.dict(os.environ, {"KAKAPO_UV": str(self.uv)})
        self.env.start()
        for name in SETTINGS:
            os.environ.pop(name, None)

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def norm(self, x):
        x = x() if callable(x) else x
        if str(x) == str(self.uv):
            return "<uv>"
        # The test interpreter may be inside the checkout, e.g. <repo>/.venv/bin/python.
        x = str(x).replace(str(Path(sys.executable).parents[1]), "<python-env>")
        if x == str(models.package_folder("kakapo-indextts")):
            return "<repo>/external/kakapo-indextts"  # location in the historical snapshot
        return x.replace(str(models.REPO), "<repo>").replace(str(Path(self.ws).resolve()), "<ws>")

    def backend(self, b):
        return mock.patch.dict(os.environ, {"KAKAPO_BACKEND": b})

    def test_every_model_is_as_the_catalogue_had_it(self):
        for b, was in BEFORE.items():
            with self.backend(b):
                now = [e for e in models.entries(b) if e["id"] not in ADDED]
                self.assertEqual([e["id"] for e in now], [e["id"] for e in was["entries"]], b)
                for w, n in zip(was["entries"], now):
                    kept = n["weights"]
                    kept = [kept[0], list(kept[1]) if isinstance(kept[1], list) else kept[1]] + ([self.norm(kept[2])] if len(kept) > 2 else [])
                    expected = list(w["weights"])
                    if expected[0] == "indextts":
                        self.assertEqual(n["downloader"], "vs_indextts.download")
                        expected[0] = "dir"
                    self.assertEqual(kept, expected, (b, w["id"]))
                    for k in set(w) - {"weights", "licence", "accept", "package"}:  # accept: the studio asks for no acceptance now
                        self.assertEqual(n.get(k), REWORDED.get((b, w["id"], k), REWORDED.get((w["id"], k), w[k])), (b, w["id"], k))
                    self.assertEqual(models.worker_package(n["env"]), w.get("package"))
                    self.assertNotIn("accept", n, (b, w["id"]))
                    for k in set(n) - set(w) - {"plugin", "about_zh", "backend", "downloader", "shared"}:  # what an entry says now and did not then
                        self.fail(f"{b} {w['id']}: {k} = {n[k]!r} was not in the catalogue")
                    if w.get("accept"):  # the short licence name the sheet knew it by is kept
                        self.assertEqual(n["licence"], w["licence"], (b, w["id"]))

    def test_every_environment_is_made_by_the_same_commands(self):
        for b, was in BEFORE.items():
            with self.backend(b):
                self.assertEqual(set(models.env_table(b)) - {"pipeline"}, set(was["envs"]), b)
                for env, e in was["envs"].items():
                    version, python, _file, extra = models.env_table(b)[env]
                    path = e["python"] if env == "main" else f"<ws>/work/runtimes/{env}-{b}-py313/bin/python"
                    extras = ["audio-separator==0.48.0"] if env == "separate" else e["extra"]
                    self.assertEqual((version, self.norm(python), list(extra)), ("3.13", path, extras), (b, env))
                    cmds = []
                    for c in models.env_commands(env):
                        if c[0] == "write":
                            lines = sorted(x.strip() for x in c[2].splitlines() if x.strip())
                            if env == "separate":
                                # Compare all remaining pins against the historical snapshot.
                                self.assertFalse(any(x.startswith(("diffq", "audio-separator")) for x in lines))
                                lines = sorted([*lines, "audio-separator==0.48.0", "diffq==0.2.4"])
                            if b == "mlx" and env == "main":
                                # The old main pin moved unchanged to the downloadable chat worker.
                                self.assertFalse(any(line.startswith("mlx-lm ") for line in lines))
                                moved, = [line for line in pins(chat_runtimes.LOCKS / "chat-mlx-vlm.txt")
                                          if line.startswith("mlx-lm ")]
                                lines = sorted([*lines, moved])
                            cmds.append(["write", self.norm(c[1]), {"pins": len(lines), "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest()}])
                        else:
                            cmds.append([self.norm(x) for x in c])
                    expected = json.dumps(e["commands"]).replace(e["python_version"], version)
                    expected = expected.replace(e["python"].removesuffix("/bin/python"), path.removesuffix("/bin/python"))
                    commands = json.loads(expected)
                    if env == "speech":
                        self.assertEqual(commands[-1][-2], "-e")
                        commands[-1][-2] = "--reinstall"  # replace older editable installs
                    if env == "separate":
                        commands.append(["<uv>", "pip", "install", "--python", path, "--no-deps", *extras])
                    if b == "mlx" and env in ("speech", "edit"):
                        commands.insert(-1 if env == "speech" else len(commands),
                                        [path, "-I", "<repo>/src/kakapo/runtime/text_modules.py", env])
                    self.assertEqual(cmds, commands, (b, env))


@pytest.mark.usefixtures("optional_speech_catalogue")
def test_each_named_runtime_has_one_lock_and_bundled_python_matches_ci():
    assert (ROOT / ".python-version").read_text().strip() == models.MAIN_PYTHON
    reg = rg.Registry(backend="mlx", installed=False)
    assert not reg.problems
    seen = set()
    for p in reg.plugins():
        for v in p.manifest.variants:
            if v.python and (p.id, v.name) != ("rikorose.deepfilternet3", "cpu-x86"):  # its library has no build for a newer one
                assert v.python == models.MAIN_PYTHON, (p.id, v.name)
            if v.env:
                assert not v.lock and not v.no_deps, (p.id, v.name)
                lock = models.env_table(v.backend)[v.env][2]
                assert lock.is_file() and pins(lock)
                seen.add(lock)
    for runtime in chat_runtimes.FAMILIES:
        lock = chat_runtimes._lock(runtime)
        assert lock.is_file() and pins(lock)
        seen.add(lock)
    assert {x for x in seen if x.parent == models.LOCKS} == set(models.LOCKS.glob("*.txt"))


def test_the_separator_file_the_pipeline_reads_is_the_plugins():
    p = rg.Registry(backend="mlx", installed=False).get("kimberleyjensen.mel-band-roformer")
    assert {w.file for v in p.manifest.variants for w in v.weights} == {models.SEPARATOR_MODEL}
