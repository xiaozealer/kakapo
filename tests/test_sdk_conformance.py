"""The plugin kit (sdk/): the conformance kit passes the template and the split stub and catches the broken example's
three faults; the worker shim keeps the protocol's promises; the kit ships the Studio schemas."""
import ast
import importlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
OPS = ROOT / "src" / "kakapo" / "ops"
SHIM = SDK / "kakapo_plugin" / "_vs_worker.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_toml = importlib.import_module("vs_conformance.toml")
kit_host = importlib.import_module("vs_conformance.host")


# ----- the kit on the three folders -----

def test_the_template_conforms():
    report = vs.run(SDK / "template")
    assert report.ok, report.text()
    assert report.checks["dropped"].ok and report.checks["cancel"].ok
    assert report.checks["recipes"].ok and "baseline" not in report.checks


def test_the_split_stub_conforms():
    report = vs.run(SDK / "examples" / "split-stub")
    assert report.ok, report.text()
    assert "recipes" not in report.checks
    assert report.checks["dropped"].ok is None  # no speak/1, so nothing to drop


def test_the_broken_plugin_fails_with_its_three_faults():
    report = vs.run(SDK / "examples" / "broken")
    assert not report.ok
    assert sorted(report.findings) == ["describe_matches_manifest", "dropped", "stdout_clean"], report.text()
    assert "0.9.0" in report.checks["describe_matches_manifest"].detail
    assert "Loading weights" in report.checks["stdout_clean"].detail


def test_the_command_line_exits_nonzero_on_findings():
    env = dict(os.environ, PYTHONPATH=str(SDK / "conformance"))
    p = subprocess.run([sys.executable, "-m", "vs_conformance", str(SDK / "examples" / "broken"), "--json"], capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 1
    assert sorted(json.loads(p.stdout)["findings"]) == ["describe_matches_manifest", "dropped", "stdout_clean"]


def test_a_real_models_downloaded_weights_can_be_given_to_the_worker(tmp_path):
    """Without --weights the worker gets an empty folder (a plugin whose load needs its files fails there); with
    --weights NAME=FOLDER it gets that folder."""
    plugin = tmp_path / "t"
    shutil.copytree(SDK / "template", plugin)
    toml = plugin / "plugin.toml"
    toml.write_text(toml.read_text().replace("memory_gb = 0.1", 'memory_gb = 0.1\n[[variant.weights]]\nname = "main"\nsource = "huggingface"\nrepo = "x/y"\nsize_mb = 1'))
    worker = plugin / "worker.py"
    worker.write_text(worker.read_text().replace(
        "        self.sample_rate = 16000\n",
        "        import os\n"
        "        if not os.path.isfile(os.path.join(weights['main'], 'w.bin')):\n"
        "            raise WorkerError('failed', 'w.bin is missing.')\n"
        "        self.sample_rate = 16000\n"))
    report = vs.run(plugin)
    assert "load" in report.findings and "w.bin is missing" in report.checks["load"].detail
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "w.bin").write_bytes(b"0")
    assert vs.run(plugin, weights={"main": str(tmp_path / "w")}).ok
    env = dict(os.environ, PYTHONPATH=str(SDK / "conformance"))
    p = subprocess.run([sys.executable, "-m", "vs_conformance", str(plugin), "--weights", f"main={tmp_path / 'w'}"],
                       capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr


SFX_WORKER = '''"""A sound-effect stub: noise as long as asked, made a piece at a time."""
import os, random, struct, wave
from _vs_worker import Worker, WorkerError

class Noise(Worker):
    plugin = "example.noise@1.0.0"
    variant = "cpu"
    ops = ["sfx/1"]

    def load(self, weights, cache, tmp, options, progress):
        progress(1.0, "ready")
        return {"sample_rate": 22050}

    def run_item(self, op, item, options, progress):
        if not str(item.get("prompt", "")).strip():
            raise WorkerError("invalid", "There is no description.")
        out, sr = self.path(item["out"]), 22050
        n, rng, part = int(float(item["dur_s"]) * sr), random.Random(int(item.get("seed", 0))), self.path(item["out"]) + ".part"
        try:
            with wave.open(part, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
                for start in range(0, n, sr // 4):
                    stop = min(n, start + sr // 4)
                    w.writeframes(b"".join(struct.pack("<h", int(3000 * (rng.random() - 0.5))) for _ in range(start, stop)))
                    progress(stop / n, "making")
            os.replace(part, out)
        finally:
            if os.path.exists(part):
                os.remove(part)
        return {"audio": self.audio_facts(out, uri=item["out"]), "flags": []}

if __name__ == "__main__":
    Noise().serve()
'''


def test_a_sound_effect_plugin_gets_golden_requests(tmp_path):
    """sfx/1 (and music/1) are run and checked as speak/1 is: three descriptions, the files against what they report and
    the length asked for, a failing item next to good ones, a cancel in mid-run."""
    plugin = tmp_path / "noise"
    shutil.copytree(SDK / "template", plugin, ignore=shutil.ignore_patterns("recipes", "__pycache__"))
    toml = plugin / "plugin.toml"
    text = toml.read_text().replace('id = "example.tone"', 'id = "example.noise"')
    text = text[:text.index("[[op]]")] + '[[op]]\ncontract = "sfx/1"\nlanguages = ["en"]\nsample_rate = 22050\nbatch = 1\n'
    toml.write_text(text)
    (plugin / "worker.py").write_text(SFX_WORKER)
    report = vs.run(plugin)
    assert report.ok, report.text()
    assert report.checks["golden"].ok and report.checks["cancel"].ok and report.checks["item_failure"].ok
    (plugin / "worker.py").write_text(SFX_WORKER.replace('int(float(item["dur_s"]) * sr)', 'int(0.2 * sr)'))
    report = vs.run(plugin)
    assert "outputs" in report.findings and "s was asked for" in report.checks["outputs"].detail


WAVE_READER = '''import wave
from _vs_worker import Worker


class Snr(Worker):
    def load(self, weights, cache, tmp, options, progress):
        return {}

    def run_item(self, op, item, options, progress):
        print("scoring", item["key"])
        with wave.open(item["audio"]) as w:  # PCM only: a 32-bit float WAV fails here
            w.getnframes()
        return {"score": 3.0}


if __name__ == "__main__":
    Snr().serve()
'''


def pcm(file, seconds=2.0, sr=16000):
    import wave

    with wave.open(str(file), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(int(8000 * ((i // 20) % 2 - 0.5)).to_bytes(2, "little", signed=True) for i in range(int(seconds * sr))))
    return str(file)


def scaffolded(tmp_path, op="score_quality/1", **kw):
    sys.path.insert(0, str(ROOT / "src"))
    from kakapo.runtime import scaffold as sc

    return sc.make("me.trial", [op], ["cpu"], tmp_path / "plugin", **kw)


def test_a_plugins_own_golden_requests_still_hand_over_one_float_wav(tmp_path):
    """tests/golden.json naming PCM files only: the last one goes as a 32-bit float WAV (converted), so a worker that
    reads with the wave module fails as it would in the studio; the failure shows what the worker wrote on stderr while
    golden ran, not during the checks after it (whose recording is not there, and which pass)."""
    plugin = scaffolded(tmp_path)
    (plugin / "tests").mkdir()
    a, b = pcm(tmp_path / "a.wav"), pcm(tmp_path / "b.wav", sr=24000)
    (plugin / "tests" / "golden.json").write_text(json.dumps({"score_quality/1": [{"audio": a}, {"audio": b, "start": 0.5}, {"audio": a}]}))
    report = vs.run(plugin)
    assert report.ok, report.text()
    assert "golden 2's recording (a.wav) went as a 32-bit float WAV" in report.checks["golden"].detail
    (plugin / "worker.py").write_text(WAVE_READER)
    report = vs.run(plugin)
    assert report.findings == ["golden"] and "unknown format: 3" in report.checks["golden"].detail
    assert "not the wave module" in report.checks["golden"].detail and report.checks["item_failure"].ok
    said = report.text().split("What the worker wrote on stderr during the golden check", 1)[1]
    assert said.rstrip().endswith("wave.Error: unknown format: 3")
    during = "\n".join(report.stderr_of("golden"))
    assert "scoring golden-0" in during and "scoring golden-2" in during
    assert "no-such-recording" not in during and "scoring fails" not in during  # item_failure's, which passed
    assert "scoring fails" in "\n".join(report.stderr_lines)
    assert report.to_dict()["stderr"]["check"] == "golden"
    # recordings the kit cannot convert (not WAV): the kit adds its own request with a float WAV
    mp3 = tmp_path / "a.mp3"
    mp3.write_bytes(b"ID3 not a wav")
    (plugin / "tests" / "golden.json").write_text(json.dumps({"score_quality/1": [{"audio": str(mp3)}]}))
    kit = importlib.import_module("vs_conformance.kit")
    k = kit._Kit(plugin, sys.executable, None, 30, 30)
    try:
        k.ref, k.ref_float = Path(a), Path(k.tmp / "ref-float.wav")
        kit.write_wav(k.ref_float, 1.0, 16000, float32=True)
        items = k.golden("score_quality/1", {"contract": "score_quality/1"})
        assert [x["audio"] for x in items] == [str(mp3), a, str(k.ref_float)]  # one of its own, two of the kit's (the third float)
        (plugin / "tests" / "golden.json").write_text(json.dumps({"score_quality/1": [{"audio": str(mp3)}] * 3}))
        items = k.golden("score_quality/1", {"contract": "score_quality/1"})
        assert len(items) == 4 and items[3]["audio"] == str(k.ref_float) and "golden 3 is the kit's own" in k.golden_note["score_quality/1"]
    finally:
        shutil.rmtree(k.tmp, ignore_errors=True)


def test_speak_golden_requests_without_clips_are_left_as_they_are(tmp_path):
    """A preset voice's own speak/1 requests may carry no clip: nothing is converted or added for them."""
    plugin = scaffolded(tmp_path, "speak/1", voice="preset")
    (plugin / "tests").mkdir()
    (plugin / "tests" / "golden.json").write_text(json.dumps({"speak/1": [{"text": "One.", "lang": "en", "voice": {}}] * 3}))
    report = vs.run(plugin)
    assert report.ok, report.text()
    assert "float" not in report.checks["golden"].detail


def test_the_float_copy_keeps_every_sample(tmp_path):
    kit = importlib.import_module("vs_conformance.kit")
    import numpy as np
    import soundfile as sf

    y = (np.random.RandomState(1).rand(999, 2) - 0.5).astype(np.float32)
    for subtype in ("PCM_U8", "PCM_16", "PCM_24", "PCM_32", "DOUBLE"):
        src, dest = tmp_path / f"{subtype}.wav", tmp_path / f"{subtype}-float.wav"
        sf.write(str(src), y, 22050, subtype=subtype)
        assert kit.to_float_wav(src, dest)
        info = sf.info(str(dest))
        assert (info.subtype, info.samplerate, info.channels, info.frames) == ("FLOAT", 22050, 2, 999)
        assert np.allclose(sf.read(str(dest), dtype="float32")[0], sf.read(str(src), dtype="float32")[0], atol=1e-6)
    (tmp_path / "x.wav").write_bytes(b"not a wav")
    assert not kit.to_float_wav(tmp_path / "x.wav", tmp_path / "y.wav") and not (tmp_path / "y.wav").exists()


def test_enhance_convert_voice_and_translate_get_golden_requests(tmp_path):
    """The kit's requests for the three operations that had none: an output exactly as long as the input; one segment
    out per segment in, with its id."""
    for op, wrong, said in (("enhance/1", "self.write_audio(item, x, sr)", "keeps the input's length exactly"),
                            ("convert_voice/1", "self.write_audio(item, x, sr)", "keeps the input's length exactly"),
                            ("translate/1", 'for s in item["segments"]]', "one segment out per segment in")):
        plugin = scaffolded(tmp_path / op.split("/")[0], op)
        report = vs.run(plugin)
        assert report.ok and report.checks["golden"].ok and report.checks["item_failure"].ok, report.text()
        worker = (plugin / "worker.py").read_text()
        bad = "self.write_audio(item, x[: len(x) // 2], sr)" if "write_audio" in wrong else 'for s in item["segments"]][:1]'
        (plugin / "worker.py").write_text(worker.replace(wrong, bad))
        report = vs.run(plugin)
        assert "outputs" in report.findings and said in report.checks["outputs"].detail, report.text()


def test_the_baseline_is_what_the_studios_own_environments_install():
    """sdk/conformance/vs_conformance/baseline/*.txt are written by scripts/make_baseline.py from runtime/locks/*.txt."""
    spec = importlib.util.spec_from_file_location("make_baseline", ROOT / "scripts" / "make_baseline.py")
    mb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mb)
    assert mb.main(["--check"]) == 0
    for backend, lists in mb.SOURCES.items():
        base = vs.read_pins((vs.kit.BASELINE / f"{backend}-py313.txt").read_text())
        own = {}
        for name in reversed(lists):
            own.update(vs.read_pins((ROOT / "src/kakapo/runtime/locks" / name).read_text()))
        assert base and all(own[k] == v or k in ("torch", "torchaudio", "torchvision", "mlx", "mlx-metal") for k, v in base.items()), backend
        torch_list = next(vs.read_pins((ROOT / "src/kakapo/runtime/locks" / n).read_text()) for n in lists if "torch==" in (ROOT / "src/kakapo/runtime/locks" / n).read_text())
        assert {k: v for k, v in base.items() if k.startswith("torch")} == {k: torch_list[k] for k in ("torch", "torchaudio", "torchvision") if k in torch_list}, \
            "PyTorch's packages come from one list together: their versions only work in pairs"


def test_a_lock_is_compared_with_the_baseline_as_advice(tmp_path):
    base = tmp_path / "baseline"
    base.mkdir()
    (base / "mlx-py313.txt").write_text("# the studio's\ntorch==2.15.0  # separate-py313.txt\nnumpy==2.4.6\nscipy==1.17.1\n")
    plugin = tmp_path / "p"
    (plugin / "locks").mkdir(parents=True)
    v = {"backend": "mlx", "python": "3.13", "lock": "locks/a.txt"}

    def note(lock, **changes):
        (plugin / "locks" / "a.txt").write_text(lock)
        return vs.baseline_note(plugin, {**v, **changes}, base)

    agrees = note("numpy==2.4.6 \\\n    --hash=sha256:aa\nTorch==2.15.0\nrequests==2.0\n")
    assert agrees == "its lock agrees with the studio's baseline (mlx-py313.txt): numpy, torch cost no more disk than the studio's own"
    differs = note("numpy==2.5.5\ntorch==2.15.0\n")
    assert differs.startswith("advice only: its lock pins numpy 2.5.5 (baseline 2.4.6); those take their own disk space.")
    assert "Locking against mlx-py313.txt" in differs
    python = note("numpy==2.4.6\n", python="3.12")
    assert python.startswith("advice only: it runs on Python 3.12, the studio's own models on 3.13;")
    assert note("requests==2.0\n") is None, "nothing of the baseline's in it"
    assert note("") is None and note("numpy==2.4.6\n", backend="remote") is None and note("numpy==2.4.6\n", backend="cuda") is None
    assert vs.baseline_note(plugin, {"backend": "mlx", "python": "3.13"}, base) is None, "no lock"

    # in a run it is one more line of the report and never a finding; the template pins nothing, so it has none
    shutil.copytree(SDK / "template", tmp_path / "t")
    (tmp_path / "t" / "locks" / "cpu-py313.txt").write_text("numpy==0.0.1\n")
    report = vs.run(tmp_path / "t")
    assert report.ok, report.text()
    assert report.checks["baseline"].ok and "advice only: its lock pins numpy 0.0.1" in report.checks["baseline"].detail


def test_the_tasks_a_plugin_brings_are_checked(tmp_path):
    m, _ = vs.read_manifest(SDK / "template")
    assert vs.read_recipes(SDK / "template", m) == []
    shutil.copytree(SDK / "template", tmp_path / "p")
    f = tmp_path / "p" / "recipes" / "tone.toml"
    text = f.read_text(encoding="utf-8")
    f.write_text(text.replace('group = "add"', 'group = "tools"').replace('op = "speak/1"', 'op = "music/1"').replace('zh = "添加计时音…"', 'zh = ""'), encoding="utf-8")
    errs = vs.read_recipes(tmp_path / "p", m)
    assert any("group must be one of" in e for e in errs), errs
    assert any("its title needs words in English and in Chinese" in e for e in errs), errs
    assert any("at least one step must use an operation this plugin does (speak)" in e for e in errs), errs
    f.write_text(text.replace('op = "speak/1"', 'op = "speak/1"\nplugin = "someone.else"'), encoding="utf-8")
    assert any("can name only the plugin itself" in e for e in vs.read_recipes(tmp_path / "p", m))


def test_a_manifest_missing_required_keys_is_a_finding(tmp_path):
    shutil.copytree(SDK / "template", tmp_path / "p")
    text = (tmp_path / "p" / "plugin.toml").read_text(encoding="utf-8")
    (tmp_path / "p" / "plugin.toml").write_text(text.replace('code_licence = "Apache-2.0"', "").replace('outputs = "unrestricted"', 'outputs = "anything"'), encoding="utf-8")
    m, errs = vs.read_manifest(tmp_path / "p")
    assert any("code_licence" in e for e in errs) and any("outputs" in e for e in errs)


# ----- what must stay in step -----

def test_the_kit_carries_the_schemas_unchanged():
    from vs_conformance.kit import GOLDEN_OPS

    kit = SDK / "conformance" / "vs_conformance" / "schemas"
    names = {p.name for p in OPS.glob("*.json")}
    required = {op.replace("/", "_") + ".json" for op in GOLDEN_OPS}
    assert required | {"protocol_1.json"} <= names
    assert names == {p.name for p in kit.glob("*.json")}
    for name in sorted(names):
        data = (OPS / name).read_bytes()
        assert (kit / name).read_bytes() == data, name
        if name != "protocol_1.json":
            schema = json.loads(data)
            op, version = Path(name).stem.rsplit("_", 1)
            assert schema["title"] == f"{op}/{version}", name
            assert {"item", "result", "result_ok", "result_failed", "error"} <= schema["$defs"].keys(), name
    assert (OPS / "__init__.py").read_bytes() == b""


def test_the_sdk_never_imports_kakapo_and_the_shim_is_standard_library_only():
    for f in SDK.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            assert not any(n == "kakapo" or n.startswith("kakapo.") for n in names), f
    stdlib = getattr(sys, "stdlib_module_names", None)
    if stdlib is None:
        pytest.skip("needs Python 3.10+")
    for f in [SHIM, SDK / "template" / "worker.py", *(SDK / "conformance" / "vs_conformance").glob("*.py")]:
        tree = ast.parse(f.read_text(encoding="utf-8"))
        # torch_device imports torch when a PyTorch worker asks for its device, never otherwise
        helper = {id(n) for d in ast.walk(tree) if isinstance(d, ast.FunctionDef) and d.name == "torch_device" for n in ast.walk(d)}
        for node in ast.walk(tree):
            if id(node) in helper and isinstance(node, ast.Import) and [a.name for a in node.names] == ["torch"]:
                continue
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                mods = [(node.module or "").split(".")[0]]
            else:
                continue
            for mod in mods:
                assert mod in stdlib or mod in ("_vs_worker", "__future__", "tomli", "tomllib"), f"{f.name} imports {mod}"


def test_the_small_toml_reader_agrees_with_tomllib():
    tomllib = pytest.importorskip("tomllib")
    for f in (SDK / "template" / "plugin.toml", SDK / "examples" / "split-stub" / "plugin.toml", SDK / "examples" / "broken" / "plugin.toml"):
        text = f.read_text(encoding="utf-8")
        assert kit_toml.parse(text) == tomllib.loads(text), f
    contracts = (ROOT / "docs" / "design" / "CONTRACTS.md").read_text(encoding="utf-8")
    sketch = contracts.split("```toml", 1)[1].split("```", 1)[0]
    assert kit_toml.parse(sketch) == tomllib.loads(sketch)
    tricky = 'a = "q\\"uote \\u00e9"\nb = \'lit\\eral\'\n[t.u]\nc = [1, 2.5, -3, true,\n  { d = "e" }, ]  # comment\n"k.q" = 0x1f\nm = """\nmulti\nline"""\n'
    assert kit_toml.parse(tricky) == tomllib.loads(tricky)


def test_the_validator_accepts_the_contracts_examples_and_rejects_broken_results():
    speak = kit_schema.load("speak_1.json")
    item = {"key": "a41f", "text": "hi", "lang": "zh", "seed": 1234, "voice": {"refs": [{"audio": "/abs/ref.wav", "text": "x"}]},
            "direction": {"style_text": "tired", "mood": {"primary": "sad", "intensity": 0.6, "secondary": None, "mix": 0.0},
                          "exemplar": {"audio": "/abs/clip.wav", "text": "…"}, "events": [{"kind": "sigh", "at": "start"}],
                          "strength": 0.8, "takes": 1, "x": {"vendor.plugin": {}}}, "out": "/abs/out.wav"}
    assert kit_schema.validate(item, speak, "#/$defs/item") == []
    good = {"ok": True, "key": "a41f", "audio": {"uri": "/abs/out.wav", "sample_rate": 48000, "channels": 1, "dur": 2.31},
            "lowering": {"applied": ["style_text"], "approximated": {"events": "a pause"}, "dropped": ["mood.secondary"], "native": {}}, "flags": []}
    assert kit_schema.validate(good, speak, "#/$defs/result") == []
    assert kit_schema.validate({"ok": False, "key": "a", "error": {"code": "failed", "message": "It broke."}}, speak, "#/$defs/result") == []
    assert kit_schema.validate({"ok": True, "key": "a41f", "lowering": {}}, speak, "#/$defs/result")  # no audio
    assert kit_schema.validate({"ok": False, "error": {"code": "exploded", "message": "x"}}, speak, "#/$defs/result")
    assert kit_schema.validate(dict(item, direction={"strength": 1.5}), speak, "#/$defs/item")
    assert kit_schema.validate(dict(item, seed=True), speak, "#/$defs/item")  # a boolean is not an integer
    sep = kit_schema.load("separate_1.json")
    assert kit_schema.validate({"key": "k", "audio": "/in.wav", "stems": ["speech", "music"], "out": {"speech": "/s.wav", "music": "/m.wav"}}, sep, "#/$defs/item") == []
    # a plugin declares its own stems: any safe lowercase id, at most 16
    six = ["vocals", "drums", "bass", "guitar", "piano", "other"]
    assert kit_schema.validate({"key": "k", "audio": "/in.wav", "stems": six, "out": {s: f"/{s}.wav" for s in six}}, sep, "#/$defs/item") == []
    assert kit_schema.validate({"key": "k", "audio": "/in.wav", "stems": ["Drums"], "out": {"Drums": "/d.wav"}}, sep, "#/$defs/item")
    assert kit_schema.validate({"key": "k", "audio": "/in.wav", "stems": ["../x"], "out": {"../x": "/d.wav"}}, sep, "#/$defs/item")
    many = [f"s{i}" for i in range(17)]
    assert kit_schema.validate({"key": "k", "audio": "/in.wav", "stems": many, "out": {s: "/x.wav" for s in many}}, sep, "#/$defs/item")
    proto = kit_schema.load("protocol_1.json")
    assert kit_schema.validate({"v": 1, "id": 7, "error": {"code": "cancelled", "message": "stopped"}}, proto) == []
    assert kit_schema.validate({"v": 1, "method": "progress", "params": {"id": 2, "frac": 0.4, "stage": "loading the model"}}, proto) == []
    assert kit_schema.validate({"v": 1, "id": 1, "method": "run", "params": {"op": "speak/1", "options": {}, "items": []}}, proto) == []
    assert kit_schema.validate({"v": 1, "id": 7, "error": {"code": "boom", "message": "x"}}, proto)
    assert kit_schema.validate({"v": 1, "method": "progress", "params": {"id": 2, "frac": 1.4}}, proto)


# ----- the shim's promises, on a scratch worker -----

SCRATCH = '''
import time
from _vs_worker import Worker

class Scratch(Worker):
    plugin = "test.scratch@1.0.0"
    variant = "cpu"
    ops = ["speak/1"]

    def load(self, weights, cache, tmp, options, progress):
        print("chatter from a library while loading")  # must reach stderr, not the protocol stream
        return {"weights": weights}

    def run_item(self, op, item, options, progress):
        if item["text"] == "oom":
            raise RuntimeError("[metal::malloc] Unable to allocate 8912896000 bytes for buffer.")
        if item["text"] == "busy":  # never calls progress: only an interrupt stops it
            end = time.time() + 30
            while time.time() < end:
                pass
        return {"audio": {"uri": item["out"], "sample_rate": 16000, "channels": 1, "dur": 0.0}, "lowering": {"applied": ["strength"]}}

if __name__ == "__main__":
    Scratch().serve()
'''


@pytest.fixture
def scratch(tmp_path):
    (tmp_path / "w").mkdir()
    shutil.copy(SHIM, tmp_path / "w" / "_vs_worker.py")
    (tmp_path / "w" / "worker.py").write_text(SCRATCH, encoding="utf-8")
    w = kit_host.WorkerProcess([sys.executable, str(tmp_path / "w" / "worker.py")], str(tmp_path), kit_host.environment())
    yield w
    w.__exit__(None, None, None)


def item(text, key="k"):
    return {"key": key, "text": text, "lang": "en", "out": "/nowhere/out.wav", "direction": {"strength": 0.5, "events": [{"kind": "sigh"}]}}


def replies(w, ids, timeout=20):
    got, end = {}, time.time() + timeout
    while set(ids) - set(got) and time.time() < end:
        try:
            m = w.inbox.get(timeout=0.2)
        except Exception:
            continue
        if isinstance(m, dict) and m.get("id") in ids:
            got[m["id"]] = m
    return got


def test_the_shim_answers_what_it_cannot_read_and_keeps_going(scratch):
    w = scratch
    w.p.stdin.write(b"this is not json\n")
    w.p.stdin.flush()
    bad = w.inbox.get(timeout=10)
    assert bad["id"] is None and bad["error"]["code"] == "invalid"
    w.p.stdin.write(json.dumps({"v": 2, "id": 5, "method": "describe"}).encode() + b"\n")
    w.p.stdin.flush()
    assert replies(w, [5])[5]["error"]["code"] == "unsupported"
    reply, _, _ = w.request("dance")
    assert reply["error"]["code"] == "unsupported"
    reply, _, _ = w.request("describe")
    assert reply["result"]["loaded"] is False


def test_the_shim_keeps_stdout_for_the_protocol_and_drops_what_the_plugin_ignores(scratch):
    w = scratch
    reply, progress, _ = w.request("load", {"weights": {"main": "file:///tmp/some%20folder"}})
    assert reply["result"]["settings"] == {"weights": {"main": "/tmp/some folder"}}  # file:// URIs arrive as paths
    assert progress and progress[-1]["frac"] == 1.0
    assert {"live_mb", "peak_mb"} <= set(reply["result"]["memory"])
    reply, progress, _ = w.request("run", {"op": "speak/1", "items": [item("hello")]})
    res = reply["result"]["items"][0]
    assert res["ok"] and res["key"] == "k"
    assert res["lowering"]["applied"] == ["strength"] and res["lowering"]["dropped"] == ["events"]
    assert any(p.get("result", {}).get("key") == "k" for p in progress)  # each item is delivered as it finishes
    time.sleep(0.2)
    assert w.noise == []
    assert any("chatter from a library" in line for line in w.stderr)


def test_out_of_memory_stops_the_run_with_its_own_code_and_keeps_what_was_done(scratch):
    w = scratch
    w.request("load", {})
    reply, _, _ = w.request("run", {"op": "speak/1", "items": [item("fine", "a"), item("oom", "b"), item("never", "c")]})
    err = reply["error"]
    assert err["code"] == "out_of_memory" and err["retryable"] is True
    assert [x["key"] for x in err["data"]["items"]] == ["a"]


def test_cancel_interrupts_a_busy_item_and_describe_answers_meanwhile(scratch):
    w = scratch
    w.request("load", {})
    w.send({"id": 10, "method": "run", "params": {"op": "speak/1", "items": [item("busy")]}})
    time.sleep(0.5)
    t0 = time.time()
    w.send({"id": 11, "method": "describe"})
    assert replies(w, [11], 5)[11]["result"]["loaded"] is True  # answered while the run is working
    w.send({"method": "cancel", "params": {"id": 10}})
    got = replies(w, [10], 10)
    assert got[10]["error"]["code"] == "cancelled" and time.time() - t0 < 10
    reply, _, _ = w.request("run", {"op": "speak/1", "items": [item("again")]})
    assert reply["result"]["items"][0]["ok"]


def test_a_cancel_for_a_run_still_waiting_its_turn_counts(scratch):
    w = scratch
    w.request("load", {})
    w.send({"id": 20, "method": "run", "params": {"op": "speak/1", "items": [item("busy")]}})
    w.send({"id": 21, "method": "run", "params": {"op": "speak/1", "items": [item("hello")]}})
    time.sleep(0.3)
    w.send({"method": "cancel", "params": {"id": 21}})
    w.send({"method": "cancel", "params": {"id": 999}})  # not running: ignored
    w.send({"method": "cancel", "params": {"id": 20}})
    got = replies(w, [20, 21], 15)
    assert got[20]["error"]["code"] == "cancelled"
    assert got[21]["error"]["code"] == "cancelled" and got[21]["error"]["data"]["items"] == []


@pytest.mark.skipif(not hasattr(signal, "SIGINT") or sys.platform == "win32", reason="POSIX signals")
def test_sigint_still_cancels_like_the_legacy_workers(scratch):
    w = scratch
    w.request("load", {})
    w.send({"id": 30, "method": "run", "params": {"op": "speak/1", "items": [item("busy")]}})
    time.sleep(0.5)
    w.p.send_signal(signal.SIGINT)
    assert replies(w, [30], 10)[30]["error"]["code"] == "cancelled"
    reply, _, _ = w.request("describe")
    assert reply["result"]["loaded"] is True  # still alive, model still loaded


def test_closing_stdin_mid_run_ends_the_worker(scratch):
    w = scratch
    w.request("load", {})
    w.send({"id": 40, "method": "run", "params": {"op": "speak/1", "items": [item("busy")]}})
    time.sleep(0.3)
    w.close_stdin()
    assert w.wait(10) == 0


@pytest.mark.parametrize("op", ["sfx/1", "music/1"])
def test_cancel_uses_a_supported_preset(tmp_path, op):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/golden.json").write_text(json.dumps({op: [{"prompt": "glass", "dur_s": 2}]}))
    kit = importlib.import_module("vs_conformance.kit")._Kit(tmp_path, sys.executable, None, 10, 20)
    try:
        items = kit.long_items(op, {})
        assert len({i["out"] for i in items}) == 50
        assert all(i["prompt"] == "glass" and i["dur_s"] == 2 for i in items)
    finally:
        shutil.rmtree(kit.tmp)
