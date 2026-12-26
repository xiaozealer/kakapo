"""Plugin manifests, the registry and `kakapo plugins`: the bundled manifests say exactly what models.CATALOGUE says."""
import io
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest

from kakapo import director, models
from kakapo.runtime import manifest as mf
from kakapo.runtime import plugins_cli
from kakapo.runtime import registry as rg
from tests.helpers import WorkspaceCase

HAVE_TOML = mf.tomllib is not None
SRC = Path(rg.__file__).resolve().parents[1]
# catalogue id -> the bundled plugin that describes it
BUNDLED = {"voxcpm2": "openbmb.voxcpm2", "drama3": "fishaudio.drama3", "indextts-2.0": "indexteam.indextts2",
           "breeze-tts-2": "breezeblue.breeze-tts2", "dots-edit": "dots.tts-edit"}
# bundled protocol-1 plugins around models the pipeline already runs
AUDIO = ("kimberleyjensen.mel-band-roformer", "qwen.qwen3-asr", "funasr.paraformer-zh")
# bundled protocol-1 plugins of the listening and chat operations (emotion/1, diarize/1, chat/1), around models the pipeline runs
LISTEN = ("astar.meralion-ser", "nvidia.nemotron3-diarization", "kakapo.director-0.8b", "kakapo.director-2b",
          "sarulab.utmos22-strong")  # and score_quality/1
REMOTE = ("generic.http-speech",)  # bundled plugins of models that run somewhere else (no catalogue entry, protocol 1)
DESIGNER = "breezeblue.breeze-tts2"  # designs voices (design_voice/1) and clones clips of them (speak/1): Mac only
NEW = ("funaudiollm.cosyvoice3",)  # bundled speech models the Models sheet does not list (no catalogue entry): Mac only
MADE = ("acestep.ace-step-1.5", "openmoss.moss-soundeffect-2", "stabilityai.stable-audio-3-sfx")  # music and sound effects, likewise
# runtimes (docs/design/RUNTIMES.md): no work of their own, an environment of their own
SEPARATORS = ("demucs.htdemucs", "demucs.htdemucs-6s")
RUNTIMES = ("kakapo.audio-cpp", "kakapo.demucs-mlx", "kakapo.diffusers", "kakapo.faster-whisper", "kakapo.mlx-audio", "kakapo.transcribe-cpp",
            "kakapo.transformers")
ELSEWHERE = ("hexgrad.kokoro-82m",)  # a small narrator of the audio.cpp runtime, bundled for Windows and Linux
OWN_ENV = ("rikorose.deepfilternet3",)  # other bundled plugins with no catalogue entry and an environment of their own
TEXT = ("qwen.qwen3.5-translate",)  # bundled translate/1 plugins: an environment of their own, no catalogue entry

GOOD = """
[plugin]
id = "acme.speaker"
name = "Acme Speaker"
version = "1.0.0"
protocol = 1
code_licence = "Apache-2.0"

[about]
en = "Speaks."
zh = "说话。"

[licence]
weights = "Apache-2.0"
commercial_use = "yes"
outputs = "unrestricted"
acceptance = false
verified = true

[[variant]]
name = "mlx-bf16"
backend = "mlx"
platforms = ["darwin-arm64"]
python = "3.13"
lock = "locks/mlx-py313.txt"
entry = "worker.py"
memory_gb = 7.5
[[variant.weights]]
name = "main"
source = "huggingface"
repo = "acme/speaker"
size_mb = 4800

[[op]]
contract = "speak/1"
languages = ["zh", "en"]
sample_rate = 48000
batch = 1
[op.voice]
modes = ["clone"]
refs = {min = 1, max = 1, needs_text = false}
[op.direction]
style_text = "native"
mood = "emulated"
exemplar = "native"
events = "none"
strength = "emulated"
takes = "native"
"""


def write_plugin(root, folder, text=GOOD):
    d = Path(root) / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.toml").write_text(text, encoding="utf-8")
    return d


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
@pytest.mark.usefixtures("optional_speech_catalogue")
class CatalogueFromManifests(WorkspaceCase):
    """For every model with a bundled manifest, catalogue_entries() equals its models.CATALOGUE entry field by field."""

    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(os.environ, {"KAKAPO_MODELS": os.path.join(self.ws, "models")})
        self.env.start()
        os.environ.pop("KAKAPO_SPEECH_WEIGHTS", None)
        os.environ.pop("KAKAPO_CUDA_WEIGHTS", None)

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def test_every_bundled_manifest_loads(self):
        reg = rg.load(backend="mlx", installed=False)
        self.assertEqual(reg.problems, [])
        self.assertEqual(sorted(p.id for p in reg.plugins()), sorted([*BUNDLED.values(), *AUDIO, *SEPARATORS, *LISTEN, *REMOTE, *NEW, *MADE, *RUNTIMES,
                                                                      *OWN_ENV, *TEXT, *ELSEWHERE, "kakapo.cinematic-audiobook"]))
        for p in reg.plugins():
            self.assertEqual(p.source, "bundled")
            self.assertEqual(Path(p.folder).name, p.id)
            self.assertTrue(p.manifest.about.en and p.manifest.about.zh)

    def test_the_models_of_the_sheet_are_the_manifests_with_a_catalogue_table(self):
        """models.entries is the registry's catalogue_entries and nothing else (what each says: tests/test_bundled_locks.py)."""
        for backend in ("mlx", "cuda"):
            reg = rg.load(backend=backend, installed=False)
            mine = reg.catalogue_entries()
            theirs = models.entries(backend)
            self.assertEqual([e["id"] for e in mine], [e["id"] for e in theirs], backend)
            for got, want in zip(mine, theirs):
                self.assertEqual(sorted(got), sorted(want), f"{backend} {got['id']}: keys")
                self.assertEqual(reg.get(got["plugin"]).manifest.catalogue["id"], got["id"])
                for k in want:
                    if k == "weights" and len(want[k]) > 2:  # a folder function: the same folder
                        self.assertEqual((got[k][:2], Path(got[k][2]())), (want[k][:2], Path(want[k][2]())), f"{backend} {got['id']}: weights")
                    else:
                        self.assertEqual(got[k], want[k], f"{backend} {got['id']}: {k}")
            downloads = {k: v for k, v in BUNDLED.items() if (variant := reg.get(v).variant) and variant.network != "loopback"}
            self.assertEqual({e["id"]: e["plugin"] for e in mine if e["id"] in BUNDLED}, downloads, backend)

    def test_an_added_plugin_is_never_a_model_of_the_sheet(self):
        text = (rg.BUNDLED / "openbmb.voxcpm2/plugin.toml").read_text(encoding="utf-8").replace('id = "openbmb.voxcpm2"', 'id = "acme.copy"')
        write_plugin(rg.installed_dir(), "acme.copy", text)
        before = [e["id"] for e in models.entries("mlx")]
        models._REGISTRIES.clear()
        try:
            self.assertEqual([e["id"] for e in models.entries("mlx")], before)
            self.assertNotIn("acme.copy", [e["plugin"] for e in models.entries("mlx")])
        finally:
            models._REGISTRIES.clear()

    def test_the_default_backend_is_the_one_in_use(self):
        with mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "cuda"}):
            reg = rg.load(installed=False)
        self.assertEqual(reg.backend, "cuda")
        self.assertEqual(reg.get("fishaudio.drama3").variant.network, "loopback")  # connected, never downloaded
        self.assertEqual([e["id"] for e in reg.catalogue_entries()][:3], ["voxcpm2", "indextts-2.0", "dots-edit"])  # speech and editing first
        self.assertNotIn("drama3", [e["id"] for e in reg.catalogue_entries()])


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
@pytest.mark.usefixtures("optional_speech_catalogue")
class BundledFacts(unittest.TestCase):
    """What the bundled manifests say beyond the catalogue: environments, workers, sounds."""

    def setUp(self):
        self.reg = rg.load(backend="mlx", installed=False)

    def test_events_are_the_sounds_the_director_offers(self):
        for plugin_id, version in (("openbmb.voxcpm2", "voxcpm2"), ("fishaudio.drama3", "drama3"), ("indexteam.indextts2", "2.0")):
            o = self.reg.get(plugin_id).op("speak")
            self.assertEqual(list(o.events), director.sounds_for(version), plugin_id)
            self.assertEqual(o.direction["events"], "native" if o.events else "none", plugin_id)

    def test_worded_models_take_style_text(self):
        worded = {p.id for p in self.reg.serving("speak") if p.op("speak").direction["style_text"] != "none"}
        # VoxCPM2 and Drama 3, the models it does not know, and Breeze TTS 2, whose clips of a designed voice are asked in words
        self.assertEqual(worded, {"openbmb.voxcpm2", "fishaudio.drama3", *REMOTE, *NEW, DESIGNER})

    def test_legacy_workers_and_environments_exist(self):
        for b in ("mlx", "cuda"):
            for p in [p for p in rg.load(backend=b, installed=False).plugins() if p.id not in REMOTE]:
                self.assertIn(p.manifest.protocol, (0, 1))
                for v in p.manifest.variants:
                    if v.runtime or p.manifest.model:  # run by a runtime: its worker and the environment of its lock (docs/design/ADAPTERS.md)
                        self.assertEqual((p.manifest.protocol, v.env), (1, ""))
                        self.assertTrue((Path(v.code or p.code_folder) / v.lock).is_file() and (Path(v.code or p.code_folder) / v.entry[0]).is_file(), p.id)
                        continue
                    if p.id in (*NEW, *MADE, *RUNTIMES, *OWN_ENV, *TEXT):  # an environment of its own, made from its lock file: none of the studio's
                        self.assertEqual((p.manifest.protocol, v.env), (1, ""))
                        self.assertTrue((Path(p.folder) / v.lock).is_file() and (Path(p.folder) / v.entry[0]).is_file(), p.id)
                        continue
                    self.assertIn(v.env, models.ENVS_BY_BACKEND[v.backend])
                    self.assertEqual(v.python or models.MAIN_PYTHON, models.ENVS_BY_BACKEND[v.backend][v.env][0])
                    roots = (SRC.parent, models.package_folder("kakapo-indextts") / "src")  # the core, and IndexTTS's package
                    if p.manifest.protocol == 1 and v.entry[0] == "-m":  # a worker in a package of the environment (IndexTTS's)
                        self.assertTrue(any((r / (v.entry[1].replace(".", "/") + ".py")).is_file() for r in roots), v.entry)
                        continue
                    if p.manifest.protocol == 1:  # a worker in the plugin folder
                        self.assertTrue((Path(p.folder) / v.entry[0]).is_file(), v.entry)
                        continue
                    self.assertTrue(any((r / (v.module.replace(".", "/") + ".py")).is_file() for r in roots), v.module)

    def test_command_of_a_worker_in_a_package(self):
        p = self.reg.get("indexteam.indextts2")  # IndexTTS's plugin worker lives in its own package
        self.assertEqual(p.command("/env/python"), ["/env/python", "-m", "vs_indextts.speak_worker"])
        self.assertEqual(rg.load(backend="cuda", installed=False).get("indexteam.indextts2").command("py"), ["py", "-m", "vs_indextts.speak_worker"])

    def test_command_of_a_legacy_worker(self):
        legacy = self.reg.get(DESIGNER).manifest  # the last bundled legacy worker became a plugin worker: one made up, as Breeze's was
        legacy = replace(legacy, protocol=0, variants=(replace(legacy.variants[0], entry=(), module="kakapo.tts.breeze_worker"),))
        p = rg.Plugin(legacy, legacy.variants[0], "bundled", self.reg.get(DESIGNER).folder)
        self.assertEqual(p.command("/env/python"), ["/env/python", "-m", "kakapo.tts.breeze_worker"])
        breeze = self.reg.get(DESIGNER)  # now run by the mlx-audio runtime, with its adapter
        runtime = Path(breeze.folder).parent / "kakapo.mlx-audio"
        self.assertEqual(breeze.command("/env/python"), ["/env/python", str(runtime / "worker.py"), "--model", str(breeze.folder),
                                                         "--family", "breeze_tts", "--adapter", str(Path(breeze.folder) / "adapter.py")])
        dots = self.reg.get("dots.tts-edit")  # a protocol-1 worker in the plugin folder, with the model in its own process
        self.assertEqual(dots.command("/env/python"), ["/env/python", str(Path(dots.folder) / "worker.py")])

    def test_serving(self):
        # Breeze TTS 2 serves speak/1 for the clips of a voice it designed (clone mode); it is not a narrator (tests/test_design_plugin.py)
        self.assertEqual(sorted(p.id for p in self.reg.serving("speak")), [DESIGNER, "fishaudio.drama3", *NEW, *REMOTE, *ELSEWHERE, "indexteam.indextts2", "openbmb.voxcpm2"])
        self.assertEqual([p.id for p in self.reg.serving("speak/1")], [p.id for p in self.reg.serving("speak")])
        self.assertEqual([p.id for p in self.reg.serving("edit_speech")], ["dots.tts-edit"])
        cuda = rg.load(backend="cuda", installed=False)
        self.assertEqual(sorted(p.id for p in cuda.serving("speak")), ["fishaudio.drama3", *REMOTE, *ELSEWHERE, "indexteam.indextts2", "openbmb.voxcpm2"])
        self.assertEqual([p.id for p in cuda.serving("design_voice")], ["openbmb.voxcpm2"])  # the starter voices; Breeze TTS 2 is a Mac's

    def test_platform_picks_variants(self):
        reg = rg.load(backend="cuda", platform="darwin-arm64", installed=False)
        self.assertEqual([p.id for p in reg.serving("speak")], [*REMOTE])
        reg = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
        self.assertEqual(reg.get("openbmb.voxcpm2").variant.name, "mlx-bf16")

    def test_shipped_as_package_data(self):
        text = (SRC.parents[1] / "pyproject.toml").read_text()
        self.assertIn('"plugins/*/plugin.toml"', text)


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class ManifestChecks(WorkspaceCase):
    def load(self, text):
        return mf.load(write_plugin(self.ws, "p", text))

    def error(self, text):
        with self.assertRaises(mf.ManifestError) as cm:
            self.load(text)
        return str(cm.exception)

    def test_contract_example_loads(self):
        m = self.load(GOOD)
        self.assertEqual((m.id, m.protocol, m.variants[0].entry, m.variants[0].memory_gb), ("acme.speaker", 1, ("worker.py",), 7.5))
        o = m.op("speak")
        self.assertEqual((o.voice.refs_min, o.voice.refs_max, o.direction["pace"]), (1, 1, "none"))
        self.assertIs(m.variant_for("mlx", "darwin-arm64"), m.variants[0])
        self.assertIsNone(m.variant_for("mlx", "linux-x86_64"))
        self.assertIsNone(m.variant_for("cuda"))

    def test_fuller_forms(self):
        text = GOOD.replace('name = "mlx-bf16"', 'id = "mlx-bf16"').replace("memory_gb = 7.5", "memory = {load_gb = 4.7, peak_gb = 7.7, measured = true, on = \"M3\"}")
        text = text.replace('entry = "worker.py"', 'entry = ["python", "-m", "vs_acme.worker"]').replace("batch = 1", "batch = {max = 8, coupled = true}")
        text = text.replace('events = "none"', 'events = {support = "native", vocab = ["sigh", "laugh"]}').replace('takes = "native"', "takes = true")
        text = text.replace('outputs = "unrestricted"', 'outputs = "non_commercial"')
        m = self.load(text)
        v, o = m.variants[0], m.op("speak/1")
        self.assertEqual((v.name, v.memory_gb, v.load_gb, v.measured, v.measured_on, v.entry), ("mlx-bf16", 7.7, 4.7, True, "M3", ("-m", "vs_acme.worker")))
        self.assertEqual((o.batch, o.batch_coupled, o.events, o.direction["events"], o.direction["takes"]), (8, True, ("sigh", "laugh"), "native", "native"))
        self.assertEqual(m.licence.outputs, "non-commercial")

    def test_errors_name_the_file_and_the_key(self):
        cases = [
            (GOOD.replace('id = "acme.speaker"', 'id = "Acme Speaker"'), "[plugin] id"),
            (GOOD.replace('name = "Acme Speaker"\n', ""), "[plugin] name is missing"),
            (GOOD.replace("protocol = 1", "protocol = 2"), "[plugin] protocol"),
            (GOOD.replace('zh = "说话。"', ""), "[about] zh is missing"),
            (GOOD.replace('commercial_use = "yes"', 'commercial_use = "maybe"'), "[licence] commercial_use must be one of yes, conditional, no"),
            (GOOD.replace('outputs = "unrestricted"\n', ""), "[licence] outputs is missing"),
            (GOOD.replace('backend = "mlx"', 'backend = "tpu"'), "[[variant]] 'mlx-bf16' backend"),
            (GOOD.replace('entry = "worker.py"', 'entry = "/usr/bin/worker.py"'), "[[variant]] 'mlx-bf16' entry"),
            (GOOD.replace('entry = "worker.py"', 'entry = ""'), "[[variant]] 'mlx-bf16' entry is missing"),
            (GOOD.replace("memory_gb = 7.5\n", ""), "memory_gb is missing"),
            (GOOD.replace('repo = "acme/speaker"\n', ""), "weights #1 repo is missing"),
            (GOOD.replace('contract = "speak/1"', 'contract = "speak"'), "[[op]] #1 contract"),
            (GOOD.replace('mood = "emulated"', 'mood = "sometimes"'), "[op.direction] mood must be native, emulated or none"),
            (GOOD.replace('mood = "emulated"', 'tempo = "native"'), "[op.direction] tempo is not a direction control"),
            (GOOD.replace("[[op]]", "[[nop]]"), "[[op]] is missing"),
            ("[plugin\n", "is not valid TOML"),
        ]
        for text, key in cases:
            msg = self.error(text)
            self.assertIn(str(Path(self.ws) / "p" / "plugin.toml"), msg)
            self.assertIn(key, msg)
            self.assertTrue(msg.endswith("."), msg)
            self.assertNotIn("\n", msg)

    def test_no_deps_takes_pinned_package_names_only(self):
        line = 'lock = "locks/mlx-py313.txt"'
        extra = GOOD.replace(line, line + '\nno_deps = ["mlx-audio-plus==0.1.8"]')
        self.assertEqual(self.load(GOOD).variants[0].no_deps, ())
        self.assertEqual(self.load(extra).variants[0].no_deps, ("mlx-audio-plus==0.1.8",))
        for bad in ("mlx-audio-plus", "--index-url=https://x.example/simple", "-r other.txt", "a==1 b==2", "https://x.example/p.whl", "a==1; b",
                    "pkg @ http://x.example/p.zip", "pkg @ https://x.example/p.zip --no-verify", "pkg @ file:///tmp/p.zip"):
            self.assertIn("no_deps must be at most 8 packages pinned as name==version", self.error(extra.replace("mlx-audio-plus==0.1.8", bad)), bad)
        # a package from an address: only in a plugin bundled with the studio (reviewed with it), never in one the user added
        at = extra.replace("mlx-audio-plus==0.1.8", "pkg @ https://x.example/archive/0123abc.zip")
        self.assertEqual(self.load(at).variants[0].no_deps, ("pkg @ https://x.example/archive/0123abc.zip",))
        with self.assertRaises(mf.ManifestError) as cm:
            mf.load(write_plugin(self.ws, "q", at), trusted=False)
        self.assertIn("no_deps must be at most 8 packages pinned as name==version", str(cm.exception))
        many = ", ".join(f'"p{i}==1"' for i in range(9))
        self.assertIn("no_deps must be at most 8", self.error(extra.replace('"mlx-audio-plus==0.1.8"', many)))
        self.assertIn("must be a list of strings", self.error(extra.replace('["mlx-audio-plus==0.1.8"]', '"mlx-audio-plus==0.1.8"')))
        shared = GOOD.replace(line, 'env = "voxcpm"\nno_deps = ["mlx-audio-plus==0.1.8"]')  # an existing environment is not this plugin's to add to
        self.assertIn("no_deps needs a lock file", self.error(shared))
        made = self.load(GOOD.replace(line, 'env = "voxcpm"\n' + line + '\nno_deps = ["mlx-audio-plus==0.1.8"]')).variants[0]  # the lock the environment is made from
        self.assertEqual((made.env, made.python, made.lock, made.no_deps), ("voxcpm", "3.13", "locks/mlx-py313.txt", ("mlx-audio-plus==0.1.8",)))

    def test_the_bundled_cosyvoice3_installs_its_runtime_without_dependencies(self):
        v = rg.load(backend="mlx", installed=False).get("funaudiollm.cosyvoice3").variant
        self.assertEqual((v.name, v.lock, v.no_deps, v.env), ("mlx-8bit", "locks/mlx-py313.txt", ("mlx-audio-plus==0.1.8",), ""))
        self.assertIsNone(rg.load(backend="cuda", platform="linux-x86_64", installed=False).get("funaudiollm.cosyvoice3").variant)

    def test_legacy_worker_extension(self):
        legacy = GOOD.replace("protocol = 1", "protocol = 0").replace('entry = "worker.py"', 'module = "kakapo.tts.voxcpm_worker"\nenv = "voxcpm"')
        legacy = legacy.replace('python = "3.13"\n', "").replace('lock = "locks/mlx-py313.txt"\n', "")
        m = self.load(legacy)
        # no lock: the environment is used as it is, never made by this plugin, so it need not say which Python
        self.assertEqual((m.variants[0].module, m.variants[0].env, m.variants[0].python, m.variants[0].entry), ("kakapo.tts.voxcpm_worker", "voxcpm", "", ()))
        self.assertIn("module is needed by a legacy worker", self.error(legacy.replace('module = "kakapo.tts.voxcpm_worker"\n', "")))
        self.assertIn("env must be one of the studio's environments (main, speech, voxcpm, edit, separate), not 'nowhere'", self.error(legacy.replace('env = "voxcpm"', 'env = "nowhere"')))
        self.assertIn("python is missing: the environment is made from the lock file with this Python", self.error(legacy.replace('env = "voxcpm"', 'env = "voxcpm"\nlock = "locks/mlx-py313.txt"')))
        self.assertIn("module is only for legacy workers", self.error(GOOD.replace('entry = "worker.py"', 'entry = "worker.py"\nmodule = "x.y"')))
        # no lock and nothing to make one from: an environment of its Python alone (a plugin that needs no packages)
        self.assertEqual(self.load(GOOD.replace('lock = "locks/mlx-py313.txt"\n', "")).variants[0].lock, "")

    def test_missing_file(self):
        with self.assertRaises(mf.ManifestError) as cm:
            mf.load(Path(self.ws) / "nothing")
        self.assertIn("does not exist", str(cm.exception))

    def test_current_platform(self):
        self.assertRegex(mf.current_platform(), r"^[a-z0-9]+-[a-z0-9_]+$")


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class InstalledPlugins(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = rg.installed_dir()
        self.assertEqual(self.root, Path(self.ws) / "work/plugins")

    def test_installed_plugins_are_found_and_broken_ones_reported(self):
        write_plugin(self.root, "acme.speaker")
        write_plugin(self.root, "acme.broken", GOOD.replace('id = "acme.speaker"', 'id = "acme.broken"').replace('outputs = "unrestricted"\n', ""))
        write_plugin(self.root, "acme.misnamed")
        write_plugin(self.root, "openbmb.voxcpm2", GOOD.replace('id = "acme.speaker"', 'id = "openbmb.voxcpm2"'))
        reg = rg.load(backend="mlx")
        p = reg.get("acme.speaker")
        self.assertEqual((p.source, p.variant.name), ("installed", "mlx-bf16"))
        self.assertFalse(p.manifest.licence.verified)  # the plugin's own word does not count
        self.assertEqual(reg.get("openbmb.voxcpm2").source, "bundled")
        self.assertIsNone(reg.get("acme.broken"))
        self.assertEqual(len(reg.problems), 3)
        text = " ".join(x.message for x in reg.problems)
        self.assertIn("[licence] outputs is missing", text)
        self.assertIn("its folder is named 'acme.misnamed'", text)
        self.assertIn("already taken by the bundled plugin", text)
        self.assertIn("acme.speaker", [x.id for x in reg.serving("speak")])
        self.assertNotIn("acme.speaker", [e["id"] for e in reg.catalogue_entries()])  # no [catalogue] table

    def test_installed_command(self):
        write_plugin(self.root, "acme.speaker")
        p = rg.load(backend="mlx").get("acme.speaker")
        self.assertEqual(p.command("/py"), ["/py", str(self.root / "acme.speaker" / "worker.py")])


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
@pytest.mark.usefixtures("optional_speech_catalogue")
class PluginsCommand(WorkspaceCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = plugins_cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_add_list_remove(self):
        src = write_plugin(os.path.join(self.ws, "elsewhere"), "my-plugin")
        (src / "worker.py").write_text("print('hi')\n")
        code, _, err = self.run_cli("check", str(src))  # the lock its manifest names is not in the folder
        self.assertEqual(code, 1)
        self.assertIn("lock 'locks/mlx-py313.txt' is not a file in the plugin folder", err)
        (src / "locks").mkdir()
        (src / "locks" / "mlx-py313.txt").write_text("")
        code, out, _ = self.run_cli("check", str(src))
        self.assertEqual(code, 0)
        self.assertIn("The manifest is valid.", out)
        code, out, _ = self.run_cli("add", str(src))
        self.assertEqual(code, 0)
        self.assertIn("not set up by this command yet", out)
        dest = Path(self.ws) / "work/plugins/acme.speaker"
        self.assertTrue((dest / "worker.py").is_file())
        code, _, err = self.run_cli("add", str(src))
        self.assertEqual(code, 1)
        self.assertIn("already installed", err)
        self.assertEqual(self.run_cli("add", "--replace", str(src))[0], 0)
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        line = next(x for x in out.splitlines() if x.startswith("acme.speaker"))
        for part in ("Acme Speaker", "speak/1", "installed", "commercial use yes", "outputs unrestricted"):
            self.assertIn(part, line)
        self.assertIn("bundled", next(x for x in out.splitlines() if x.startswith("openbmb.voxcpm2")))
        code, out, _ = self.run_cli("remove", "acme.speaker")
        self.assertEqual(code, 0)
        self.assertFalse(dest.exists())

    def test_refusals(self):
        bad = write_plugin(self.ws, "bad", GOOD.replace('outputs = "unrestricted"\n', ""))
        code, _, err = self.run_cli("check", str(bad))
        self.assertEqual(code, 1)
        self.assertIn("[licence] outputs is missing", err)
        self.assertEqual(self.run_cli("add", str(bad))[0], 1)
        self.assertFalse((Path(self.ws) / "work/plugins").exists())
        bundled = Path(self.ws) / "copy"
        shutil.copytree(SRC / "plugins/openbmb.voxcpm2", bundled)
        code, _, err = self.run_cli("add", str(bundled))
        self.assertEqual(code, 1)
        self.assertIn("bundled", err)
        code, _, err = self.run_cli("remove", "openbmb.voxcpm2")
        self.assertEqual(code, 1)
        self.assertIn("cannot be removed", err)
        code, _, err = self.run_cli("remove", "../etc")
        self.assertEqual(code, 1)
        self.assertIn("No installed plugin", err)

    def test_list_reports_a_broken_plugin(self):
        write_plugin(Path(self.ws) / "work/plugins", "acme.broken", "[plugin\n")
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("not loaded:", out)

    def test_cli_entry(self):
        from kakapo import cli

        self.assertEqual(cli.COMMANDS["plugins"][0], "kakapo.runtime.plugins_cli")


if __name__ == "__main__":
    unittest.main()
