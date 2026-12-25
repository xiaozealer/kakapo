"""MERaLiON-SER, the model kakapo/emotion.py runs for the voice bank's moods, as a bundled protocol-1 plugin serving
emotion/1. The worker is the shipped worker.py with a stand-in for EmotionModel (tests/plugins_audio/meralion_ser_standin.py);
no model is loaded."""
import importlib
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo import emotion, models
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGIN = "astar.meralion-ser"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PLUGIN
STANDIN = ROOT / "tests" / "plugins_audio" / "meralion_ser_standin.py"
OP = "emotion/1"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")


def tone(file, seconds, sr=16000, channels=1, amp=0.3):
    t = np.arange(int(round(seconds * sr))) / sr
    y = np.stack([amp * np.sin(2 * math.pi * 220.0 * (c + 1) * t) for c in range(channels)], axis=1).astype(np.float32)
    sf.write(str(file), y, sr, subtype="PCM_16")
    return str(file)


class Worker:
    """The stand-in worker started as the host starts a plugin's, through the kit's fake host."""

    def __init__(self, tmp_path, env=None):
        environ = kit_host.environment()
        environ.update(env or {})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(STANDIN)], str(cwd), environ)
        reply, _, why = self.w.request("load", {"weights": {}, "cache": str(tmp_path), "tmp": str(tmp_path), "options": {}}, 60)
        assert reply and "result" in reply, why or reply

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

    def start(**env):
        w = Worker(tmp_path, env)
        made.append(w)
        return w

    yield start
    for w in made:
        w.close()


def check_scores(res):
    assert res["ok"], res
    assert list(res["scores"]) == emotion.LABELS
    assert all(isinstance(v, float) and 0.0 <= v <= 1.0 for v in res["scores"].values())
    assert abs(sum(res["scores"].values()) - 1.0) < 0.01


# ----- the manifest and the registry -----

def test_the_plugin_is_listed_under_emotion_on_both_backends():
    entry = next(e for e in models.CATALOGUE if e["id"] == "emotion")
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        assert PLUGIN in [p.id for p in reg.serving("emotion")]
        assert PLUGIN in [p.id for p in reg.serving("emotion/1")]
        p = reg.get(PLUGIN)
        assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue["id"] == "emotion"
        assert p.variant.backend == backend and p.variant.name == backend and p.variant.env == ("main" if backend == "mlx" else "pipeline")
        assert p.command("/env/python") == ["/env/python", str(FOLDER / "worker.py")]
        assert p.manifest.licence.verified is False
        assert (entry["plugin"], entry["name"]) == (PLUGIN, p.manifest.name)  # its row in the Models sheet is this plugin
        assert [(w.repo, w.store, w.size_mb) for w in p.variant.weights] == [("MERaLiON/MERaLiON-SER-v1", "cache", entry["mb"])]
        assert p.variant.memory_gb == entry["memory_gb"]


def test_the_op_lists_the_models_labels_and_window():
    op = mf.tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["op"]
    assert len(op) == 1 and op[0]["contract"] == OP
    assert op[0]["labels"] == emotion.LABELS
    assert op[0]["max_s"] == 30 and op[0]["batch"] == 1


# ----- the conformance kit -----

def test_the_kits_protocol_checks_pass(tmp_path, monkeypatch):
    """Every check of the kit, golden requests, a failing item and a cancel of emotion/1 included."""
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    folder = tmp_path / PLUGIN
    shutil.copytree(FOLDER, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n", encoding="utf-8")
    report = vs.run(folder, python=sys.executable, timeout=60)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- emotion/1 -----

def test_a_clip_gets_a_score_for_each_label(worker, tmp_path):
    w = worker()
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", 12.0, sr=44100, channels=2)}])[0]
    check_scores(res)
    assert res["key"] == "k" and res["flags"] == []
    assert res["scores"]["neutral"] == round(12 / 60, 3)  # the whole clip was heard, read at 16 kHz mono


def test_a_long_clip_is_scored_on_its_first_30_seconds_and_flagged(worker, tmp_path):
    w = worker()
    long, exact = w.results([{"key": "long", "audio": tone(tmp_path / "long.wav", 45.0, sr=22050)},
                             {"key": "exact", "audio": tone(tmp_path / "exact.wav", 30.0)}])
    check_scores(long)
    assert long["flags"] == ["truncated"] and long["scores"]["neutral"] == 0.5  # 30 s heard of 45
    check_scores(exact)
    assert exact["flags"] == [] and exact["scores"]["neutral"] == 0.5
    assert not list(tmp_path.glob("tmp*.wav"))  # the cut, written in the host's tmp folder, is removed


def test_silent_and_empty_clips_are_still_scored(worker, tmp_path):
    w = worker()
    empty = tmp_path / "empty.wav"
    sf.write(str(empty), np.zeros((0, 1), dtype=np.float32), 16000, subtype="PCM_16")
    silent, nothing = w.results([{"key": "s", "audio": tone(tmp_path / "silent.wav", 2.0, amp=0.0)}, {"key": "e", "audio": str(empty)}])
    for res in (silent, nothing):
        check_scores(res)
        assert res["flags"] == []


def test_several_clips_in_one_run_each_get_their_own_result(worker, tmp_path):
    w = worker()
    items = [{"key": f"c{s}", "audio": tone(tmp_path / f"c{s}.wav", float(s))} for s in (3, 6, 9)]
    items[1]["audio"] = "file://" + items[1]["audio"]
    res = w.results(items)
    assert [r["key"] for r in res] == ["c3", "c6", "c9"]
    for r, s in zip(res, (3, 6, 9)):
        check_scores(r)
        assert r["scores"]["neutral"] == round(s / 60, 3)


def test_a_failing_item_fails_alone(worker, tmp_path):
    w = worker()
    src = tone(tmp_path / "in.wav", 1.5)
    junk = tmp_path / "junk.wav"
    junk.write_text("not audio")
    good, no_audio, missing, unreadable, good2 = w.results([
        {"key": "a", "audio": src}, {"key": "b"}, {"key": "c", "audio": str(tmp_path / "nothing.wav")},
        {"key": "d", "audio": str(junk)}, {"key": "e", "audio": "file://" + src}])
    check_scores(good)
    assert good2["ok"] and good2["scores"] == good["scores"]
    for res, message in ((no_audio, "The item has no audio."), (missing, "The input audio file does not exist."),
                         (unreadable, "The input audio could not be read.")):
        assert res["ok"] is False and res["error"]["code"] == "invalid" and res["error"]["message"] == message, res


def test_a_run_is_cancelled_between_clips_and_the_worker_serves_after(worker, tmp_path):
    w = worker(VS_STANDIN_DELAY="0.5")
    items = [{"key": f"c{i}", "audio": tone(tmp_path / f"c{i}.wav", 1.0)} for i in range(4)]
    rid, sent = w.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w.run(items, cancel_once)
    assert reply["error"]["code"] == "cancelled"
    assert len(reply["error"]["data"]["items"]) < len(items)
    res = w.results([{"key": "after", "audio": items[0]["audio"]}])[0]
    check_scores(res)
