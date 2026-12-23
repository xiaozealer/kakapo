"""Nemotron 3 Diarization, the model `kakapo diarize` and `kakapo speakers` run, as a bundled protocol-1 plugin
serving diarize/1. The worker is the shipped worker.py with a stand-in for the model
(tests/plugins_audio/nemotron_diarization_standin.py); no model is loaded."""
import importlib
import json
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo import models
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
ENTRY = ROOT / "tests" / "plugins_audio" / "nemotron_diarization_standin.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")

PID, OP = "nvidia.nemotron3-diarization", "diarize/1"
REPOS = {"mlx": "mlx-community/Nemotron-3-Diarization", "cuda": "nvidia/Nemotron-3-Diarization"}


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
        self.tmp = tmp_path / "run-tmp"
        self.tmp.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(ENTRY)], str(cwd), environ)
        reply, _, why = self.w.request("load", {"weights": {}, "cache": str(tmp_path), "tmp": str(self.tmp), "options": {}}, 60)
        assert reply and "result" in reply, why or reply
        self.settings = reply["result"]["settings"]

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


# ----- the manifest and the registry -----

def test_the_plugin_is_listed_under_diarize_on_both_backends():
    names = {m["name"] for m in models.CATALOGUE if m["id"] == "diarize"}
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        assert PID in [p.id for p in reg.serving("diarize")]
        assert PID in [p.id for p in reg.serving("diarize/1")]
        p = reg.get(PID)
        assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue["id"] == "diarize"
        assert p.variant.backend == backend and p.variant.name == backend and p.variant.env == "voxcpm"
        assert [(w.repo, w.store) for w in p.variant.weights] == [(REPOS[backend], "cache")]
        assert p.command("/env/python") == ["/env/python", str(PLUGINS / PID / "worker.py")]
        assert p.manifest.licence.verified is False and p.manifest.licence.commercial_use == "yes"
        assert names == {p.manifest.name}  # its row in the Models sheet is this plugin


def test_the_manifest_gives_what_the_contract_asks_of_diarize():
    raw = mf.tomllib.loads((PLUGINS / PID / "plugin.toml").read_text(encoding="utf-8"))
    op = next(o for o in raw["op"] if o["contract"] == OP)
    assert op["max_speakers"] == 8 and op["overlap"] is True
    sizes = {v["name"]: (v["weights"][0]["size_mb"], v["memory_gb"]) for v in raw["variant"]}
    want = {m["backend"]: (m["mb"], m["memory_gb"]) for m in models.CATALOGUE if m["id"] == "diarize"}
    assert sizes == want


# ----- the conformance kit -----

@pytest.mark.parametrize("variant", REPOS)
def test_the_diarizer_passes_the_kits_protocol_checks(tmp_path, monkeypatch, variant):
    """Every check of the kit, golden requests, a failing item and a cancel of diarize/1 included (the turns inside
    the kit's 2 s clip); the results themselves are checked below."""
    monkeypatch.setenv("VS_STANDIN_TURNS", "[[0.0, 1.2, 0], [1.0, 1.9, 1]]")
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    folder = tmp_path / PID
    shutil.copytree(PLUGINS / PID, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(ENTRY)!r}, run_name='__main__')\n", encoding="utf-8")
    report = vs.run(folder, python=sys.executable, variant=variant, timeout=60)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())
    monkeypatch.setenv("VS_STANDIN_TURNS", "[[0.0, 4.12, 0]]")  # a turn past the end of what it was given: a finding
    report = vs.run(folder, python=sys.executable, variant=variant, timeout=60)
    assert report.findings == ["outputs"] and "outside the 2.00 s it was given" in report.checks["outputs"].detail


# ----- diarize/1 -----

@pytest.mark.parametrize("variant", REPOS)
def test_load_uses_the_variants_build_and_repo_whatever_the_environment_says(worker, variant):
    # The host names the selected manifest variant, even when the ambient backend disagrees.
    other = "cuda" if variant == "mlx" else "mlx"
    w = worker(VS_VARIANT=variant, KAKAPO_BACKEND=other)
    assert w.settings == {"model": REPOS[variant], "threshold": 0.5, "rate": 16000}


def test_overlapping_turns_are_kept_and_speakers_go_by_speech(worker, tmp_path):
    w = worker()
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", 10.0), "max_speakers": None}])[0]
    assert res["ok"] and res["key"] == "k"
    assert res["turns"] == [{"start": 0.0, "end": 4.12, "speaker": "0"}, {"start": 3.8, "end": 9.5, "speaker": "1"},
                            {"start": 9.6, "end": 10.0, "speaker": "2"}]
    assert res["speakers"] == ["1", "0", "2"]  # 5.7 s, 4.12 s, 0.4 s
    assert res["flags"] == []


def test_turns_come_sorted_by_start(worker, tmp_path):
    w = worker(VS_STANDIN_TURNS=json.dumps([[5.0, 6.0, 1], [0.5, 2.0, 0], [1.5, 3.0, 1]]))
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", 7.0)}])[0]
    assert [t["start"] for t in res["turns"]] == [0.5, 1.5, 5.0]
    assert res["speakers"] == ["1", "0"]


def test_max_speakers_keeps_the_most_heard_and_labels_the_rest_other(worker, tmp_path):
    turns = [[0.0, 3.0, 0], [3.0, 8.0, 1], [8.0, 9.0, 2], [9.0, 9.5, 3], [9.5, 12.0, 0]]
    w = worker(VS_STANDIN_TURNS=json.dumps(turns))
    src = tone(tmp_path / "in.wav", 12.0)
    one, two, eight = w.results([{"key": "a", "audio": src, "max_speakers": 1}, {"key": "b", "audio": src, "max_speakers": 2},
                                 {"key": "c", "audio": src, "max_speakers": 8}])
    assert [t["speaker"] for t in one["turns"]] == ["0", "OTHER", "OTHER", "OTHER", "0"]
    assert one["speakers"] == ["0", "OTHER"]  # OTHER last, though it has more speech (6.5 s of several speakers, 5.5 s)
    assert [t["speaker"] for t in two["turns"]] == ["0", "1", "OTHER", "OTHER", "0"]
    assert two["speakers"] == ["0", "1", "OTHER"]
    assert eight["speakers"] == ["0", "1", "2", "3"] and "OTHER" not in {t["speaker"] for t in eight["turns"]}


def test_any_recording_reaches_the_model_as_16k_mono_and_the_copy_is_removed(worker, tmp_path):
    record = tmp_path / "given.jsonl"
    w = worker(VS_STANDIN_RECORD=str(record))
    src = tone(tmp_path / "stereo.wav", 3.0, sr=44100, channels=2)
    res = w.results([{"key": "k", "audio": "file://" + src}])[0]
    assert res["ok"] and res["turns"]
    given = [json.loads(x) for x in record.read_text().splitlines()]
    assert len(given) == 1
    assert (given[0]["rate"], given[0]["channels"], given[0]["frames"]) == (16000, 1, 48000)
    assert Path(given[0]["path"]).parent == w.tmp  # written in the run's temporary folder
    assert not Path(given[0]["path"]).exists() and list(w.tmp.iterdir()) == []


def test_silence_gives_no_turns_and_says_so(worker, tmp_path):
    w = worker()
    silent, empty = w.results([{"key": "a", "audio": tone(tmp_path / "silence.wav", 2.0, amp=0.0)},
                               {"key": "b", "audio": tone(tmp_path / "empty.wav", 0.0)}])
    for r in (silent, empty):
        assert r["ok"] and r["turns"] == [] and r["speakers"] == [] and r["flags"] == ["no_speech"]


def test_a_failing_item_fails_alone(worker, tmp_path):
    w = worker()
    src = tone(tmp_path / "in.wav", 10.0)
    junk = tmp_path / "junk.wav"
    junk.write_text("not audio")
    items = [{"key": "a", "audio": src}, {"key": "b"}, {"key": "c", "audio": str(tmp_path / "nothing.wav")},
             {"key": "d", "audio": str(junk)}, {"key": "e", "audio": src, "max_speakers": 0},
             {"key": "f", "audio": src, "max_speakers": "2"}, {"key": "g", "audio": src, "max_speakers": True},
             {"key": "h", "audio": src, "max_speakers": 1.5}, {"key": "i", "audio": "file://" + src, "max_speakers": 2}]
    res = w.results(items)
    assert [r["key"] for r in res] == [it["key"] for it in items]
    assert res[0]["ok"] and res[-1]["ok"] and res[-1]["speakers"] == ["1", "0", "OTHER"]
    for r in res[1:-1]:
        assert r["ok"] is False and r["error"]["code"] == "invalid", r
    assert res[2]["error"]["message"] == "The input audio file does not exist."
    assert res[3]["error"]["message"] == "The input audio could not be read."
    assert "max_speakers" in res[4]["error"]["message"]


def test_a_cancel_lands_between_recordings(worker, tmp_path):
    w = worker(VS_STANDIN_DELAY="0.3")
    src = tone(tmp_path / "in.wav", 10.0)
    rid, sent = w.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w.run([{"key": f"k{i}", "audio": src} for i in range(20)], cancel_once)
    assert reply["error"]["code"] == "cancelled" and len(reply["error"]["data"]["items"]) < 20
    assert list(w.tmp.iterdir()) == []
    res = w.results([{"key": "after", "audio": src}])[0]
    assert res["ok"] and res["speakers"] == ["1", "0", "2"]
