"""UTMOS22, the quality score speech_models.load_utmos gives, as a bundled protocol-1 plugin serving score_quality/1.
The worker is the shipped worker.py with a stand-in for the model (tests/plugins_audio/utmos22_standin.py): its own
search for the code and checkpoint in a hub cache, its reading of the clip and its limits are what runs. No model is
loaded."""
import ast
import importlib
import importlib.util
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo.runtime import registry as rg

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGIN = "sarulab.utmos22-strong"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PLUGIN
STANDIN = ROOT / "tests" / "plugins_audio" / "utmos22_standin.py"
OP = "score_quality/1"
CODE, CHECKPOINT = "tarepan_SpeechMOS_v1.2.0", "utmos22_strong_step7459_v1.pt"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")


def standin_score(y):
    """What the stand-in model gives 16 kHz mono samples (tests/plugins_audio/utmos22_standin.py)."""
    return 1.0 + len(y) / 16000 / 10 + (float(np.abs(y).max()) if len(y) else 0.0)


def tone(file, seconds, sr=16000, channels=1, amp=0.3):
    t = np.arange(int(round(seconds * sr))) / sr
    y = np.stack([amp * np.sin(2 * math.pi * 220.0 * (c + 1) * t) for c in range(channels)], axis=1).astype(np.float32)
    sf.write(str(file), y, sr, subtype="PCM_16")
    return str(file)


def heard(file):
    """The clip as the worker and speech_models.Scorer read it."""
    import librosa

    return librosa.load(str(file), sr=16000, mono=True)[0]


def hub(folder):
    """A hub cache as torch.hub leaves it after loading the model: its code folder and its checkpoint (empty here)."""
    (folder / CODE).mkdir(parents=True)
    (folder / CODE / "hubconf.py").write_text("")
    (folder / "checkpoints").mkdir()
    (folder / "checkpoints" / CHECKPOINT).write_bytes(b"")
    return folder


class Worker:
    """The stand-in worker started as the host starts a plugin's, through the kit's fake host."""

    def __init__(self, tmp_path, weights=None, env=None):
        environ = kit_host.environment()
        environ.update({"KAKAPO_DEVICE": "cpu", "TORCH_HOME": str(tmp_path / "torch")})
        environ.update(env or {})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(STANDIN)], str(cwd), environ)
        self.loaded, _, self.why = self.w.request("load", {"weights": weights or {}, "cache": str(tmp_path), "tmp": str(tmp_path), "options": {}}, 60)

    def run(self, items, on_progress=None, timeout=120):
        reply, progress, why = self.w.request("run", {"op": OP, "options": {}, "items": items}, timeout, on_progress)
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
def ready(tmp_path, worker):
    """A worker that found the model in the studio's hub cache (TORCH_HOME/hub)."""
    hub(tmp_path / "torch" / "hub")
    w = worker()
    assert w.loaded and "result" in w.loaded, w.why or w.loaded
    return w


# ----- the manifest, the registry and the folder -----

def test_the_plugin_answers_the_quality_step_on_both_backends():
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        assert [p.id for p in reg.serving("score_quality/1")] == [PLUGIN]
        p = reg.get(PLUGIN)
        assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue == {"id": "quality", "task": "listening", "order": 85}
        assert p.variant.backend == backend and p.variant.name == backend and p.variant.env == ("main" if backend == "mlx" else "pipeline") and not p.variant.lock
        assert p.command("/env/python") == ["/env/python", str(FOLDER / "worker.py")]
        assert p.manifest.licence.verified is False
        # torch.hub's two files, which set-up fetches by address into PyTorch's hub cache, laid out as torch.hub lays them out
        assert [(w.source, w.store, w.size_mb) for w in p.variant.weights] == [("url", "torch_hub", 411.1)]
        files = p.variant.weights[0].files
        assert [f.path for f in files] == ["tarepan_SpeechMOS_v1.2.0", f"checkpoints/{CHECKPOINT}"]
        assert [f.unpack for f in files] == ["zip", ""] and all(f.url.startswith("https://github.com/tarepan/SpeechMOS/") for f in files)


def test_the_op_says_the_models_scale_measure_and_rate():
    o = rg.load(backend="mlx", installed=False).get(PLUGIN).op("score_quality")
    assert (o.scale.lowest, o.scale.highest, o.scale.better) == (1, 5, "higher")
    assert o.measure == "utmos22-strong" and o.sample_rate == 16000 and o.batch == 1
    assert o.max_s is None  # the model hears a clip of any length whole, as the direct call does


def test_nothing_in_the_plugin_folder_imports_the_studio():
    for f in FOLDER.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not any(n == "kakapo" or n.startswith("kakapo.") for n in names), (f.name, names)


def test_the_worker_looks_where_torch_hub_keeps_the_model():
    sys.path.insert(0, str(FOLDER))
    try:
        spec = importlib.util.spec_from_file_location("utmos_worker_for_test", FOLDER / "worker.py")
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
    finally:
        sys.path.remove(str(FOLDER))
    assert (w.CODE, w.CHECKPOINT, w.ENTRY, w.SR) == (CODE, CHECKPOINT, "utmos22_strong", 16000)
    assert "torch.hub.load" not in (ROOT / "src" / "kakapo" / "speech_models.py").read_text(encoding="utf-8")  # the worker is the only place it loads


# ----- the conformance kit -----

def test_the_kits_protocol_checks_pass(tmp_path, monkeypatch):
    """Every check of the kit, golden requests, a failing item and a cancel of score_quality/1 included; the model is
    given as a weights folder laid out as a hub cache."""
    monkeypatch.setenv("KAKAPO_DEVICE", "cpu")
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    folder = tmp_path / PLUGIN
    shutil.copytree(FOLDER, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n", encoding="utf-8")
    report = vs.run(folder, python=sys.executable, timeout=60, weights={"main": str(hub(tmp_path / "w"))})
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- loading -----

def test_without_the_model_in_the_hub_cache_the_load_fails_and_says_where_it_looked(tmp_path, worker):
    w = worker()
    assert w.loaded and "error" in w.loaded, w.loaded
    message = w.loaded["error"]["message"]
    assert CODE in message and CHECKPOINT in message and str(tmp_path / "torch" / "hub") in message


def test_a_hub_with_only_the_code_is_not_enough(tmp_path, worker):
    (tmp_path / "torch" / "hub" / CODE).mkdir(parents=True)
    (tmp_path / "torch" / "hub" / CODE / "hubconf.py").write_text("")
    assert "error" in worker().loaded


def test_the_weights_folder_the_host_gives_is_looked_in_first(tmp_path, worker):
    w = worker(weights={"main": str(hub(tmp_path / "given"))})
    assert "result" in w.loaded, w.loaded


# ----- score_quality/1 -----

def test_a_clip_gets_the_score_of_its_samples_read_at_16_khz_mono(ready, tmp_path):
    src = tone(tmp_path / "in.wav", 2.5, sr=44100, channels=2)
    res = ready.results([{"key": "k", "audio": src}])[0]
    assert res["ok"] and res["key"] == "k" and res["flags"] == []
    assert res["score"] == standin_score(heard(src))


def test_a_long_clip_is_heard_whole(ready, tmp_path):
    res = ready.results([{"key": "long", "audio": tone(tmp_path / "long.wav", 45.0)}])[0]
    assert res["score"] == standin_score(heard(tmp_path / "long.wav")) and res["flags"] == []


def test_a_float_clip_is_scored_on_exactly_its_samples(ready, tmp_path):
    """speech_models.PluginUTMOS hands the worker a 32-bit float WAV: the samples arrive as they were."""
    y = (np.random.default_rng(1).standard_normal(16000) * 0.2).astype(np.float32)
    sf.write(str(tmp_path / "f.wav"), y, 16000, subtype="FLOAT")
    assert ready.results([{"key": "f", "audio": str(tmp_path / "f.wav")}])[0]["score"] == standin_score(y)


def test_start_and_end_pick_the_part_heard(ready, tmp_path):
    src = tone(tmp_path / "in.wav", 4.0)
    res = ready.results([{"key": "p", "audio": src, "start": 1.0, "end": 2.5}])[0]
    assert res["score"] == standin_score(heard(src)[16000:40000])


def test_silence_is_scored_and_a_part_too_short_for_the_model_fails(ready, tmp_path):
    empty = tmp_path / "empty.wav"
    sf.write(str(empty), np.zeros((0, 1), dtype=np.float32), 16000, subtype="PCM_16")
    silent, short, nothing, just = ready.results([
        {"key": "s", "audio": tone(tmp_path / "silent.wav", 2.0, amp=0.0)}, {"key": "t", "audio": tone(tmp_path / "t.wav", 0.02)},
        {"key": "e", "audio": str(empty)}, {"key": "j", "audio": tone(tmp_path / "j.wav", 0.025)}])
    assert silent["ok"] and silent["score"] == standin_score(np.zeros(32000))
    for res in (short, nothing):
        assert res["ok"] is False and res["error"]["code"] == "invalid" and res["error"]["data"]["reason"] == "too_short", res
    assert just["ok"]  # 400 samples: the model's first frame


def test_a_failing_item_fails_alone(ready, tmp_path):
    src = tone(tmp_path / "in.wav", 1.5)
    junk = tmp_path / "junk.wav"
    junk.write_text("not audio")
    good, no_audio, missing, unreadable, good2 = ready.results([
        {"key": "a", "audio": src}, {"key": "b"}, {"key": "c", "audio": str(tmp_path / "nothing.wav")},
        {"key": "d", "audio": str(junk)}, {"key": "e", "audio": "file://" + src}])
    assert good["ok"] and good2["ok"] and good2["score"] == good["score"]
    for res, message in ((no_audio, "The item has no audio."), (missing, "The input audio file does not exist."),
                         (unreadable, "The input audio could not be read.")):
        assert res["ok"] is False and res["error"]["code"] == "invalid" and res["error"]["message"] == message, res


def test_a_run_is_cancelled_between_clips_and_the_worker_serves_after(tmp_path, worker):
    hub(tmp_path / "torch" / "hub")
    w = worker(env={"VS_STANDIN_DELAY": "0.5"})
    items = [{"key": f"c{i}", "audio": tone(tmp_path / f"c{i}.wav", 1.0)} for i in range(4)]
    rid, sent = w.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w.run(items, cancel_once)
    assert reply["error"]["code"] == "cancelled"
    assert len(reply["error"]["data"]["items"]) < len(items)
    assert w.results([{"key": "after", "audio": items[0]["audio"]}])[0]["ok"]
