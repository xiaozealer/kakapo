"""The models the pipeline already runs, as bundled protocol-1 plugins: the vocal Mel-Band RoFormer (separate/1), Qwen3-ASR
and Paraformer-zh (transcribe/1). Every worker is the shipped worker.py with a stand-in for its model
(tests/plugins_audio/); no model is loaded. The enhance/1 plugin, DeepFilterNet 3, has tests of its own
(tests/test_enhance_plugin.py)."""
import importlib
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
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
ENTRIES = ROOT / "tests" / "plugins_audio"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit = importlib.import_module("vs_conformance.kit")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")

SEPARATOR, QWEN, PARAFORMER = "kimberleyjensen.mel-band-roformer", "qwen.qwen3-asr", "funasr.paraformer-zh"
STANDIN = {SEPARATOR: "separate_standin.py", QWEN: "qwen3_asr_standin.py", PARAFORMER: "paraformer_standin.py"}
OPS_OF = {SEPARATOR: "separate/1", QWEN: "transcribe/1", PARAFORMER: "transcribe/1"}


def kit_folder(tmp_path, plugin_id):
    """A copy of the plugin folder whose worker.py runs the stand-in entry, so the kit starts it as the host would."""
    folder = tmp_path / plugin_id
    shutil.copytree(PLUGINS / plugin_id, folder)
    (folder / "worker.py").write_text(
        f"import runpy\nrunpy.run_path({str(ENTRIES / STANDIN[plugin_id])!r}, run_name='__main__')\n", encoding="utf-8")
    return folder


def tone(file, seconds=None, sr=44100, channels=1, frames=None, freq=220.0, amp=0.3):
    n = frames if frames is not None else int(round(seconds * sr))
    t = np.arange(n) / sr
    y = np.stack([amp * np.sin(2 * math.pi * freq * (c + 1) * t) for c in range(channels)], axis=1).astype(np.float32)
    sf.write(str(file), y, sr, subtype="PCM_16")
    return str(file)


class Worker:
    """A stand-in worker started as the host starts a plugin's, through the kit's fake host."""

    def __init__(self, plugin_id, tmp_path, env=None):
        environ = kit_host.environment()
        environ.update(env or {})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(ENTRIES / STANDIN[plugin_id])], str(cwd), environ)
        self.op = OPS_OF[plugin_id]
        reply, _, why = self.w.request("load", {"weights": {}, "cache": str(tmp_path), "tmp": str(tmp_path), "options": {}}, 60)
        assert reply and "result" in reply, why or reply

    def run(self, items, on_progress=None, timeout=120):
        reply, progress, why = self.w.request("run", {"op": self.op, "options": {}, "items": items}, timeout, on_progress)
        assert reply is not None, why
        return reply, progress

    def results(self, items):
        reply, _ = self.run(items)
        assert "result" in reply, reply
        res = reply["result"]["items"]
        s = kit_schema.op_schema(self.op)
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

    def start(plugin_id, **env):
        w = Worker(plugin_id, tmp_path, env)
        made.append(w)
        return w

    yield start
    for w in made:
        w.close()


# ----- the manifests and the registry -----

def test_each_plugin_is_listed_under_its_operation():
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        assert SEPARATOR in [p.id for p in reg.serving("separate")]
        assert SEPARATOR in [p.id for p in reg.serving("separate/1")]
        assert {QWEN, PARAFORMER} <= {p.id for p in reg.serving("transcribe")}
        assert {p.id for p in reg.serving("enhance")} <= {"rikorose.deepfilternet3"}  # DeepFilterNet 3, where its variant runs
        for pid, env, short in ((SEPARATOR, "separate", "music-removal"), (QWEN, "voxcpm", "asr"), (PARAFORMER, "main" if backend == "mlx" else "pipeline", "recognition")):
            p = reg.get(pid)
            assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue["id"] == short  # its row in the Models sheet
            assert p.variant.backend == backend and p.variant.name == backend and p.variant.env == env
            assert p.command("/env/python") == ["/env/python", str(PLUGINS / pid / "worker.py")]
            assert p.manifest.licence.verified is False


def test_tasks_name_the_new_operation():
    assert rg.TASKS["enhance"] == "cleaning"
    assert rg.TASKS["separate"] == "cleaning" and rg.TASKS["transcribe"] == "listening"


def test_the_schemas_accept_the_contracts_examples():
    t = kit_schema.op_schema("transcribe/1")
    assert kit_schema.validate({"key": "k", "audio": "/abs/in.wav", "lang": None, "words": True, "speakers": False}, t, "#/$defs/item") == []
    ok = {"ok": True, "key": "k", "lang": "en", "segments": [{"id": "s1", "start": 0.0, "end": 2.4, "text": "Hello", "speaker": None,
                                                              "words": [{"start": 0.0, "end": 0.31, "text": "Hello"}]}]}
    assert kit_schema.validate(ok, t, "#/$defs/result") == []
    assert kit_schema.validate({**ok, "segments": [{"id": "s1", "start": 0, "end": 1, "text": "x"}]}, t, "#/$defs/result") != []
    e = kit_schema.op_schema("enhance/1")
    assert kit_schema.validate({"key": "k", "audio": "/abs/in.wav", "out": "/abs/out.wav"}, e, "#/$defs/item") == []
    assert kit_schema.validate({"ok": True, "key": "k", "audio": {"uri": "/abs/out.wav", "sample_rate": 48000, "channels": 1, "dur": 2.0}},
                               e, "#/$defs/result") == []
    assert kit_schema.validate({"key": "k", "audio": "/abs/in.wav"}, e, "#/$defs/item") != []


# ----- the conformance kit -----

def run_kit(folder, monkeypatch):
    """The kit on a plugin folder: golden requests, a failing item and a cancel on every operation it serves."""
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    return vs.run(folder, python=sys.executable, timeout=60)


def test_the_separator_passes_every_check_of_the_kit(tmp_path, monkeypatch):
    report = run_kit(kit_folder(tmp_path, SEPARATOR), monkeypatch)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close",
                 "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


@pytest.mark.parametrize("plugin_id", [QWEN, PARAFORMER])
def test_the_transcribers_pass_the_kits_protocol_checks(tmp_path, monkeypatch, plugin_id):
    report = run_kit(kit_folder(tmp_path, plugin_id), monkeypatch)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- separate/1: stems exactly as long as the input -----

@pytest.mark.parametrize("sr,channels,frames", [
    (44100, 1, 4411),        # short, odd, mono
    (44100, 2, 88201),       # the kit's odd stereo length
    (22050, 1, 7001),        # resampled for the model and back
    (48000, 2, 490001),      # long (several windows), resampled, odd
    (16000, 1, 1),           # one frame
])
def test_stems_keep_the_inputs_length_rate_and_channels(worker, tmp_path, sr, channels, frames):
    w = worker(SEPARATOR)
    src = tone(tmp_path / "in.wav", sr=sr, channels=channels, frames=frames)
    item = {"key": "k", "audio": src, "stems": ["speech", "music"],
            "out": {"speech": str(tmp_path / "speech.wav"), "music": "file://" + str(tmp_path / "music.wav")}}
    res = w.results([item])[0]
    assert res["ok"] and res["key"] == "k", res
    x, _ = sf.read(src, dtype="float32", always_2d=True)
    stems = {}
    for s in ("speech", "music"):
        y, got_sr = sf.read(str(tmp_path / f"{s}.wav"), dtype="float32", always_2d=True)
        assert (len(y), got_sr, y.shape[1]) == (frames, sr, channels), s
        facts = res["stems"][s]
        assert (facts["sample_rate"], facts["channels"]) == (sr, channels)
        assert abs(facts["dur"] - frames / sr) < 1e-3
        stems[s] = y
    assert res["stems"]["music"]["uri"].startswith("file://")
    assert np.max(np.abs(stems["speech"] + stems["music"] - x)) < 1e-3  # music is the input minus speech
    if frames > 1000:  # the stand-in's voice is half the input, through resampling and cross-fades
        inner = slice(frames // 10, frames - frames // 10)
        assert np.max(np.abs(stems["speech"][inner] - 0.5 * x[inner])) < 0.01
    assert "music_is_input_minus_speech" in res["flags"]
    assert ("resampled_for_model" in res["flags"]) == (sr != 44100)
    assert ("mono_doubled_for_model" in res["flags"]) == (channels == 1)
    assert not list(tmp_path.glob("*.part"))


def test_more_than_two_channels_become_stereo_and_say_so(worker, tmp_path):
    w = worker(SEPARATOR)
    src = tone(tmp_path / "in.wav", sr=44100, channels=3, frames=12345)
    res = w.results([{"key": "k", "audio": src, "stems": ["speech", "music"],
                      "out": {"speech": str(tmp_path / "s.wav"), "music": str(tmp_path / "m.wav")}}])[0]
    assert res["ok"] and "downmixed_to_stereo" in res["flags"]
    for s in ("s", "m"):
        info = sf.info(str(tmp_path / f"{s}.wav"))
        assert (info.frames, info.channels, info.samplerate) == (12345, 2, 44100)


def test_one_stem_asked_for_and_stems_the_model_cannot_make(worker, tmp_path):
    w = worker(SEPARATOR)
    src = tone(tmp_path / "in.wav", sr=44100, channels=2, frames=5000)
    only, other, missing_file = w.results([
        {"key": "a", "audio": src, "stems": ["speech"], "out": {"speech": str(tmp_path / "only.wav")}},
        {"key": "b", "audio": src, "stems": ["other"], "out": {"other": str(tmp_path / "other.wav")}},
        {"key": "c", "audio": str(tmp_path / "nothing.wav"), "stems": ["speech"], "out": {"speech": str(tmp_path / "c.wav")}}])
    assert only["ok"] and list(only["stems"]) == ["speech"] and not (tmp_path / "music.wav").exists()
    assert other["error"]["code"] == "unsupported" and not (tmp_path / "other.wav").exists()
    assert missing_file["error"]["code"] == "invalid"


def test_a_long_input_is_cancelled_between_windows_and_leaves_no_files(worker, tmp_path):
    w = worker(SEPARATOR, VS_STANDIN_DELAY="0.2")
    src = tone(tmp_path / "long.wav", seconds=30.0, sr=44100, channels=2)  # 17 windows of 2 s
    out = {"speech": str(tmp_path / "speech.wav"), "music": str(tmp_path / "music.wav")}
    rid, sent, fracs = w.w.next_id, [], []

    def cancel_once(p):
        fracs.append(p.get("frac"))
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, progress = w.run([{"key": "long", "audio": src, "stems": ["speech", "music"], "out": out}], cancel_once)
    assert reply["error"]["code"] == "cancelled" and reply["error"]["data"]["items"] == []
    assert any("separating 1/" in (p.get("stage") or "") for p in progress)
    assert len(fracs) < 5  # it stopped at the next window, not at the end
    assert not any(Path(p).exists() for p in out.values()) and not list(tmp_path.glob("*.part"))
    res = w.results([{"key": "after", "audio": tone(tmp_path / "short.wav", sr=44100, channels=2, frames=999),
                      "stems": ["speech"], "out": {"speech": str(tmp_path / "after.wav")}}])[0]
    assert res["ok"] and sf.info(str(tmp_path / "after.wav")).frames == 999


# ----- transcribe/1: the shape of a transcript -----

def check_transcript(res, dur):
    assert res["ok"], res
    prev_end = 0.0
    for i, seg in enumerate(res["segments"]):
        assert seg["id"] == f"s{i + 1}" and seg["speaker"] is None and seg["text"].strip()
        assert 0 <= seg["start"] <= seg["end"] <= dur + 1e-6
        assert seg["start"] >= prev_end - 1e-6
        prev_end = seg["end"]
        for word in seg["words"]:
            assert 0 <= word["start"] <= word["end"] <= dur + 1e-6 and word["text"].strip()


def test_qwen_gives_clauses_with_the_aligners_word_times(worker, tmp_path):
    w = worker(QWEN)
    src = tone(tmp_path / "in.wav", seconds=4.0, sr=24000, channels=2)
    res = w.results([{"key": "k", "audio": src, "lang": None, "words": True, "speakers": False}])[0]
    check_transcript(res, 4.0)
    assert res["lang"] == "en"
    assert [s["text"] for s in res["segments"]] == ["Hello there,", "this is a test.", "Is it working?", "Yes."]
    words = [x["text"] for s in res["segments"] for x in s["words"]]
    assert words == ["Hello", "there", "this", "is", "a", "test", "Is", "it", "working", "Yes"]
    step = 4.0 / 10  # the stand-in aligner's times, carried through unchanged
    first = res["segments"][0]["words"][0]
    assert (first["start"], first["end"]) == (0.0, round(0.8 * step, 3))
    assert res["segments"][0]["start"] == 0.0 and res["segments"][-1]["end"] == round(9.8 * step, 3)
    assert res["flags"] == []


def test_qwen_in_chinese_times_characters_and_says_so(worker, tmp_path):
    w = worker(QWEN, VS_STANDIN_LANG="zh")
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", seconds=3.0, sr=16000)}])[0]
    check_transcript(res, 3.0)
    assert res["lang"] == "zh" and [s["text"] for s in res["segments"]] == ["你好，", "这是一个测试。", "它能用吗？", "能。"]
    assert all(len(x["text"]) == 1 for s in res["segments"] for x in s["words"])
    assert "words_are_characters" in res["flags"]


def test_qwen_flags_what_it_does_not_do(worker, tmp_path):
    w = worker(QWEN)
    src = tone(tmp_path / "in.wav", seconds=2.0, sr=16000)
    hinted, wordless, silent, missing = w.results([
        {"key": "a", "audio": src, "lang": "fr", "speakers": True},
        {"key": "b", "audio": src, "words": False},
        {"key": "c", "audio": tone(tmp_path / "silence.wav", seconds=1.0, sr=16000, amp=0.0)},
        {"key": "d", "audio": str(tmp_path / "nothing.wav")}])
    assert {"lang_hint_ignored", "speakers_not_labelled"} <= set(hinted["flags"]) and hinted["lang"] == "en"
    assert all(s["words"] == [] for s in wordless["segments"]) and wordless["segments"]
    assert "words_not_requested" in wordless["flags"]
    assert silent["segments"] == [] and silent["lang"] is None and "no_speech" in silent["flags"]
    assert missing["error"]["code"] == "invalid"


def test_qwen_hears_a_long_recording_in_pieces(worker, tmp_path):
    w = worker(QWEN)
    res = w.results([{"key": "k", "audio": tone(tmp_path / "long.wav", seconds=250.0, sr=16000)}])[0]
    check_transcript(res, 250.0)
    assert len(res["segments"]) == 3 * 4  # three pieces of at most 120 s, four clauses each
    assert res["segments"][4]["start"] > 80


def test_a_long_transcript_is_cancelled_between_pieces(worker, tmp_path):
    w = worker(QWEN, VS_STANDIN_DELAY="0.5")
    src = tone(tmp_path / "long.wav", seconds=600.0, sr=16000)
    rid, sent = w.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w.run([{"key": "long", "audio": src}], cancel_once)
    assert reply["error"]["code"] == "cancelled"
    res = w.results([{"key": "after", "audio": tone(tmp_path / "short.wav", seconds=1.0, sr=16000)}])[0]
    assert res["ok"]


def test_paraformer_gives_its_own_token_times(worker, tmp_path):
    w = worker(PARAFORMER)
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", seconds=3.5, sr=16000), "lang": "zh", "words": True}])[0]
    check_transcript(res, 3.5)
    assert res["lang"] == "zh" and len(res["segments"]) == 1
    seg = res["segments"][0]
    assert seg["text"] == "你好这是test一个"
    assert [x["text"] for x in seg["words"]] == ["你", "好", "这", "是", "test", "一", "个"]
    step = 3500 / 7
    assert seg["words"][1] == {"start": round(int(step) / 1000, 3), "end": round(int(1.8 * step) / 1000, 3), "text": "好"}
    assert (seg["start"], seg["end"]) == (seg["words"][0]["start"], seg["words"][-1]["end"])
    assert res["flags"] == ["no_punctuation"]


@pytest.mark.parametrize("times", ["none", "short"])
def test_paraformer_without_token_times_gives_no_words_and_says_so(worker, tmp_path, times):
    w = worker(PARAFORMER, VS_STANDIN_TIMES=times)
    res = w.results([{"key": "k", "audio": tone(tmp_path / "in.wav", seconds=2.0, sr=16000)}])[0]
    check_transcript(res, 2.0)
    assert res["segments"][0]["words"] == [] and res["segments"][0]["text"] == "你好这是test一个"
    assert {"no_word_times", "segment_times_are_piece_bounds"} <= set(res["flags"])
    assert (res["segments"][0]["start"], res["segments"][0]["end"]) == (0.0, 2.0)


def test_paraformer_hears_a_long_recording_in_pieces_and_cancels_between_them(worker, tmp_path):
    w = worker(PARAFORMER)
    res = w.results([{"key": "k", "audio": tone(tmp_path / "long.wav", seconds=95.0, sr=16000)}])[0]
    check_transcript(res, 95.0)
    assert len(res["segments"]) == 4  # pieces of at most 30 s
    w2 = worker(PARAFORMER, VS_STANDIN_DELAY="0.5")
    rid, sent = w2.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(True)
            w2.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = w2.run([{"key": "long", "audio": str(tmp_path / "long.wav")}], cancel_once)
    assert reply["error"]["code"] == "cancelled"


@pytest.mark.parametrize("plugin_id", [QWEN, PARAFORMER])
def test_a_failing_transcript_item_fails_alone(worker, tmp_path, plugin_id):
    w = worker(plugin_id)
    src = tone(tmp_path / "in.wav", seconds=1.5, sr=16000)
    junk = tmp_path / "junk.wav"
    junk.write_text("not audio")
    good, no_audio, unreadable, good2 = w.results([
        {"key": "a", "audio": src}, {"key": "b"}, {"key": "c", "audio": str(junk)}, {"key": "d", "audio": "file://" + src}])
    assert good["ok"] and good2["ok"] and good["segments"] == good2["segments"]
    assert no_audio["error"]["code"] == "invalid" and unreadable["error"]["code"] == "invalid"
