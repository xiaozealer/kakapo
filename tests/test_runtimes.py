"""Runtimes as plugins (docs/design/RUNTIMES.md): a runtime ([runtime]) brings the worker and the environment, a model
of one ([model]) is data only, and the registry gives the model its runtime's code: the same set-up, environment and
worker as a plugin with its own."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kakapo import config, hub
from kakapo.runtime import lockfiles
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from tests.test_hub import CLONER, HEXGRAD, KOKORO, MAC, SHA, WHISPER, Hub
from tests.test_plugin_setup import HAVE_TOML

RT_ID = "kakapo.mlx-audio"
RUNTIME = rg.BUNDLED / RT_ID


def base(**more):
    data = {"plugin": {"id": "hf.someone-x", "name": "x", "version": "1.0.0", "code_licence": "Apache-2.0"},
            "about": {"en": "x", "zh": "x"}, "licence": {"weights": "mit", "commercial_use": "yes", "outputs": "unrestricted"},
            "model": {"runtime": RT_ID, "family": "voxcpm2"},
            "variant": [{"name": "mlx", "backend": "mlx", "memory_gb": 8,
                         "weights": [{"source": "huggingface", "repo": "someone/x", "size_mb": 10}]}],
            "op": [{"contract": "speak/1", "languages": ["en"], "sample_rate": 24000, "voice": {"modes": ["clone"]}}]}
    data.update(more)
    return data


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Manifests(unittest.TestCase):
    def test_the_bundled_runtime_reads_as_one(self):
        m = mf.load(RUNTIME)
        self.assertEqual(m.ops, ())  # it does no work of its own
        self.assertEqual([(x.task, x.pipeline_tag, x.library, x.contract) for x in m.runtime.search],
                         [("speech", "text-to-speech", "mlx", "speak/1"),
                          ("listening", "automatic-speech-recognition", "mlx", "transcribe/1")])
        self.assertEqual(m.runtime.locks, {"kokoro": "locks/kokoro.txt", "kokoro-torch": "locks/kokoro-torch.txt",
                                           "chatterbox-torch": "locks/chatterbox-torch.txt",
                                           "voxcpm2-torch": "locks/voxcpm2-torch.txt", "kitten-onnx": "locks/kitten-onnx.txt"})
        self.assertEqual(m.runtime.convert, "convert.py")
        self.assertEqual(mf.folder_problems(m, RUNTIME), [])

    def test_a_model_is_data_only(self):
        m = mf.parse(base(), trusted=False)
        self.assertEqual((m.model.runtime, m.model.family), (RT_ID, "voxcpm2"))
        v = m.variants[0]
        self.assertEqual((v.python, v.lock, v.entry, v.platforms), ("", "", (), (MAC,)))
        for key, value in (("entry", "worker.py"), ("lock", "locks/mlx.txt"), ("python", "3.11"), ("args", ["-x"]), ("env", "speech"), ("no_deps", ["other==1"])):
            bad = base()
            bad["variant"][0][key] = value
            with self.assertRaises(mf.ManifestError) as e:
                mf.parse(bad, trusted=False)
            self.assertIn("comes from the runtime", str(e.exception))

    def test_a_folder_is_a_runtime_or_a_model_of_one(self):
        both = base(runtime={"families": "families.toml"})
        with self.assertRaises(mf.ManifestError):
            mf.parse(both, trusted=False)
        with self.assertRaises(mf.ManifestError):
            mf.parse(base(model={"runtime": "not an id", "family": "x"}), trusted=False)


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Composing(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.installed = self.tmp / "plugins"
        self.installed.mkdir()

    def add(self, x):
        f = hub.inspect(x["id"], get=Hub(x), platform=MAC, registry=rg.load(installed=False))
        hub.make(f, self.installed / f["id"])
        return f["id"]

    def reg(self):
        return rg.Registry(backend="mlx", installed=self.installed)

    def test_a_model_gets_its_runtimes_worker_and_environment(self):
        pid = self.add(CLONER)
        r = self.reg()
        self.assertEqual(r.problems, [])
        p, rt = r.get(pid), r.get(RT_ID)
        self.assertEqual(p.code_folder, rt.folder)
        self.assertEqual((p.variant.python, p.variant.lock, p.variant.entry), ("3.13", "locks/mlx.txt", ("worker.py",)))
        self.assertEqual(p.variant.weights[0].repo, CLONER["id"])  # its own weights
        self.assertEqual(p.command("py"), ["py", str(RUNTIME / "worker.py"), "--model", p.folder])
        self.assertEqual([x.id for x in r.serving("speak/1")].count(pid), 1)
        self.assertNotIn(RT_ID, [x.id for x in r.serving("speak/1")])  # the runtime serves nothing itself
        self.assertEqual([x.id for x in r.runtimes("speech")], ["kakapo.audio-cpp", RT_ID, "kakapo.transformers"])
        self.assertEqual([x.id for x in r.runtimes("music")], ["kakapo.audio-cpp", "kakapo.diffusers", "kakapo.transformers"])
        self.assertNotEqual(rg.plugin_stamp(p), rg.files_stamp(p.folder))  # an edit of the runtime's worker restarts it too

    def test_models_of_the_runtime_share_one_environment_and_a_family_gets_its_own(self):
        cloner, kokoro = self.add(CLONER), self.add(KOKORO)
        other = self.add(dict(CLONER, id="someone/voxcpm2-mlx-8bit"))
        r = self.reg()
        self.assertEqual(su.lock_key(r.get(cloner)), su.lock_key(r.get(other)))  # the runtime's own packages, one environment
        self.assertIsNotNone(su.lock_key(r.get(cloner)))
        self.assertEqual(r.get(kokoro).variant.lock, "locks/kokoro.txt")
        self.assertNotEqual(su.lock_key(r.get(kokoro)), su.lock_key(r.get(cloner)))
        self.assertIsNotNone(su.lock_key(r.get(kokoro)))  # shareable by every model of its family

    def test_an_original_converted_at_set_up_runs_in_its_converters_environment(self):
        pid, kokoro = self.add(HEXGRAD), self.add(KOKORO)
        r = self.reg()
        self.assertEqual(r.problems, [])
        p = r.get(pid)
        self.assertEqual((p.variant.lock, p.manifest.model.convert, p.manifest.model.program),
                         ("locks/kokoro-torch.txt", "kokoro-torch", "convert.py"))
        self.assertEqual(p.variant.entry, ("worker.py",))  # once converted, the runtime's worker runs it as any model of it
        self.assertNotEqual(su.lock_key(p), su.lock_key(r.get(kokoro)))  # its packages and PyTorch: not Kokoro's own environment
        self.assertEqual(su.convert_command(p, p.variant.weights[0])[1:3], [str(RUNTIME / "convert.py"), "kokoro-torch"])

    def test_a_converter_its_runtime_does_not_have_is_a_problem_of_the_model(self):
        pid = self.add(HEXGRAD)
        toml = self.installed / pid / "plugin.toml"
        toml.write_text(toml.read_text(encoding="utf-8").replace('convert = "kokoro-torch"', 'convert = "made-up"'), encoding="utf-8")
        r = self.reg()
        self.assertIsNone(r.get(pid))
        self.assertTrue(any("made-up" in str(x) for x in r.problems), r.problems)

    def test_a_transcription_model_is_written_and_served_as_transcribe(self):
        f = hub.inspect(WHISPER["id"], get=Hub(WHISPER), platform=MAC, task="listening", registry=rg.load(installed=False))
        self.assertEqual((f["family"], f["contract"], f["takes"]), ("whisper", "transcribe/1", {"lang": True, "words": True}))
        self.assertEqual(f["languages"], ["en", "zh", "de", "yue"])  # every language its card names, not the studio's two
        pid = f["id"]
        hub.make(f, self.installed / pid)
        m = mf.load(self.installed / pid)
        op = m.op("transcribe/1")
        self.assertTrue(op.untimed and op.own_text)
        self.assertIsNone(m.op("speak/1"))
        self.assertIn("Transcribes speech, with the time of each word", m.about.en)
        r = self.reg()
        self.assertEqual(r.problems, [])
        self.assertIn(pid, [x.id for x in r.serving("transcribe/1")])
        self.assertEqual(r.get(pid).variant.lock, "locks/mlx.txt")  # the runtime's own environment, shared with its speech models
        self.assertEqual(json.loads((self.installed / pid / "model.json").read_text())["contract"], "transcribe/1")

    def test_a_model_whose_runtime_is_not_here_is_a_problem(self):
        pid = self.add(CLONER)
        toml = self.installed / pid / "plugin.toml"
        toml.write_text(toml.read_text().replace(f'runtime = "{RT_ID}"', 'runtime = "someone.gone"'))
        r = self.reg()
        self.assertIsNone(r.get(pid))
        self.assertIn("someone.gone", r.problems[0].message)
        from kakapo.runtime import plugins_cli

        self.assertIn("add that runtime first", plugins_cli.check_folder(self.installed / pid)[1][0])

    def test_the_worker_reads_the_model_it_was_started_for(self):
        import subprocess
        import sys

        out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); sys.argv = ['w']; import worker",
                              str(RUNTIME)], capture_output=True, text=True)
        self.assertIn("--model", out.stderr)  # started without its model: one sentence, nothing loaded


TF = "kakapo.transformers"


def torch_repo(rid, model_type, tag, files=("config.json", "model.safetensors"), langs=("en",), downloads=100, **kw):
    """A model with PyTorch weights as Hugging Face's API describes it."""
    return {"id": rid, "sha": SHA, "downloads": downloads, "private": False, "gated": False, "library_name": "transformers",
            "pipeline_tag": tag, "tags": ["transformers", "safetensors", tag, "license:mit"], "config": {"model_type": model_type, **kw},
            "cardData": {"license": "mit", "language": list(langs)},
            "siblings": [{"rfilename": f, "size": 300_000_000 if f.endswith((".safetensors", ".bin", ".h5")) else 1000} for f in files]}


W2V = torch_repo("facebook/wav2vec2-base-960h", "wav2vec2", "automatic-speech-recognition",
                 files=("config.json", "model.safetensors", "pytorch_model.bin", "tf_model.h5", "vocab.json"))
MUSICGEN = torch_repo("facebook/musicgen-small", "musicgen", "text-to-audio")
MMS = torch_repo("facebook/mms-tts-fra", "vits", "text-to-speech", langs=("fr",), sampling_rate=16000)
QWEN_ASR = torch_repo("Qwen/Qwen3-ASR-0.6B-hf", "qwen3_asr", "automatic-speech-recognition",
                      files=("config.json", "model.safetensors", "processor_config.json", "chat_template.jinja", "tokenizer.json"))
GRANITE = torch_repo("ibm-granite/granite-4.0-1b-speech", "granite_speech", "automatic-speech-recognition")
TORCH_WHISPER = torch_repo("openai/whisper-small", "whisper", "automatic-speech-recognition", langs=("en", "fr"))


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class TransformersRuntime(unittest.TestCase):
    """Models with PyTorch weights, run by transformers' pipelines on CUDA, a Mac's GPU or the CPU."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)

    def facts(self, x, task, platform=MAC):
        return hub.inspect(x["id"], get=Hub(x), platform=platform, task=task, registry=self.bundled)

    def test_it_finds_listening_speech_and_music(self):
        rt = rg.BUNDLED / TF
        m = mf.load(rt)
        self.assertEqual(mf.folder_problems(m, rt), [])
        self.assertEqual(sorted(m.runtime.tasks()), ["listening", "music", "speech"])
        self.assertEqual([(v.name, v.backend, v.platforms, v.lock) for v in m.variants],
                         [("cuda", "cuda", ("linux-x86_64", "windows-x86_64"), "locks/cuda.txt"),
                          ("cpu", "cpu", ("darwin-arm64", "linux-x86_64", "windows-x86_64"), "locks/cpu.txt")])
        self.assertIn("*.bin", m.runtime.skip)
        self.assertIn("music", hub.findable(self.bundled))

    def test_a_ctc_model_is_written_for_both_builds_and_fetches_only_its_safetensors(self):
        f = self.facts(W2V, "listening")
        self.assertEqual((f["runtime_id"], f["family"], f["contract"], f["takes"]), (TF, "wav2vec2", "transcribe/1", {"lang": False, "words": True}))
        self.assertEqual(f["size_mb"], 300)  # the .bin and .h5 copies are not counted: they are never downloaded
        folder = hub.make(f, self.tmp / "plugins" / f["id"])
        m = mf.load(folder)
        self.assertEqual([(v.name, v.backend) for v in m.variants], [("cuda", "cuda"), ("cpu", "cpu")])
        self.assertIn("*.bin", m.variants[0].weights[0].skip)
        mac = rg.Registry(backend="mlx", installed=self.tmp / "plugins")
        p = mac.get(f["id"])
        self.assertEqual((p.variant.name, p.variant.lock, p.variant.platforms), ("cpu", "locks/cpu.txt", ("darwin-arm64", "linux-x86_64", "windows-x86_64")))  # a Mac: PyTorch on its GPU
        self.assertEqual(p.command("py")[1:], [str(rg.BUNDLED / TF / "worker.py"), "--model", p.folder])
        nvidia = rg.Registry(backend="cuda", platform="linux-x86_64", installed=self.tmp / "plugins").get(f["id"])
        self.assertEqual((nvidia.variant.name, nvidia.variant.lock), ("cuda", "locks/cuda.txt"))

    def on(self, platform, preview="1"):
        """The plugins a computer of this platform with an NVIDIA GPU is offered."""
        with mock.patch.dict(os.environ, {"KAKAPO_PREVIEW_BUILDS": preview}), mock.patch.object(config, "host_backends", return_value=("cuda", "cpu")):
            return rg.Registry(backend="cuda", platform=platform, installed=self.tmp / "plugins")

    def test_the_windows_build_is_offered_as_experimental_and_can_be_hidden(self):
        windows = "windows-x86_64"
        self.assertIsNone(self.on(windows, "0").get(TF).variant)
        for platform, marked in ((windows, True), ("linux-x86_64", False)):
            self.assertEqual(rg.experimental(self.on(platform, "").get(TF).variant, platform), marked, platform)
        self.assertEqual(self.on(windows).get(TF).variant.lock, "locks/cuda.txt")  # one lock for both systems
        self.assertEqual(self.on("linux-x86_64").get(TF).variant.lock, "locks/cuda.txt")
        self.assertFalse(hub.judge(MMS, hub.Runtime(self.on(windows, "0").get(TF)), platform=windows)["runs"])
        self.assertTrue(hub.judge(MMS, hub.Runtime(self.on(windows).get(TF)), platform=windows)["runs"])

    def test_a_program_a_bundled_model_runs_on_is_listed_though_its_runtime_is_a_preview(self):
        cpp, kokoro = "kakapo.audio-cpp", "hexgrad.kokoro-82m"
        for platform, preview, name in (("windows-x86_64", "0", "vulkan"), ("windows-x86_64", "", "vulkan"), ("windows-x86_64", "1", "vulkan"),
                                        ("linux-x86_64", "0", "cpu"), ("linux-x86_64", "", "cpu"), ("linux-x86_64", "1", "vulkan")):
            with self.subTest(platform=platform, preview=preview):
                reg = self.on(platform, preview)
                self.assertEqual(reg.get(cpp).variant is not None, preview != "0")  # what other models may run on
                program = next(p for p in reg.programs() if p.id == cpp)
                self.assertEqual(reg.get(kokoro).variant.name, name)
                self.assertEqual(program.variant.name, name if preview == "0" else "vulkan")  # one download serves both on Linux
                own = [w for w in reg.get(kokoro).variant.weights if w.owner == cpp]
                self.assertEqual([("windows" in f.url, "ubuntu" in f.url) for w in own for f in w.files],
                                 [(platform.startswith("windows"), platform.startswith("linux"))])  # this system's program only
                self.assertEqual([w.files for w in own], [w.files for w in program.variant.weights])  # what it downloaded, to remove

    def test_a_model_never_takes_another_systems_build(self):
        windows = "windows-x86_64"
        f = hub.inspect(MMS["id"], get=Hub(MMS), platform=windows, task="speech", registry=self.on(windows))
        hub.make(f, self.tmp / "plugins" / f["id"])
        locks = {(p, asked): getattr(self.on(p, asked).get(f["id"]).variant, "lock", None)
                 for p in (windows, "linux-x86_64") for asked in ("1", "0")}
        self.assertEqual(locks, {(windows, "1"): "locks/cuda.txt", (windows, "0"): None,
                                 ("linux-x86_64", "1"): "locks/cuda.txt", ("linux-x86_64", "0"): "locks/cuda.txt"})
        # one added while Windows' builds were not offered runs there once they are, on the lock that is Windows' too
        shutil.rmtree(self.tmp / "plugins")
        with mock.patch.dict(os.environ, {"KAKAPO_PREVIEW_BUILDS": "0"}):
            f = self.facts(MMS, "speech")
            hub.make(f, self.tmp / "plugins" / f["id"])
        self.assertIsNone(self.on(windows, "0").get(f["id"]).variant)
        added = self.on(windows, "").get(f["id"]).variant
        self.assertIn(windows, added.platforms)
        self.assertTrue(rg.experimental(added, windows) and not rg.experimental(added, "linux-x86_64"))  # as its runtime's build is

    def test_the_build_follows_the_hardware_and_not_only_the_system(self):
        want = {("linux-x86_64", True): ("cuda", "cuda", "vulkan", "vulkan"), ("linux-x86_64", False): ("cpu", "cpu", "vulkan", "cpu"),
                ("windows-x86_64", True): ("cuda", "cuda", "vulkan", "vulkan"),
                ("windows-x86_64", False): ("cpu", "cpu", "vulkan", "cpu")}
        gpu = ({"name": "GPU", "vram_gb": 24.0, "driver": "1"},)
        for (platform, has_gpu), names in want.items():
            with self.subTest(platform=platform, gpu=has_gpu), mock.patch.dict(os.environ, {"KAKAPO_PREVIEW_BUILDS": "1", "KAKAPO_BACKEND": ""}), \
                    mock.patch.object(config, "nvidia_gpus", return_value=gpu if has_gpu else ()), mock.patch.object(config, "apple_silicon", return_value=False), \
                    mock.patch.object(mf, "current_platform", return_value=platform):
                reg = rg.load(installed=False)
                self.assertEqual(tuple(reg.get(f"kakapo.{x}").variant.name for x in ("transformers", "faster-whisper", "transcribe-cpp", "audio-cpp")), names)

    def test_a_model_for_two_systems_runs_on_the_one_lock_where_its_runtime_is_offered(self):
        windows, linux, both = "windows-x86_64", "linux-x86_64", ["linux-x86_64", "windows-x86_64"]
        weights = [{"source": "huggingface", "repo": "someone/x", "size_mb": 10}]
        variant = {"name": "cuda", "backend": "cuda", "platforms": both, "memory_gb": 1, "weights": weights}
        model = base(model={"runtime": TF, "family": "vits"}, variant=[variant])
        adapted = base(plugin={**base()["plugin"], "id": "hf.someone-y"}, variant=[{**variant, "runtime": TF, "family": "vits"}])
        del adapted["model"]
        parsed = {x["plugin"]["id"]: mf.parse(x, trusted=False) for x in (model, adapted)}
        load = mf.load
        for name in parsed:
            (self.tmp / "plugins" / name).mkdir(parents=True)
        with mock.patch.object(rg.mf, "load", lambda path, *a, **k: parsed.get(Path(path).parent.name) or load(path, *a, **k)):
            for name in parsed:
                for here, preview, lock in ((windows, "1", "locks/cuda.txt"), (windows, "", "locks/cuda.txt"), (windows, "0", None),
                                            (linux, "1", "locks/cuda.txt"), (linux, "0", "locks/cuda.txt")):
                    with self.subTest(name, here=here, preview=preview):
                        p = self.on(here, preview).get(name)
                        self.assertEqual(getattr(p.variant, "lock", None), lock)
                        self.assertEqual([v.platforms for v in p.manifest.variants], [(linux,) if preview == "0" else (linux, windows)])

    def test_the_windows_lock_has_cuda_pytorch_by_its_hash(self):
        shared = (rg.BUNDLED / TF / "locks/cuda.txt").read_text(encoding="utf-8")
        self.assertRegex(lockfiles.here(shared, "linux-x86_64", "3.13"), r"(?m)^torch==")  # PyPI's, which is a CUDA build there
        lock = lockfiles.here(shared, "windows-x86_64", "3.13")
        self.assertRegex(lock, r"(?m)^torch @ https://download\.pytorch\.org/whl/cu\d+/torch-\S+-win_amd64\.whl \\\n +--hash=sha256:[0-9a-f]{64}$")
        self.assertNotRegex(lock, r"(?m)^(nvidia-|triton)|-r [/A-Z]")  # Linux's packages, or a path of whoever compiled it
        self.assertIsNotNone(su.lock_key(self.on("windows-x86_64").get(TF)))  # models can share its environment

    def test_a_repo_with_only_a_pytorch_bin_is_taken_and_downloads_that(self):
        # an older repo (MusicGen medium, wav2vec2 fine-tunes): only pytorch_model.bin, which PyTorch loads tensors-only
        old = torch_repo("facebook/musicgen-medium", "musicgen", "text-to-audio",
                         files=("config.json", "pytorch_model-00001-of-00002.bin", "pytorch_model-00002-of-00002.bin",
                                "pytorch_model.bin.index.json", "tf_model.h5", "optimizer.pt"))
        self.assertTrue(hub.judge(old, hub.Runtime(self.bundled.get(TF)), platform=MAC, task="music")["runs"])
        f = self.facts(old, "music")
        self.assertNotIn("*.bin", f["skip"])
        self.assertIn("*.h5", f["skip"])
        self.assertIn("*.pt", f["skip"])
        self.assertEqual(f["size_mb"], 600)  # its two .bin parts, not the .h5 copy
        m = mf.load(hub.make(f, self.tmp / "plugins" / f["id"]))
        self.assertNotIn("*.bin", m.variants[0].weights[0].skip)
        # a repo with both keeps to its .safetensors (W2V above): the .bin copy is never downloaded
        self.assertIn("*.bin", self.facts(W2V, "listening")["skip"])
        # weights of another kind only (.h5, ONNX) are still refused, in one sentence
        tf_only = torch_repo("someone/tf-only", "musicgen", "text-to-audio", files=("config.json", "tf_model.h5"))
        j = hub.judge(tf_only, hub.Runtime(self.bundled.get(TF)), platform=MAC, task="music")
        self.assertFalse(j["runs"])
        self.assertIn(".safetensors, pytorch_model*.bin", j["why"]["en"])

    def test_the_worker_loads_tensors_only(self):
        src = (rg.BUNDLED / TF / "worker.py").read_text()
        self.assertIn('os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"', src)
        self.assertIn('os.environ.pop("TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD", None)', src)

    def test_a_music_model_makes_music_without_singing(self):
        j = hub.judge(MUSICGEN, hub.Runtime(self.bundled.get(TF)), platform=MAC, task="music")
        self.assertTrue(j["runs"])
        self.assertTrue(any("without singing" in n["en"] for n in j["notes"]))
        f = self.facts(MUSICGEN, "music")
        self.assertEqual((f["family"], f["sample_rate"]), ("musicgen", 32000))
        op = mf.load(hub.make(f, self.tmp / "m")).op("music/1")
        self.assertEqual((op.controls, op.sample_rate), ({"lyrics": "none", "dur_s": "native"}, 32000))

    def test_a_speech_model_speaks_its_own_language_in_its_own_voice(self):
        f = self.facts(MMS, "speech")
        self.assertEqual((f["runtime_id"], f["family"], f["languages"], f["sample_rate"]), (TF, "vits", ["fr"], 16000))
        op = mf.load(hub.make(f, self.tmp / "s")).op("speak/1")
        self.assertEqual((op.voice.modes, op.voice.presets), (("preset",), ()))  # its one voice: never a chapter's narrator

    def test_a_family_its_pipeline_cannot_run_is_said_before_anything_is_downloaded(self):
        j = hub.judge(GRANITE, hub.Runtime(self.bundled.get(TF)), platform=MAC, task="listening")
        self.assertFalse(j["runs"])
        self.assertIn("does not run it yet", j["why"]["en"])

    def test_families_asked_with_their_own_prompt_transcribe(self):
        """Qwen3-ASR, Canary and Cohere's Transcribe 2.0: the worker asks them as their processor writes the prompt,
        told the language when it is given; Moonshine Streaming runs in the pipeline as Moonshine does."""
        rt = hub.Runtime(self.bundled.get(TF))
        canary = torch_repo("nvidia/canary-1b-v2", "canary", "automatic-speech-recognition",
                            files=("config.json", "model.safetensors", "canary-1b-v2.nemo", "processor_config.json", "chat_template.jinja"))
        for x in (QWEN_ASR, canary, torch_repo("CohereLabs/cohere-transcribe-2.0", "cohere_asr_v2", "automatic-speech-recognition"),
                  torch_repo("moonshine-ai/moonshine-streaming-tiny", "moonshine_streaming", "automatic-speech-recognition")):
            j = hub.judge(x, rt, platform=MAC, task="listening")
            self.assertTrue(j["runs"], (x["id"], j["why"]))
        f = self.facts(QWEN_ASR, "listening")
        self.assertEqual((f["family"], f["takes"]), ("qwen3_asr", {"lang": True, "words": False}))
        f = self.facts(canary, "listening")
        self.assertIn("*.nemo", f["skip"])  # NeMo's own copy of the weights is not downloaded
        self.assertEqual(f["size_mb"], 300)
        # Qwen's own layout of the same model_type (thinker.*, as Qwen publishes it and its fine-tunes keep it) is not transformers'
        own = torch_repo("someone/qwen3-asr-finetune", "qwen3_asr", "automatic-speech-recognition",
                         files=("config.json", "model.safetensors", "preprocessor_config.json", "tokenizer.json", "chat_template.jinja"))
        j = hub.judge(own, rt, platform=MAC, task="listening")
        self.assertFalse(j["runs"])
        self.assertIn("processor_config.json", j["why"]["en"])
        self.assertIn("processor_config.json", j["why"]["zh"])

    def test_the_worker_asks_the_families_the_script_lets_run(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("_tf_families", Path(__file__).resolve().parents[1] / "scripts" / "hub_families_transformers.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        w = self.worker("canary")
        self.assertEqual(set(w.PROMPTED), script.PROMPTED)
        rows = hub.Runtime(self.bundled.get(TF)).families("transcribe/1")
        for fam in script.PROMPTED:
            self.assertNotIn("unsupported", rows[fam])
            self.assertTrue(rows[fam]["lang"])

    def worker(self, family):
        import importlib.util

        tmp = self.tmp / f"w-{family}"
        tmp.mkdir()
        (tmp / "model.json").write_text(json.dumps({"family": family, "contract": "transcribe/1", "takes": {"lang": True, "words": False}}))
        rt = rg.BUNDLED / TF
        argv, sys.argv = sys.argv, ["worker.py", "--model", str(tmp)]
        sys.path.insert(0, str(rt))
        try:
            spec = importlib.util.spec_from_file_location(f"_tf_worker_{family}", rt / "worker.py")
            w = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(w)
        finally:
            sys.argv = argv
            sys.path.remove(str(rt))
        return w

    def test_a_prompted_family_is_asked_a_window_at_a_time(self):
        import types

        try:
            import numpy as np
            import soundfile as sf
        except ImportError:
            self.skipTest("needs numpy and soundfile")
        audio = self.tmp / "a.wav"
        sf.write(audio, np.zeros(16000 * 65, dtype="float32"), 16000)
        for family, lang, said in (("qwen3_asr", None, "hello"), ("cohere_asr_v2", "ja", "こんにちは"), ("canary", "de", "hallo")):
            w = self.worker(family)
            x = w.Transformers()
            x.pipe, x.where = None, "cpu"
            x.proc = types.SimpleNamespace(feature_extractor=types.SimpleNamespace(sampling_rate=16000))
            asked = []
            x.ask = lambda part, rate, key, lang, asked=asked, said=said: asked.append((len(part) / rate, key, lang)) or said
            r = x.run_item("transcribe/1", {"key": "a", "audio": str(audio), "lang": lang}, {}, lambda f, s: None)
            key = "source_language" if family == "canary" else "language"
            self.assertEqual(asked, [(30.0, key, lang), (30.0, key, lang), (5.0, key, lang)])
            self.assertEqual([(s["start"], s["end"]) for s in r["segments"]], [(0.0, 30.0), (30.0, 60.0), (60.0, 65.0)])
            self.assertEqual((r["lang"], r["flags"]), (lang, ["no_word_times"]))
            self.assertEqual(r["text"], ("" if family == "cohere_asr_v2" else " ").join([said] * 3))
            r = x.run_item("transcribe/1", {"key": "b", "audio": str(audio), "lang": lang, "times": False}, {}, lambda f, s: None)
            self.assertEqual((r["segments"], r["flags"]), ([], ["untimed"]))
        with self.assertRaises(w.WorkerError) as e:  # Canary does not hear which language is spoken: it is told
            x.run_item("transcribe/1", {"key": "c", "audio": str(audio), "lang": None}, {}, lambda f, s: None)
        self.assertEqual(e.exception.code, "invalid")

    def test_each_runtime_claims_the_weights_laid_out_for_it(self):
        rows = hub.search("whisper", task="listening", get=Hub(WHISPER, TORCH_WHISPER), platform=MAC, registry=self.bundled)
        by = {r["repo"]: (r["runs"], r["runtime"]) for r in rows}
        self.assertEqual(by[WHISPER["id"]], (True, "kakapo.mlx-audio"))  # MLX weights: the faster build on a Mac
        self.assertEqual(by[TORCH_WHISPER["id"]], (True, TF))  # the maker's own PyTorch weights run too
        self.assertTrue(hub.judge(TORCH_WHISPER, hub.Runtime(self.bundled.get(TF)), platform="linux-x86_64", task="listening")["runs"])
        self.assertFalse(hub.judge(WHISPER, hub.Runtime(self.bundled.get("kakapo.mlx-audio")), platform="linux-x86_64", task="listening")["runs"])

    def test_the_worker_makes_sentences_of_timed_words(self):
        import importlib.util

        tmp = self.tmp / "w"
        tmp.mkdir()
        (tmp / "model.json").write_text(json.dumps({"family": "wav2vec2", "contract": "transcribe/1", "takes": {}}))
        rt = rg.BUNDLED / TF
        argv, sys.argv = sys.argv, ["worker.py", "--model", str(tmp)]
        sys.path.insert(0, str(rt))
        try:
            spec = importlib.util.spec_from_file_location("_tf_worker", rt / "worker.py")
            w = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(w)
        finally:
            sys.argv = argv
            sys.path.remove(str(rt))
        words = [{"start": 0.0, "end": 0.3, "text": "Hello"}, {"start": 0.3, "end": 0.6, "text": "there."},
                 {"start": 1.0, "end": 1.4, "text": "Again"}]
        got = w.sentences(words)
        self.assertEqual([(x["start"], x["end"], x["text"], len(x["words"])) for x in got], [(0.0, 0.6, "Hello there.", 2), (1.0, 1.4, "Again", 1)])
        self.assertEqual(w.sentences([{"start": 0, "end": 1, "text": "你好"}, {"start": 1, "end": 2, "text": "世界。"}])[0]["text"], "你好世界。")


DF = "kakapo.diffusers"
PARTS = ("model_index.json", "transformer/config.json", "transformer/diffusion_pytorch_model.safetensors", "vae/config.json",
         "vae/diffusion_pytorch_model.safetensors", "text_encoder/model.safetensors", "scheduler/scheduler_config.json")


def pipeline_repo(rid, cls, library="diffusers", tag=None, files=PARTS, tagged=True, index=True, licence="mit", **kw):
    """A pipeline in diffusers' layout as Hugging Face's API describes it: its class in config.diffusers and a
    "diffusers:<class>" tag when the repo is diffusers' own; else only its model_index.json says it."""
    own = library == "diffusers"
    return {"id": rid, "sha": SHA, "downloads": kw.pop("downloads", 100), "private": False, "gated": kw.pop("gated", False),
            "library_name": library, **({"pipeline_tag": tag} if tag else {}),
            "tags": [library, "diffusers", "safetensors", f"license:{licence}"] + ([f"diffusers:{cls}"] if own and tagged else []),
            "config": {"diffusers": {"_class_name": cls}} if own and tagged else None, "cardData": {"license": licence},
            "index": {"_class_name": cls, "_diffusers_version": "0.43.0"} if index else None,
            "siblings": [{"rfilename": f, "size": 1_000_000_000 if f.endswith((".safetensors", ".ckpt")) else 1000} for f in files], **kw}


ACE = pipeline_repo("ACE-Music/acestep-v15-xl-turbo-diffusers", "AceStepPipeline", tag="text-to-audio")
LDM2 = pipeline_repo("cvssp/audioldm2", "AudioLDM2Pipeline", licence="cc-by-nc-sa-4.0")
OPEN = pipeline_repo("someone/stable-audio-open-1.0", "StableAudioPipeline", library="stable-audio-tools", tag="text-to-audio",
                     files=PARTS + ("model.safetensors", "model.ckpt", "model_config.json"))
GATED = dict(OPEN, id="stabilityai/stable-audio-open-1.0", gated="auto", index=None)
PICTURES = pipeline_repo("someone/sdxl", "StableDiffusionXLPipeline", tag="text-to-image")


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class DiffusersRuntime(unittest.TestCase):
    """Music and sound-effect pipelines in diffusers' layout, run in the transformers runtime's environment."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)
        self.rt = hub.Runtime(self.bundled.get(DF))

    def facts(self, x, task, platform=MAC):
        return hub.inspect(x["id"], get=Hub(x), platform=platform, task=task, registry=self.bundled)

    def test_it_finds_music_and_sound_effects_in_the_environment_of_transformers(self):
        rt = rg.BUNDLED / DF
        m = mf.load(rt)
        self.assertEqual(mf.folder_problems(m, rt), [])
        self.assertEqual([(x.task, x.contract) for x in m.runtime.search], [("music", "music/1"), ("sfx", "sfx/1")])
        self.assertIn("diffusers:AceStepPipeline", m.runtime.search[0].tags)
        self.assertEqual(m.runtime.config, ("_class_name",))
        self.assertEqual(hub.findable(self.bundled), ["cleaning", "convert", "designing", "editing", "listening", "music", "other", "sfx", "speech", "translate"])
        for v in ("cpu", "cuda"):  # the same packages as transformers': one environment serves both
            a = rg.Registry(backend="cuda" if v == "cuda" else "mlx", platform="linux-x86_64" if v == "cuda" else MAC, installed=False)
            self.assertEqual(su.lock_key(a.get(DF)), su.lock_key(a.get(TF)))
            self.assertIn("diffusers==", (rt / "locks" / f"{v}.txt").read_text(encoding="utf-8"))

    def test_a_search_also_asks_for_each_pipeline_that_names_no_task(self):
        h = Hub(ACE, LDM2, OPEN, PICTURES)
        rows = hub.search("", task="sfx", get=h, platform=MAC, registry=self.bundled)
        asked = [u for u in h.urls if "/api/models?" in u]
        self.assertEqual(len(asked), 1 + len(self.rt.rule("sfx").tags))  # the task's tag, then each pipeline's
        self.assertTrue(any("filter=diffusers%3AAudioLDM2Pipeline" in u for u in asked))
        by = {r["repo"]: r for r in rows}
        self.assertTrue(by[LDM2["id"]]["runs"])
        self.assertEqual(by[OPEN["id"]]["family"], "StableAudioPipeline")  # another library's repo: read from its model_index.json
        self.assertTrue(by[OPEN["id"]]["runs"])
        self.assertFalse(by[PICTURES["id"]]["runs"])  # a picture pipeline: no family of sound
        self.assertFalse(by[ACE["id"]]["runs"])  # ACE-Step makes music, not sound effects

    def test_ace_step_is_written_to_sing_its_lyrics(self):
        j = hub.judge(ACE, self.rt, platform=MAC, task="music")
        self.assertTrue(j["runs"])
        self.assertFalse(any("without singing" in n["en"] for n in j["notes"]))
        f = self.facts(ACE, "music")
        self.assertEqual((f["runtime_id"], f["family"], f["takes"], f["sample_rate"]), (DF, "AceStepPipeline", {"lyrics": True}, 48000))
        m = mf.load(hub.make(f, self.tmp / "ace"))
        op = m.op("music/1")
        self.assertEqual((op.controls, op.sample_rate), ({"lyrics": "native", "dur_s": "native"}, 48000))
        self.assertIn("singing the lyrics", m.about.en)

    def test_a_sound_effect_model_of_another_library_fetches_only_diffusers_parts(self):
        f = self.facts(OPEN, "sfx")
        self.assertEqual((f["family"], f["contract"], f["sample_rate"], f["takes"]), ("StableAudioPipeline", "sfx/1", 44100, {}))
        self.assertEqual(f["size_mb"], 3000)  # its parts; the one-file copy (model.safetensors, model.ckpt) is never fetched
        folder = hub.make(f, self.tmp / "plugins" / f["id"])
        m = mf.load(folder)
        self.assertEqual(m.op("sfx/1").sample_rate, 44100)
        self.assertIn("model.safetensors", m.variants[0].weights[0].skip)
        self.assertEqual(json.loads((folder / "model.json").read_text())["family"], "StableAudioPipeline")
        p = rg.Registry(backend="mlx", installed=self.tmp / "plugins").get(f["id"])
        self.assertEqual(p.command("py")[1:], [str(rg.BUNDLED / DF / "worker.py"), "--model", p.folder])
        self.assertEqual(p.variant.lock, "locks/cpu.txt")

    def test_a_gated_pipeline_whose_index_cannot_be_read_says_so(self):
        with self.assertRaises(hub.HubError) as e:
            self.facts(GATED, "sfx")
        self.assertIn("accepted its terms", str(e.exception))
        row = next(r for r in hub.search("", task="sfx", get=Hub(GATED), platform=MAC, registry=self.bundled) if r["repo"] == GATED["id"])
        self.assertEqual((row["runs"], row["family"]), (False, None))
        self.assertIn("agreed to its terms", row["why"]["en"])  # not "no family": which one it is is not shown

    def test_a_repository_of_another_library_typed_by_name_is_read_by_its_model_index(self):
        """Stable Audio Open is stable-audio-tools' on Hugging Face, with diffusers' layout beside: typed by its name
        it is read as a search's listing is, and a gated one's model_index.json with this computer's sign-in."""
        row = hub.search(OPEN["id"], task="music", get=Hub(OPEN), platform=MAC, registry=self.bundled)
        self.assertEqual([(r["repo"], r["family"], r["runs"]) for r in row], [(OPEN["id"], "StableAudioPipeline", True)])
        asked = []

        def signed(repo, name, revision):
            asked.append((repo, name, revision))
            return {"_class_name": "StableAudioPipeline"} if name == hub.INDEX else None

        row = hub.search(GATED["id"], task="sfx", get=Hub(GATED), platform=MAC, registry=self.bundled, signed=signed)
        self.assertEqual([(r["family"], r["runs"]) for r in row], [("StableAudioPipeline", True)])
        f = hub.inspect(GATED["id"], get=Hub(GATED), platform=MAC, task="sfx", registry=self.bundled, signed=signed)
        self.assertEqual((f["family"], f["gated"]), ("StableAudioPipeline", True))
        self.assertIn((GATED["id"], hub.INDEX, SHA), asked)
        self.assertIn("gated = true", (hub.make(f, self.tmp / "open") / "plugin.toml").read_text())
        with self.assertRaises(hub.HubError):  # not signed in, or the terms not agreed to: as before
            hub.inspect(GATED["id"], get=Hub(GATED), platform=MAC, task="sfx", registry=self.bundled, signed=lambda *a: None)

    def test_comfyui_single_file_ace_step_stays_refused(self):
        """ComfyUI's one-file ACE-Step: diffusers 0.43 has no single-file loader for it (no model_index.json either)."""
        comfy = {"id": "Comfy-Org/ACE-Step-1.5", "sha": SHA, "library_name": "diffusion-single-file", "gated": False,
                 "tags": ["diffusion-single-file", "comfyui", "text-to-audio", "license:apache-2.0"], "config": {},
                 "siblings": [{"rfilename": f, "size": 1} for f in ("checkpoints/ace_step_1.5_turbo_aio.safetensors",
                                                                    "split_files/diffusion_models/acestep_v1.5_turbo.safetensors",
                                                                    "split_files/vae/ace_1.5_vae.safetensors")]}
        row = hub.search(comfy["id"], task="music", get=Hub(comfy), platform=MAC, registry=self.bundled)
        self.assertEqual([r["runs"] for r in row], [False])
        with self.assertRaises(hub.HubError):
            hub.inspect(comfy["id"], get=Hub(comfy), platform=MAC, task="music", registry=self.bundled)


class TransformersWorker(unittest.TestCase):
    def test_an_english_only_whisper_is_not_told_the_language(self):
        import importlib.util
        from types import SimpleNamespace

        folder, tmp = rg.BUNDLED / "kakapo.transformers", Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "model.json").write_text(json.dumps({"family": "whisper", "contract": "transcribe/1", "takes": {"lang": True, "words": True}}))
        with mock.patch.object(sys, "argv", ["worker.py", "--model", str(tmp)]), mock.patch.object(sys, "path", [str(folder), *sys.path]):
            spec = importlib.util.spec_from_file_location("_transformers_worker", folder / "worker.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        (tmp / "a.wav").write_bytes(b"")
        for multilingual, lang, told in ((False, "en", None), (True, "en", "en"), (False, "zh", "zh"), (None, "en", "en")):
            with self.subTest(multilingual=multilingual, lang=lang), mock.patch.object(module, "read_mono", return_value=([0.0] * 16000, 16000)):
                x = next(v for v in vars(module).values() if isinstance(v, type) and v.__module__ == module.__name__ and hasattr(v, "transcribe"))()
                config = SimpleNamespace(**({} if multilingual is None else {"is_multilingual": multilingual}))
                x.pipe = mock.Mock(return_value={"text": "hello", "chunks": []}, feature_extractor=SimpleNamespace(sampling_rate=16000),
                                   model=SimpleNamespace(generation_config=config))
                x.transcribe({"audio": str(tmp / "a.wav"), "lang": lang}, lambda *a, **k: None)
                self.assertEqual(x.pipe.call_args.kwargs.get("generate_kwargs", {}).get("language"), told)


class DiffusersWorker(unittest.TestCase):
    """The diffusers worker's arguments for each family, with a pipeline that only records them."""

    def load(self, family, contract, rate=48000):
        import importlib.util
        import types

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "model.json").write_text(json.dumps({"family": family, "contract": contract, "takes": {}, "sample_rate": rate}))
        rt = rg.BUNDLED / DF
        argv, sys.argv = sys.argv, ["worker.py", "--model", str(tmp)]
        sys.path.insert(0, str(rt))
        try:
            spec = importlib.util.spec_from_file_location("_df_worker", rt / "worker.py")
            w = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(w)
        finally:
            sys.argv = argv
            sys.path.remove(str(rt))
        calls = []

        class Pipe:
            sample_rate = rate

            def __call__(self, prompt, lyrics="", audio_duration=60.0, vocal_language="en", generator=None,
                         num_inference_steps=8, callback_on_step_end=None):
                calls.append(dict(prompt=prompt, lyrics=lyrics, audio_duration=audio_duration, vocal_language=vocal_language))
                for i in range(num_inference_steps):
                    callback_on_step_end(self, i, 0, {})
                import numpy as np

                return types.SimpleNamespace(audios=np.zeros((1, 2, int(audio_duration * rate)), dtype="float32"))

        x = w.Diffusers()
        x.pipe, x.where, x.rate = Pipe(), "cpu", rate
        return w, x, calls, tmp

    def test_ace_step_sings_the_lyrics_in_the_language_of_their_script(self):
        w, x, calls, tmp = self.load("AceStepPipeline", "music/1")
        seen = []
        r = x.run_item("music/1", {"key": "a", "prompt": "a calm song", "lyrics": "月亮代表我的心", "dur_s": 12.0, "out": str(tmp / "a.wav")},
                       {}, lambda f, s: seen.append(f))
        self.assertEqual(calls[-1], {"prompt": "a calm song", "lyrics": "月亮代表我的心", "audio_duration": 12.0, "vocal_language": "zh"})
        self.assertEqual(r["lowering"]["applied"], ["prompt", "lyrics", "dur_s"])
        self.assertEqual((r["audio"]["dur"], r["audio"]["channels"], r["flags"]), (12.0, 2, []))
        self.assertAlmostEqual(seen[-1], 0.95)
        r = x.run_item("music/1", {"key": "b", "prompt": "a calm tune", "dur_s": 4.0, "out": str(tmp / "b.wav")}, {}, lambda f, s: None)
        self.assertEqual(calls[-1]["lyrics"], "[Instrumental]")
        self.assertEqual((calls[-1]["audio_duration"], r["lowering"]["approximated"], r["audio"]["dur"]), (10.0, {"dur_s": 10.0}, 10.0))  # its shortest
        r = x.run_item("music/1", {"key": "c", "prompt": "a calm tune", "dur_s": 900.0, "out": str(tmp / "c.wav")}, {}, lambda f, s: None)
        self.assertEqual((calls[-1]["audio_duration"], r["flags"]), (600.0, ["shortened"]))
        self.assertEqual([w.written_in(t) for t in ("hello", "さくら", "사랑", "你好")], ["en", "ja", "ko", "zh"])

    def test_a_description_is_needed(self):
        w, x, calls, tmp = self.load("AceStepPipeline", "music/1")
        with self.assertRaises(w.WorkerError):
            x.run_item("music/1", {"key": "a", "prompt": " ", "out": str(tmp / "a.wav")}, {}, lambda f, s: None)


class Converting(unittest.TestCase):
    """The runtime's convert.py around a converter: what it writes replaces the folder's files only once it is all
    there, the files it read then go, and what stops it is one line with the folder as it was. (The converters
    themselves need PyTorch, ONNX and mlx-audio, which the studio's own Python does not have.)"""

    def setUp(self):
        import importlib.util

        saved = {k: os.environ.get(k) for k in ("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "HF_HUB_OFFLINE")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        spec = importlib.util.spec_from_file_location("_mlx_audio_convert", RUNTIME / "convert.py")
        self.c = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.c)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "voices").mkdir()
        for f in ("config.json", "model.pth", "voices/a.pt"):
            (self.tmp / f).write_text(f)

    def run_main(self, *argv):
        import io
        from contextlib import redirect_stdout

        out = io.StringIO()
        with redirect_stdout(out):
            code = self.c.main(list(argv))
        return code, out.getvalue().strip().splitlines()[-1]

    def test_it_reads_tensors_only_and_fetches_nothing(self):
        self.assertEqual((os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"], os.environ["HF_HUB_OFFLINE"]), ("1", "1"))
        self.assertEqual(sorted(self.c.CONVERTERS), ["chatterbox-torch", "kitten-onnx", "kokoro-torch", "voxcpm2-torch"])

    def test_what_it_writes_replaces_what_it_read(self):
        def fake(folder, out):
            (out / "voices").mkdir()
            (out / "model.safetensors").write_text("new")
            (out / "voices" / "a.safetensors").write_text("new")
            (out / "config.json").write_text("new")
            return [folder / "model.pth", folder / "voices/a.pt", folder / "config.json"]

        self.c.CONVERTERS["fake"] = fake
        self.assertEqual(self.run_main("fake", str(self.tmp)), (0, "converted: 3 files written"))
        got = sorted(str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*") if p.is_file())
        self.assertEqual(got, ["config.json", "model.safetensors", "voices/a.safetensors"])  # config.json written over, not removed
        self.assertEqual((self.tmp / "config.json").read_text(), "new")

    def test_what_stops_it_is_one_line_and_the_folder_is_as_it_was(self):
        def broken(folder, out):
            (out / "model.safetensors").write_text("half")
            raise KeyError("kmodel.bert.embeddings.position_embeddings.weight")

        def refused(folder, out):
            raise self.c.Refused("Kokoro's weights should be one .pth file, and the folder has 2.")

        def lacking(folder, out):
            raise ModuleNotFoundError("No module named 'torch'", name="torch")

        before = sorted(p.name for p in self.tmp.rglob("*"))
        for fn, said in ((broken, "mlx-audio's converter stopped: KeyError 'kmodel.bert.embeddings.position_embeddings.weight'."),
                         (refused, "Kokoro's weights should be one .pth file, and the folder has 2."),
                         (lacking, "Converting needs torch, which this model's environment does not have.")):
            self.c.CONVERTERS["x"] = fn
            self.assertEqual(self.run_main("x", str(self.tmp)), (1, said))
            self.assertEqual(sorted(p.name for p in self.tmp.rglob("*")), before)
        self.assertEqual(self.run_main("made-up", str(self.tmp)), (1, "mlx-audio's runtime has no converter named 'made-up'."))


class Worker(unittest.TestCase):
    """The runtime's worker made into the contract's answer what each family gives, without loading a model."""

    @classmethod
    def setUpClass(cls):
        import importlib.util

        tmp = Path(tempfile.mkdtemp())
        (tmp / "model.json").write_text(json.dumps({"family": "whisper", "contract": "transcribe/1", "takes": {}}))
        argv, sys.argv = sys.argv, ["worker.py", "--model", str(tmp)]
        sys.path.insert(0, str(RUNTIME))
        try:
            spec = importlib.util.spec_from_file_location("_mlx_audio_worker", RUNTIME / "worker.py")
            cls.w = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.w)
        finally:
            sys.argv = argv
            sys.path.remove(str(RUNTIME))
            shutil.rmtree(tmp, True)

    def test_segments_with_their_words(self):  # Whisper's
        got = {"text": " Hello there.", "segments": [{"start": 0.0, "end": 1.204, "text": " Hello there.",
                                                     "words": [{"word": " Hello", "start": 0.0, "end": 0.5, "probability": 0.9},
                                                               {"word": " there.", "start": 0.5, "end": 1.2}]}]}
        self.assertEqual(self.w.pieces(got), [{"start": 0.0, "end": 1.204, "text": "Hello there.",
                                               "words": [{"start": 0.0, "end": 0.5, "text": "Hello"}, {"start": 0.5, "end": 1.2, "text": "there."}]}])

    def test_sentences_whose_tokens_are_made_words(self):  # Parakeet's
        from types import SimpleNamespace as N

        toks = [N(text=" Hel", start=0.1, end=0.2), N(text="lo", start=0.2, end=0.4), N(text=" world", start=0.5, end=0.9)]
        got = N(text="Hello world", sentences=[N(text="Hello world", start=0.1, end=0.9, tokens=toks)])
        self.assertEqual(self.w.pieces(got)[0]["words"], [{"start": 0.1, "end": 0.4, "text": "Hello"}, {"start": 0.5, "end": 0.9, "text": "world"}])

    def test_no_times_is_no_pieces(self):
        from types import SimpleNamespace as N

        self.assertEqual(self.w.pieces(N(text="words only", segments=None)), [])
        self.assertEqual(self.w.pieces({"text": "x", "segments": [{"text": "no times"}]}), [])


if __name__ == "__main__":
    unittest.main()


AC = "kakapo.audio-cpp"
GGUF = {"id": "audio-cpp/audio.cpp-gguf", "sha": SHA, "gated": False, "tags": ["license:other"],
        "siblings": [{"rfilename": "Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf", "size": 190_000_000},
                     {"rfilename": "ACE-Step1.5-GGUF/turbo/ace-step-1.5-turbo-bf16.gguf", "size": 10_090_000_000},
                     {"rfilename": "Parakeet-TDT-0.6B-v3-GGUF/parakeet-tdt-0.6b-v3-q8_0.gguf", "size": 900_000_000},
                     {"rfilename": "Other-GGUF/other.gguf", "size": 5}]}


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class AudioCppRuntime(unittest.TestCase):
    """audio.cpp lists its models itself: each family of its families file is one model, in a folder of a repository
    on Hugging Face; the program is the runtime's own download, kept once for all its models."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)
        self.rt = hub.Runtime(self.bundled.get(AC))

    def test_it_lists_speech_transcription_music_and_sound_effects(self):
        m = mf.load(rg.BUNDLED / AC)
        self.assertEqual(mf.folder_problems(m, rg.BUNDLED / AC), [])
        self.assertEqual([(x.task, x.contract, x.listed) for x in m.runtime.search],
                         [("speech", "speak/1", True), ("listening", "transcribe/1", True), ("music", "music/1", True), ("sfx", "sfx/1", True),
                          ("convert", "convert_voice/1", True)])
        w = m.variants[0].weights[0]
        self.assertEqual((w.name, w.source, w.files[0].unpack, w.files[0].path), ("program", "url", "tar.gz", "audio.cpp"))
        self.assertEqual([(v.name, v.backend, v.platforms, v.lock, v.preview) for v in m.variants],
                         [("metal", "cpu", (MAC,), "locks/all.txt", False),
                          ("vulkan", "cuda", ("linux-x86_64", "windows-x86_64"), "locks/all.txt", True), ("cpu", "cpu", ("linux-x86_64", "windows-x86_64"), "locks/all.txt", True)])
        self.assertTrue(all(f"/v{m.version}/" in v.weights[0].files[0].url for v in m.variants))  # one version everywhere
        for kind in ("speak", "transcribe", "music", "sfx"):
            fams = self.rt.families(f"{kind}/1")
            self.assertTrue(fams)
            for k, v in fams.items():  # each names the files that make it and what the program is given
                self.assertTrue(v["files"] and v["ref"].startswith(v["repo"]) and v["task"], k)
        self.assertEqual(len({v["ref"] for v in self.rt.families("speak/1").values()}), len(self.rt.families("speak/1")))

    def test_a_search_asks_hugging_face_nothing_for_its_models(self):
        h = Hub(listing=[])
        rows = [r for r in hub.search("kokoro", task="speech", get=h, platform=MAC, registry=self.bundled) if r["runtime"] == AC]
        self.assertEqual([(r["repo"], r["family"], r["runs"]) for r in rows], [("audio-cpp/audio.cpp-gguf/Kokoro-82M-GGUF", "kokoro_tts", True)])
        self.assertFalse(any(AC in u for u in h.urls))
        self.assertEqual(rows[0]["url"], f"{hub.HF}/audio-cpp/audio.cpp-gguf/tree/main/Kokoro-82M-GGUF")
        page = hub.search(rows[0]["url"], task="speech", get=Hub(), platform=MAC, registry=self.bundled)  # its page's address finds it
        self.assertEqual([r["family"] for r in page], ["kokoro_tts"])
        self.assertEqual(hub.model_id(rows[0]["url"], task="speech", registry=self.bundled), rows[0]["plugin"])
        self.assertEqual(hub.model_id("someone/x", task="speech", registry=self.bundled), "hf.someone-x")
        music = hub.search("", task="music", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        self.assertIn("ace_step", [r["family"] for r in music if r["runtime"] == AC])
        linux = hub.search("kokoro", task="speech", get=Hub(listing=[]), platform="linux-x86_64", registry=self.bundled)
        self.assertTrue(next(r for r in linux if r["runtime"] == AC)["runs"])  # on its experimental build

    def test_a_model_is_its_files_in_the_repository_and_the_program_comes_from_the_runtime(self):
        f = hub.inspect("audio-cpp/audio.cpp-gguf/Kokoro-82M-GGUF", get=Hub(GGUF), platform=MAC, task="speech", registry=self.bundled)
        self.assertEqual((f["repo"], f["revision"], f["only"], f["size_mb"]), (GGUF["id"], SHA, ["Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf"], 190))
        self.assertEqual((f["licence"], f["licence_answers"]["commercial_use"]), ("Apache-2.0", "yes"))
        self.assertEqual([p["lang"] for p in f["presets"]], ["en"] * 28 + ["zh"] * 8)  # af_*, bf_*: English; z*: Chinese
        m = mf.load(hub.make(f, self.tmp / "kokoro"))
        self.assertEqual(m.variants[0].weights[0].only, ("Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf",))
        self.assertEqual(json.loads((self.tmp / "kokoro" / "model.json").read_text())["path"], "Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf")
        ws = self.tmp / "ws"
        shutil.copytree(self.tmp / "kokoro", self.tmp / "plugins" / f["id"])
        p = rg.Registry(backend="mlx", platform=MAC, installed=self.tmp / "plugins").get(f["id"])
        self.assertEqual([w.name for w in p.variant.weights], ["main", "program"])
        paths = su.weights_paths(p, ws)
        self.assertTrue(paths["program"].endswith(f"plugins/{AC}/program"))  # one copy, whichever model of it is set up
        self.assertTrue(paths["main"].endswith(f"plugins/{f['id']}/main"))
        for x in paths.values():
            Path(x).mkdir(parents=True)
        su.remove(p, ws)
        self.assertEqual((Path(paths["main"]).exists(), Path(paths["program"]).exists()), (False, True))  # its other models use it

    def test_a_file_the_repository_no_longer_has_is_said(self):
        gone = {**GGUF, "siblings": GGUF["siblings"][1:]}
        with self.assertRaises(hub.HubError) as e:
            hub.inspect("audio-cpp/audio.cpp-gguf/Kokoro-82M-GGUF", get=Hub(gone), platform=MAC, task="speech", registry=self.bundled)
        self.assertIn("no longer has", str(e.exception))

    def test_music_that_sings_and_transcription(self):
        f = hub.inspect("audio-cpp/audio.cpp-gguf/ACE-Step1.5-GGUF", get=Hub(GGUF), platform=MAC, task="music", registry=self.bundled)
        op = mf.load(hub.make(f, self.tmp / "ace")).op("music/1")
        self.assertEqual((op.controls["lyrics"], op.sample_rate), ("native", 48000))
        f = hub.inspect("audio-cpp/audio.cpp-gguf/Parakeet-TDT-0.6B-v3-GGUF", get=Hub(GGUF), platform=MAC, task="listening", registry=self.bundled)
        self.assertEqual((f["family"], f["takes"]["words"]), ("parakeet_tdt", True))
        mf.load(hub.make(f, self.tmp / "parakeet"))

    def test_the_families_file_is_what_the_script_writes(self):
        sys.path.insert(0, str(rg.BUNDLED.parents[2] / "scripts"))
        self.addCleanup(sys.path.remove, str(rg.BUNDLED.parents[2] / "scripts"))
        import hub_families_audiocpp as gen

        spec = {"family": "x_tts", "display_name": "X", "tasks": ["tts"], "languages": ["en-us", "zh"], "status": "supported",
                "capabilities": {}, "options": {"request": [{"name": "voice_id", "default": "af_a", "values": ["af_a", "zm_b"]}, {"name": "language"}]},
                "packages": [{"id": "x_q8", "default": True, "files": ["X-GGUF/x.gguf"]}],
                "package_defaults": {"download": {"kind": "huggingface_snapshot", "repo": "o/r"}}}
        row = gen.rows(spec, {"x_tts": {"licence": "MIT", "commercial": "yes", "upstream": ""}})["speak"]
        self.assertEqual((row["path"], row["folder"], row["voices"], row["default_voice"], row["lang_codes"], row["clone"]),
                         ("X-GGUF/x.gguf", "X-GGUF", ["af_a", "zm_b"], "af_a", {"en": "en-us"}, False))
        self.assertEqual(row["voice_langs"]["z"], "zh")
        video = {**spec, "tasks": ["sfx"], "options": {"request": [{"name": "duration_sec"}, {"name": "num_frames"}]}}
        self.assertEqual(gen.rows(video, {}), {})  # one that makes pictures is not the studio's
        several = {**spec, "packages": [{"id": "x_q8", "default": True, "files": ["X-GGUF/x-q8.gguf", "X-GGUF/codec.gguf", "X-GGUF/cfg.json"]},
                                        {"id": "x_f16", "files": ["X-GGUF/x-f16.gguf", "X-GGUF/codec.gguf", "X-GGUF/cfg.json"]},
                                        {"id": "x_st", "format": "safetensors", "files": ["model.safetensors"]},
                                        {"id": "x_theirs", "files": ["x.gguf"], "download": {"kind": "huggingface_snapshot", "repo": "a/b"}}]}
        row = gen.rows(several, {})["speak"]
        self.assertEqual(row["path"], "X-GGUF/x-q8.gguf")  # its first GGUF, as audio.cpp gives an installed package to its server
        self.assertEqual([(p["package"], p["path"], p["own_licence"]) for p in row["packages"]],
                         [("x_f16", "X-GGUF/x-f16.gguf", False), ("x_theirs", "x.gguf", True)])  # GGUFs only; another repository's says its own licence

    def test_a_family_of_parts_is_its_folder_and_a_session_option_for_each(self):
        sys.path.insert(0, str(rg.BUNDLED.parents[2] / "scripts"))
        self.addCleanup(sys.path.remove, str(rg.BUNDLED.parents[2] / "scripts"))
        import hub_families_audiocpp as gen

        side = ["sidecars/yue2-model-config.json"]
        spec = {"family": "yue2", "display_name": "YuE2", "tasks": ["music"], "languages": ["en"], "status": "supported",
                "capabilities": {"music": ["lyrics", "style_control"]},
                "options": {"request": [{"name": "style", "required": True}, {"name": "lyrics"}, {"name": "seed"}],
                            "session": [{"name": "model_gguf", "default": "yue2-3b-q8_0.gguf"}, {"name": "vae_gguf", "default": "yue2-vae-f16.gguf"}]},
                "packages": [{"id": "main_q8", "default": True, "files": [*side, "yue2-3b-q8_0.gguf"]},
                             {"id": "main_bf16", "files": [*side, "yue2-3b-bf16.gguf"]},
                             {"id": "vae_f16", "files": [*side, "yue2-vae-f16.gguf"]}],
                "package_defaults": {"download": {"kind": "huggingface_snapshot", "repo": "audio-cpp/Yue2-3B-GGUF"}}}
        row = gen.rows(spec, {})["music"]
        self.assertEqual((row["path"], row["prompt_as"], row["length"], row["options"]), ("", "style", "emulated", ["lyrics", "seed", "style"]))
        self.assertEqual(row["session"], {"yue2.model_gguf": "yue2-3b-q8_0.gguf", "yue2.vae_gguf": "yue2-vae-f16.gguf"})
        self.assertEqual(row["files"], [*side, "yue2-3b-q8_0.gguf", "yue2-vae-f16.gguf"])  # its VAE, a package of its own, comes with it
        ours = [(p["package"], p["session"]["yue2.model_gguf"]) for p in row["packages"] if p["repo"] == "audio-cpp/Yue2-3B-GGUF"]
        self.assertEqual(ours, [("main_bf16", "yue2-3b-bf16.gguf")])  # the VAE alone is no model
        theirs = [p for p in row["packages"] if p["repo"] == "ngquocvinh/YuE2-3B-GGUF"]  # a build the specs do not list (gen.EXTRA)
        self.assertTrue(theirs and all(p["own_licence"] and "yue2-vae-f16.gguf" in p["files"] for p in theirs))

    def test_every_package_its_specs_list_is_a_model(self):
        """Other quantisations of a family and other repositories' builds made for audio.cpp: each is called by its own
        ref, found by words that name it, and one from another repository has that repository's licence."""
        search = hub.search("ace step xl turbo", task="music", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        refs = [r["repo"] for r in search if r["runtime"] == AC]
        self.assertIn("CaptainArni/audio.cpp-gguf/ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf", refs)
        self.assertNotIn("audio-cpp/audio.cpp-gguf/ACE-Step1.5-GGUF", refs)  # the words name another package than the family's own
        plain = [r["repo"] for r in hub.search("ace step", task="music", get=Hub(listing=[]), platform=MAC, registry=self.bundled) if r["runtime"] == AC]
        self.assertEqual(plain, ["audio-cpp/audio.cpp-gguf/ACE-Step1.5-GGUF"])  # the family's own, as before
        by_repo = hub.search("CaptainArni/audio.cpp-gguf", task="music", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        self.assertEqual(len([r for r in by_repo if r["runtime"] == AC]), 4)
        ref = "CaptainArni/audio.cpp-gguf/ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf"
        theirs = {"id": "CaptainArni/audio.cpp-gguf", "sha": SHA, "gated": False, "tags": ["license:mit"], "cardData": {"license": "mit"},
                  "siblings": [{"rfilename": "ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf", "size": 15_277_379_424}]}
        f = hub.inspect(ref, get=Hub(theirs), platform=MAC, task="music", registry=self.bundled)
        self.assertEqual((f["family"], f["only"], f["path"], f["licence"], f["licence_from"]),
                         ("ace_step", ["ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf"], "ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf", "mit", "repo"))
        text = (hub.make(f, self.tmp / "xl") / "plugin.toml").read_text()
        self.assertIn("the repository's own licence tag", text)
        self.assertEqual(hub.model_id(f"{hub.HF}/CaptainArni/audio.cpp-gguf/blob/main/ACE-Step1.5-GGUF/xl-turbo/ace-step-1.5-xl-turbo-bf16.gguf",
                                      task="music", registry=self.bundled), f["id"])
        speech = [r["repo"] for r in hub.search("kitten", task="speech", get=Hub(listing=[]), platform=MAC, registry=self.bundled) if r["runtime"] == AC]
        self.assertNotIn("dignome/kitten_tts2/kitten-tts2-q4-multilingual.gguf", speech)
        self.assertIn("dignome/kitten_tts2/kitten-tts2-q4-multilingual.gguf",
                      [r["repo"] for r in hub.search("dignome", task="speech", get=Hub(listing=[]), platform=MAC, registry=self.bundled)])

    def test_yue2_sings_with_its_vae_and_takes_no_length(self):
        repo = {"id": "audio-cpp/Yue2-3B-GGUF", "sha": SHA, "gated": False, "tags": ["license:cc-by-nc-4.0"],
                "siblings": [{"rfilename": f, "size": 1000} for f in ("sidecars/yue2-model-config.json", "sidecars/yue2-generation-config.json",
                                                                      "sidecars/yue2-qwen.tiktoken", "sidecars/yue2-vae-config.json", "yue2-3b-q8_0.gguf",
                                                                      "yue2-3b-bf16.gguf", "yue2-vae-f16.gguf")]}
        f = hub.inspect("audio-cpp/Yue2-3B-GGUF/yue2-3b-bf16.gguf", get=Hub(repo), platform=MAC, task="music", registry=self.bundled)
        self.assertEqual((f["family"], f["path"], f["licence"], f["licence_answers"]["commercial_use"]), ("yue2", "", "CC-BY-NC-4.0", "no"))
        self.assertEqual(f["session"], {"yue2.model_gguf": "yue2-3b-bf16.gguf", "yue2.vae_gguf": "yue2-vae-f16.gguf"})
        self.assertIn("yue2-vae-f16.gguf", f["only"])
        self.assertNotIn("yue2-3b-q8_0.gguf", f["only"])
        folder = hub.make(f, self.tmp / "yue2")
        op = mf.load(folder).op("music/1")
        self.assertEqual((op.controls["lyrics"], op.controls["dur_s"]), ("native", "emulated"))
        self.assertEqual(json.loads((folder / "model.json").read_text())["session"], f["session"])

    def test_gguf_for_other_engines_is_not_audio_cpp(self):
        """Serveurperso's (qwentts.cpp, omnivoice.cpp) and ggml-org's (llama.cpp) GGUFs: not one of audio.cpp's."""
        for name in ("Serveurperso/Qwen3-TTS-GGUF", "ggml-org/Qwen3-ASR-1.7B-GGUF"):
            for task in ("speech", "listening"):
                rows = hub.search(name.split("/")[0], task=task, get=Hub(listing=[]), platform=MAC, registry=self.bundled)
                self.assertFalse([r for r in rows if r["runtime"] == AC], name)
            x = {"id": name, "sha": SHA, "library_name": "gguf", "tags": ["gguf"], "siblings": [{"rfilename": "model-Q8_0.gguf", "size": 1}]}
            with self.assertRaises(hub.HubError):
                hub.inspect(name, get=Hub(x), platform=MAC, task="speech", registry=self.bundled)


FAKE_SERVER = r'''
import base64, io, json, os, socketserver, struct, sys, time, wave
from http.server import BaseHTTPRequestHandler

args = sys.argv[1:]
sock = args[args.index("--host") + 1][len("unix:"):]
log = os.environ["FAKE_ACPP_LOG"]
with open(log, "a") as f:
    f.write(json.dumps({"argv": args}) + "\n")
if os.environ.get("FAKE_ACPP_MODE") == "die":
    print("error: the model could not be loaded", flush=True)
    sys.exit(3)


def wav(n, rate):
    b = io.BytesIO()
    w = wave.open(b, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
    w.writeframes(struct.pack("<%dh" % n, *([1000] * n)))
    w.close()
    return base64.b64encode(b.getvalue()).decode()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def address_string(self):
        return "unix"

    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send(200, {"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(log, "a") as f:
            f.write(json.dumps({"post": body}) + "\n")
        req = body["request"]
        if req.get("text") == "slow":
            time.sleep(30)
        if req.get("text") == "bad":
            return self.send(400, {"error": {"message": "unknown voice"}})
        if "audio" in req:
            words = [{"word": w, "start_sample": a, "end_sample": b, "confidence": 1} for w, a, b in
                     (("Hello", 0, 8000), ("there.", 8000, 16000), ("Good", 20000, 24000), ("day.", 24000, 30000))]
            return self.send(200, {"result": {"text": "Hello there. Good day.", "sample_rate": 16000, "words": words}})
        dur = float((req.get("options") or {}).get("duration_sec", 0.5))
        return self.send(200, {"result": {"audio": wav(int(22050 * dur), 22050), "sample_rate": 22050, "channels": 1}})


class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


S(sock, H).serve_forever()
'''


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class AudioCppWorker(unittest.TestCase):
    """The worker starts the program's server for its model and sends it each item; here a server that only records."""

    def load(self, family, contract, rate=24000, path="m.gguf", mode="", session=None):
        import importlib.util
        import os

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "model").mkdir()
        facts = {"family": family, "contract": contract, "takes": {}, "sample_rate": rate, "path": path, **({"session": session} if session else {})}
        (tmp / "model" / "model.json").write_text(json.dumps(facts))
        (tmp / "main").mkdir()
        if path:
            (tmp / "main" / path).write_bytes(b"GGUF")
        prog = tmp / "program" / "audio.cpp" / "audiocpp_server"
        prog.parent.mkdir(parents=True)
        prog.write_text(f"#!{sys.executable}\n" + FAKE_SERVER)
        prog.chmod(0o755)
        self.log = tmp / "server.jsonl"
        old = {k: os.environ.get(k) for k in ("FAKE_ACPP_LOG", "FAKE_ACPP_MODE")}
        os.environ.update(FAKE_ACPP_LOG=str(self.log), FAKE_ACPP_MODE=mode)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in old.items()])
        rt = rg.BUNDLED / AC
        argv, sys.argv = sys.argv, ["worker.py", "--model", str(tmp / "model")]
        sys.path.insert(0, str(rt))
        try:
            spec = importlib.util.spec_from_file_location("_ac_worker", rt / "worker.py")
            w = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(w)
        finally:
            sys.argv = argv
            sys.path.remove(str(rt))
        x = w.AudioCpp()
        weights = {"main": str(tmp / "main"), "program": str(tmp / "program")}
        x._weights = weights
        self.addCleanup(x.stop)
        return w, x, tmp, weights

    def posts(self):
        return [json.loads(line)["post"] for line in self.log.read_text().splitlines() if '"post"' in line]

    def test_kokoro_speaks_in_its_voices_at_the_manifest_rate(self):
        w, x, tmp, weights = self.load("kokoro_tts", "speak/1")
        x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        argv = json.loads(self.log.read_text().splitlines()[0])["argv"]
        self.assertEqual(argv[argv.index("--family") + 1], "kokoro_tts")
        self.assertEqual(argv[argv.index("--task") + 1], "tts")
        self.assertEqual(argv[argv.index("--model") + 1], str(tmp / "main" / "m.gguf"))
        r = x.run_item("speak/1", {"key": "a", "text": "你好", "lang": "zh", "voice": {"preset": "zf_xiaobei"}, "out": str(tmp / "a.wav")},
                       {}, lambda f=None, s=None: None)
        self.assertEqual(self.posts()[-1]["request"]["voice_id"], "zf_xiaobei")
        self.assertNotIn("language", self.posts()[-1]["request"])  # Kokoro's voice says its language
        self.assertEqual((r["audio"]["sample_rate"], r["lowering"]["native"]), (24000, {"voice": "zf_xiaobei"}))
        x.run_item("speak/1", {"key": "b", "text": "Hi", "lang": "en", "out": str(tmp / "b.wav")}, {}, lambda f=None, s=None: None)
        self.assertEqual(self.posts()[-1]["request"]["voice_id"], "af_heart")  # its default
        x.run_item("speak/1", {"key": "z", "text": "你好", "lang": "zh", "out": str(tmp / "z.wav")}, {}, lambda f=None, s=None: None)
        self.assertEqual(self.posts()[-1]["request"]["voice_id"], "zf_xiaobei")  # no voice named: its first Chinese one
        self.assertEqual(w.language("en"), "en-us")
        with self.assertRaises(w.WorkerError) as e:
            x.run_item("speak/1", {"key": "c", "text": "bad", "out": str(tmp / "c.wav")}, {}, lambda f=None, s=None: None)
        self.assertIn("unknown voice", str(e.exception))

    def test_the_build_says_what_the_program_runs_on(self):
        w, x, tmp, weights = self.load("kokoro_tts", "speak/1")
        with mock.patch.dict(os.environ, {"VS_AUDIOCPP_BACKEND": ""}):
            self.assertEqual([w.backend(v) for v in ("metal", "vulkan", "cpu")], ["metal", "vulkan", "cpu"])
            x.variant = "vulkan"
            self.assertEqual(x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)["device"], "vulkan")
        argv = json.loads(self.log.read_text().splitlines()[0])["argv"]
        self.assertEqual(argv[argv.index("--backend") + 1], "vulkan")

    def test_a_cancel_stops_the_server_and_the_next_item_starts_it_again(self):
        w, x, tmp, weights = self.load("kokoro_tts", "speak/1")
        x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        first = x.proc
        calls = []
        cancelled = sys.modules[w.WorkerError.__module__].Cancelled  # the shim's, which the worker imported

        def progress(f=None, s=None):
            calls.append(s)
            if len(calls) > 3:
                raise cancelled()

        with self.assertRaises(cancelled):
            x.run_item("speak/1", {"key": "a", "text": "slow", "out": str(tmp / "a.wav")}, {}, progress)
        self.assertIsNone(x.proc)
        self.assertIsNotNone(first.poll())
        r = x.run_item("speak/1", {"key": "b", "text": "Hi", "out": str(tmp / "b.wav")}, {}, lambda f=None, s=None: None)
        self.assertEqual(r["audio"]["sample_rate"], 24000)

    def test_the_program_is_told_where_espeak_is(self):
        """Kokoro's English and Piper phonemize with eSpeak-ng: the copy espeakng-loader carries in the environment."""
        import os
        import types
        from unittest import mock

        w, x, tmp, weights = self.load("kokoro_tts", "speak/1")
        (tmp / "libespeak-ng.dylib").write_bytes(b"")
        data = tmp / ("long-environment-name" * 8) / "espeak-ng-data"
        data.mkdir(parents=True)
        fake = types.SimpleNamespace(get_library_path=lambda: str(tmp / "libespeak-ng.dylib"), get_data_path=lambda: str(data))
        with mock.patch.dict(sys.modules, {"espeakng_loader": fake}), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUDIOCPP_ESPEAK_LIBRARY", None)
            os.environ.pop("AUDIOCPP_ESPEAK_DATA", None)
            self.assertEqual(w.espeak(tmp), {"AUDIOCPP_ESPEAK_LIBRARY": str(tmp / "libespeak-ng.dylib"), "AUDIOCPP_ESPEAK_DATA": str(tmp / "espeak-ng-data")})
            self.assertTrue((tmp / "espeak-ng-data").samefile(data))
            os.environ["AUDIOCPP_ESPEAK_LIBRARY"] = "/opt/mine.dylib"  # one set already stays
            os.environ["AUDIOCPP_ESPEAK_DATA"] = str(data)
            self.assertEqual(w.espeak(tmp), {})
        with mock.patch.dict(sys.modules, {"espeakng_loader": None}):
            self.assertEqual(w.espeak(tmp), {})
        self.assertIn("espeakng-loader==", (rg.BUNDLED / AC / "locks" / "all.txt").read_text())

    def test_a_server_that_stops_as_it_starts_says_why(self):
        w, x, tmp, weights = self.load("kokoro_tts", "speak/1", mode="die")
        with self.assertRaises(w.WorkerError) as e:
            x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        self.assertIn("the model could not be loaded", str(e.exception))

    def test_ace_step_sings_and_its_length_is_held_to_its_span(self):
        w, x, tmp, weights = self.load("ace_step", "music/1", rate=48000)
        x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        argv = json.loads(self.log.read_text().splitlines()[0])["argv"]
        self.assertEqual(argv[argv.index("--task") + 1], "gen")
        r = x.run_item("music/1", {"key": "a", "prompt": "a calm song", "lyrics": "月亮代表我的心", "dur_s": 1.0, "out": str(tmp / "a.wav")},
                       {}, lambda f=None, s=None: None)
        opts = self.posts()[-1]["request"]["options"]
        self.assertEqual((opts["lyrics"], opts["language"], opts["duration_sec"], opts["route"]), ("月亮代表我的心", "zh", 1.0, "text2music"))
        self.assertEqual((r["audio"]["sample_rate"], r["audio"]["dur"], r["flags"]), (48000, 1.0, []))
        r = x.run_item("music/1", {"key": "b", "prompt": "a long tune", "dur_s": 900.0, "out": str(tmp / "b.wav")}, {}, lambda f=None, s=None: None)
        self.assertEqual((self.posts()[-1]["request"]["options"]["duration_sec"], r["flags"]), (240.0, ["shortened"]))
        self.assertNotIn("lyrics", self.posts()[-1]["request"]["options"])

    def test_yue2_is_its_folder_with_its_parts_named_and_takes_the_description_as_its_style(self):
        parts = {"yue2.model_gguf": "yue2-3b-bf16.gguf", "yue2.vae_gguf": "yue2-vae-f16.gguf"}
        w, x, tmp, weights = self.load("yue2", "music/1", rate=44100, path="", session=parts)
        x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        argv = json.loads(self.log.read_text().splitlines()[0])["argv"]
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--task") + 1]), (str(tmp / "main"), "gen"))
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--session-option"],
                         ["yue2.model_gguf=yue2-3b-bf16.gguf", "yue2.vae_gguf=yue2-vae-f16.gguf"])
        r = x.run_item("music/1", {"key": "a", "prompt": "indie pop, warm vocal", "lyrics": "[Verse]\nHello", "dur_s": 1.0, "out": str(tmp / "a.wav")},
                       {}, lambda f=None, s=None: None)
        opts = self.posts()[-1]["request"]["options"]
        self.assertEqual((opts["style"], opts["lyrics"]), ("indie pop, warm vocal", "[Verse]\nHello"))
        self.assertNotIn("duration_sec", opts)  # it takes no length: what it makes is cut or padded
        self.assertEqual((r["audio"]["dur"], r["audio"]["sample_rate"]), (1.0, 44100))
        x.run_item("music/1", {"key": "b", "prompt": "lofi beat", "dur_s": 2.0, "out": str(tmp / "b.wav")}, {}, lambda f=None, s=None: None)
        self.assertEqual(self.posts()[-1]["request"]["options"]["lyrics"], "")  # none: an instrumental, not the description sung

    def test_transcription_times_each_word_from_its_samples(self):
        import numpy as np
        import soundfile as sf

        w, x, tmp, weights = self.load("parakeet_tdt", "transcribe/1", rate=16000)
        x.load(weights, "", str(tmp), {}, lambda f=None, s=None: None)
        sf.write(tmp / "in.wav", np.zeros((44100 * 2, 2), dtype="float32"), 44100)
        r = x.run_item("transcribe/1", {"key": "a", "audio": str(tmp / "in.wav")}, {}, lambda f=None, s=None: None)
        sent = self.posts()[-1]["request"]["audio"]
        self.assertFalse(Path(sent).exists())  # the 16 kHz copy it was sent, gone
        self.assertEqual([s["text"] for s in r["segments"]], ["Hello there.", "Good day."])
        self.assertEqual([(s["start"], s["end"]) for s in r["segments"]], [(0.0, 1.0), (1.25, 1.875)])
        self.assertEqual((r["text"], r["flags"]), ("Hello there. Good day.", []))
