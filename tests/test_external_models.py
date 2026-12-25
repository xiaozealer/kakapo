"""Models used where the user keeps them: runtime/external.py, runtime/local_inspect.py, the pool, and their routes.
The models are tiny made-up files. Nothing here loads one, starts a real worker or uses the network."""
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from kakapo import config, narrators  # noqa: E402
from kakapo.runtime import external, manifest, select  # noqa: E402
from kakapo.runtime import local_inspect as li  # noqa: E402
from kakapo.runtime import pool as pools  # noqa: E402
from kakapo.runtime import registry as rg  # noqa: E402
from kakapo.runtime import setup as su  # noqa: E402
from kakapo.services import speak, steps  # noqa: E402
from kakapo.studio import plugins_api  # noqa: E402

LINKS = pytest.mark.skipif(sys.platform == "win32", reason="making links needs a permission on Windows")


def tensors(path, names, data=b"\0" * 8):
    head = json.dumps({n: {"dtype": "F32", "shape": [2], "data_offsets": [i * 8, i * 8 + 8]} for i, n in enumerate(names)}).encode()
    Path(path).write_bytes(struct.pack("<Q", len(head)) + head + data * len(names))


def write(folder, **files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, obj in files.items():
        (folder / f"{name}.json").write_text(json.dumps(obj), encoding="utf-8")
    return folder


def whisper(folder, **cfg):
    write(folder, config={"model_type": "whisper", "architectures": ["WhisperForConditionalGeneration"], "d_model": 8, "vocab_size": 51865, **cfg},
          generation_config={"lang_to_id": {"<|en|>": 1, "<|fr|>": 2}}, preprocessor_config={"sampling_rate": 16000},
          tokenizer={"a": 1}, tokenizer_config={"b": 1})
    tensors(folder / "model.safetensors", ["model.encoder.conv1.weight", "model.decoder.embed_tokens.weight"])
    return folder


def vits(folder, tok=None, **cfg):
    write(folder, config={"model_type": "vits", "architectures": ["VitsModel"], "sampling_rate": 16000, "num_speakers": 1, **cfg},
          vocab={"a": 1, "b": 2}, tokenizer_config={"phonemize": False, "is_uroman": False, "language": "fra", **(tok or {})})
    tensors(folder / "model.safetensors", ["text_encoder.embed_tokens.weight", "decoder.conv_pre.weight"])
    return folder


def chat(folder):
    write(folder, config={"model_type": "qwen2", "architectures": ["Qwen2ForCausalLM"]}, tokenizer={"a": 1})
    tensors(folder / "model.safetensors", ["model.embed_tokens.weight"])
    return folder


def shot(folder):
    return {str(p): (p.lstat().st_size, p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else b"") for p in sorted(Path(folder).rglob("*"))}


class FakePool:
    """Stands in for the worker pool: remembers what was asked, and answers as `answer` says."""

    def __init__(self):
        self.asked, self.stopped, self.busy, self.answer = [], [], [], None

    def run(self, plugin, op, items, **kw):
        self.asked.append((plugin.id, op, items))
        if self.answer is not None:
            return self.answer(plugin, op, items, **kw)
        if op == "speak/1":
            import numpy as np
            import soundfile as sf

            sf.write(items[0]["out"], np.sin(np.arange(16000) / 20).astype("float32") * 0.3, 16000)
            return {"items": [{"key": "test", "ok": True}]}
        return {"items": [{"key": "test", "ok": True, "text": "the quick brown fox"}]}

    def runs(self, plugin):
        return self.busy

    def cancel(self, plugin, run_id=None):
        return True

    def stop(self, plugin):
        self.stopped.append(plugin.id)


class Desk:
    def __init__(self, tmp_path):
        self.tmp, self.ws, self.pool, self.uses = tmp_path, tmp_path / "ws", FakePool(), {}
        self.ws.mkdir()
        app = FastAPI()
        self.router = plugins_api.mount(app, self.ws, budget=64, in_use=lambda p: self.uses.get(p.id), test_pool=lambda: self.pool)
        self.client = TestClient(app, client=("127.0.0.1", 5000))
        self.far = TestClient(app, client=("10.0.0.9", 5000))

    def post(self, url, body=None, code=200):
        r = self.client.post(url, json=body or {})
        assert r.status_code == code, r.text
        return r.json()

    def inspect(self, folder, code=200):
        return self.post("/api/models/local/inspect", {"folder": str(folder)}, code)

    def wait(self, job):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            j = self.client.get(f"/api/plugins/jobs/{job}").json()
            if j["state"] != "running":
                return j
            time.sleep(0.01)
        raise AssertionError("the job did not end")

    def add(self, folder, **body):
        got = self.post("/api/models/local/add", {"token": self.inspect(folder)["token"], **body})
        assert self.wait(got["job"])["result"] == {"id": got["id"]}
        return got["id"]

    def act(self, pid, action, **body):
        return self.wait(self.post(f"/api/models/local/{pid}/{action}", body)["job"])

    def row(self, pid):
        return next(x for x in self.client.get("/api/models/local").json()["external"] if x["id"] == pid)

    def plugin(self, pid):
        return rg.load(workspace=self.ws).get(pid)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKAPO_LOCAL_MODELS", str(tmp_path / "private"))
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hf"))
    monkeypatch.setattr(su, "_env_ready", lambda *a: True)
    yield Desk(tmp_path)
    steps.refresh()


# ---------------- what a folder is
@pytest.mark.parametrize("platform,backend", [
    ("darwin-arm64", "mlx"), ("windows-x86_64", "cpu"), ("windows-x86_64", "cuda"),
    ("linux-x86_64", "cpu"), ("linux-x86_64", "cuda"),
])
def test_import_uses_runtime_builds_across_platforms(desk, platform, backend):
    from kakapo import hub

    reg = rg.load(workspace=desk.ws, platform=platform, backend=backend)
    for make in (whisper, vits):
        folder = make(desk.tmp / f"renamed-{make.__name__}")
        found = li.inspect(str(folder), desk.ws, registry=reg)
        assert found.status == "ready" and found.memory_gb == hub.estimate_memory_gb(found.bytes)
        pid = li.register(found, li.hash_files(found.real, found.files), desk.ws, plugin_id=li.new_id(found.family))
        model = rg.load(workspace=desk.ws, platform=platform, backend=backend).get(pid)
        assert model.variant and model.variant.backend == reg.get(found.runtime).variant.backend
        assert model.source == "external" and Path(su.weights_paths(model, desk.ws)["main"]).samefile(folder)


def test_whisper_language_metadata_takes_precedence_over_vocabulary_size(desk):
    folder = whisper(desk.tmp / "speech", vocab_size=51864)
    assert desk.inspect(folder)["languages"] == ["en", "fr"]
    write(folder, generation_config={"is_multilingual": False})
    assert desk.inspect(folder)["languages"] == ["en"]
    write(folder, generation_config={})
    got = desk.inspect(folder)
    assert got["needs_language"] and not got["languages"]
    pid = desk.add(folder, language="fr")
    assert desk.row(pid)["languages"] == ["fr"]
    assert desk.act(pid, "test")["state"] == "done"
    assert "lang" not in desk.pool.asked[-1][2][0]


def test_search_offers_only_the_audited_runtime_and_layout(desk, monkeypatch):
    from kakapo import hub

    folder = whisper(desk.tmp / "model")
    got = desk.inspect(folder)
    base = dict(family=got["family"], runtime=got["runtime"], contract="transcribe/1", runs=True, formats=[".safetensors"])
    cases = [{}, {"runtime": "unreviewed"}, {"contract": "speak/1"}, {"formats": [".bin"]},
             {"runs": False}, {"convert": "needed"}, {"family": "unknown"}]
    rows = [dict({**base, **changes}, repo=f"someone/model-{i}") for i, changes in enumerate(cases)]
    monkeypatch.setattr(hub, "search", lambda *a, **kw: rows)
    result = desk.client.get("/api/hub/search?task=listening").json()
    assert [r["can_inspect_local"] for r in result["rows"]] == [True] + [False] * (len(rows) - 1)


def test_inspect_reads_a_whisper_and_touches_nothing(desk, monkeypatch):
    folder = whisper(desk.tmp / "My Whisper")
    before = shot(desk.tmp)
    monkeypatch.setattr(li, "hash_files", lambda *a: pytest.fail("inspect hashed the weights"))
    got = desk.inspect(folder)
    assert (got["status"], got["task"], got["family"], got["actions"]) == ("ready", "listening", "whisper", ["add"])
    assert got["languages"] == ["en", "fr"] and got["name"] == "My Whisper" and got["token"] and got["origin"] is None
    assert got["bytes"] == sum(p.stat().st_size for p in folder.iterdir()) and got["hardware"]["fit"] == "fits"
    assert shot(desk.tmp) == before


@pytest.mark.parametrize("tok, languages, asks", [
    ({}, ["fr"], False), ({"language": None}, [], True), ({"language": None, "phonemize": True}, ["en"], False), ({"language": "yor"}, ["yor"], False)])
def test_the_language_of_a_voice(desk, tok, languages, asks):
    got = desk.inspect(vits(desk.tmp / "v", tok))
    assert (got["status"], got["languages"], got["needs_language"]) == ("ready", languages, asks)


def broken(change):
    def make(tmp):
        folder = whisper(tmp / "m")
        change(folder)
        return folder
    return make


def shards(folder, present=("model-00001-of-00002.safetensors",), names=("model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors")):
    (folder / "model.safetensors").unlink()
    write(folder, **{"model.safetensors.index": {"weight_map": {f"t{i}": n for i, n in enumerate(names)}}})
    for n in present:
        tensors(folder / n, ["model.encoder.conv1.weight", "model.decoder.embed_tokens.weight"])


@pytest.mark.parametrize("change, status, missing", [
    (lambda f: (f / "model.safetensors").unlink(), "incomplete", ["model.safetensors"]),
    (lambda f: (f / "config.json").unlink(), "incomplete", ["config.json"]),
    (lambda f: (f / "tokenizer.json").unlink(), "incomplete", ["tokenizer.json"]),
    (lambda f: (f / "preprocessor_config.json").unlink(), "incomplete", ["preprocessor_config.json"]),
    (lambda f: (f / "model.safetensors").write_bytes((f / "model.safetensors").read_bytes()[:-3]), "incomplete", ["model.safetensors"]),
    (lambda f: (f / "model.safetensors").write_bytes(b"\xff" * 64), "incomplete", ["model.safetensors"]),
    (lambda f: (f / "model.safetensors").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 9\n"), "incomplete", ["model.safetensors"]),
    (shards, "incomplete", ["model-00002-of-00002.safetensors"]),
    (lambda f: shards(f, names=("../outside.safetensors",)), "unsupported", []),
    (lambda f: ((f / "model.safetensors").unlink(), (f / "pytorch_model.bin").write_bytes(b"x")), "unsupported", []),
    (lambda f: tensors(f / "model.safetensors", ["encoder.blocks.0.mlp1.weight"]), "unsupported", []),  # MLX's own layout
    (lambda f: write(f, adapter_config={"base_model_name_or_path": "someone/else"}), "unsupported", []),
    (lambda f: write(f, config={"model_type": "whisper", "d_model": 8, "quantization_config": {"bits": 4}}), "unsupported", []),
    (lambda f: write(f, config={"model_type": "whisper", "d_model": 8, "custom_pipelines": {"x": {"impl": "a.B"}}}), "unsupported", []),
    (lambda f: write(f, config={"model_type": "never-heard-of"}), "unsupported", []),
    (lambda f: (f / "config.json").write_text("[" * 5000), "unsupported", []),
])
def test_what_cannot_be_used_says_why(desk, change, status, missing):
    got = desk.inspect(broken(change)(desk.tmp))
    assert (got["status"], got["missing"]) == (status, missing), got["problem"]
    assert got["token"] is None and got["actions"] == [] and got["problem"]["en"] and got["problem"]["zh"]
    assert str(desk.tmp) not in json.dumps(got["problem"])


def test_unsupported_voices_and_formats(desk):
    assert desk.inspect(vits(desk.tmp / "a", {"is_uroman": True}))["status"] == "unsupported"
    assert desk.inspect(vits(desk.tmp / "b", num_speakers=4))["status"] == "unsupported"
    (desk.tmp / "c").mkdir()
    (desk.tmp / "c" / "model.gguf").write_bytes(b"GGUF")
    assert "GGUF" in desk.inspect(desk.tmp / "c")["problem"]["en"]


def test_weights_beside_safetensors_are_not_part_of_the_model(desk):
    folder = whisper(desk.tmp / "m")
    (folder / "pytorch_model.bin").write_bytes(b"pickle")
    (folder / "notes.txt").write_text("mine")
    pid = desk.add(folder)
    assert "model.safetensors" in external.get(pid, desk.ws)["files"] and "pytorch_model.bin" not in external.get(pid, desk.ws)["files"]
    (folder / "notes.txt").write_text("edited")
    assert desk.row(pid)["state"] == "ready"


@pytest.mark.parametrize("path", ["", "relative/folder", "~nobody-here/x", "/no/such/folder", "a\0b"])
def test_a_path_that_is_no_folder(desk, path):
    desk.inspect(path, 400)


def test_only_from_this_computer(desk):
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    calls = [("post", "/api/models/local/inspect", {"folder": str(folder)}), ("post", "/api/models/local/add", {"token": "x"}),
             ("get", "/api/models/local", None), ("get", f"/api/models/local/{pid}/sample", None), ("delete", f"/api/models/local/{pid}", None),
             ("delete", f"/api/plugins/{pid}", None), *[("post", f"/api/models/local/{pid}/{a}", {"folder": "/x"}) for a in ("test", "recheck", "locate")]]
    for method, url, body in calls:
        assert desk.far.request(method, url, json=body).status_code == 403, url
    assert external.get(pid, desk.ws)


@pytest.mark.parametrize("place", ["models/plugins/x/main", "ws/studio/m", "private/models/m", "models/hub/loose"])
def test_kakapos_own_folders_are_refused(desk, place):
    desk.inspect(whisper(desk.tmp / place), 400)


def test_a_folder_around_kakapos_models_is_refused(desk):
    (desk.tmp / "models" / "plugins").mkdir(parents=True)
    desk.inspect(whisper(desk.tmp / "models"), 400)


# ---------------- Hugging Face caches
def cached(root, make=whisper, revisions=("a" * 40,), repo="models--someone--tiny", main=None):
    """A cache as the Hub's library lays it out: files are links to blobs."""
    top = root / repo
    for rev in revisions:
        plain = make(root / f".plain-{rev[:4]}")
        snap = top / "snapshots" / rev
        snap.mkdir(parents=True)
        (top / "blobs").mkdir(exist_ok=True)
        for f in plain.iterdir():
            blob = top / "blobs" / f"{f.name}-{rev[:4]}"
            shutil.copyfile(f, blob)
            (snap / f.name).symlink_to(Path("../../blobs") / blob.name)
        shutil.rmtree(plain)
    (top / "refs").mkdir()
    (top / "refs" / "main").write_text(main or revisions[0])
    return top


@LINKS
@pytest.mark.parametrize("cache", ["hf", "models/hub", "models/hub-override"])  # the user's own, and the one Kakapo downloads into
def test_a_cache_snapshot_is_used_and_protected(desk, cache, monkeypatch):
    override = cache.endswith("-override")
    cache = cache.removesuffix("-override")
    (desk.tmp / cache).mkdir(parents=True)
    if cache == "models/hub" and not override:
        monkeypatch.delenv("HF_HUB_CACHE")
        monkeypatch.setenv("HF_HOME", str(desk.tmp / "hf-home"))
    top = cached(desk.tmp / cache, revisions=("a" * 40, "b" * 40), main="b" * 40)
    got = desk.inspect(top)
    assert got["folder"].endswith("b" * 40) and got["name"] == "tiny" and got["origin"] == {"repo": "someone/tiny", "revision": "b" * 40}
    assert {(r["revision"][0], r["complete"]) for r in got["revisions"]} == {("a", True), ("b", True)}
    pid = desk.add(top)
    for path in (top, top / "blobs", top / "blobs" / "config.json-bbbb", top / "snapshots" / ("b" * 40), desk.tmp / cache):
        with pytest.raises(external.InUse):
            external.guard(path)
    external.guard(top / "blobs" / "config.json-aaaa")  # the other revision is nobody's
    listed = {s["revision"][0]: s["added"] for s in desk.client.get("/api/models/local").json()["snapshots"]}
    assert listed == {"a": None, "b": pid}
    (top / "blobs" / "model.safetensors-bbbb").unlink()
    assert desk.row(pid)["state"] == "missing"


@LINKS
def test_a_link_out_of_the_folder_is_refused(desk):
    folder = whisper(desk.tmp / "m")
    shutil.move(folder / "model.safetensors", desk.tmp / "elsewhere.safetensors")
    (folder / "model.safetensors").symlink_to(desk.tmp / "elsewhere.safetensors")
    assert desk.inspect(folder)["status"] == "unsupported"


@LINKS
def test_read_checks_do_not_rely_on_platform_case_folding(desk, monkeypatch):
    folder = whisper(desk.tmp / "one")
    other = desk.tmp / "two"
    other.mkdir()
    # Simulate an overly conservative cleanup match on a case-sensitive disk.
    monkeypatch.setattr(external, "_norm", lambda path: str(path).replace("two", "one"))
    assert external.overlaps(folder, other)
    assert not external.same(folder, other)
    weight = folder / "model.safetensors"
    elsewhere = weight.rename(other / weight.name)
    weight.symlink_to(elsewhere)
    with pytest.raises(ValueError):
        external.target(folder.resolve(), weight.name)


# ---------------- chat models
def test_a_chat_folder_goes_to_the_chat_models(desk, monkeypatch):
    from kakapo.studio import chat_hub

    monkeypatch.setattr(chat_hub, "local_runtime", lambda folder: "torch")
    folder = chat(desk.tmp / "chat")
    got = desk.inspect(folder)
    assert (got["status"], got["task"], got["actions"], got["runtime"]) == ("ready", "chat", ["chat"], "torch")
    desk.post("/api/models/local/add", {"token": got["token"]}, 400)
    tensors(folder / "model-00001-of-00009.safetensors", ["x"])  # MLX would load it with the other
    mixed = desk.inspect(folder)
    assert mixed["status"] == "unsupported" and "mixes" in mixed["problem"]["en"]


def test_a_chat_model_no_runtime_opens_says_so_without_its_path(desk, monkeypatch):
    from kakapo.studio import chat_hub

    folder = chat(desk.tmp / "chat")

    def refuse(f):
        raise ValueError(f"Cannot use {f}/config.json.")

    monkeypatch.setattr(chat_hub, "local_runtime", refuse)
    got = desk.inspect(folder)
    assert got["status"] == "unsupported" and got["token"] is None and str(folder) not in got["problem"]["en"]


# ---------------- adding
def test_added_in_place_and_once(desk):
    folder = whisper(desk.tmp / "m")
    before = shot(folder)
    pid = desk.add(folder, name="  Mine\n ")
    row = desk.row(pid)
    assert (row["name"], row["folder"], row["state"], row["tested"], row["in_use"]) == ("Mine", str(folder), "ready", False, False)
    assert desk.post("/api/models/local/add", {"token": desk.inspect(folder)["token"]}) == {"id": pid, "job": None}
    assert desk.inspect(folder)["existing"] == pid and shot(folder) == before
    p = desk.plugin(pid)
    assert p.source == "external" and p.manifest.licence.verified is False and su.weights_paths(p, desk.ws) == {"main": str(folder)}
    for f in Path(p.folder).iterdir():
        assert str(desk.tmp) not in f.read_text(encoding="utf-8")


def test_the_id_is_named_by_content_not_place(desk):
    a, b = desk.add(whisper(desk.tmp / "a")), desk.add(whisper(desk.tmp / "b"))
    assert a != b and pools.weights_identity(desk.plugin(a).variant) == pools.weights_identity(desk.plugin(b).variant)
    assert pools.weights_identity(desk.plugin(a).variant).startswith("external@sha256:")
    c = desk.add(whisper(desk.tmp / "c", extra=1))
    assert pools.weights_identity(desk.plugin(c).variant) != pools.weights_identity(desk.plugin(a).variant)


def test_a_voice_without_a_language_asks_for_it(desk):
    token = desk.inspect(vits(desk.tmp / "v", {"language": None}))["token"]
    desk.post("/api/models/local/add", {"token": token}, 400)
    desk.post("/api/models/local/add", {"token": token, "language": "French"}, 422)
    got = desk.post("/api/models/local/add", {"token": token, "language": "fr"})
    desk.wait(got["job"])
    assert tuple(desk.plugin(got["id"]).manifest.op("speak/1").languages) == ("fr",)


def test_add_refuses_an_old_token_and_a_changed_folder(desk, monkeypatch):
    desk.post("/api/models/local/add", {"token": "nothing"}, 409)
    folder = whisper(desk.tmp / "m")
    token = desk.inspect(folder)["token"]
    write(folder, tokenizer={"other": 2})
    desk.post("/api/models/local/add", {"token": token}, 409)


def test_a_stopped_or_failed_add_leaves_nothing(desk, monkeypatch):
    folder = whisper(desk.tmp / "m")

    def until_stopped(real, stats, stop, progress):
        while not stop():
            time.sleep(0.01)
        raise InterruptedError

    monkeypatch.setattr(li, "hash_files", until_stopped)
    got = desk.post("/api/models/local/add", {"token": desk.inspect(folder)["token"]})
    assert desk.post("/api/models/local/add", {"token": desk.inspect(folder)["token"]}) == got  # the job already running
    desk.post(f"/api/plugins/jobs/{got['job']}/cancel")
    assert desk.wait(got["job"])["state"] == "stopped" and external.records(desk.ws) == {}

    def lost(*a):
        raise FileNotFoundError(2, "No such file or directory", str(folder / "model.safetensors"))

    monkeypatch.setattr(li, "hash_files", lost)
    job = desk.wait(desk.post("/api/models/local/add", {"token": desk.inspect(folder)["token"]})["job"])
    assert job["state"] == "failed" and str(folder) not in job["error"] and external.records(desk.ws) == {}


def test_a_crash_between_the_two_writes_registers_nothing(desk, monkeypatch):
    found = li.inspect(str(whisper(desk.tmp / "m")), desk.ws)
    files = li.hash_files(found.real, found.files)
    monkeypatch.setattr(external, "write_json", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        li.register(found, files, desk.ws, plugin_id="local.whisper-1")
    assert external.records(desk.ws) == {} and not external.descriptor("local.whisper-1").exists()


def test_hashing_notices_a_file_that_changes_under_it(desk):
    found = li.inspect(str(whisper(desk.tmp / "m")), desk.ws)
    path = Path(found.real) / "model.safetensors"

    def touch(frac):
        os.utime(path, ns=(1, 1))

    with pytest.raises(ValueError):
        li.hash_files(found.real, {"model.safetensors": found.files["model.safetensors"]}, progress=touch)


# ---------------- after it was added
@pytest.mark.parametrize("change", [
    lambda f: write(f, tokenizer={"other": 2}),
    lambda f: write(f, adapter_config={"base_model_name_or_path": "someone/else"}),  # appears beside the files
    lambda f: write(f, **{"config.5.0.0": {}}),
    lambda f: tensors(f / "model.safetensors", ["model.encoder.conv1.weight", "model.decoder.embed_tokens.weight"], b"\1" * 8)])
def test_changed_files_are_never_used(desk, change):
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    change(folder)
    p = desk.plugin(pid)
    assert desk.row(pid)["state"] == "changed" and not su.state(p, desk.ws)["ready"]
    with pytest.raises(external.Unavailable):
        external.require(p, desk.ws)
    with pytest.raises(su.SetupError):
        su.set_up(p, desk.ws)
    desk.post(f"/api/models/local/{pid}/test", code=409)


def test_recheck_takes_the_same_bytes_only(desk):
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    os.utime(folder / "config.json", ns=(5, 5))
    assert desk.row(pid)["state"] == "changed"
    assert desk.act(pid, "recheck")["result"] == {"id": pid} and desk.row(pid)["state"] == "ready"
    write(folder, tokenizer={"other": 2})
    assert desk.act(pid, "recheck")["state"] == "failed" and desk.row(pid)["state"] == "changed"
    assert desk.add(folder) != pid  # the new content is a model of its own


def test_a_moved_folder_is_located_and_keeps_its_id(desk):
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    identity = pools.weights_identity(desk.plugin(pid).variant)
    folder.rename(desk.tmp / "moved")
    assert desk.row(pid)["state"] == "missing"
    other = whisper(desk.tmp / "other", extra=1)
    assert desk.act(pid, "locate", folder=str(other))["state"] == "failed" and desk.row(pid)["folder"] == str(folder)
    assert desk.act(pid, "locate", folder=str(desk.tmp / "moved"))["result"] == {"id": pid}
    assert desk.row(pid)["state"] == "ready" and su.weights_paths(desk.plugin(pid), desk.ws) == {"main": str(desk.tmp / "moved")}
    assert pools.weights_identity(desk.plugin(pid).variant) == identity


def test_the_check_runs_it_and_marks_it_tested(desk, monkeypatch):
    hears, says = desk.add(whisper(desk.tmp / "w")), desk.add(vits(desk.tmp / "v"))
    assert desk.act(hears, "test")["result"] == {"task": "listening", "text": "the quick brown fox"}
    result = desk.act(says, "test")["result"]
    assert result["task"] == "speech" and desk.client.get(result["audio"]).content[:4] == b"RIFF"
    _, op, (item,) = desk.pool.asked[-1]
    assert op == "speak/1" and item["lang"] == "fr" and item["text"].startswith("Bonjour") and item["voice"] == {"preset": "default"}
    assert desk.row(hears)["tested"] and desk.row(says)["tested_at"]
    from kakapo.runtime import discovery

    monkeypatch.setattr(discovery, "runtime_build", lambda p: {"id": "another", "version": "9"})
    assert not desk.row(hears)["tested"]


@pytest.mark.parametrize("answer", [
    lambda *a, **k: {"items": [{"key": "test", "ok": True, "text": " "}]},
    lambda *a, **k: {"items": [{"key": "test", "ok": False, "error": {"message": "It could not."}}]}])
def test_a_failed_check_is_not_tested(desk, answer):
    pid = desk.add(whisper(desk.tmp / "w"))
    desk.pool.answer = answer
    job = desk.act(pid, "test")
    assert job["state"] == "failed" and job["error"] and not desk.row(pid)["tested"]


# ---------------- leaving
@pytest.mark.parametrize("url", ["/api/models/local/{}", "/api/plugins/{}"])
def test_detaching_leaves_the_folder(desk, url):
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    before = shot(folder)
    p = desk.plugin(pid)
    assert su.owned_paths(p, desk.ws) == [] and list(su.kept_paths(p)) == [] and su.remove(p, desk.ws) == []
    desk.uses[pid] = "it is the speech model in use"
    assert desk.client.delete(url.format(pid)).status_code == 409 and desk.row(pid)["in_use"]
    desk.uses.clear()
    got = desk.client.delete(url.format(pid))
    assert got.status_code == 200 and got.json()["removed"] == pid and shot(folder) == before
    assert desk.plugin(pid) is None and not external.descriptor(pid).exists() and desk.pool.stopped == [pid]
    assert desk.client.delete(f"/api/models/local/{pid}").status_code == 404
    external.guard(folder)  # nothing uses it now


def test_a_model_a_step_names_stays(desk):
    from kakapo.settings import WorkspaceSettings

    pid = desk.add(whisper(desk.tmp / "m"))
    WorkspaceSettings(desk.ws).update(steps={"asr": pid})
    assert desk.client.delete(f"/api/models/local/{pid}").status_code == 409


def test_the_command_line_forgets_it_too(desk):
    import argparse
    import io

    from kakapo.runtime import plugins_cli

    folder = whisper(desk.tmp / "m")
    pid, out = desk.add(folder), io.StringIO()
    before = shot(folder)
    from kakapo.settings import WorkspaceSettings

    settings = WorkspaceSettings(desk.ws)
    args = argparse.Namespace(id=pid, workspace=str(desk.ws))
    settings.choose_step("asr", pid)
    assert plugins_cli.cmd_remove(args, out) == 1 and external.get(pid, desk.ws)
    settings.choose_step("asr", "")
    assert plugins_cli.cmd_remove(args, out) == 0
    assert shot(folder) == before and external.records(desk.ws) == {} and str(folder) in out.getvalue()


# ---------------- what others may see and do
def test_no_path_leaves_this_computer(desk):
    folder = whisper(desk.tmp / "kept-somewhere")
    pid = desk.add(folder)
    for url in ("/api/plugins", f"/api/discovery/{pid}", "/api/discovery", "/api/capabilities"):
        assert str(folder) not in desk.client.get(url).text, url
    row = next(x for x in desk.client.get("/api/plugins").json()["plugins"] if x["id"] == pid)
    assert row["external"] == {"state": "ready", "problem": None, "tested": False, "transcription": False} and row["state"]["missing_mb"] == 0
    assert not [p for p in desk.ws.rglob("*") if p.is_file() and str(folder).encode() in p.read_bytes()]


def test_a_workspace_sees_only_its_own(desk):
    pid = desk.add(whisper(desk.tmp / "m"))
    other = desk.tmp / "other-ws"
    shutil.copytree(desk.ws, other)
    assert rg.load(workspace=other).get(pid) is None and external.records(other) == {}
    with pytest.raises(external.InUse):  # but what one uses, none may delete
        external.guard(desk.tmp / "m")


def test_nothing_chooses_it_by_itself(desk, monkeypatch):
    voice, ears = desk.add(vits(desk.tmp / "v")), desk.add(whisper(desk.tmp / "w"))
    reg = rg.load(workspace=desk.ws)
    monkeypatch.setattr(su, "state", lambda p, *a, **k: {"ready": p.source == "external", "installed": True, "environment": {"ready": True},
                                                         "download_mb": 0, "missing_mb": 0, "weights": [], "next": {}})
    monkeypatch.setattr(rg, "load", lambda *a, **k: reg)
    monkeypatch.delenv("KAKAPO_SPEECH", raising=False)
    assert config.speech_model() != voice
    monkeypatch.setenv("KAKAPO_SPEECH", voice)
    assert config.speech_model() == voice  # chosen, it is used
    assert voice in [x["id"] for x in speak.choices(reg, desk.ws)]
    rows = narrators.options(reg, desk.ws, room=32)
    assert narrators.in_use([r for r in rows if r["plugin"] == voice]) is None
    assert narrators.in_use(rows, voice)["plugin"] == voice
    for op, pid in (("speak/1", voice), ("transcribe/1", ears)):
        mine = [reg.get(pid)]
        assert select.choose(op, (), mine, "personal", reg.backend, None, None, {pid}).plugin is None
        assert select.choose(op, (), mine, "personal", reg.backend, None, None, {pid}, preferred=pid).plugin.id == pid
    steps.use(registry=reg)
    assert ears not in [p.id for p in steps._order("asr", None)] and steps._order("asr", ears)[0].id == ears


def test_a_task_offers_it_to_be_chosen(desk):
    from kakapo import recipes

    pid = desk.add(whisper(desk.tmp / "w"))
    reg = rg.load(workspace=desk.ws)
    mine = reg.get(pid)

    class Executor:
        registry = reg

        def candidates(self, op):
            return [mine]

        def ready(self):
            return {pid}

        def local_proposal(self, op, needs, ready, project, requested=None):
            return select.choose(op, needs, [mine], "personal", reg.backend, None, None, ready, preferred=requested)

    task = next(t for t in recipes.load() if [s["op"] for s in t["steps"]] == ["transcribe/1"])
    assert recipes._models(task, Executor(), None, {pid}) == [{"id": pid, "name": mine.name}]
    assert not Executor().local_proposal("transcribe/1", [], {pid}, None)  # left to Kakapo, it is not used


def test_only_kakapo_may_write_such_a_manifest(desk, tmp_path):
    pid = desk.add(whisper(desk.tmp / "m"))
    text = Path(desk.plugin(pid).folder, "plugin.toml").read_text(encoding="utf-8")
    manifest.load(Path(desk.plugin(pid).folder) / "plugin.toml", trusted=True)
    with pytest.raises(manifest.ManifestError):
        manifest.load(Path(desk.plugin(pid).folder) / "plugin.toml", trusted=False)
    for change in (('source = "external"', 'source = "external"\nrepo = "a/b"'), ("sha256:", "md5:")):
        bad = tmp_path / "bad" / pid
        shutil.rmtree(bad, ignore_errors=True)
        bad.mkdir(parents=True)
        (bad / "plugin.toml").write_text(text.replace(*change), encoding="utf-8")
        with pytest.raises(manifest.ManifestError):
            manifest.load(bad / "plugin.toml", trusted=True)


def test_a_damaged_list_protects_and_does_not_hide_the_rest(desk):
    desk.add(whisper(desk.tmp / "m"))
    (external.root() / "sources.json").write_text("{", encoding="utf-8")
    with pytest.raises(external.InUse):
        external.guard(desk.tmp / "anything")
    reg = rg.load(workspace=desk.ws)
    assert reg.plugins() and any("local models" in p.message for p in reg.problems)
    got = desk.client.get("/api/models/local").json()
    assert got["external"] == [] and got["problem"]


# ---------------- the worker
class FakeClient:
    made, during = [], None

    def __init__(self, command, **kw):
        self.command, self.kw, self.closed, self.lock = command, kw, False, __import__("threading").RLock()
        self.loaded, self.settings, self.progress, self.stats, self.idle_unload_s = True, {}, None, {}, 0
        FakeClient.made.append(self)

    def run(self, op, items, **kw):
        if FakeClient.during:
            FakeClient.during()
        return {"items": [{"key": i["key"], "ok": True} for i in items]}

    def close(self):
        self.closed = True

    def unregister(self):
        pass


@pytest.fixture
def worked(desk, monkeypatch):
    from kakapo.runtime import worker

    monkeypatch.setattr(worker, "WorkerClient", FakeClient)
    monkeypatch.setenv("HF_TOKEN", "secret")
    FakeClient.made, FakeClient.during = [], None
    folder = whisper(desk.tmp / "m")
    pid = desk.add(folder)
    yield desk, folder, pid, pools.Pool(workspace=desk.ws, env_python=lambda p: sys.executable, make_room=False)
    FakeClient.during = None


ITEM = [{"key": "a", "audio": "x.wav"}]


def test_its_worker_is_offline_and_reads_the_folder(worked):
    desk, folder, pid, pool = worked
    pool.run(desk.plugin(pid), "transcribe/1", ITEM, options={})
    (c,) = FakeClient.made
    env = c.kw["env"]()
    assert c.kw["load_params"]()["weights"] == {"main": str(folder)}
    assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == env["KAKAPO_IN_PLACE"] == "1" and "HF_TOKEN" not in env
    assert Path(env["HF_HUB_CACHE"]).is_relative_to(desk.ws.resolve())


def test_a_file_changed_during_a_run_spoils_it_and_the_next_needs_a_recheck(worked):
    desk, folder, pid, pool = worked
    p = desk.plugin(pid)
    FakeClient.during = lambda: write(folder, tokenizer={"other": 2})
    with pytest.raises(external.Unavailable):
        pool.run(p, "transcribe/1", ITEM, options={})
    with pytest.raises(external.Unavailable):  # before a caller can look up what was made before
        pool.settings(p)


def test_a_located_folder_gets_a_new_worker(worked):
    desk, folder, pid, pool = worked
    pool.run(desk.plugin(pid), "transcribe/1", ITEM, options={})
    shutil.copytree(folder, desk.tmp / "copy")
    desk.act(pid, "locate", folder=str(desk.tmp / "copy"))
    pool.run(desk.plugin(pid), "transcribe/1", ITEM, options={})
    assert len(FakeClient.made) == 2 and FakeClient.made[0].closed


def test_a_workers_words_do_not_carry_the_folder(worked):
    from kakapo.runtime import protocol

    desk, folder, pid, pool = worked

    def fail():
        raise protocol.Failed(f"cannot open {folder}/config.json")

    FakeClient.during = fail
    with pytest.raises(protocol.Failed) as ex:
        pool.run(desk.plugin(pid), "transcribe/1", ITEM, options={})
    assert str(folder) not in str(ex.value) + ex.value.message and "the model folder" in ex.value.message


def test_the_workers_guard_refuses_connections_and_writes(tmp_path):
    """In a process of its own: an audit hook cannot be taken off again."""
    whisper(tmp_path / "m")
    write(tmp_path / "d", model={"family": "whisper", "contract": "transcribe/1"})
    code = """
import runpy, socket, sys, os
worker, model = sys.argv[1], sys.argv[4]
sys.argv = ["worker.py", "--model", sys.argv[3]]
sys.path.insert(0, os.path.dirname(worker))
g = runpy.run_path(worker, run_name="worker")
g["IN_PLACE"].add(os.path.realpath(model))
def refused(f):
    try:
        f()
    except PermissionError:
        return True
    return False
f = os.path.join(model, "config.json")
assert refused(lambda: socket.create_connection(("127.0.0.1", 9)))
assert refused(lambda: socket.getaddrinfo("huggingface.co", 443))
assert refused(lambda: open(f, "a")) and refused(lambda: open(os.path.join(model, "new"), "w"))
assert refused(lambda: os.open(f, os.O_RDWR)) and refused(lambda: os.remove(f)) and refused(lambda: os.rename(f, f + "x"))
assert refused(lambda: os.mkdir(os.path.join(model, "d")))
open(f).read()
open(os.path.join(os.path.dirname(model), "beside"), "w").close()
print("held")
"""
    worker = Path(rg.BUNDLED) / "kakapo.transformers" / "worker.py"
    before = shot(tmp_path / "m")
    r = subprocess.run([sys.executable, "-c", code, str(worker), "", str(tmp_path / "d"), str(tmp_path / "m")], capture_output=True, text=True,
                       env={**os.environ, "KAKAPO_IN_PLACE": "1"}, timeout=60)
    assert r.stdout.strip().endswith("held"), r.stderr
    assert shot(tmp_path / "m") == before


def test_transcription_requires_a_test_and_restores_only_the_selected_asr(desk):
    from kakapo.services import steps
    from kakapo.settings import WorkspaceSettings

    selected = desk.add(whisper(desk.tmp / "whisper"))
    other = desk.add(vits(desk.tmp / "voice"))
    url = f"/api/models/local/{selected}/transcription"
    settings = WorkspaceSettings(config.workspace())
    settings.choose_step("judge", "other.judge")
    desk.post(url, {"active": True}, code=409)
    desk.post(f"/api/models/local/{other}/transcription", {"active": True}, code=400)
    assert not desk.row(selected)["transcription"]
    assert desk.act(selected, "test")["state"] == "done"
    assert not steps.chosen("asr")
    desk.post(url, {"active": True})
    assert steps.chosen("asr") == selected and desk.row(selected)["transcription"]
    assert desk.client.delete(f"/api/models/local/{selected}").status_code == 409
    desk.post(url, {"active": False})
    assert not steps.chosen("asr") and steps.chosen("judge") == "other.judge"
    settings.choose_step("asr", "another.model")
    desk.post(url, {"active": False}, code=409)
    assert steps.chosen("asr") == "another.model"
