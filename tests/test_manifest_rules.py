"""The manifest's rules, written once (runtime/manifest_rules.py) and copied into the conformance kit: its defaults,
[variant_defaults], the old and the short form reading the same, the kit accepting the smallest manifest and refusing
what it refused before, the recordings the kit hands over (16-bit PCM and 32-bit float WAVs), and the promises of a
result it checks (a score on its scale, the declared emotion labels)."""
import importlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kakapo.runtime import manifest as mf
from kakapo.runtime import manifest_rules as rules
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit = importlib.import_module("vs_conformance.kit")
kit_rules = importlib.import_module("vs_conformance.manifest_rules")
ENVS = {"mlx": ("main", "voxcpm"), "cuda": ("main", "voxcpm")}

# The smallest manifest the studio and the kit take: what is the plugin's own and nothing else.
SMALLEST = """\
[plugin]
id = "me.tone"
name = "Tone"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "A tone."
zh = "测试音。"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[[variant]]
backend = "cpu"
python = "3.13"
memory_gb = 0.1
[[op]]
contract = "speak/1"
"""

# A worker for it: a short tone, every direction control left to the shim to list as dropped.
TONE_WORKER = '''\
import math
import struct
import wave

from _vs_worker import Worker


class Tone(Worker):
    plugin = "me.tone@1.0.0"
    variant = "cpu"
    ops = ["speak/1"]

    def load(self, weights, cache, tmp, options, progress):
        progress(1.0, "ready")
        return {}

    def run_item(self, op, item, options, progress):
        out = self.path(item["out"])
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            for k in range(4):
                w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 8.0))) for i in range(2000)))
                progress((k + 1) / 4, "speaking")
        return {"audio": self.audio_facts(out, uri=item["out"]), "lowering": {}, "flags": []}


if __name__ == "__main__":
    Tone().serve()
'''


def parse(text, folder=None, envs=ENVS):
    return mf.parse(mf.tomllib.loads(text), Path(folder or "/nowhere") / "plugin.toml", envs=envs)


def plugin_folder(tmp_path, manifest=SMALLEST, worker=TONE_WORKER, name="p"):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    (folder / "worker.py").write_text(worker, encoding="utf-8")
    shutil.copy(SDK / "kakapo_plugin" / "_vs_worker.py", folder / "_vs_worker.py")
    return folder


# ----- one definition -----

def test_the_kit_carries_the_studios_rules_unchanged():
    spec = importlib.util.spec_from_file_location("sync_rules", ROOT / "scripts" / "sync_rules.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    assert sync.stale() == [], "run scripts/sync_rules.py"
    assert kit_rules.OUTPUTS == mf.OUTPUTS and kit_rules.OP_KEYS == mf.OP_KEYS
    assert mf.Variant is rules.Variant and mf.ManifestError is rules.ManifestError  # runtime/manifest re-exports them
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_rules.py"), "--check"], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout


# ----- the defaults -----

def test_each_default():
    m = parse(SMALLEST)
    assert m.protocol == 1 and m.licence.verified is False
    v = m.variants[0]
    assert (v.name, v.platforms, v.entry, v.lock, v.python) == ("cpu", (), ("worker.py",), "", "3.13")
    assert m.ops[0].direction == dict.fromkeys(mf.CONTROLS, "none")  # no [op.direction]: every control is none
    by_backend = SMALLEST.replace('backend = "cpu"', 'backend = "mlx"\nenv = "main"').replace('python = "3.13"\n', "")
    assert parse(by_backend).variants[0].platforms == ("darwin-arm64",)
    cuda = parse(by_backend.replace('"mlx"', '"cuda"')).variants[0]
    assert (cuda.platforms, cuda.preview, cuda.needs_gpu) == (("linux-x86_64", "windows-x86_64"), ("windows-x86_64",), False)
    remote = SMALLEST.replace('backend = "cpu"', 'backend = "remote"').replace('python = "3.13"\n', "")
    assert (parse(remote).variants[0].name, parse(remote).variants[0].platforms) == ("remote", ())
    weights = SMALLEST.replace("memory_gb = 0.1\n", 'memory_gb = 0.1\n[[variant.weights]]\nsource = "huggingface"\nrepo = "a/b"\nsize_mb = 1\n')
    assert parse(weights).variants[0].weights[0].name == "main"


def test_a_lock_is_defaulted_only_when_there_is_one_or_something_to_make_it_from(tmp_path):
    folder = tmp_path / "p"
    (folder / "locks").mkdir(parents=True)
    assert parse(SMALLEST, folder).variants[0].lock == ""  # no packages: no lock file needed
    (folder / "requirements.in").write_text("numpy\n")
    assert parse(SMALLEST, folder).variants[0].lock == "locks/cpu.txt"  # where `plugins lock` writes it
    (folder / "requirements.in").unlink()
    (folder / "locks" / "cpu.in").write_text("numpy\n")
    assert parse(SMALLEST, folder).variants[0].lock == "locks/cpu.txt"
    (folder / "locks" / "cpu.in").unlink()
    (folder / "locks" / "cpu.txt").write_text("")
    assert parse(SMALLEST, folder).variants[0].lock == "locks/cpu.txt"
    # a variant in one of the studio's environments, or a remote one, never gets one it did not name
    env = SMALLEST.replace('backend = "cpu"', 'backend = "mlx"\nname = "cpu"\nenv = "main"')
    assert parse(env, folder).variants[0].lock == ""


def test_a_plugin_with_no_packages_gets_an_environment_of_its_python_alone(tmp_path):
    folder = plugin_folder(tmp_path)
    m = mf.load(folder, envs=ENVS, trusted=False)
    cmds = su.env_commands(rg.Plugin(m, m.variants[0], "installed", str(folder)), tmp_path / "venv", tool="uv")
    assert cmds == [["uv", "venv", "--allow-existing", "--python", "3.13", str(tmp_path / "venv")]]


# ----- [variant_defaults] -----

TWO = """\
[plugin]
id = "me.two"
name = "Two"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "Two."
zh = "二。"
[licence]
weights = "MIT"
commercial_use = "yes"
outputs = "attribution"
[variant_defaults]
env = "main"
memory_gb = 3
[[variant_defaults.weights]]
source = "huggingface"
repo = "a/b"
size_mb = 10
[[variant]]
backend = "mlx"
[[variant]]
backend = "cuda"
memory_gb = 5
[[variant.weights]]
name = "big"
source = "huggingface"
repo = "a/c"
size_mb = 20
[[op]]
contract = "emotion/1"
"""

TWO_OLD = """\
[plugin]
id = "me.two"
name = "Two"
version = "1.0.0"
protocol = 1
publisher = "me"
code_licence = "MIT"
[about]
en = "Two."
zh = "二。"
[licence]
weights = "MIT"
commercial_use = "yes"
outputs = "attribution"
acceptance = false
verified = false
[[variant]]
name = "mlx"
backend = "mlx"
platforms = ["darwin-arm64"]
env = "main"
entry = "worker.py"
memory_gb = 3
[[variant.weights]]
name = "main"
source = "huggingface"
repo = "a/b"
size_mb = 10
[[variant]]
name = "cuda"
backend = "cuda"
platforms = ["linux-x86_64", "windows-x86_64"]
preview = ["windows-x86_64"]
env = "main"
entry = "worker.py"
memory_gb = 5
[[variant.weights]]
name = "big"
source = "huggingface"
repo = "a/c"
size_mb = 20
[[op]]
contract = "emotion/1"
[op.direction]
style_text = "none"
"""


def test_every_variant_inherits_the_defaults_table_and_may_override_a_key():
    mlx, cuda = parse(TWO).variants
    assert (mlx.name, mlx.env, mlx.memory_gb, [w.repo for w in mlx.weights]) == ("mlx", "main", 3, ["a/b"])
    assert (cuda.name, cuda.env, cuda.memory_gb, [(w.name, w.repo) for w in cuda.weights]) == ("cuda", "main", 5, [("big", "a/c")])
    with pytest.raises(mf.ManifestError) as e:
        parse(TWO.replace("[variant_defaults]\n", '[variant_defaults]\nname = "x"\n'))
    assert "[variant_defaults] name is each variant's own" in str(e.value)
    data = mf.tomllib.loads(TWO)
    data["variant_defaults"] = 3
    with pytest.raises(mf.ManifestError) as e:
        mf.parse(data, "/nowhere/plugin.toml", envs=ENVS)
    assert "[variant_defaults] must be a table" in str(e.value)


def test_the_old_and_the_short_form_read_the_same():
    assert parse(TWO) == parse(TWO_OLD)
    old = SMALLEST.replace('code_licence = "MIT"', 'protocol = 1\ncode_licence = "MIT"').replace(
        'outputs = "unrestricted"', 'outputs = "unrestricted"\nverified = false').replace(
        'backend = "cpu"', 'name = "cpu"\nbackend = "cpu"\nplatforms = []\nentry = "worker.py"')
    assert parse(old) == parse(SMALLEST)


def test_every_bundled_manifest_reads_the_same_with_defaults_written_out():
    for path in rg.BUNDLED.glob("*/plugin.toml"):
        data = mf.tomllib.loads(path.read_text(encoding="utf-8"))
        defaults = data.pop("variant_defaults", {})
        if "variant" in data:
            data["variant"] = [defaults | variant for variant in data["variant"]]
        assert mf.parse(data, path).on() == mf.load(path), path
    assert "variant_defaults" in (ROOT / "src/kakapo/plugins/sarulab.utmos22-strong/plugin.toml").read_text(encoding="utf-8")


# ----- the kit -----

def test_the_kit_accepts_the_smallest_manifest(tmp_path):
    assert len(SMALLEST.splitlines()) == 18
    folder = plugin_folder(tmp_path)
    m, errs = vs.read_manifest(folder)
    assert errs == [], errs
    v = m["variant"][0]
    assert (v["name"], v["entry"], m["plugin"]["protocol"]) == ("cpu", "worker.py", 1)  # what the kit starts and compares
    report = vs.run(folder)
    assert report.ok, report.text()
    assert report.checks["dropped"].ok and report.checks["describe_matches_manifest"].ok


MISTAKES = [  # what the kit refused before the defaults, and still does
    ('id = "me.tone"', 'id = "Me Tone"', "[plugin] id"),
    ('name = "Tone"\n', "", "[plugin] name is missing"),
    ('version = "1.0.0"', 'version = "one"', "[plugin] version"),
    ('code_licence = "MIT"\n', "", "code_licence is missing"),
    ('zh = "测试音。"\n', "", "[about] zh is missing"),
    ('weights = "none"\n', "", "[licence] weights is missing"),
    ('commercial_use = "yes"', 'commercial_use = "maybe"', "commercial_use must be one of"),
    ('outputs = "unrestricted"', 'outputs = "anything"', "outputs must be one of"),
    ('outputs = "unrestricted"', 'outputs = "unrestricted"\nverified = true', "verified is set by the registry maintainer"),
    ('backend = "cpu"', 'backend = "tpu"', "backend must be one of"),
    ('python = "3.13"\n', "", "python is missing"),
    ("memory_gb = 0.1\n", "", "memory_gb is missing"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\nlock = "locks/x.txt"\n', "kakapo plugins lock"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\nentry = "nothing.py"\n', "entry 'nothing.py' is not a file"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\nlock = "locks/cpu.txt"\nno_deps = ["numpy"]\n', "no_deps must be"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\n[[variant.weights]]\nsource = "huggingface"\nrepo = "a/b"\n', "size_mb is missing"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\n[[variant.weights]]\nsize_mb = 1\n', "source is missing"),
    ("memory_gb = 0.1\n", 'memory_gb = 0.1\n[[variant.weights]]\nsource = "url"\n[[variant.weights.files]]\npath = "w"\n'
     'url = "https://example.com/w"\nsha256 = "abc"\nsize_mb = 1\n', "sha256 must be"),
    ('[[op]]\ncontract = "speak/1"\n', "", "[[op]] is missing"),
    ('contract = "speak/1"', 'contract = "speak"', "contract must be an operation"),
    ('contract = "speak/1"', 'contract = "speak/1"\nuntimmed = true', "untimmed is not a key of [[op]]"),
    ('contract = "speak/1"', 'contract = "speak/1"\n[op.direction]\nmood = "sometimes"', "mood must be native, emulated or none"),
    ('contract = "speak/1"', 'contract = "embed_speaker/1"\nspace = "x"', "dim is missing"),
    ('contract = "speak/1"', 'contract = "score_quality/1"\nscale = {lowest = 5, highest = 1, better = "higher"}\nmeasure = "m"', "highest 1 not above lowest 5"),
    ('contract = "speak/1"', 'contract = "score_quality/1"\nscale = {lowest = 1, highest = 5, better = "higher"}', "measure is missing"),
    ('code_licence = "MIT"', 'code_licence = "MIT"\nprotocol = 2', "protocol must be 1"),
]


@pytest.mark.parametrize("old,new,said", MISTAKES, ids=[m[2][:30] for m in MISTAKES])
def test_the_kit_still_refuses_each_mistake(tmp_path, old, new, said):
    assert old in SMALLEST
    folder = plugin_folder(tmp_path, SMALLEST.replace(old, new, 1))
    _, errs = vs.read_manifest(folder)
    assert any(said in e for e in errs), errs


def test_the_kit_takes_what_the_studio_takes_and_lists_every_problem_at_once(tmp_path):
    # outputs = "attribution", no verified, no platforms, weights without a name: refused by the kit before, read by the studio
    folder = plugin_folder(tmp_path, TWO.replace('env = "main"\n', 'python = "3.13"\n'))
    assert vs.read_manifest(folder)[1] == []
    folder = plugin_folder(tmp_path, SMALLEST.replace('code_licence = "MIT"\n', "").replace('outputs = "unrestricted"', 'outputs = "x"'), name="q")
    errs = vs.read_manifest(folder)[1]
    assert any("code_licence" in e for e in errs) and any("outputs" in e for e in errs), errs


# ----- what the kit hands over and what it checks a result against -----

HEARD = """\
[plugin]
id = "me.heard"
name = "Heard"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "Heard."
zh = "听。"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[[variant]]
backend = "cpu"
python = "3.13"
memory_gb = 0.1
[[op]]
contract = "{op}"
{keys}
"""

HEARD_WORKER = '''\
import os
import time
import wave

from _vs_worker import Worker, WorkerError

READER = {reader!r}


class Heard(Worker):
    plugin = "me.heard@1.0.0"
    variant = "cpu"
    ops = [{op!r}]

    def load(self, weights, cache, tmp, options, progress):
        progress(1.0, "ready")
        return {{}}

    def run_item(self, op, item, options, progress):
        src = self.path(item["audio"])
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The recording is not there.")
        if READER == "wave":
            with wave.open(src, "rb") as w:  # PCM only: a float WAV fails here, as it failed in the studio
                w.getnframes()
        for k in range(3):
            time.sleep(0.01)
            progress((k + 1) / 3, "listening")
        return {result}


if __name__ == "__main__":
    Heard().serve()
'''


def heard(tmp_path, op, keys, result, reader="any"):
    worker = HEARD_WORKER.format(reader=reader, op=op, result=result)
    return plugin_folder(tmp_path, HEARD.format(op=op, keys=keys), worker, name=f"h-{reader}-{len(list(tmp_path.iterdir()))}")


def test_the_kit_writes_float_wavs_and_reads_them_back(tmp_path):
    kit.write_wav(tmp_path / "f.wav", 0, 16000, channels=2, frames=1601, float32=True)
    kit.write_wav(tmp_path / "p.wav", 0, 16000, channels=2, frames=1601)
    f, p = kit.wav_info(str(tmp_path / "f.wav"))[0], kit.wav_info(str(tmp_path / "p.wav"))[0]
    assert (f["float"], p["float"]) == (True, False)
    assert {k: f[k] for k in ("sample_rate", "channels", "frames")} == {k: p[k] for k in ("sample_rate", "channels", "frames")} == \
        {"sample_rate": 16000, "channels": 2, "frames": 1601}
    try:
        import soundfile
    except ImportError:
        return
    x, sr = soundfile.read(str(tmp_path / "f.wav"), dtype="float32")
    assert (sr, x.shape, soundfile.info(str(tmp_path / "f.wav")).subtype) == (16000, (1601, 2), "FLOAT")


def test_a_worker_that_reads_pcm_only_fails_on_the_float_wav_the_studio_sends(tmp_path):
    keys = 'measure = "m"\nscale = {lowest = 1, highest = 5, better = "higher"}'
    ok = vs.run(heard(tmp_path, "score_quality/1", keys, '{"score": 3.0}'))
    assert ok.ok, ok.text()
    report = vs.run(heard(tmp_path, "score_quality/1", keys, '{"score": 3.0}', reader="wave"))
    assert "golden" in report.findings
    assert "golden 2" in report.checks["golden"].detail and "32-bit float WAV" in report.checks["golden"].detail
    assert "golden 0" not in report.checks["golden"].detail  # the PCM ones it reads


def test_a_score_off_its_declared_scale_is_a_finding(tmp_path):
    keys = 'measure = "m"\nscale = {lowest = 1, highest = 5, better = "higher"}'
    report = vs.run(heard(tmp_path, "score_quality/1", keys, '{"score": 8.0}'))
    assert "outputs" in report.findings
    assert "the score 8.0 is off the manifest's scale, 1 to 5" in report.checks["outputs"].detail


def test_emotion_scores_are_exactly_the_declared_labels(tmp_path):
    keys = 'labels = ["happy", "sad"]'
    assert vs.run(heard(tmp_path, "emotion/1", keys, '{"scores": {"happy": 0.4, "sad": 0.6}}')).ok
    report = vs.run(heard(tmp_path, "emotion/1", keys, '{"scores": {"happy": 0.4, "calm": 0.6}}'))
    assert "outputs" in report.findings
    detail = report.checks["outputs"].detail
    assert "scores ['calm'], which [[op]] labels does not list" in detail and "no score for ['sad']" in detail
