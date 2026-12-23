"""The contracts of the four model uses of the audiobook that the host still ran itself: transcribe/1's untimed text in
the model's own words (two optional fields within version 1), embed_speaker/1 (a voiceprint), score_quality/1 (a quality score)
and design_voice/1 (a take of a new voice). docs/design/CONTRACTS.md section 8. The schemas, the manifest facts, the
shim and the kit, the words of the page and the recipes, and the steps registered for the builders who move the callers
(services/steps.py: none answers yet). No model runs here."""
import importlib
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from kakapo import recipes
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.services import steps
from kakapo.studio.page import read_page

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk"
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
for p in (SDK / "conformance", SDK / "kakapo_plugin"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
shim = importlib.import_module("_vs_worker")
NAMES = ("transcribe", "embed_speaker", "score_quality", "design_voice")
NEW = ("embed_speaker", "score_quality", "design_voice")
FAILED = {"ok": False, "key": "k", "error": {"code": "invalid", "message": "The recording is too short for a voiceprint.",
                                             "data": {"reason": "too_short", "dur": 0.3}}}


def check(op, value, part):
    return kit_schema.validate(value, kit_schema.op_schema(op), f"#/$defs/{part}")


# ----- the schemas -----

def test_transcribe_may_be_asked_for_text_only_and_answers_as_before_without_it():
    old_item = {"key": "k", "audio": "/abs/in.wav", "lang": None, "words": True, "speakers": False}
    assert check("transcribe/1", old_item, "item") == []
    assert check("transcribe/1", {"key": "k", "audio": "/abs/take.wav", "lang": "zh", "times": False}, "item") == []
    assert check("transcribe/1", {"key": "k", "audio": "/abs/take.wav", "times": "no"}, "item") != []
    timed = {"ok": True, "key": "k", "lang": "en", "segments": [{"id": "s1", "start": 0.0, "end": 2.4, "text": "It is 3.5 metres.",
                                                                 "speaker": None, "words": []}]}
    assert check("transcribe/1", timed, "result") == [], "a result without text is what every worker gave so far"
    assert check("transcribe/1", {**timed, "text": "It is 3.5 metres."}, "result") == []
    untimed = {"ok": True, "key": "k", "lang": "zh", "segments": [], "text": "早上很安静。", "flags": ["untimed"]}
    assert check("transcribe/1", untimed, "result") == []
    assert check("transcribe/1", {**untimed, "text": None}, "result") != []
    assert check("transcribe/1", {"ok": True, "key": "k", "lang": "zh", "text": "早上很安静。"}, "result") != [], "segments stay required"


def test_embed_speaker_gives_one_vector_of_a_part_of_a_recording():
    assert check("embed_speaker/1", {"key": "k", "audio": "/abs/clip.wav"}, "item") == []
    assert check("embed_speaker/1", {"key": "k", "audio": "file:///abs/ch.wav", "start": 12.4, "end": 15.95}, "item") == []
    assert check("embed_speaker/1", {"key": "k", "audio": "/abs/ch.wav", "start": 0, "end": None}, "item") == []
    assert check("embed_speaker/1", {"key": "k", "audio": "/abs/ch.wav", "start": -1.0}, "item") != []
    assert check("embed_speaker/1", {"key": "k"}, "item") != []
    ok = {"ok": True, "key": "k", "vector": [0.0132, -0.0871, 0.1544], "dim": 3, "normalised": True}
    assert check("embed_speaker/1", ok, "result") == []
    assert check("embed_speaker/1", {**ok, "flags": ["truncated"]}, "result") == []
    assert check("embed_speaker/1", {**ok, "vector": []}, "result") != [], "an empty vector"
    assert check("embed_speaker/1", {**ok, "vector": [0.1, "x"]}, "result") != []
    assert check("embed_speaker/1", {**ok, "dim": 0}, "result") != []
    assert check("embed_speaker/1", {k: v for k, v in ok.items() if k != "normalised"}, "result") != [], "whether it is unit length is said"
    assert check("embed_speaker/1", FAILED, "result") == [], "too short: a failed item, never a made-up vector"


def test_quality_gives_one_score():
    assert check("score_quality/1", {"key": "k", "audio": "/abs/clip.wav"}, "item") == []
    assert check("score_quality/1", {"key": "k", "audio": "/abs/src.wav", "start": 3.0, "end": 7.5}, "item") == []
    assert check("score_quality/1", {"key": "k", "audio": ""}, "item") != []
    assert check("score_quality/1", {"ok": True, "key": "k", "score": 3.42}, "result") == []
    assert check("score_quality/1", {"ok": True, "key": "k", "score": "good"}, "result") != []
    assert check("score_quality/1", {"ok": True, "key": "k"}, "result") != []
    assert check("score_quality/1", FAILED, "result") == []


def test_design_voice_makes_one_take_from_a_description():
    item = {"key": "k", "description": "A man in his fifties, low and husky.", "text": "The morning was quiet.", "lang": "en",
            "seed": 7, "direction": {"style_text": "calm, neutral delivery"}, "out": "/abs/anchor.wav"}
    assert check("design_voice/1", item, "item") == []
    assert check("design_voice/1", {k: v for k, v in item.items() if k not in ("seed", "direction")}, "item") == []
    for k in ("description", "text", "lang", "out"):
        assert check("design_voice/1", {x: v for x, v in item.items() if x != k}, "item") != [], k
    assert check("design_voice/1", {**item, "description": ""}, "item") != []
    assert check("design_voice/1", {**item, "lang": "English"}, "item") != []
    assert check("design_voice/1", {**item, "seed": -1}, "item") != []
    ok = {"ok": True, "key": "k", "audio": {"uri": "/abs/anchor.wav", "sample_rate": 24000, "channels": 1, "dur": 5.82}}
    assert check("design_voice/1", ok, "result") == []
    assert check("design_voice/1", {**ok, "lowering": {"approximated": {"style_text": "added to the description"}}}, "result") == []
    assert check("design_voice/1", {**ok, "heard": "the morning was quiet"}, "result") == [], "extra fields are allowed, as everywhere"
    assert check("design_voice/1", {"ok": True, "key": "k"}, "result") != []
    runaway = {"ok": False, "key": "k", "error": {"code": "failed", "message": "The take ran on past its words.", "data": {"reason": "runaway"}}}
    assert check("design_voice/1", runaway, "result") == []


def test_the_contracts_document_shows_each_and_its_examples_fit():
    doc = (ROOT / "docs/design/CONTRACTS.md").read_text(encoding="utf-8")
    assert "still do this work in the host" not in doc, "the stale sentence is gone"
    part = doc[doc.index("### The judge's text"):doc.index("**`transcribe/1`, untimed")]
    for name in NAMES:
        assert f"// {name}/1" in part, name
    blocks, cur = [], None
    for line in part.splitlines():
        if line.startswith("// "):
            cur = line.split(":")[0][3:].split(",")[0]
        elif line.startswith("{"):
            blocks.append([cur, line])
        elif line.startswith(" ") and blocks:
            blocks[-1][1] += line
    assert len(blocks) == 8
    for op, text in blocks:
        value = json.loads(text.replace("…", "x"))
        assert check(op, value, "result" if "ok" in value else "item") == [], text


# ----- the manifest -----

def manifest_with(op):
    with open(PLUGINS / "astar.meralion-ser" / "plugin.toml", "rb") as f:
        data = mf.tomllib.load(f)
    data["op"] = [op]
    return data


EMBED = {"contract": "embed_speaker/1", "dim": 192, "space": "campplus-zh-16k", "sample_rate": 16000, "max_s": 60}
QUALITY = {"contract": "score_quality/1", "scale": {"lowest": 1, "highest": 5, "better": "higher"}, "measure": "utmos22-strong", "sample_rate": 16000}


def test_the_manifest_reads_the_new_facts():
    e = mf.parse(manifest_with(EMBED)).op("embed_speaker")
    assert (e.dim, e.space, e.sample_rate, e.max_s) == (192, "campplus-zh-16k", 16000, 60)
    q = mf.parse(manifest_with(QUALITY)).op("score_quality/1")
    assert q.scale == mf.Scale(1, 5, "higher") and q.measure == "utmos22-strong"
    t = mf.parse(manifest_with({"contract": "transcribe/1", "languages": ["zh"], "untimed": True, "own_text": True})).op("transcribe")
    assert t.untimed is True and t.own_text is True
    d = mf.parse(manifest_with({"contract": "design_voice/1", "languages": ["zh", "en"], "sample_rate": 24000,
                                "direction": {"style_text": "emulated"}})).op("design_voice")
    assert d.direction["style_text"] == "emulated" and d.sample_rate == 24000


def test_the_bundled_recognisers_promise_untimed_text_and_paraformer_gives_voiceprints():
    """Paraformer-zh and Qwen3-ASR honour times = false and give their own text; CAM++ (in Paraformer's plugin) gives
    voiceprints of its own space."""
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        for p in reg.serving("transcribe"):
            o = p.op("transcribe")
            assert (o.untimed, o.own_text) == (True, True), p.id
        assert [p.id for p in reg.serving("embed_speaker")] == ["funasr.paraformer-zh"]
        e = reg.get("funasr.paraformer-zh").op("embed_speaker")
        assert (e.dim, e.space, e.sample_rate, e.max_s) == (192, "funasr.campplus:mean-1.5s", 16000, None)
        assert [p.id for p in reg.serving("score_quality")] == ["sarulab.utmos22-strong"]


@pytest.mark.parametrize("op, change, word", [
    (EMBED, {"dim": None}, "dim"),
    (EMBED, {"dim": 0}, "dim"),
    (EMBED, {"dim": 19.5}, "dim"),
    (EMBED, {"space": None}, "space"),
    (EMBED, {"space": "cam plus"}, "space"),
    (QUALITY, {"scale": None}, "scale"),
    (QUALITY, {"scale": {"lowest": 5, "highest": 1, "better": "higher"}}, "scale"),
    (QUALITY, {"scale": {"lowest": 1, "highest": 5, "better": "up"}}, "better"),
    (QUALITY, {"scale": {"lowest": "1", "highest": 5, "better": "higher"}}, "lowest"),
    (QUALITY, {"scale": [1, 5]}, "scale"),
    (QUALITY, {"measure": None}, "measure"),
    ({"contract": "transcribe/1", "untimed": "yes"}, {}, "untimed"),
    ({"contract": "transcribe/1", "own_text": 1}, {}, "own_text"),
])
def test_the_manifest_refuses_wrong_facts(op, change, word):
    op = {k: v for k, v in {**op, **change}.items() if v is not None}
    with pytest.raises(mf.ManifestError, match=word):
        mf.parse(manifest_with(op))


# ----- the shim and the kit -----

def test_the_shim_asks_each_new_item_for_its_fields_and_makes_results_plain():
    assert shim.REQUIRED["embed_speaker/1"] == ("key", "audio") and shim.REQUIRED["score_quality/1"] == ("key", "audio")
    assert set(shim.REQUIRED["design_voice/1"]) == {"key", "description", "text", "lang", "out"}

    class Array(list):  # stands in for a numpy array: the shim never imports numpy
        def tolist(self):
            return list(self)

    w = shim.Worker()
    r = w._finish("embed_speaker/1", {"key": "k"}, {"vector": Array([0.6, 0.8]), "normalised": True})
    assert r == {"ok": True, "key": "k", "vector": [0.6, 0.8], "normalised": True, "dim": 2} and type(r["vector"]) is list
    for bad in ([], [0.1, float("nan")], ["x"], None):
        with pytest.raises(shim.WorkerError):
            w._finish("embed_speaker/1", {"key": "k"}, {"vector": bad, "normalised": True})
    assert w._finish("score_quality/1", {"key": "k"}, {"score": 3})["score"] == 3.0
    with pytest.raises(shim.WorkerError):
        w._finish("score_quality/1", {"key": "k"}, {"score": float("inf")})
    d = w._finish("design_voice/1", {"key": "k", "direction": {"style_text": "calm"}}, {"audio": {}})
    assert d["lowering"]["dropped"] == ["style_text"], "a control the result does not mention is dropped, as in speak/1"


VOICE_WORKER = '''"""A stub of the three new operations: a voiceprint of the file's length, a fixed score, a silent take."""
import os, struct, wave
from _vs_worker import Worker, WorkerError

class Voice(Worker):
    plugin = "example.voice@1.0.0"
    variant = "cpu"
    ops = ["embed_speaker/1", "score_quality/1", "design_voice/1"]

    def run_item(self, op, item, options, progress):
        if op != "design_voice/1" and not os.path.isfile(self.path(item["audio"])):
            raise WorkerError("invalid", "The recording is not there.")
        if op == "embed_speaker/1":
            return {"vector": [0.6, 0.8], "normalised": True}
        if op == "score_quality/1":
            return {"score": 3.5}
        out, part = self.path(item["out"]), self.path(item["out"]) + ".part"
        with wave.open(part, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\\0\\0" * 2400)
        os.replace(part, out)
        return {"audio": self.audio_facts(out, uri=item["out"]), "lowering": {"applied": ["style_text"]}}

if __name__ == "__main__":
    Voice().serve()
'''
OPS_TOML = '''[[op]]
contract = "embed_speaker/1"
dim = 2
space = "example-2d"
sample_rate = 16000

[[op]]
contract = "score_quality/1"
scale = {lowest = 1, highest = 5, better = "higher"}
measure = "example-mos"

[[op]]
contract = "design_voice/1"
languages = ["en"]
sample_rate = 24000
[op.direction]
style_text = "native"
'''


def voice_plugin(tmp_path):
    plugin = tmp_path / "voice"
    shutil.copytree(SDK / "template", plugin, ignore=shutil.ignore_patterns("recipes", "__pycache__"))
    toml = plugin / "plugin.toml"
    text = toml.read_text(encoding="utf-8").replace('id = "example.tone"', 'id = "example.voice"')
    toml.write_text(text[:text.index("[[op]]")] + OPS_TOML, encoding="utf-8")
    (plugin / "worker.py").write_text(VOICE_WORKER, encoding="utf-8")
    return plugin


def test_plugins_check_and_the_kit_take_a_plugin_of_the_new_operations(tmp_path):
    from kakapo.runtime import plugins_cli

    plugin = voice_plugin(tmp_path)
    m, problems = plugins_cli.check_folder(plugin)
    assert problems == [] and [o.contract for o in m.ops] == ["embed_speaker/1", "score_quality/1", "design_voice/1"]
    assert vs.read_manifest(plugin)[1] == []
    report = vs.run(plugin)
    assert report.ok, report.text()
    assert report.checks["invalid"].ok, "an item without its fields is refused by the shim"
    for name in ("golden", "outputs", "item_failure", "serves_after_cancel"):  # on each of the three operations
        assert report.checks[name].ok is True, (name, report.text())
    worker = plugin / "worker.py"  # a voiceprint and a score of a recording that is not there: found on both operations
    worker.write_text(worker.read_text(encoding="utf-8").replace('if op != "design_voice/1" and', 'if False and'), encoding="utf-8")
    report = vs.run(plugin)
    assert report.findings == ["item_failure"], report.text()
    assert "embed_speaker/1: an item whose recording is not there answered ok" in report.checks["item_failure"].detail
    assert "score_quality/1: an item whose recording is not there answered ok" in report.checks["item_failure"].detail
    (plugin / "plugin.toml").write_text(OPS_TOML.replace("dim = 2\n", "").replace('measure = "example-mos"\n', ""), encoding="utf-8")
    errs = vs.read_manifest(plugin)[1]
    assert any("dim" in e for e in errs) and any("measure" in e for e in errs)


# ----- the page and the recipes -----

def test_each_has_its_group_in_the_models_sheet_and_its_words():
    assert (rg.TASKS["embed_speaker"], rg.TASKS["score_quality"], rg.TASKS["design_voice"], rg.TASKS["transcribe"]) == \
        ("listening", "listening", "designing", "listening")
    page = read_page()
    assert "PLUG_TASK" not in page  # the page draws the server's group (registry.TASKS), with no copy of the table
    words = page[page.index("const OP_WORDS = "):page.index("async function loadPlugins")]
    for name in NAMES:
        said = re.search(rf'\b{name}: t\("([^"]+)"\)', words)
        assert said, name
        assert re.search(rf'^"{re.escape(said.group(1))}": "[^"]+",$', page, re.M), f"no zh for {said.group(1)!r}"
        en, zh = recipes.OP_WORDS[name]
        assert en and zh and zh != en


# ----- the steps registered for the builders -----

@pytest.fixture
def bundled_steps(monkeypatch):
    monkeypatch.setattr(steps, "installed", lambda p: True)  # set up or not: nothing answers these steps yet
    yield lambda reg: (steps.refresh(), steps.use(registry=reg))
    steps._state.update(registry=None, unavailable={})


def test_the_judge_and_the_voiceprint_are_the_recognition_plugins(bundled_steps):
    assert {"judge", "voiceprint", "quality", "design"} <= set(steps.STEPS)
    assert steps.STEPS["judge"][0] == steps.STEPS["asr"][0] == "transcribe/1" and steps.STEPS["judge"][1] != steps.STEPS["asr"][1]
    for backend in ("mlx", "cuda"):
        bundled_steps(rg.load(backend=backend, installed=False))
        for step in ("judge", "voiceprint"):
            assert steps.plugin(step).id == "funasr.paraformer-zh" and steps.why_not(step) == "", (backend, step)
        # the design step is answered by Breeze TTS 2's plugin where it runs (a Mac): tests/test_design_plugin.py
        assert (steps.candidate("design") is not None) == (backend == "mlx")
        if backend != "mlx":
            assert steps.plugin("design") is None and steps.why_not("design") == "no plugin answers it here"
        assert steps.candidate("asr") is not None, "the steps that were answered still are"
        assert steps.candidate("quality").id == "sarulab.utmos22-strong", "the quality score has its plugin (tests/test_quality_step.py)"


def test_the_judge_and_the_voiceprint_are_answered_once_the_recognition_plugin_promises_them(tmp_path, bundled_steps):
    """What the builder of the line check and the voiceprints changes in the manifest: the judge needs untimed text in
    the model's own words, the voiceprint embed_speaker/1; both come from the one plugin, and share its worker."""
    src = PLUGINS / "funasr.paraformer-zh"
    shutil.copytree(src, tmp_path / src.name)
    toml = tmp_path / src.name / "plugin.toml"
    text = toml.read_text(encoding="utf-8").split("\nuntimed = true")[0] + "\n"  # its transcribe/1 as it was before
    assert "own_text" not in text and "embed_speaker" not in text

    def answering(extra):
        toml.write_text(text + extra, encoding="utf-8")
        bundled_steps(rg.Registry(backend="mlx", bundled=tmp_path, installed=False))
        return [s for s in ("judge", "voiceprint") if steps.plugin(s) is not None]

    assert answering("") == []
    assert answering("untimed = true\n") == [], "untimed alone: the text could still be joined segments"
    assert answering("untimed = true\nown_text = true\n") == ["judge"]
    other = answering('untimed = true\nown_text = true\n\n[[op]]\ncontract = "embed_speaker/1"\ndim = 192\nspace = "campplus"\n')
    assert other == ["judge"], "vectors of another space: the studio's thresholds are not theirs (steps.VALUES)"
    both = answering('untimed = true\nown_text = true\n\n[[op]]\ncontract = "embed_speaker/1"\ndim = 192\nspace = "funasr.campplus:mean-1.5s"\n')
    assert both == ["judge", "voiceprint"] and steps.plugin("judge").id == steps.plugin("voiceprint").id == src.name
