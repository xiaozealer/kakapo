"""`kakapo plugins new` and `plugins shim` (runtime/scaffold.py): for every operation the conformance kit has golden
requests for, the folder `new` makes passes the kit as it is, run by a Python with nothing but its standard library; two
operations make one plugin, two backends share [variant_defaults]; what `new` refuses; the shim copy kept current, and
the kit's note on an older one; `plugins check` names what a manifest lacks in its folder."""
import importlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

from kakapo.runtime import manifest as mf
from kakapo.runtime import plugins_cli
from kakapo.runtime import scaffold as sc

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk"
SHIM = SDK / "kakapo_plugin" / "_vs_worker.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit = importlib.import_module("vs_conformance.kit")
posix = pytest.mark.skipif(os.name == "nt", reason="the standard-library-only Python is a shell script")

# What a newcomer gets is short: the ceilings of a one-operation scaffold's files, in lines.
MANIFEST_MOST = 36
WORKER_MOST = 30
README_MOST = 10


@pytest.fixture(scope="module")
def stdlib_python(tmp_path_factory):
    """A Python that sees its standard library only (-S: no site-packages, so no numpy or soundfile), as a plugin's
    environment made from an empty lock would be."""
    f = tmp_path_factory.mktemp("py") / "python"
    f.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n')
    f.chmod(0o755)
    return str(f)


def new(tmp_path, *args, capsys=None):
    code = plugins_cli.main(["new", *args])
    return code, (capsys.readouterr() if capsys else None)


def make(tmp_path, ops, backends=("cpu",), pid="me.mymodel"):
    return sc.make(pid, list(ops), list(backends), tmp_path / pid)


def test_every_operation_the_kit_has_requests_for_has_a_scaffold():
    assert set(sc.OPS) == set(kit.GOLDEN_OPS)
    assert all(kit.has_golden(op) for op in sc.OPS)


SHAPES = [(op, None) for op in sorted(sc.OPS)] + [("speak/1", "preset")]  # every scaffold, speak/1's preset one too


@posix
@pytest.mark.parametrize("op,voice", SHAPES)
def test_a_new_plugin_passes_the_kit_as_it_is_with_the_standard_library_alone(tmp_path, stdlib_python, op, voice, capsys):
    folder = tmp_path / "me.mymodel"
    code, said = new(tmp_path, "me.mymodel", "--op", op, *(["--voice", voice] if voice else []), "--dir", str(folder), capsys=capsys)
    assert code == 0, said.err
    assert sorted(p.name for p in folder.iterdir()) == ["LICENSE_SDK", "README.md", "_vs_worker.py", "plugin.toml", "worker.py"]
    assert (folder / "LICENSE_SDK").read_bytes() == (SDK / "LICENSE").read_bytes()
    report = vs.run(folder, python=stdlib_python)
    assert report.ok, report.text()
    m = mf.load(folder, trusted=False)
    assert [o.contract for o in m.ops] == [op] and plugins_cli.check_folder(folder) == (m, [])
    # what the author reads: short, every key of [[op]] says what it is for, one place for the model, one failure
    toml, worker = (folder / "plugin.toml").read_text(), (folder / "worker.py").read_text()
    assert len(toml.splitlines()) <= MANIFEST_MOST and len(worker.splitlines()) <= WORKER_MOST, (len(toml.splitlines()), len(worker.splitlines()))
    assert len((folder / "README.md").read_text().splitlines()) <= README_MOST
    keys = [x for x in toml.split("[[op]]", 1)[1].splitlines()[2:] if re.match(r"^[a-z_]+ = ", x)]
    assert all("  # " in x for x in keys), keys
    assert worker.count("# your model here") == 1 and worker.count("how an item fails") == 1
    assert re.findall(r"^    def (\w+)", worker, re.M) == ["load", "run_item"]
    assert 'code_licence = "fill in"' in toml and 'weights = "fill in"' in toml and "verified" not in toml
    assert (folder / "_vs_worker.py").read_bytes() == SHIM.read_bytes()
    assert max(map(len, worker.splitlines())) <= 120
    compile(worker, "worker.py", "exec")
    imports = re.search(r"^from _vs_worker import (.*)$", worker, re.M).group(1)
    assert ("WorkerError" in imports) == ("raise WorkerError" in worker)  # imported when it is used


def test_the_preset_speak_scaffold_speaks_in_its_own_voices_and_drops_clips(tmp_path, capsys):
    folder = tmp_path / "me.say"
    code, said = new(tmp_path, "me.say", "--op", "speak/1", "--voice", "preset", "--dir", str(folder), capsys=capsys)
    assert code == 0, said.err
    voice = mf.load(folder, trusted=False).ops[0].voice
    assert voice.modes == ("preset",) and voice.refs_max == 0 and "refs" not in (folder / "plugin.toml").read_text()
    assert '"voice.refs"' in (folder / "worker.py").read_text()
    readme = (folder / "README.md").read_text()
    narrator = [x for x in readme.splitlines() if "narrator" in x]  # one line: its `plugins try` line, with the note
    assert len(narrator) == 1 and sc.PRESET_NOTE in narrator[0] and 'plugins try . --text "' in narrator[0], readme
    assert sc.PRESET_NOTE in said.out
    clone = make(tmp_path, ["speak/1"], pid="me.clone")
    assert mf.load(clone, trusted=False).ops[0].voice.modes == ("clone",) and "narrator" not in (clone / "README.md").read_text()
    report = vs.run(folder)
    assert report.ok and report.checks["dropped"].ok, report.text()


def test_voice_is_for_speak_only(tmp_path, capsys):
    code, said = new(tmp_path, "me.x", "--op", "score_quality/1", "--voice", "preset", "--dir", str(tmp_path / "x"), capsys=capsys)
    assert code == 1 and "--voice is for speak/1 only" in said.err and "score_quality/1" in said.err and not (tmp_path / "x").exists()
    with pytest.raises(sc.Refused, match="no voice 'design'"):
        sc.make("me.x", ["speak/1"], ["cpu"], tmp_path / "y", voice="design")
    folder = sc.make("me.x", ["speak/1", "score_quality/1"], ["cpu"], tmp_path / "z", voice="preset")  # speak/1 is among them
    assert 'modes = ["preset"]' in (folder / "plugin.toml").read_text()


DOCS = (ROOT / "docs" / "PLUGINS.md").read_text(encoding="utf-8")
FILLED_BY_SHIM = {"speak/1": {"lowering"}, "design_voice/1": {"lowering"}, "embed_speaker/1": {"dim"}}


def _toml_keys(text: str) -> set:
    """[[op]]'s keys as table.key ("voice.modes"), of the lines that are not comments."""
    keys, table = set(), ""
    for line in text.splitlines():
        if line.startswith("[op."):
            table = line.split("]")[0][4:] + "."
        elif re.match(r"^[a-z_]+ = ", line):
            keys.add(table + line.split(" = ")[0])
    return keys - {"contract"}


@pytest.mark.parametrize("op,voice", SHAPES)
def test_each_scaffold_agrees_with_its_operations_section_of_the_guide(op, voice):
    """The keys the scaffold's [[op]] sets are keys its section shows, and its stand-in result has every key of the
    section's result (but those the shim fills in)."""
    section = re.search(r"```toml op\n(.*?)```", DOCS.split(f"### {op}\n", 1)[1], re.S).group(1)
    ours = _toml_keys("\n".join(sc._op_lines("me.x", sc.op_def(op, voice))))
    assert ours <= _toml_keys(section), sorted(ours - _toml_keys(section))
    shown = json.loads(re.search(rf"```json result {re.escape(op)}\n(.*?)```", DOCS, re.S).group(1))
    body = sc.op_def(op, voice).body
    assert all(f'"{k}"' in body for k in set(shown) - FILLED_BY_SHIM.get(op, set())), (sorted(shown), body)
    assert "flags" in shown and '"flags":' in body


def test_two_operations_make_one_plugin_that_serves_both(tmp_path):
    folder = make(tmp_path, ["speak/1", "score_quality/1"])
    report = vs.run(folder)
    assert report.ok, report.text()
    assert report.checks["dropped"].ok  # its speak/1 lists the controls it does not honour (the shim does)
    assert [o.contract for o in mf.load(folder).ops] == ["speak/1", "score_quality/1"]
    assert 'if op == "speak/1":' in (folder / "worker.py").read_text()


def test_every_operation_in_one_worker_keeps_its_lines_short(tmp_path):
    folder = make(tmp_path, sorted(sc.OPS))
    worker = (folder / "worker.py").read_text()
    compile(worker, "worker.py", "exec")
    assert max(map(len, worker.splitlines())) <= 120
    assert len(mf.load(folder).ops) == len(sc.OPS)


def test_two_backends_share_variant_defaults(tmp_path):
    folder = make(tmp_path, ["emotion/1"], ["mlx", "cuda"])
    toml = (folder / "plugin.toml").read_text()
    lines = toml.splitlines()
    assert any(x.startswith("[variant_defaults]") for x in lines) and lines.count("[[variant]]") == 2 and toml.count("python =") == 1
    m = mf.load(folder)
    assert [(v.name, v.backend, v.platforms, v.python) for v in m.variants] == [
        ("mlx", "mlx", ("darwin-arm64",), "3.13"), ("cuda", "cuda", ("linux-x86_64", "windows-x86_64"), "3.13")]
    report = vs.run(folder, variant="mlx" if sys.platform == "darwin" else "cuda")
    assert report.ok, report.text()


def test_what_new_refuses(tmp_path, capsys):
    for pid in ("mymodel", "Me.Model", "me/model"):
        code, said = new(tmp_path, pid, "--op", "speak/1", "--dir", str(tmp_path / "x"), capsys=capsys)
        assert code == 1 and "publisher.name" in said.err and not (tmp_path / "x").exists()
    code, said = new(tmp_path, "me.x", "--op", "sing/1", "--dir", str(tmp_path / "x"), capsys=capsys)
    assert code == 1 and "no operation 'sing/1'" in said.err and "score_quality/1" in said.err and "speak/1" in said.err
    full = tmp_path / "full"
    full.mkdir()
    (full / "notes.txt").write_text("mine")
    code, said = new(tmp_path, "me.x", "--op", "speak/1", "--dir", str(full), capsys=capsys)
    assert code == 1 and "not empty" in said.err and sorted(p.name for p in full.iterdir()) == ["notes.txt"]
    code, said = new(tmp_path, "sarulab.utmos22-strong", "--op", "score_quality/1", "--dir", str(tmp_path / "y"), capsys=capsys)
    assert code == 1 and "bundled" in said.err
    code, said = new(tmp_path, "me.x", "--dir", str(tmp_path / "z"), capsys=capsys)
    assert code == 1 and "--op" in said.err
    empty = tmp_path / "empty"
    empty.mkdir()
    assert new(tmp_path, "me.x", "--op", "score_quality", "--dir", str(empty))[0] == 0  # an empty folder is used; /1 is implied
    assert 'contract = "score_quality/1"' in (empty / "plugin.toml").read_text()


def test_new_says_what_to_type_next_and_list_says_what_each_operation_is_for(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, said = new(tmp_path, "me.snr", "--op", "score_quality/1", capsys=capsys)
    assert code == 0 and (tmp_path / "me.snr" / "worker.py").is_file()
    out = said.out
    # in order: the "fill in" values, the kit, adding it in place, then `plugins try` on a recording; never the studio
    nxt = [x.strip().split("  # ")[0].strip() for x in out.split("Next:", 1)[1].strip().splitlines()]
    assert nxt == ["edit me.snr/plugin.toml", "kakapo plugins check me.snr --run",
                   "kakapo plugins add me.snr --link --setup", "kakapo plugins try me.snr clip.wav"], nxt
    assert '"fill in"' in out and 'the quality step uses it only with measure = "utmos22-strong"' in out
    assert "kakapo studio" not in out and "steps --" not in out
    readme = (tmp_path / "me.snr" / "README.md").read_text()
    assert "kakapo plugins check . --run" in readme and "kakapo plugins try . clip.wav" in readme
    assert "edit plugin.toml" in readme
    # the try line fits the operation: a text for speak/1, sfx/1 and music/1; --op when there are several; none for
    # an operation `plugins try` does not run (the kit's line says so)
    assert sc.next_commands("me.s", "s", ["speak/1"])[-1][0] == 'kakapo plugins try s --text "Hello there."'
    assert sc.next_commands("me.s", "s", ["sfx/1"])[-1][0].startswith("kakapo plugins try s --text ")
    words = sc.next_commands("me.t", "t", ["translate/1"])
    assert words[-1][0] == 'kakapo plugins try t --text "We bake every morning." --to zh' and "translation" in words[-1][1]
    assert "does not run" not in words[1][1]
    both = [c for c, _ in sc.next_commands("me.s", "s", ["speak/1", "emotion/1"])]
    assert both[-2:] == ['kakapo plugins try s --op speak/1 --text "Hello there."',
                         "kakapo plugins try s --op emotion/1 clip.wav"]
    chat = sc.next_commands("me.c", "c", ["chat/1"])
    assert [c for c, _ in chat][-1] == "kakapo plugins add c --link --setup" and "chat/1" in chat[1][1]
    voice = sc.next_commands("me.v", "v", ["embed_speaker/1"])[-1][1]
    assert 'the voiceprint step uses it only with space = "funasr.campplus:mean-1.5s"' in voice
    code, said = new(tmp_path, "--list", capsys=capsys)
    studio = sorted(f.stem.replace("_1", "/1") for f in (ROOT / "src" / "kakapo" / "ops").glob("*_1.json") if f.stem != "protocol_1")
    assert code == 0 and [x.split()[0] for x in said.out.splitlines()] == list(sc.OPS) and sorted(sc.OPS) == studio


def test_an_operation_new_cannot_make_yet_is_listed_with_the_reason_and_refused_with_it(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sc, "OPS", {c: o for c, o in sc.OPS.items() if c != "translate/1"})  # as if the kit had no requests
    code, said = new(tmp_path, "--list", capsys=capsys)
    line = [x for x in said.out.splitlines() if x.startswith("translate/1")]
    assert code == 0 and len(said.out.splitlines()) == len(sc.OPS) + 1 and line and sc.NO_SCAFFOLD in line[0]
    code, said = new(tmp_path, "me.x", "--op", "translate/1", "--dir", str(tmp_path / "x"), capsys=capsys)
    assert code == 1 and sc.NO_SCAFFOLD in said.err and not (tmp_path / "x").exists()


def test_shim_check_finds_a_stale_copy_and_shim_refreshes_it(tmp_path, capsys):
    folder = make(tmp_path, ["diarize/1"])
    old = SHIM.read_text().replace(f"SHIM_VERSION = {kit.SHIM_VERSION}", "SHIM_VERSION = 1")
    (folder / "_vs_worker.py").write_text(old)
    assert plugins_cli.main(["shim", str(folder), "--check"]) == 1
    assert f"has shim 1, the SDK's is {kit.SHIM_VERSION}" in capsys.readouterr().out
    report = vs.run(folder)  # older is advice, never a fault
    assert report.ok and f"kakapo plugins shim {folder}" in report.checks["shim"].detail, report.text()
    assert plugins_cli.main(["shim", str(folder)]) == 0
    assert (folder / "_vs_worker.py").read_bytes() == SHIM.read_bytes()
    assert plugins_cli.main(["shim", str(folder), "--check"]) == 0
    assert "shim" not in vs.run(folder).checks
    assert plugins_cli.main(["shim", str(tmp_path / "nowhere")]) == 1


def test_refresh_preserves_author_license_and_refuses_conflicting_sdk_terms(tmp_path):
    folder = make(tmp_path, ["diarize/1"])
    (folder / "LICENSE").write_text("Plugin terms")
    (folder / "LICENSE_SDK").write_text("Custom SDK terms")
    with pytest.raises(sc.Refused, match="different terms"):
        sc.write_shim(folder)
    assert (folder / "LICENSE_SDK").read_text() == "Custom SDK terms"
    (folder / "LICENSE_SDK").unlink()
    sc.write_shim(folder)
    assert (folder / "LICENSE_SDK").read_bytes() == (SDK / "LICENSE").read_bytes()
    assert (folder / "LICENSE").read_text() == "Plugin terms"


def test_the_kit_knows_the_sdks_shim_version_and_new_copies_the_sdks_shim():
    assert kit.SHIM_VERSION == sc.shim_version(SHIM)
    assert sc.shim_source().read_bytes() == SHIM.read_bytes()


def test_plugins_check_names_what_the_manifest_lacks_in_its_folder(tmp_path, capsys):
    folder = make(tmp_path, ["chat/1"])
    (folder / "worker.py").unlink()
    assert plugins_cli.main(["check", str(folder)]) == 1
    assert "entry 'worker.py' is not a file in the plugin folder" in capsys.readouterr().err
