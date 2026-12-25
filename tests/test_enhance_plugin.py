"""DeepFilterNet 3, the bundled enhance/1 plugin (Clean Up a Recording). Two workers are run as the host runs a
plugin's, through the kit's fake host, and no model is loaded:
- the shipped worker.py with a stand-in for the model (tests/plugins_audio/deepfilternet3_standin.py): its reading,
  resampling to 48 kHz and back, windows, cross-fades, cancel and writing are what runs;
- the shipped worker.py whole, with a stand-in `df` package (tests/plugins_audio/fake_df/): its loading, the df.io it
  replaces, and its options are what runs."""
import ast
import importlib
import json
import math
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo import recipes
from kakapo.runtime import registry as rg

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGIN = "rikorose.deepfilternet3"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PLUGIN
STANDIN = ROOT / "tests" / "plugins_audio" / "deepfilternet3_standin.py"
FAKE_DF = ROOT / "tests" / "plugins_audio" / "fake_df"
OP = "enhance/1"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")


def tone(file, seconds=None, sr=48000, channels=1, frames=None, amp=0.4, subtype="PCM_16"):
    n = frames if frames is not None else int(round(seconds * sr))
    t = np.arange(n) / sr
    y = np.stack([amp * np.sin(2 * math.pi * 220.0 * (c + 1) * t) for c in range(channels)], axis=1).astype(np.float32)
    sf.write(str(file), y, sr, subtype=subtype)
    return str(file)


def model_folder(root, nested=True, checkpoint=True):
    """A weights folder as set-up leaves it: the zip's DeepFilterNet3/ folder with config.ini and checkpoints/."""
    d = Path(root) / "DeepFilterNet3" if nested else Path(root)
    (d / "checkpoints").mkdir(parents=True)
    (d / "config.ini").write_text("[df]\nsr = 48000\n")
    if checkpoint:
        (d / "checkpoints" / "model_120.ckpt.best").write_bytes(b"")
    return str(root)


class Worker:
    """A worker started as the host starts a plugin's: the stand-in entry, or the shipped worker.py with fake_df."""

    def __init__(self, tmp_path, entry=STANDIN, weights=None, options=None, env=None):
        environ = kit_host.environment()
        environ.update(env or {})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(entry)], str(cwd), environ)
        self.options = options or {}
        self.loaded, _, self.why = self.w.request("load", {"weights": weights or {}, "cache": str(tmp_path), "tmp": str(tmp_path),
                                                           "options": self.options}, 60)

    def run(self, items, on_progress=None, timeout=120):
        reply, progress, why = self.w.request("run", {"op": OP, "options": self.options, "items": items}, timeout, on_progress)
        assert reply is not None, why
        return reply, progress

    def results(self, items):
        reply, _ = self.run(items)
        assert "result" in reply, reply
        res = reply["result"]["items"]
        s = kit_schema.op_schema(OP)
        for r in res:
            assert kit_schema.validate(r, s, "#/$defs/result") == [], r
        return res

    def close(self):
        self.w.__exit__(None, None, None)
        assert not self.w.noise, self.w.noise
        assert not self.w.envelope_errors, self.w.envelope_errors


@pytest.fixture
def worker(tmp_path):
    made = []

    def start(**kw):
        w = Worker(tmp_path, **kw)
        made.append(w)
        return w

    yield start
    for w in made:
        w.close()


@pytest.fixture
def ready(worker):
    w = worker()
    assert w.loaded and "result" in w.loaded, w.why or w.loaded
    return w


def real(worker, tmp_path, **kw):
    """The shipped worker.py, with the stand-in df package on its path."""
    env = {"PYTHONPATH": os.pathsep.join([str(FAKE_DF), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep), **kw.pop("env", {})}
    return worker(entry=FOLDER / "worker.py", env=env, **kw)


# ----- the manifest, the registry and the folder -----

def test_the_plugin_serves_enhance_on_every_system():
    reg = rg.load(backend="mlx", platform="darwin-arm64", installed=False)
    assert reg.problems == []
    assert [p.id for p in reg.serving("enhance/1")] == [PLUGIN]
    p = reg.get(PLUGIN)
    assert p.source == "bundled" and p.manifest.protocol == 1 and not p.manifest.catalogue  # a row of its own under Models
    assert (p.variant.backend, p.variant.name, p.variant.env, p.variant.lock) == ("cpu", "cpu", "", "locks/cpu-py313.txt")
    assert p.command("/env/python") == ["/env/python", str(FOLDER / "worker.py")]
    lic = p.manifest.licence
    assert (lic.weights, lic.commercial_use, lic.outputs, lic.verified) == ("MIT OR Apache-2.0", "yes", "unrestricted", False)
    [w] = p.variant.weights
    [f] = w.files
    assert (w.source, f.path, f.unpack) == ("url", "DeepFilterNet3", "zip")
    assert f.url.startswith("https://github.com/Rikorose/DeepFilterNet/raw/") and f.url.endswith("/models/DeepFilterNet3.zip")
    for system in ("linux-x86_64", "windows-x86_64"):  # one lock for both, on the last Python its library is built for
        v = rg.load(backend="cuda", platform=system, installed=False).get(PLUGIN).variant
        assert (v.backend, v.python, v.lock, v.weights) == ("cpu", "3.11", "locks/cpu-py311.txt", p.variant.weights)


def test_the_op_keeps_the_input_rate_and_offers_its_two_options():
    o = rg.load(backend="mlx", platform="darwin-arm64", installed=False).get(PLUGIN).op("enhance")
    assert o.sample_rate is None and o.batch == 1  # files come out at the input's rate, not the model's 48 kHz
    assert set(o.options) == {"atten_lim_db", "post_filter"}


def test_the_clean_up_task_is_served_by_it():
    """Clean Up a Recording (recipes/improve.toml) is one enhance/1 step, which this plugin now serves on a Mac."""
    clean = next(it for it in recipes.load() if it["id"] == "clean-up")
    assert recipes.ops_of(clean) == [OP]
    v = recipes.view(clean, registry=rg.load(backend="mlx", platform="darwin-arm64", installed=False))
    assert v["available"] is True and v["missing"] is None


def test_the_licence_text_and_the_lock_are_in_the_folder():
    text = (FOLDER / "MODEL_LICENSE").read_text(encoding="utf-8")
    assert "The MIT License (MIT)" in text and "Apache License" in text and "All code and model weights in this repository" in text
    for name in ("cpu-py313.txt", "cpu-py311.txt"):
        lock = (FOLDER / "locks" / name).read_text(encoding="utf-8")
        for pin in ("deepfilternet==0.5.6", "deepfilterlib==0.5.6", "torch==2.15.0", "numpy==1.26.4"):
            assert pin in lock, pin
        assert "torchaudio" not in lock and "--hash=sha256:" in lock


def test_nothing_in_the_plugin_folder_imports_the_studio():
    for f in FOLDER.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not any(n == "kakapo" or n.startswith("kakapo.") for n in names), (f.name, names)


# ----- the conformance kit -----

def test_the_kits_checks_pass_with_the_stand_in(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    folder = tmp_path / PLUGIN
    shutil.copytree(FOLDER, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n", encoding="utf-8")
    report = vs.run(folder, python=sys.executable, timeout=60, weights={"main": model_folder(tmp_path / "w")})
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


def test_the_kits_checks_pass_with_the_shipped_worker_and_a_stand_in_df(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(FAKE_DF), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep))
    report = vs.run(FOLDER, python=sys.executable, timeout=60, weights={"main": model_folder(tmp_path / "w")})
    assert report.ok, report.text()


# ----- cleaning -----

def test_a_48k_mono_recording_is_cleaned_at_its_own_length(ready, tmp_path):
    src = tone(tmp_path / "in.wav", 5.0)
    [r] = ready.results([{"key": "a", "audio": src, "out": str(tmp_path / "out.wav")}])
    assert r["ok"] and r["flags"] == []
    a = r["audio"]
    assert (a["sample_rate"], a["channels"]) == (48000, 1)
    y, sr = sf.read(tmp_path / "out.wav", dtype="float32", always_2d=True)
    x, _ = sf.read(src, dtype="float32", always_2d=True)
    assert sf.info(str(tmp_path / "out.wav")).subtype == "PCM_24"
    assert y.shape == x.shape
    assert np.allclose(y, x * 0.5, atol=1e-3)  # windows cross-faded back into one: the stand-in's half everywhere


def test_another_rate_and_stereo_are_kept_exactly(ready, tmp_path):
    src = tone(tmp_path / "in.wav", frames=44100 * 3 + 7, sr=44100, channels=2)
    [r] = ready.results([{"key": "a", "audio": src, "out": str(tmp_path / "out.wav")}])
    assert r["ok"] and r["flags"] == ["resampled_for_model"]
    info = sf.info(str(tmp_path / "out.wav"))
    assert (info.samplerate, info.channels, info.frames) == (44100, 2, 44100 * 3 + 7)
    y, _ = sf.read(tmp_path / "out.wav", dtype="float32", always_2d=True)
    x, _ = sf.read(src, dtype="float32", always_2d=True)
    mid = slice(1000, -1000)  # resampling there and back blurs the very edges
    assert np.allclose(y[mid], x[mid] * 0.5, atol=0.01)


def test_a_float_wav_and_an_empty_one_are_cleaned(ready, tmp_path):
    f = tone(tmp_path / "f.wav", frames=16001, sr=16000, subtype="FLOAT")
    e = tone(tmp_path / "e.wav", frames=0, sr=22050)
    res = ready.results([{"key": "f", "audio": f, "out": str(tmp_path / "f_out.wav")},
                         {"key": "e", "audio": e, "out": str(tmp_path / "e_out.wav")}])
    assert all(r["ok"] for r in res), res
    assert sf.info(str(tmp_path / "f_out.wav")).frames == 16001
    assert (sf.info(str(tmp_path / "e_out.wav")).frames, res[1]["audio"]["dur"]) == (0, 0)


def test_a_missing_recording_or_output_fails_alone(ready, tmp_path):
    good = tone(tmp_path / "in.wav", 1.0)
    res = ready.results([{"key": "gone", "audio": str(tmp_path / "nope.wav"), "out": str(tmp_path / "a.wav")},
                         {"key": "no-out", "audio": good},
                         {"key": "ok", "audio": good, "out": str(tmp_path / "b.wav")}])
    assert [r["ok"] for r in res] == [False, False, True]
    assert {r["error"]["code"] for r in res[:2]} == {"invalid"}
    assert not (tmp_path / "a.wav").exists()


def test_a_run_is_cancelled_between_windows_and_the_worker_serves_after(tmp_path, worker):
    w = worker(env={"VS_STANDIN_DELAY": "0.3"})
    src = tone(tmp_path / "long.wav", 12.0)  # several 2-second windows
    rid, sent = w.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w.run([{"key": "long", "audio": src, "out": str(tmp_path / "out.wav")}], cancel_once)
    assert reply["error"]["code"] == "cancelled"
    assert not (tmp_path / "out.wav").exists() and not list(tmp_path.glob("out.wav*"))
    short = tone(tmp_path / "short.wav", 0.5)
    assert w.results([{"key": "after", "audio": short, "out": str(tmp_path / "after.wav")}])[0]["ok"]


# ----- loading, with the shipped worker and a stand-in df package -----

def test_the_worker_loads_the_unpacked_folder_without_torchaudio(tmp_path, worker):
    pytest.importorskip("torch")
    log = tmp_path / "df.log"
    w = real(worker, tmp_path, weights={"main": model_folder(tmp_path / "w")}, env={"VS_FAKE_DF_LOG": str(log)})
    assert w.loaded and "result" in w.loaded, w.why or w.loaded
    settings = w.loaded["result"]["settings"] if "settings" in w.loaded["result"] else w.loaded["result"]
    assert json.dumps(settings).find("DeepFilterNet3") >= 0
    [asked] = [json.loads(x) for x in log.read_text().splitlines()]
    assert asked == {"folder": str(tmp_path / "w" / "DeepFilterNet3"), "post_filter": False, "log_level": "WARNING", "log_file": None}
    src = tone(tmp_path / "in.wav", 1.0)
    [r] = w.results([{"key": "a", "audio": src, "out": str(tmp_path / "out.wav")}])
    y, _ = sf.read(tmp_path / "out.wav", dtype="float32")
    x, _ = sf.read(src, dtype="float32")
    assert r["ok"] and np.allclose(y, x * 0.25, atol=1e-3)


def test_the_options_reach_the_model(tmp_path, worker):
    pytest.importorskip("torch")
    log = tmp_path / "df.log"
    w = real(worker, tmp_path, weights={"main": model_folder(tmp_path / "w", nested=False)}, env={"VS_FAKE_DF_LOG": str(log)},
             options={"atten_lim_db": 6.0, "post_filter": True})
    assert w.loaded and "result" in w.loaded, w.why or w.loaded
    assert json.loads(log.read_text())["post_filter"] is True and json.loads(log.read_text())["folder"] == str(tmp_path / "w")
    src = tone(tmp_path / "in.wav", 1.0)
    w.results([{"key": "a", "audio": src, "out": str(tmp_path / "out.wav")}])
    y, _ = sf.read(tmp_path / "out.wav", dtype="float32")
    x, _ = sf.read(src, dtype="float32")
    assert np.allclose(y, x * 10 ** (-6 / 20), atol=1e-3)  # at most 6 dB taken out


@pytest.mark.parametrize("case, words", [("none", "set the model up under Models"), ("empty", "the checkpoint in checkpoints/"),
                                         ("exit", "checkpoint could not be loaded"), ("rate", "not DeepFilterNet3's 48 kHz")])
def test_a_load_that_cannot_work_fails_in_a_sentence(tmp_path, worker, case, words):
    pytest.importorskip("torch")
    weights = {} if case == "none" else {"main": model_folder(tmp_path / "w", checkpoint=case != "empty")}
    env = {"VS_FAKE_DF_EXIT": "1"} if case == "exit" else {"VS_FAKE_DF_SR": "16000"} if case == "rate" else {}
    w = real(worker, tmp_path, weights=weights, env=env)
    assert w.loaded is not None and "error" in w.loaded, w.loaded
    assert w.loaded["error"]["code"] == "failed" and words in w.loaded["error"]["message"], w.loaded
