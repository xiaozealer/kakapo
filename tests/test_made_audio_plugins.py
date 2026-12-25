"""The bundled plugins of music/1 and sfx/1: ACE-Step 1.5 (music), MOSS-SoundEffect 2.0 and Stable Audio 3 Small-SFX
(sound effects). Each worker is the shipped worker.py with a stand-in for its model (tests/plugins_audio/*_standin.py):
the weights' checks, the item's checks, the lengths, the cut, the checkpoints folder ACE-Step is given and the file
written are what runs. No model is loaded and nothing is downloaded."""
import importlib
import importlib.util
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo.runtime import registry as rg
from kakapo.runtime import select

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
STANDINS = ROOT / "tests" / "plugins_audio"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")

ACE, MOSS, SA3 = "acestep.ace-step-1.5", "openmoss.moss-soundeffect-2", "stabilityai.stable-audio-3-sfx"
# per plugin: its operation, its stand-in entry, and the files of its weights folder the worker checks for
PLUGIN = {
    ACE: ("music/1", "ace_step_standin.py", ("acestep-v15-turbo/model.safetensors", "acestep-v15-turbo/config.json",
                                             "acestep-v15-turbo/modeling_acestep_v15_turbo.py", "vae/diffusion_pytorch_model.safetensors",
                                             "Qwen3-Embedding-0.6B/model.safetensors", "Qwen3-Embedding-0.6B/tokenizer.json",
                                             "acestep-5Hz-lm-1.7B/model.safetensors", "config.json")),
    MOSS: ("sfx/1", "moss_sfx_standin.py", ("model_index.json", "mlx/dit.safetensors", "mlx/vae.safetensors",
                                            "text_encoder/config.json", "tokenizer/tokenizer.json")),
    SA3: ("sfx/1", "sa3_sfx_standin.py", ("model_config.json", "model.safetensors", "t5gemma-b-b-ul2/config.json")),
}


def weights(folder, plugin):
    """A weights folder laid out as the plugin's Hugging Face repo, every file a few bytes."""
    for rel in PLUGIN[plugin][2]:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(rel.encode())
    return folder


class Worker:
    """A plugin's stand-in worker started as the host starts one, through the kit's fake host."""

    def __init__(self, tmp_path, plugin, folder=None, env=None):
        self.op = PLUGIN[plugin][0]
        environ = kit_host.environment()
        environ.update(env or {})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.cache = tmp_path / "cache"
        self.w = kit_host.WorkerProcess([sys.executable, str(STANDINS / PLUGIN[plugin][1])], str(cwd), environ)
        folder = weights(tmp_path / "w", plugin) if folder is None else folder
        self.loaded, _, self.why = self.w.request("load", {"weights": {"main": str(folder)}, "cache": str(self.cache),
                                                           "tmp": str(tmp_path), "options": {}}, 60)

    def run(self, items, timeout=60):
        reply, progress, why = self.w.request("run", {"op": self.op, "options": {}, "items": items}, timeout)
        assert reply is not None and "result" in reply, why or reply
        out = reply["result"]["items"]
        s = kit_schema.op_schema(self.op)
        for r in out:
            assert kit_schema.validate(r, s, "#/$defs/result") == [], r
        return out, progress

    def close(self):
        self.w.__exit__(None, None, None)
        assert not self.w.noise, self.w.noise
        assert not self.w.envelope_errors, self.w.envelope_errors


@pytest.fixture
def worker(tmp_path):
    made = []

    def start(plugin, **kw):
        w = Worker(tmp_path, plugin, **kw)
        made.append(w)
        return w

    yield start
    for w in made:
        w.close()


def ready(worker, plugin, **kw):
    w = worker(plugin, **kw)
    assert w.loaded and "result" in w.loaded, w.why or w.loaded
    return w


def item(tmp_path, key, prompt="Rain on a tin roof.", dur_s=2.0, **fields):
    return {"key": key, "prompt": prompt, "dur_s": dur_s, "seed": 7, "out": str(tmp_path / f"{key}.wav"), **fields}


# ----- the manifests and the registry -----

def test_each_plugin_is_bundled_and_serves_its_operation():
    mac = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
    assert mac.problems == []
    assert [p.id for p in mac.serving("music/1")] == [ACE]
    assert {p.id for p in mac.serving("sfx/1")} == {MOSS, SA3}
    for pid, (op, _, _) in PLUGIN.items():
        p = mac.get(pid)
        assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue in (None, {})
        assert (p.variant.name, p.variant.backend, p.variant.env, p.variant.lock) == ("mlx", "mlx", "", "locks/mlx.txt")
        assert not p.variant.no_deps  # every package is in the hashed lock, the model's library at one commit included
        assert p.command("/env/python") == ["/env/python", str(PLUGINS / pid / "worker.py")]
        assert p.manifest.licence.verified is False
        assert [w.source for w in p.variant.weights] == ["huggingface"]
    linux = rg.load(backend="cuda", platform="linux-x86_64", installed=False)
    here = {pid for pid in PLUGIN if linux.get(pid).variant is not None}  # the others are built on MLX
    assert here == {"acestep.ace-step-1.5", "stabilityai.stable-audio-3-sfx"} & set(PLUGIN)


def test_the_licence_facts_are_the_ones_read_on_the_publishers_pages():
    reg = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
    lic = {pid: reg.get(pid).manifest.licence for pid in PLUGIN}
    assert (lic[ACE].weights, lic[ACE].commercial_use, lic[ACE].outputs) == ("MIT", "yes", "unrestricted")
    assert (lic[MOSS].weights, lic[MOSS].commercial_use, lic[MOSS].outputs) == ("Apache-2.0", "yes", "unrestricted")
    sa3 = lic[SA3]
    assert (sa3.weights, sa3.commercial_use, sa3.outputs, sa3.train_on_outputs) == ("Stability AI Community License", "conditional", "conditional", "no")
    assert any("US$1,000,000" in c for c in sa3.conditions) and any("Powered by Stability AI" in c for c in sa3.conditions)
    assert any("Gemma" in c for c in sa3.conditions) and "LICENSE_GEMMA.md" in sa3.files
    w = reg.get(SA3).variant.weights[0]
    assert (w.repo, w.gated) == ("stabilityai/stable-audio-3-small-sfx", True)
    assert [(x.repo, x.gated) for x in reg.get(ACE).variant.weights + reg.get(MOSS).variant.weights] == [
        ("ACE-Music/Ace-Step1.5", False), ("mlx-community/MOSS-SoundEffect-v2.0-bf16", False)]


def test_the_ops_say_their_languages_rates_and_controls():
    reg = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
    music = reg.get(ACE).manifest.op("music/1")
    assert (music.languages, music.sample_rate, music.controls) == (("en", "zh", "ja", "ko"), 48000, {"lyrics": "native", "dur_s": "native"})
    moss, sa3 = reg.get(MOSS).manifest.op("sfx/1"), reg.get(SA3).manifest.op("sfx/1")
    assert (tuple(moss.languages), moss.sample_rate, moss.quality) == (("en", "zh"), 48000, 2)
    assert (tuple(sa3.languages), sa3.sample_rate, sa3.quality) == (("en",), 44100, 1)


def test_a_chinese_description_goes_to_moss_and_moss_is_chosen_first_when_both_are_set_up():
    reg = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
    both = {MOSS, SA3}
    for lang, installed, want in (("zh", both, MOSS), ("en", both, MOSS), ("en", {SA3}, SA3), ("zh", {SA3}, MOSS)):
        c = select.choose("sfx", [f"lang:{lang}"], reg.plugins(), "personal", "mlx", "darwin-arm64", 64.0, installed)
        assert c.plugin is not None and c.plugin.id == want, (lang, installed, c.reason)
    c = select.choose("music", ["lang:zh"], reg.plugins(), "personal", "mlx", "darwin-arm64", 64.0, set())
    assert c.plugin.id == ACE


def test_each_lock_pins_the_models_library_at_one_commit_with_hashes():
    for pid, lib in ((ACE, "ace-step @ https://github.com/ACE-Step/ACE-Step-1.5/archive/"),
                     (MOSS, "moss-sfx-mlx @ https://github.com/xocialize/moss-soundeffect-mlx/archive/"),
                     (SA3, "stable-audio-3 @ https://github.com/Stability-AI/stable-audio-3/archive/")):
        lock = (PLUGINS / pid / "locks" / "mlx.txt").read_text(encoding="utf-8")
        line = next(x for x in lock.splitlines() if x.startswith(lib))
        assert len(line[len(lib):].split(".zip")[0]) == 40, line  # a commit, not a branch
        pins = [x for x in lock.splitlines() if x and not x.startswith((" ", "#"))]
        assert pins and all("==" in x or " @ https://" in x for x in pins), pid
        assert lock.count("--hash=sha256:") >= len(pins), pid


# ----- the conformance kit -----

@pytest.mark.parametrize("plugin", list(PLUGIN))
def test_the_kit_passes_with_a_stand_in_for_the_model(tmp_path, monkeypatch, plugin):
    """Every check of the kit: golden requests, lengths within 25%, a failing item, a cancel between steps."""
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.02")
    folder = tmp_path / plugin
    shutil.copytree(PLUGINS / plugin, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDINS / PLUGIN[plugin][1])!r}, run_name='__main__')\n",
                                      encoding="utf-8")
    report = vs.run(folder, python=sys.executable, timeout=60, weights={"main": str(weights(tmp_path / "w", plugin))})
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- loading -----

@pytest.mark.parametrize("plugin", list(PLUGIN))
def test_without_the_models_files_the_load_fails_and_names_what_is_missing(tmp_path, worker, plugin):
    folder = weights(tmp_path / "w", plugin)
    gone = PLUGIN[plugin][2][0]
    os.remove(folder / gone)
    if plugin == ACE:
        shutil.rmtree(folder / gone.split("/")[0])
    w = worker(plugin, folder=folder)
    assert "error" in w.loaded, w.loaded
    assert gone.split("/")[0] in w.loaded["error"]["message"] and "Models" in w.loaded["error"]["message"]


def test_ace_step_is_given_a_mirror_of_the_download_that_it_may_rewrite(tmp_path, worker):
    """Large files linked, small ones copied: the library rewrites the model's .py files in its checkpoints folder,
    and the downloaded folder stays as it was."""
    folder = weights(tmp_path / "w", ACE)
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    w = ready(worker, ACE, folder=folder)
    mirror = w.cache / "checkpoints"
    for rel in PLUGIN[ACE][2]:
        f = mirror / rel
        assert f.is_file(), rel
        assert f.is_symlink() == rel.endswith(".safetensors"), rel
    (mirror / "acestep-v15-turbo" / "modeling_acestep_v15_turbo.py").write_text("rewritten")
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
    w.close()
    w2 = ready(worker, ACE, folder=folder)  # a second start keeps the mirror and makes it whole again
    assert (w2.cache / "checkpoints" / "acestep-v15-turbo" / "modeling_acestep_v15_turbo.py").read_bytes() == b"acestep-v15-turbo/modeling_acestep_v15_turbo.py"


# ----- sound effects -----

def test_moss_asks_for_tenths_and_writes_exactly_the_length_asked(tmp_path, worker):
    w = ready(worker, MOSS)
    (r,), progress = w.run([item(tmp_path, "a", "下雨了，雨点打在铁皮屋顶上。", dur_s=1.23)])
    assert r["ok"] and r["audio"]["sample_rate"] == 48000 and r["audio"]["channels"] == 1
    y, sr = sf.read(r["audio"]["uri"])
    assert (sr, len(y)) == (48000, round(1.23 * 48000))
    native = r["lowering"]["native"]
    assert native["seconds"] == 1.3 and native["prompt"] == "下雨了，雨点打在铁皮屋顶上。 duration: 1.3s" and native["steps"] == 100
    assert len(progress) > 50  # one report per step of the model's


@pytest.mark.parametrize("plugin, most", [(MOSS, 30), (SA3, 120)])
def test_a_sound_longer_than_the_model_makes_fails_and_says_the_most(tmp_path, worker, plugin, most):
    w = ready(worker, plugin)
    (r, ok), _ = w.run([item(tmp_path, "long", dur_s=most + 0.5), item(tmp_path, "fine", dur_s=0.5)])
    assert r["ok"] is False and r["error"]["code"] == "invalid" and r["error"]["data"] == {"reason": "too_long", "most_s": most}
    assert f"at most {most} seconds" in r["error"]["message"] and not os.path.exists(tmp_path / "long.wav")
    assert ok["ok"] is True


@pytest.mark.parametrize("plugin", [MOSS, SA3])
def test_an_item_without_a_description_or_length_is_invalid(tmp_path, worker, plugin):
    w = ready(worker, plugin)
    res, _ = w.run([item(tmp_path, "a", prompt="  "), item(tmp_path, "b", dur_s=0), item(tmp_path, "c", dur_s="long")])
    assert [r["error"]["code"] for r in res] == ["invalid"] * 3
    assert res[0]["error"]["message"] == "Describe the sound to make."


def test_stable_audio_writes_stereo_as_long_as_asked_when_its_decoder_falls_short(tmp_path, worker):
    w = ready(worker, SA3)
    (r,), _ = w.run([item(tmp_path, "a", dur_s=2.0)])
    y, sr = sf.read(r["audio"]["uri"])
    assert (sr, y.shape) == (44100, (88200, 2)) and r["audio"]["dur"] == pytest.approx(2.0)
    assert np.all(y[-7:] == 0) and np.abs(y[:100]).max() > 0


# ----- music -----

def test_music_shorter_than_ten_seconds_is_made_ten_seconds_long_cut_and_faded(tmp_path, worker):
    w = ready(worker, ACE)
    (r,), _ = w.run([item(tmp_path, "a", "A calm solo piano melody.", dur_s=5.0, lyrics=None)])
    y, sr = sf.read(r["audio"]["uri"])
    assert (sr, y.shape) == (48000, (240000, 2))
    low = r["lowering"]
    assert low["applied"] == ["prompt"] and "dur_s" in low["approximated"] and "10 s" in low["approximated"]["dur_s"]
    assert low["native"]["duration"] == 10.0 and low["native"]["instrumental"] is True and low["native"]["lyrics"] == "[Instrumental]"
    assert abs(y[-1]).max() < 1e-3 and np.abs(y[-2400:-1200]).max() > 0  # the last 50 ms fade out


def test_music_with_lyrics_is_sung_in_their_language_and_as_long_as_asked(tmp_path, worker):
    w = ready(worker, ACE)
    (r,), _ = w.run([item(tmp_path, "a", "A warm folk song.", dur_s=12.5, lyrics="月亮出来了\n照在小河上")])
    y, sr = sf.read(r["audio"]["uri"])
    assert len(y) == 12.5 * 48000
    low = r["lowering"]
    assert low["applied"] == ["prompt", "lyrics", "dur_s"] and low["approximated"] == {}
    assert low["native"]["vocal_language"] == "zh" and low["native"]["instrumental"] is False
    assert low["native"]["plan"] == {"caption": "A warm folk song.", "vocal_language": "zh", "bpm": 90}


def test_music_longer_than_ten_minutes_fails(tmp_path, worker):
    w = ready(worker, ACE)
    (r,), _ = w.run([item(tmp_path, "a", dur_s=601)])
    assert r["error"]["code"] == "invalid" and r["error"]["data"]["most_s"] == 600


def test_the_language_of_sung_words_is_read_from_their_script_as_the_studio_reads_a_description():
    from kakapo.ops.bindings import written_in

    spec = importlib.util.spec_from_file_location("ace_worker_text", PLUGINS / ACE / "worker.py")
    sys.path.insert(0, str(PLUGINS / ACE))
    try:
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
    finally:
        sys.path.remove(str(PLUGINS / ACE))
    for text in ("la la", "月亮", "つきが", "달이 떴다", "Hello 世界"):
        assert w.written_in(text) == written_in(text), text
