"""Speech models from Hugging Face (kakapo/hub): the mlx-audio runtime, search, whether a repo runs here, the folder
of data written for it, and adding it over HTTP and from the command line. Hugging Face is a stand-in here: nothing is
asked of the network."""
import io
import json
import re
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest

from kakapo import hub
from kakapo.runtime import manifest as mf
from kakapo.runtime import plugins_cli
from kakapo.runtime import registry as rg
from kakapo.studio.page import read_page
from tests.studio_sources import frontend
from tests.test_plugin_setup import HAVE_TOML, SetupCase

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    FastAPI = None

ROOT = Path(__file__).resolve().parent.parent
PAGE = read_page()
MAC = "darwin-arm64"
SHA = "a71e4d38b236d968966a2002c4c895dbd12b1c3c"


def repo(rid, files=("config.json", "model.safetensors"), config=None, licence="apache-2.0", downloads=10, sizes=None, **kw):
    """A model as Hugging Face's API describes it."""
    sizes = sizes or {}
    return {"id": rid, "sha": SHA, "downloads": downloads, "private": False, "gated": False, "config": config or {},
            "tags": ["mlx", "text-to-speech", "en", f"license:{licence}"] if licence else ["mlx", "text-to-speech"],
            "cardData": {"license": licence, "language": ["en"]} if licence else {},
            "siblings": [{"rfilename": f, "size": sizes.get(f, 1000)} for f in files], **kw}


KOKORO = repo("mlx-community/Kokoro-82M-bf16", files=("config.json", "kokoro-v1_0.safetensors", "voices/af_heart.safetensors",
                                                       "voices/am_adam.safetensors", "README.md"),
              sizes={"kokoro-v1_0.safetensors": 327_000_000}, downloads=64079)
CLONER = repo("someone/voxcpm2-mlx", config={"model_type": "voxcpm2", "audio_vae_config": {"sample_rate": 16000, "out_sample_rate": 48000}},
              sizes={"model.safetensors": 4_960_000_000}, downloads=500)
PTH = repo("hexgrad/Kokoro-82M", files=("config.json", "kokoro-v1_0.pth"), downloads=13_000_000)
UNKNOWN = repo("someone/brand-new-tts", config={"model_type": "brand_new"}, downloads=5)
WHISPER = repo("mlx-community/whisper-large-v3-turbo", config={"model_type": "whisper", "sample_rate": 16000}, downloads=900,
               pipeline_tag="automatic-speech-recognition", cardData={"license": "mit", "language": ["en", "zh", "de", "yue"]},
               sizes={"model.safetensors": 1_610_000_000})
BUNDLED = rg.load(installed=False)  # the bundled runtime, mlx-audio, and nothing of a workspace
RT = next(r for r in hub.runtimes("speech", BUNDLED) if r.id == "kakapo.mlx-audio")
RUNTIME = ROOT / "src/kakapo/plugins/kakapo.mlx-audio"


class Hub:
    """The Hugging Face API as get(url) -> JSON: a search answers `listing`, a repo its own record, a config.json the
    repo's config."""

    def __init__(self, *repos, listing=None):
        self.repos = {r["id"]: r for r in repos}
        self.listing = list(repos) if listing is None else listing
        self.urls = []

    def __call__(self, url, timeout=30):
        self.urls.append(url)
        if url.startswith(f"{hub.HF}/api/models?"):
            return self.listing
        if url.startswith(f"{hub.HF}/api/models/"):
            rid = url[len(f"{hub.HF}/api/models/"):].split("?")[0].replace("%2F", "/")
            if rid not in self.repos:
                raise hub.HubError("Hugging Face has no such repository.")
            return self.repos[rid]
        if url.endswith("/config.json"):
            rid = url[len(hub.HF) + 1:].split("/resolve/")[0]
            return self.repos[rid]["config"]
        if url.endswith("/model_index.json"):  # a diffusers pipeline's; a gated repo's is not shown without signing in
            rid = url[len(hub.HF) + 1:].split("/resolve/")[0]
            if self.repos[rid].get("index") is None:
                raise hub.HubError("Hugging Face does not show that repository without signing in; it may be private or gated.")
            return self.repos[rid]["index"]
        raise AssertionError(url)


class Families(unittest.TestCase):
    def test_the_table_is_read_from_the_library_and_names_the_families(self):
        self.assertEqual(RT.id, "kakapo.mlx-audio")
        f = RT.table
        self.assertEqual(f["runtime"], "mlx-audio")
        self.assertEqual(RT.label, f"mlx-audio {f['version']}")
        lock = (RUNTIME / "locks/mlx.txt").read_text(encoding="utf-8")
        self.assertIn(f"mlx-audio=={f['version']}", lock)  # the table is of the version the environment installs
        self.assertEqual(RT.plugin.manifest.version, f["version"])
        fam = RT.families("speak/1")
        self.assertGreaterEqual(len(fam), 30)
        self.assertTrue(fam["voxcpm2"]["clone"] and fam["voxcpm2"]["instruct"])
        self.assertFalse(fam["kokoro"]["clone"])
        self.assertTrue(fam["kokoro"]["voice"] and fam["kokoro"]["tried"])
        self.assertIn("moss_tts_delay", fam["moss_tts"]["aliases"])  # a family that loads another's Model is that one
        ears = RT.families("transcribe/1")  # mlx-audio's transcription families, by the same reading
        self.assertGreaterEqual(len(ears), 25)
        self.assertTrue(ears["whisper"]["lang"] and ears["whisper"]["words"])
        self.assertIn("parakeet_tdt", ears["parakeet"]["aliases"])
        self.assertIn("llama", f["ambiguous"])  # mlx-audio's own: a generic name is not a family by a repo's name

    def test_a_family_is_found_by_its_config_and_never_by_a_generic_name(self):
        self.assertEqual(RT.family_of({"flow_lm": {}, "mimi": {}}, "x/anything"), "pocket_tts")  # a config that names none
        self.assertIsNone(RT.family_of({}, "someone/llama-3-8b"))
        self.assertEqual(RT.family_of({"model_type": "llama"}, "canopylabs/orpheus-3b"), "llama")  # its config says so
        self.assertEqual(RT.family_of({"model_type": "whisper"}, "x/y", "transcribe/1"), "whisper")
        self.assertEqual(RT.family_of(None, "mlx-community/parakeet-tdt-0.6b-v3", "transcribe/1"), "parakeet")
        self.assertIsNone(RT.family_of({"model_type": "whisper"}, "x/y"))  # not a speech model

    def test_a_family_is_found_as_the_library_finds_it(self):
        self.assertEqual(RT.family_of({"model_type": "voxcpm2"}, "x/anything"), "voxcpm2")
        self.assertEqual(RT.family_of({"model_type": "moss_tts_delay"}, "x/y"), "moss_tts")  # an alias
        self.assertEqual(RT.family_of({}, "mlx-community/Kokoro-82M-bf16"), "kokoro")  # from the name
        self.assertEqual(RT.family_of({}, "mlx-community/chatterbox-turbo-4bit"), "chatterbox_turbo")  # the longest name first
        self.assertIsNone(RT.family_of({"model_type": "brand_new"}, "someone/brand-new-tts"))


class Judging(unittest.TestCase):
    def test_what_runs_here_and_the_sentence_for_what_does_not(self):
        ok = hub.judge(KOKORO, RT, platform=MAC)
        self.assertTrue(ok["runs"])
        self.assertEqual(ok["family"], "kokoro")
        self.assertTrue(any("each voice of a chapter is given one of them" in n["en"] for n in ok["notes"]))  # how it narrates: said before it is added
        self.assertTrue(hub.judge(CLONER, RT, platform=MAC)["runs"])
        self.assertFalse(hub.judge(CLONER, RT, platform=MAC)["notes"][:1] and "own voices" in hub.judge(CLONER, RT, platform=MAC)["notes"][0]["en"])
        for x, words in ((PTH, "none of the weights mlx-audio"), (UNKNOWN, "no family"), ({**KOKORO, "private": True}, "private")):
            j = hub.judge(x, RT, platform=MAC)
            self.assertFalse(j["runs"])
            self.assertIn(words, j["why"]["en"])
            self.assertTrue(j["why"]["zh"])
        linux = hub.judge(KOKORO, RT, platform="linux-x86_64")
        self.assertFalse(linux["runs"])
        self.assertIn("Apple-silicon", linux["why"]["en"])

    def test_a_family_that_needs_a_package_nobody_adds_is_refused(self):
        fam = RT.families("speak/1")
        missing = next((k for k, v in fam.items() if v.get("missing")), None)
        if missing is None:
            self.skipTest("every family runs with what the environment has")
        j = hub.judge(repo(f"someone/{missing}-x", config={"model_type": missing}), RT, platform=MAC)
        self.assertFalse(j["runs"])
        self.assertIn("packages", j["why"]["en"])

    def test_a_family_that_needs_packages_runs_only_with_a_lock_of_the_runtimes(self):
        from dataclasses import replace

        self.assertTrue(hub.judge(KOKORO, RT, platform=MAC)["runs"])  # [runtime.locks] kokoro
        bare = hub.Runtime(BUNDLED.get(RT.id))
        bare.spec = replace(bare.spec, locks={})
        j = hub.judge(KOKORO, bare, platform=MAC)
        self.assertFalse(j["runs"])
        self.assertIn("misaki", j["why"]["en"])

    def test_licence_answers_a_program_can_give(self):
        self.assertEqual(hub.licence_facts("apache-2.0"), {"commercial_use": "yes", "outputs": "unrestricted"})
        self.assertEqual(hub.licence_facts("cc-by-nc-4.0")["commercial_use"], "no")
        self.assertEqual(hub.licence_facts("other")["commercial_use"], "conditional")
        self.assertEqual(hub.licence_facts("")["commercial_use"], "conditional")

    def test_names_and_addresses(self):
        self.assertEqual(hub.repo_name("https://huggingface.co/mlx-community/Kokoro-82M-bf16/tree/main"), "mlx-community/Kokoro-82M-bf16")
        self.assertEqual(hub.repo_name("mlx-community/Kokoro-82M-bf16"), "mlx-community/Kokoro-82M-bf16")
        self.assertIsNone(hub.repo_name("kokoro"))
        self.assertEqual(hub.plugin_id("mlx-community/Kokoro-82M-bf16"), "hf.mlx-community-kokoro-82m-bf16")
        self.assertTrue(mf.ID.match(hub.plugin_id("Some_One/Model.V2")))
        self.assertEqual(hub.packages(["misaki==0.9.4", "spacy", "en_core_web_sm @ https://x/y.whl", "a[b]>=1"]), "misaki, spacy, en_core_web_sm, a")


class Originals(unittest.TestCase):
    """A family's original repositories that mlx-audio loads as published (families.toml `originals`), though Hugging
    Face does not tag them MLX: Qwen's Qwen3-TTS (no library named), NVIDIA's Parakeet (transformers')."""

    def judge(self, x, task="speech"):
        return hub._best(x, [r for r in hub.runtimes(task, BUNDLED) if not r.listed(task)], platform=MAC, task=task)

    def original(self, rid, model_type, library=None, tag="text-to-speech", files=("config.json", "model.safetensors")):
        return {"id": rid, "sha": SHA, "downloads": 10, "private": False, "gated": False, "library_name": library,
                "pipeline_tag": tag, "tags": [tag, "safetensors"] + ([library] if library else []), "config": {"model_type": model_type},
                "cardData": {"license": "apache-2.0"}, "siblings": [{"rfilename": f, "size": 1000} for f in files]}

    def test_the_originals_it_was_checked_against_run_with_mlx_audio(self):
        for x, task, fam in ((self.original("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "qwen3_tts"), "speech", "qwen3_tts"),
                             (self.original("Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", "qwen3_tts", "qwen-tts"), "speech", "qwen3_tts"),
                             (self.original("OpenMOSS-Team/MOSS-TTS-v1.5", "moss_tts_delay"), "speech", "moss_tts"),
                             (self.original("Qwen/Qwen3-ASR-1.7B", "qwen3_asr", tag="automatic-speech-recognition"), "listening", "qwen3_asr"),
                             (self.original("nvidia/parakeet-tdt-0.6b-v3", "parakeet_tdt", "transformers", "automatic-speech-recognition"),
                              "listening", "parakeet")):
            j = self.judge(x, task)
            self.assertEqual((j["runs"], j["runtime"], j["family"]), (True, "kakapo.mlx-audio", fam), x["id"])

    def test_another_layout_of_the_family_or_a_name_alone_is_still_refused(self):
        # Qwen3-ASR's -hf repos are transformers' layout: their weights are named otherwise
        hf = self.original("Qwen/Qwen3-ASR-1.7B-hf", "qwen3_asr", "transformers", "automatic-speech-recognition")
        self.assertFalse(self.judge(hf, "listening")["runs"])
        # a repo whose name says qwen3-tts but whose config does not: never taken for an original
        named = self.original("someone/qwen3-tts-something", "llama")
        self.assertFalse(self.judge(named)["runs"])
        # Kokoro's .pth without the voices its converter needs: still refused
        self.assertFalse(self.judge(self.original("hexgrad/Kokoro-82M", "kokoro", files=("config.json", "kokoro-v1_0.pth")))["runs"])

    def test_a_forced_aligner_is_not_offered_for_listening(self):
        for x in (self.original("Qwen/Qwen3-ForcedAligner-0.6B", "qwen3_asr", tag="automatic-speech-recognition"),
                  dict(repo("mlx-community/Qwen3-ForcedAligner-0.6B-8bit", config={"model_type": "qwen3_forced_aligner"}),
                       pipeline_tag="automatic-speech-recognition")):
            j = self.judge(x, "listening")
            self.assertFalse(j["runs"], x["id"])
            self.assertIn("forced aligner", j["why"]["en"])

    def test_the_script_and_the_families_file_agree(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hub_families", ROOT / "scripts" / "hub_families.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        got = {(c.split("/")[0], f): v["originals"] for c in ("speak/1", "transcribe/1") for f, v in RT.families(c).items()
               if v.get("originals")}
        self.assertEqual(got, mod.ORIGINALS)
        self.assertEqual(RT.families("transcribe/1")["qwen3_asr"]["aligners"], mod.ALIGNERS[("transcribe", "qwen3_asr")])


def published(rid, library=None, files=(), config=None, sizes=None):
    """An original repository as Hugging Face describes it, with no MLX tag (Kokoro's, Chatterbox's, Kitten TTS's)."""
    sizes = sizes or {}
    return {"id": rid, "sha": SHA, "downloads": 10, "private": False, "gated": False, "library_name": library,
            "pipeline_tag": "text-to-speech", "tags": ["text-to-speech"] + ([library] if library else []), "config": config or {},
            "cardData": {"license": "apache-2.0", "language": ["en"]},
            "siblings": [{"rfilename": f, "size": sizes.get(f, 1000)} for f in files]}


# their files and configs as Hugging Face lists them (the configs' keys only, where nothing else is read)
HEXGRAD = published("hexgrad/Kokoro-82M", files=(".gitattributes", "README.md", "config.json", "kokoro-v1_0.pth", "DONATE.md",
                                                 "samples/HEARME.wav", "voices/af_heart.pt", "voices/bm_george.pt"),
                    config={"istftnet": {}, "dim_in": 64, "plbert": {}, "vocab": {}, "n_token": 178},
                    sizes={"kokoro-v1_0.pth": 327_212_226, "voices/af_heart.pt": 523_425, "voices/bm_george.pt": 523_425,
                           "samples/HEARME.wav": 2_000_000})
RESEMBLE = published("ResembleAI/chatterbox", "chatterbox",
                     files=("README.md", "ve.safetensors", "t3_cfg.safetensors", "s3gen.safetensors", "tokenizer.json", "conds.pt",
                            "ve.pt", "t3_cfg.pt", "s3gen.pt", "t3_mtl23ls_v2.safetensors", "s3gen_v3.safetensors", "grapheme_mtl_merged_expanded_v1.json"),
                     sizes={"t3_cfg.safetensors": 2_129_000_000, "s3gen.safetensors": 1_056_000_000, "ve.safetensors": 5_700_000,
                            "tokenizer.json": 25_470, "t3_mtl23ls_v2.safetensors": 2_140_000_000, "s3gen_v3.safetensors": 1_060_000_000})
OPENBMB = published("openbmb/VoxCPM2", "voxcpm", files=("config.json", "model.safetensors", "audiovae.pth", "tokenizer.json",
                                                        "tokenizer_config.json", "special_tokens_map.json", "tokenization_voxcpm2.py",
                                                        "README.md", "assets/voxcpm_logo.png"),
                    config={"architecture": "voxcpm2", "audio_vae_config": {"sample_rate": 16000, "out_sample_rate": 48000}},
                    sizes={"model.safetensors": 4_580_000_000, "audiovae.pth": 380_000_000})
KITTEN = published("KittenML/kitten-tts-nano-0.8-int8", files=("config.json", "kitten_tts_nano_v0_8.onnx", "voices.npz", "README.md"),
                   config={"name": "Kitten TTS Nano", "version": "0.8", "type": "ONNX2", "model_file": "kitten_tts_nano_v0_8.onnx",
                           "voices": "voices.npz"})


class Converted(unittest.TestCase):
    """A family's original repositories published in a layout mlx-audio does not load (families.toml [<kind>.<family>.convert]):
    they run once set-up converted their weights with the runtime's convert.py."""

    def setUp(self):
        import tempfile

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def judge(self, x, config=None):
        return hub._best(x, [r for r in hub.runtimes("speech", BUNDLED) if not r.listed("speech")], platform=MAC, task="speech",
                         config=config)

    def test_the_originals_run_once_converted_and_say_so(self):
        for x, fam, conv in ((HEXGRAD, "kokoro", "kokoro-torch"), (RESEMBLE, "chatterbox", "chatterbox-torch"),
                             (OPENBMB, "voxcpm2", "voxcpm2-torch"), (KITTEN, "kitten_tts", "kitten-onnx")):
            for config in (None, x["config"]):  # as a search lists it, and with its config.json read
                j = self.judge(x, config)
                self.assertEqual((j["runs"], j["family"], j["convert"]), (True, fam, conv), x["id"])
                self.assertTrue(any("converts them once" in n["en"] and "转换" in n["zh"] for n in j["notes"]), x["id"])

    def test_what_its_converter_cannot_read_is_still_refused(self):
        # a config.json that is not Kokoro's, though the files are named alike
        self.assertFalse(self.judge(HEXGRAD, {"model_type": "llama"})["runs"])
        # Chatterbox without one of its three parts
        part = dict(RESEMBLE, siblings=[s for s in RESEMBLE["siblings"] if s["rfilename"] != "s3gen.safetensors"])
        self.assertFalse(self.judge(part)["runs"])
        # Kitten TTS 2's layout (a graph per language, a config that names no one file): its converter does not read it
        two = published("KittenML/kitten-tts-2-mini", files=("config.json", "en/model.onnx", "voices.npz"), config={"type": "ONNX3", "languages": {}})
        self.assertFalse(self.judge(two, two["config"])["runs"])

    def test_without_its_converters_lock_it_is_refused_in_one_sentence(self):
        import copy
        import dataclasses

        bare = copy.copy(RT)  # the runtime without the lock of Kokoro's converter
        bare.spec = dataclasses.replace(RT.spec, locks={k: v for k, v in RT.spec.locks.items() if k != "kokoro-torch"})
        j = hub._best(HEXGRAD, [bare], platform=MAC, task="speech")
        self.assertFalse(j["runs"])
        self.assertIn("(torch)", j["why"]["en"])
        self.assertIn("（torch）", j["why"]["zh"])

    def test_its_folder_names_the_converter_and_downloads_what_it_reads(self):
        f = hub.inspect(HEXGRAD["id"], get=Hub(HEXGRAD), platform=MAC, registry=BUNDLED)
        self.assertEqual((f["family"], f["convert"]), ("kokoro", "kokoro-torch"))
        self.assertEqual(f["voices"], ["af_heart", "bm_george"])  # its voices, before they are converted
        self.assertEqual(f["size_mb"], 328)  # the .pth and the voices; not the samples
        folder = hub.make(f, self.tmp / "k")
        m = mf.load(folder)
        self.assertEqual((m.model.family, m.model.convert), ("kokoro", "kokoro-torch"))
        w = m.variants[0].weights[0]
        self.assertEqual(sorted(w.only), ["*.pth", "config.json", "voices/*.pt"])
        self.assertIn("kokoro-torch", (folder / "README.md").read_text())
        self.assertEqual(plugins_cli.check_folder(folder)[1], [])

    def test_chatterbox_downloads_its_english_model_only(self):
        f = hub.inspect(RESEMBLE["id"], get=Hub(RESEMBLE), platform=MAC, registry=BUNDLED)
        self.assertEqual(f["convert"], "chatterbox-torch")
        self.assertEqual(sorted(f["only"]), ["s3gen.safetensors", "t3_cfg.safetensors", "tokenizer.json", "ve.safetensors"])
        self.assertEqual(f["size_mb"], 3191)  # not the multilingual model or the .pt copies beside it

    def test_the_script_and_the_families_file_agree(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hub_families", ROOT / "scripts" / "hub_families.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        got = {("speak", f): v["convert"] for f, v in RT.families("speak/1").items() if v.get("convert")}
        self.assertEqual(got, mod.CONVERTS)
        for conv in got.values():  # each converter has its lock in the runtime, and convert.py knows it
            self.assertIn(conv["converter"], RT.spec.locks)
            self.assertIn(f'"{conv["converter"]}"', (RUNTIME / "convert.py").read_text())


class Searching(unittest.TestCase):
    def test_what_runs_comes_first_and_the_words_are_all_that_is_sent(self):
        h = Hub(PTH, UNKNOWN, KOKORO)
        rows = hub.search("kokoro", get=h, platform=MAC, installed={"hf.mlx-community-kokoro-82m-bf16"}, registry=BUNDLED)
        self.assertEqual([r["repo"] for r in rows], [KOKORO["id"], "audio-cpp/audio.cpp-gguf/Kokoro-82M-GGUF", PTH["id"], UNKNOWN["id"]])
        # what runs here, by downloads, then the models a runtime lists itself (audio.cpp's: nothing asked), then the rest
        self.assertTrue(rows[0]["added"])
        self.assertEqual(rows[0]["licence"], "apache-2.0")
        # each runtime of speech asks for its own: mlx-audio's MLX weights, transformers' PyTorch ones, and mlx-audio
        # the original repos it loads as published, in whatever library (Qwen's Qwen3-TTS names none)
        self.assertEqual(len(h.urls), 4)
        self.assertTrue(all("search=kokoro" in u for u in h.urls))
        self.assertEqual(sum("pipeline_tag=text-to-speech" in u for u in h.urls), 3)
        self.assertEqual(sorted((re.search(r"filter=(\w+)", u) or re.match("()", "")).group(1) for u in h.urls), ["", "", "mlx", "transformers"])

    def test_explicit_search_does_not_require_a_runtime_or_any_tags(self):
        repo = {"id": "example/unclassified"}
        for task in hub.findable(BUNDLED):
            h = Hub(repo, {"id": repo["id"].upper()})
            rows = hub.search("unclassified", task=task, get=h, registry=BUNDLED)
            self.assertTrue(any("pipeline_tag" not in u and "filter=" not in u for u in h.urls), task)
            self.assertEqual(len(rows), 1, task)
            self.assertFalse(rows[0]["runs"], task)
            self.assertTrue(rows[0]["why"]["en"], task)
        h = Hub(repo)
        self.assertEqual(hub.search("", task="editing", get=h, registry=BUNDLED), [])
        self.assertEqual(h.urls, [])

    def test_package_and_parent_repository_are_one_match_but_a_fork_is_separate(self):
        parent = "audio-cpp/SoulX-Singer-GGUF"
        fork = "someone/SoulX-Singer-GGUF"
        rows = hub.search("SoulX-Singer", task="convert", platform=MAC, registry=BUNDLED,
                          get=Hub({"id": parent}, {"id": fork}, {"id": fork.lower()}))
        self.assertEqual(len(rows), 2)
        self.assertEqual(hub.repo_name(rows[0]["repo"]), parent)
        self.assertTrue(rows[0]["runs"])
        self.assertEqual(rows[1]["repo"], fork)
        self.assertFalse(rows[1]["runs"])

    def test_unfiltered_matches_survive_a_failed_task_filter(self):
        warnings = []

        def get(url):
            if "pipeline_tag" in url:
                raise hub.HubError("partial")
            return [{"id": "foo/untagged"}]

        rows = hub.search("untagged", get=get, platform=MAC, registry=BUNDLED, warnings=warnings)
        self.assertEqual([r["repo"] for r in rows], ["foo/untagged"])
        self.assertEqual(warnings, ["partial"])

    def test_exact_repo_never_falls_back_to_a_fork_after_an_error(self):
        def missing(url):
            if "/api/models/" in url:
                raise hub.RepoNotFound("missing")
            self.fail(url)

        self.assertEqual(hub.search("owner/model", task="convert", get=missing, registry=BUNDLED), [])

    def test_an_address_finds_that_repo(self):
        h = Hub(CLONER)
        rows = hub.search("https://huggingface.co/someone/voxcpm2-mlx", get=h, platform=MAC, registry=BUNDLED)
        self.assertEqual([r["repo"] for r in rows], [CLONER["id"]])
        self.assertIn("/api/models/someone", h.urls[0])


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Folder(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_cloning_model_is_a_folder_of_data_run_by_the_runtime(self):
        f = hub.inspect(CLONER["id"], get=Hub(CLONER), platform=MAC, registry=BUNDLED)
        self.assertEqual((f["family"], f["sample_rate"], f["size_mb"]), ("voxcpm2", 48000, 4960))  # the output's rate, not the input's
        self.assertEqual((f["runtime_id"], f["contract"]), (RT.id, "speak/1"))
        folder = hub.make(f, self.tmp / "p")
        m = mf.load(folder)
        self.assertEqual(m.id, "hf.someone-voxcpm2-mlx")
        self.assertEqual((m.model.runtime, m.model.family), (RT.id, "voxcpm2"))
        op = m.op("speak/1")
        self.assertEqual(op.voice.modes, ("clone",))
        self.assertTrue(op.voice.needs_text)
        self.assertEqual(op.direction.get("style_text"), "native")
        v = m.variants[0]
        self.assertEqual((v.backend, v.platforms, v.weights[0].repo, v.weights[0].revision), ("mlx", (MAC,), CLONER["id"], SHA))
        self.assertEqual((v.python, v.lock, v.entry), ("", "", ()))  # nothing that runs: the runtime brings it
        self.assertFalse(m.licence.verified)
        self.assertEqual(sorted(x.name for x in folder.iterdir()), ["README.md", "model.json", "plugin.toml"])  # no code
        self.assertEqual(json.loads((folder / "model.json").read_text())["family"], "voxcpm2")
        self.assertEqual(plugins_cli.check_folder(folder)[1], [])  # what `plugins add` refuses, it does not refuse

    def test_a_preset_model_is_given_its_voices(self):
        f = hub.inspect(KOKORO["id"], get=Hub(KOKORO), platform=MAC, registry=BUNDLED)
        self.assertEqual(f["voices"], ["af_heart", "am_adam"])
        folder = hub.make(f, self.tmp / "k")
        m = mf.load(folder)
        self.assertEqual(m.op("speak/1").voice.modes, ("preset",))
        self.assertEqual(m.op("speak/1").languages, ("en",))
        v = m.op("speak/1").voice  # its voices, so it narrates: each voice of a chapter is given one
        self.assertEqual(([(x.id, x.label, x.gender) for x in v.presets], v.default_preset),
                         ([("af_heart", "Heart (American)", "female"), ("am_adam", "Adam (American)", "male")], "af_heart"))
        self.assertEqual(json.loads((folder / "model.json").read_text())["voice_langs"]["b"], "en")  # a British voice's accent code
        self.assertFalse((folder / "locks").exists())  # its family's lock is the runtime's

    def test_a_family_lock_is_compiled_into_the_runtimes_folder(self):
        tmp = self.tmp / "rt"
        shutil.copytree(RUNTIME, tmp, ignore=shutil.ignore_patterns("__pycache__"))
        asked = []

        def run(cmd, **kw):
            asked.append(cmd)
            Path(cmd[cmd.index("-o") + 1]).write_text("addict==2.4.0 \\\n    --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")

        out = hub.compile_lock(tmp, "kokoro", RT.families("speak/1")["kokoro"]["requires"], run=run)
        self.assertEqual(out, tmp / "locks/kokoro.txt")
        cmd = asked[0]
        self.assertEqual(cmd[:2], ["/usr/bin/env", f"MACOSX_DEPLOYMENT_TARGET={hub.MACOS}"])  # MLX has no wheels for macOS 13
        self.assertEqual(cmd[cmd.index("-c") + 1], str(tmp / "locks/mlx.txt"))  # held to the runtime's own lock
        wanted = (tmp / "locks/kokoro.in").read_text()
        self.assertIn(f"mlx-audio=={RT.table['version']}", wanted)
        self.assertIn("misaki==", wanted)
        self.assertNotIn("misaki[en]", wanted)  # its [en] extra would bring PyTorch

    def test_a_lock_that_cannot_be_worked_out_is_one_sentence(self):
        tmp = self.tmp / "rt"
        shutil.copytree(RUNTIME, tmp, ignore=shutil.ignore_patterns("__pycache__"))

        def run(cmd, **kw):
            raise RuntimeError("error: No solution found\nhint: something about mlx")

        with self.assertRaises(hub.HubError) as e:
            hub.compile_lock(tmp, "kokoro", RT.families("speak/1")["kokoro"]["requires"], run=run)
        self.assertIn("misaki", str(e.exception))
        self.assertNotIn("https://", str(e.exception))

    def test_what_does_not_run_is_refused_before_anything_is_written(self):
        for x in (PTH, UNKNOWN):
            with self.assertRaises(hub.HubError):
                hub.inspect(x["id"], get=Hub(x), platform=MAC, registry=BUNDLED)


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class MlxHubCase(SetupCase):
    """These search and setup fixtures offer Apple silicon builds."""
    def setUp(self):
        super().setUp()
        # Search checks the platform. The installed registry selects the backend independently.
        self.enterContext(mock.patch.object(mf, "current_platform", return_value=MAC))
        self.enterContext(mock.patch.dict("os.environ", KAKAPO_BACKEND="mlx"))


class Adding(MlxHubCase):
    def test_get_adds_it_as_any_plugin_and_says_what_set_up_downloads(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = plugins_cli.cmd_get(type("A", (), {"repo": CLONER["id"], "workspace": self.ws, "replace": False, "setup": False})(),
                                       get=Hub(CLONER))
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("plugins setup hf.someone-voxcpm2-mlx", out.getvalue())
        p = rg.load(workspace=self.ws).get("hf.someone-voxcpm2-mlx")
        self.assertIsNotNone(p)
        self.assertEqual(p.source, "installed")
        self.assertFalse(list((Path(self.ws) / "work" / "tmp" / "hub").glob("*")))  # the folder it was written in is gone

    def test_search_on_the_command_line(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = plugins_cli.cmd_search(type("A", (), {"words": ["kokoro"], "limit": 5, "workspace": self.ws})(), get=Hub(PTH, KOKORO))
        self.assertEqual(code, 0)
        self.assertIn("hexgrad/Kokoro-82M", out.getvalue())
        self.assertIn("none of the weights", out.getvalue())


class ConvertedSetUp(MlxHubCase):
    """Set-up of an original whose weights are converted: after the download, in the model's own environment, before
    it is ready; once."""

    def add(self, x):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = plugins_cli.cmd_get(type("A", (), {"repo": x["id"], "workspace": self.ws, "replace": False, "setup": False})(),
                                       get=Hub(x))
        self.assertEqual(code, 0)
        # This fixture converts a Kokoro checkpoint for the MLX runtime on any CI host.
        return rg.load(workspace=self.ws, backend="mlx").get(hub.plugin_id(x["id"]))

    def stand(self, fails=None):
        from tests.test_plugin_setup import StandIns

        stand = StandIns()
        plain = stand.run

        def run(cmd, should_stop=None):
            plain(cmd, should_stop)
            if str(cmd[1]).endswith("convert.py") and fails:
                raise RuntimeError("Traceback (most recent call last):\n  ...\n" + fails)

        stand.run = run
        return stand

    def test_it_is_converted_after_the_download_in_its_own_environment(self):
        from kakapo.runtime import setup as su
        from kakapo.runtime import weights as wt

        p = self.add(HEXGRAD)
        st = su.state(p, self.ws)
        self.assertIn("converted to the layout its runtime loads", st["next"]["en"])
        self.assertIn("转换", st["next"]["zh"])
        stand, seen = self.stand(), []
        su.set_up(p, self.ws, progress=lambda f, s: seen.append(s), run=stand.run, fetch=stand.fetch, verify=False, adopt=False)
        folder = self.weights(p.id)
        convert = [c for c in stand.commands if str(c[1]).endswith("convert.py")]
        self.assertEqual(convert, [[su.env_python(p, self.ws), str(RUNTIME / "convert.py"), "kokoro-torch", str(folder)]])
        self.assertLess(seen.index("downloading main"), seen.index("converting its weights"))
        self.assertLess(seen.index("converting its weights"), seen.index("weights ready"))
        self.assertEqual(wt.marked(folder)[wt.CONVERTED], "kokoro-torch")
        self.assertEqual(wt.marked(folder)["repo"], HEXGRAD["id"])
        st = su.state(p, self.ws)
        self.assertTrue(st["weights"][0]["converted"])
        self.assertEqual(st["missing_mb"], 0)
        # a converted folder is never offered to another model of the same repo: its files are no longer the repo's
        self.assertEqual([x for x in wt.places(HEXGRAD["id"], SHA, Path(self.ws) / "work/models") if x["where"] == "plugin"], [])
        # once: a second set-up converts nothing
        again = self.stand()
        su.set_up(p, self.ws, run=again.run, fetch=again.fetch, verify=False, adopt=False)
        self.assertEqual([c for c in again.commands if str(c[1]).endswith("convert.py")], [])

    def test_a_conversion_that_fails_is_one_sentence_and_is_not_ready(self):
        from kakapo.runtime import setup as su
        from kakapo.runtime import weights as wt

        p = self.add(HEXGRAD)
        stand = self.stand(fails="Kokoro's weights should be one .pth file, and the folder has 0.")
        with self.assertRaises(su.SetupError) as e:
            su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False, adopt=False)
        self.assertEqual(str(e.exception), f"Converting the weights of {p.name} failed: Kokoro's weights should be one .pth file, "
                                           "and the folder has 0.")
        self.assertIsNone(wt.marked(self.weights(p.id)))  # not taken for a finished download either
        st = su.state(p, self.ws)
        self.assertFalse(st["ready"])
        self.assertFalse(st["weights"][0]["present"])


@unittest.skipUnless(HAVE_TOML and FastAPI is not None, "needs tomllib and fastapi")
class Routes(MlxHubCase):
    def setUp(self):
        super().setUp()
        from kakapo.studio import plugins_api

        self.hub = Hub(PTH, CLONER)
        app = FastAPI()
        plugins_api.mount(app, self.ws, hub_fetch=self.hub, budget=64)
        self.client = TestClient(app)

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_a_bundled_repo_uses_its_existing_download_even_offline(self):
        for repo, pid in [("https://huggingface.co/IndexTeam/IndexTTS-2", "indexteam.indextts2"), ("openbmb/VoxCPM2", "openbmb.voxcpm2")]:
            found = self.client.get("/api/hub/search", params={"q": repo}).json()
            self.assertEqual((found["matches"], found["rows"]), ([pid], []))
            added = self.client.post("/api/hub/add", json={"repo": repo}).json()
            self.assertEqual((added["id"], added["source"]), (pid, "bundled"))
        self.assertEqual(self.hub.urls, [])

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_find_a_bundled_model_by_name_when_the_hub_is_down(self):
        with mock.patch.object(hub, "search", side_effect=hub.HubError("offline")):
            found = self.client.get("/api/hub/search?q=index-tts").json()
        self.assertEqual(found["matches"], ["indexteam.indextts2"])
        self.assertEqual(found["warning"], "offline")

    def test_search_compares_memory_without_adding_or_installing(self):
        data = self.client.get("/api/hub/search?task=speech&q=").json()
        local = data["local_hardware"]["openbmb.voxcpm2"]
        self.assertEqual((local["memory_gb"], local["fit"]), (8, "fits"))
        preview = self.client.get("/api/hub/fit", params={"repo": CLONER["id"]}).json()
        facts = hub.inspect(CLONER["id"], get=self.hub)
        self.assertEqual(preview["memory_gb"], facts["memory_gb"])
        self.assertEqual(preview["fit_label"]["en"], "Should fit")
        self.assertFalse(preview["measured"])
        self.assertIsNone(rg.load(workspace=self.ws).get(facts["id"]))
        self.assertFalse(any(".safetensors" in u for u in self.hub.urls))

    def test_missing_sizes_or_restricted_results_have_no_fit_claim(self):
        for change in [dict(gated=True), dict(private=True), dict(siblings=[{"rfilename": "model.safetensors"}])]:
            with self.subTest(change=change), mock.patch.dict(self.hub.repos, {CLONER["id"]: {**CLONER, **change}}):
                self.hub.urls.clear()
                preview = self.client.get("/api/hub/fit", params={"repo": CLONER["id"]}).json()
                self.assertIsNone(preview["fit"])
                self.assertEqual(preview["fit_label"]["en"], "Memory unknown")
                self.assertEqual(len(self.hub.urls), 1)

    def test_search_then_add(self):
        top = self.client.get("/api/hub/search?task=speech&q=").json()  # no words: the most downloaded of the kind
        self.assertTrue(top["searchable"])
        self.assertIn(CLONER["id"], [r["repo"] for r in top["rows"]])
        self.assertNotIn("search=", self.hub.urls[-1])
        self.assertIn("pipeline_tag=text-to-speech", self.hub.urls[-1])
        rows = self.client.get("/api/hub/search?q=vox").json()["rows"]
        row = next(r for r in rows if r["repo"] == CLONER["id"])
        self.assertFalse(row["added"])
        self.assertTrue(row["runs"], row.get("why"))
        r = self.client.post("/api/hub/add", json={"repo": CLONER["id"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["id"], "hf.someone-voxcpm2-mlx")
        self.assertEqual(r.json()["speech"], r.json()["id"])
        self.assertEqual(r.json()["runtime"], "kakapo.mlx-audio")
        self.assertEqual(r.json()["task"], "speech")  # its row is in the Speaking group, marked added by you
        self.assertEqual(r.json()["source"], "installed")
        self.assertTrue(next(x for x in self.client.get("/api/hub/search?q=vox").json()["rows"] if x["repo"] == CLONER["id"])["added"])
        self.assertEqual(self.client.post("/api/hub/add", json={"repo": CLONER["id"]}).status_code, 409)

    def test_mlx_only_model_is_not_a_narrator_on_other_backends(self):
        from kakapo.studio import plugins_api

        added = self.client.post("/api/hub/add", json={"repo": CLONER["id"]})
        self.assertEqual(added.status_code, 200, added.text)
        other = rg.load(workspace=self.ws, backend="cuda").get(added.json()["id"])
        self.assertIsNone(other.variant)
        self.assertIsNone(plugins_api.entry(other, self.ws)["speech"])

    def test_a_category_without_import_support_can_discover_but_not_add(self):
        r = self.client.get("/api/hub/search?task=editing&q=noise").json()
        self.assertTrue(r["searchable"])
        self.assertIn("editing", self.client.get("/api/plugins").json()["findable"])
        self.assertTrue(r["rows"])
        for row in r["rows"]:
            self.assertFalse(row["runs"])
            self.assertEqual(row["capabilities"]["tasks"][0]["task"], "editing")
            self.assertIsNone(row["capabilities"]["tasks"][0]["op"])
        self.assertEqual(self.client.post("/api/hub/add", json={"task": "editing", "repo": CLONER["id"]}).status_code, 400)

    def test_listed_only_search_includes_public_repositories_but_cannot_install_them(self):
        repo = "GiantAILab/YingMusic-SVC"
        raw = {"id": repo, "siblings": [{"rfilename": "YingMusic-SVC-full.pt"}, {"rfilename": "bs_roformer.ckpt"}]}
        self.hub.repos[repo] = raw
        self.hub.listing = [raw, raw]
        for q in ("YingMusic-SVC", repo, f"https://huggingface.co/{repo}", f"https://huggingface.co/{repo}?ref=example"):
            result = self.client.get("/api/hub/search", params={"task": "convert", "q": q}).json()
            row, = result["rows"]
            self.assertEqual(row["repo"], repo)
            self.assertEqual(row["formats"], [".ckpt", ".pt"])
            self.assertFalse(row["runs"])
            self.assertIn("packaged build", row["why"]["en"])
            self.assertEqual(row["capabilities"]["tasks"][0]["state"], "unsupported")
        self.assertEqual(self.client.post("/api/hub/add", json={"task": "convert", "repo": repo}).status_code, 400)
        for q in ("SoulX-Singer", "Vevo2"):
            rows = self.client.get("/api/hub/search", params={"task": "convert", "q": q}).json()["rows"]
            self.assertTrue(rows[0]["runs"], rows)
            self.assertFalse(rows[-1]["runs"])

    def test_catalogue_build_survives_hub_failure(self):
        def offline(url):
            raise hub.HubError("offline")

        from kakapo.studio import plugins_api

        app = FastAPI()
        plugins_api.mount(app, self.ws, hub_fetch=offline)
        data = TestClient(app).get("/api/hub/search?task=convert&q=Vevo2").json()
        self.assertTrue(data["rows"][0]["runs"])
        self.assertEqual(data["warning"], "offline")

    def test_refusals_are_one_sentence(self):
        r = self.client.post("/api/hub/add", json={"repo": PTH["id"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("weights", r.json()["detail"])
        self.assertEqual(self.client.post("/api/hub/add", json={"repo": "not a repo"}).status_code, 400)

    def test_hugging_face_out_of_reach(self):
        def down(url, timeout=30):
            raise hub.HubError("Hugging Face could not be reached; check the connection and try again.")

        from kakapo.studio import plugins_api

        app = FastAPI()
        plugins_api.mount(app, self.ws, hub_fetch=down, budget=64)
        r = TestClient(app).get("/api/hub/search?q=absent-from-catalogue")
        self.assertEqual(r.status_code, 502)
        self.assertIn("could not be reached", r.json()["detail"])


class Page(unittest.TestCase):
    def test_one_model_picker_with_hugging_face_and_its_words_in_both_languages(self):
        self.assertIn('id="hubbtn"', PAGE)
        self.assertIn('onclick="findModel()"', PAGE)  # Models' Find a Model… is the same picker, for the first kind it can find
        self.assertIn('id="hubsheet"', PAGE)
        self.assertIn("/api/hub/search?task=${encodeURIComponent(HUB.task)}&q=", PAGE)
        self.assertIn('api("/api/hub/add", {repo: x.repo, task: HUB.task})', PAGE)  # added for the kind it was found for
        self.assertIn("plugGo(p.id)", PAGE)  # Download sets it up in its row, as a model's own Download does
        # the models the studio has for the kind are the Models sheet's own rows, drawn by its one row function
        self.assertRegex(frontend("features/models/ModelSearch.vue"), r"<ModelRow\s")
        self.assertIn("const plugGroup = x =>", PAGE)
        self.assertIn("HUB.task", frontend("features/models/catalog.ts"))
        for key in ("Browse audio…", "Find a Model", "Asking Hugging Face…", "{n} downloads", "runs as {family}", "Added", "gated",
                    "Models for this", "On Hugging Face", "Find More…", "Choose a Model…",
                    "Compatible only",
                    "Leave this open, and what you were doing goes on once it is set up.",
                    "These models are other people's. The licence shown is the one the model's page states, read by a program: read the page before you rely on it."):
            self.assertIn(f'"{key}": "', PAGE, key)

    def test_every_task_without_a_model_opens_the_picker_and_goes_on(self):
        # the kind of model is the server's (registry.TASKS): no copy of that table in the page
        self.assertNotIn("PLUG_TASK", PAGE)
        self.assertNotIn("opTask", PAGE)
        self.assertIn('async function openSetup(task, section = "library", plugin, onReady)', PAGE)
        self.assertIn('studioUI.views.settings(section)', PAGE)
        self.assertIn('class="setgroup" :data-task="g.task"', frontend("features/models/Models.vue"))
        # a task whose model is not set up is pressable and opens the picker, then goes on
        self.assertIn("if (pjNoModel(it)) return findModel(it.task, {still: () => !!PJ.id, run: async () => { await pjIntents(PJ.sel); pjIntent(id, at); }});", PAGE)
        self.assertIn('const why = pjIntentWhy(x, c), off = why && !pjNoModel(x);', PAGE)
        # a plan step without a model: the picker, and the plan is made again once one is set up
        self.assertIn('findLink(s.task, t("Choose a Model…"), `planFind(${q(s.task)})`)', PAGE)
        self.assertIn("() => pjIntentPlan());", PAGE)
        # The keyboard shortcut still opens the shared assistant panel.
        self.assertIn('new Event("studio:assistant")', PAGE)
        # a kind no model here offers (needKinds): the picker, not a dead end
        self.assertIn("findModel(miss.find(x => !x.id).kind, resume)", PAGE)
        # the work goes on from either sheet that shows the set-up
        self.assertIn('const setupShown = () => ["setupsheet", "hubsheet"].find(id => $(id).open);', PAGE)
        # the task's sheet, the plan's steps and the sheets that run a model link to Models
        self.assertIn('id="intentmodels"', PAGE)
        self.assertIn('modelsLink(s.task, t("Manage Models…"))', PAGE)
        for group in ("designing", "editing", "listening"):
            self.assertIn(f"onclick=\"openSetup('{group}')\" data-i18n>Models…</button>", PAGE, group)
        for key in ("Models…", "Manage Models…", "Model: {name}", "Press it to choose one and download it."):
            self.assertIn(f'"{key}": "', PAGE, key)
        for gone in ("Set one up in Models…", "{task} needs a model", "pjIntentModels", "hubOpen"):
            self.assertNotIn(gone, PAGE, gone)


if __name__ == "__main__":
    unittest.main()
