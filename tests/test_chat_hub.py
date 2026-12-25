"""Exercise the downloader without contacting the Hub or loading weights."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo.studio import chat_hub as hub

SNAP = hub.Snapshot(repo="someorg/chat-it", revision="a" * 40)
FILES = {"config.json": 2, "model.safetensors": 2, "tokenizer.json": 2}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(hub.config, "llm_dir", lambda: tmp_path / "chat")
    monkeypatch.setattr(hub.chat_validation, "check", lambda folder, runtime: None)
    return hub._target(SNAP.repo)


def test_discovery_prefers_native_conversation_models_and_keeps_exact_ids(monkeypatch):
    hf = pytest.importorskip("huggingface_hub")
    models = [
        SimpleNamespace(id="test/base", library_name="transformers", tags=[]),
        SimpleNamespace(id="test/other", library_name="transformers", tags=["conversational"]),
        SimpleNamespace(id="test/native", library_name="mlx", tags=["conversational"]),
        SimpleNamespace(id="test/gguf", library_name="gguf", tags=["conversational"]),
    ]

    def found(*a, **kw):
        if "pipeline_tag" in kw:
            return iter(models)
        return iter([models[1], SimpleNamespace(id="test/untagged", library_name=None, tags=None)])

    monkeypatch.setattr(hf.HfApi, "list_models", found)
    monkeypatch.setattr(hub.llm_builtin, "engine", lambda: "mlx")
    assert hub._search("test") == ["test/native", "test/other", "test/untagged", "test/base", "test/gguf"]
    assert hub._search("test/gguf") == ["test/gguf"]
    monkeypatch.setattr(hub.llm_builtin, "engine", lambda: "torch")
    models[1], models[2] = models[2], models[1]
    assert hub._search("test")[:2] == ["test/other", "test/native"]


def test_exact_search_and_snapshot_filter(storage, monkeypatch, tmp_path):
    hf = pytest.importorskip("huggingface_hub")
    assert hub._search("https://huggingface.co/someorg/chat-it") == [SNAP.repo]
    names = [*FILES, "model.py", "pickle.bin", "../bad", "sub/model.safetensors", "adapter_model.safetensors"]
    info = SimpleNamespace(sha=SNAP.revision, tags=["license:mit"],
                           siblings=[SimpleNamespace(rfilename=f, size=2) for f in names])
    monkeypatch.setattr(hf.HfApi, "model_info", lambda *a, **kw: info)
    cfg = tmp_path / "config.json"
    cfg.write_text('{"model_type":"unknown","model_file":"bad.py"}')
    monkeypatch.setattr(hf, "hf_hub_download", lambda *a, **kw: cfg)
    with pytest.raises(ValueError, match="Custom model code"):
        hub._inspect(SNAP.repo)
    monkeypatch.setattr(hub, "_supported", lambda cfg: ["mlx-lm"])
    meta, files = hub._inspect(SNAP.repo)
    assert files == FILES and meta["size"] == 6 and meta["licence"] == "mit"
    assert not meta["folder"] and not meta["chat"]
    assert meta["discovery"]["tasks"][0]["state"] == "expected"
    assert meta["discovery"]["subject"]["version"] == SNAP.revision
    storage.mkdir(parents=True)
    for name in FILES:
        (storage / name).write_text("{}")
    info.siblings.append(SimpleNamespace(rfilename="chat_template.jinja", size=100))
    installed, _ = hub._inspect(SNAP.repo)
    assert installed["folder"] == str(storage) and installed["chat"]
    with pytest.raises(ValueError, match="revision"):
        hub._inspect(SNAP.repo, "b" * 40)
    info.siblings.pop(1)
    with pytest.raises(ValueError, match="safetensors"):
        hub._inspect(SNAP.repo)


@pytest.mark.parametrize("outcome", ["done", "error", "stopped"])
def test_partial_or_stopped_download_never_appears_in_dropdown(storage, monkeypatch, outcome):
    job = hub.Download()

    def inspect(repo, rev):
        assert repo == SNAP.repo and rev == SNAP.revision
        return dict(size=6, repo=repo, revision=rev, runtime="mlx-lm", runtimes=["mlx-lm"]), FILES

    def run(command, stop):
        target = Path(command[-2])
        options = json.loads(command[-1])
        assert options["revision"] == SNAP.revision
        assert set(options["allow_patterns"]) in ({"config.json", "tokenizer.json"}, {"model.safetensors"})
        for name in options["allow_patterns"]:
            (target / name).write_text("{}")
        if outcome == "stopped":
            job.stop.set()
        if outcome == "error" and "model.safetensors" in options["allow_patterns"]:
            (target / "model.safetensors").write_text("x")
        assert hub.config.llm_folders() == []

    monkeypatch.setattr(hub, "_inspect", inspect)
    monkeypatch.setattr(hub.chat_runtimes, "prepare", lambda runtime, stop: None)
    monkeypatch.setattr(hub.setup, "run_command", run)
    job._run(SNAP)
    assert job.status()["state"] == outcome
    if outcome == "done":
        assert hub.config.llm_folders() == [storage]
        assert json.loads((storage / ".voice-source.json").read_text())["revision"] == SNAP.revision
        job._run(SNAP)
        assert job.status()["state"] == "error"
    else:
        assert not storage.exists()


def test_progress_counts_only_snapshot_and_partial_files(tmp_path):
    job = hub.Download()
    job.state = dict(state="running", size=30)
    job.progress = tmp_path, ("config.json", "model.safetensors")
    (tmp_path / "config.json").write_bytes(b"{}")
    (tmp_path / "unrelated").write_bytes(b"abcdef")
    cache = tmp_path / ".cache/huggingface/download"
    cache.mkdir(parents=True)
    partial = cache / "abc.incomplete"
    partial.write_bytes(b"1234567")
    (cache / "model.lock").write_bytes(b"12345")
    assert job.status()["downloaded"] == 9
    partial.rename(tmp_path / "model.safetensors")
    assert job.status()["downloaded"] == 9
    assert "downloaded" not in job.state


@pytest.mark.parametrize("extra", [{}, {"quantization": {"bits": 8}}, {"quantization_config": {"quant_method": "gptq"}}])
def test_minicpm5_other_builds_point_to_the_mlx_snapshot(monkeypatch, extra):
    monkeypatch.setattr(hub.llm_builtin, "engine", lambda: "mlx")
    with pytest.raises(ValueError, match="openbmb/MiniCPM5-15B-A2.5B-MLX"):
        hub._supported(dict(model_type="minicpm5_moe", use_gated_attention=True, **extra))


def test_recheck_runtime_at_exact_revision_and_persist_override(storage, monkeypatch):
    job = hub.Download()
    prepared = []
    def inspect(repo, rev):
        assert rev == SNAP.revision
        return dict(size=6, repo=repo, revision=rev, runtime="mlx-lm", runtimes=["mlx-lm", "mlx-vlm"]), FILES

    def prepare(runtime, stop):
        prepared.append(runtime)
        assert job.status()["phase"] == "setup"

    def check(folder, runtime):
        assert job.status()["phase"] == "validate"
        assert runtime == "mlx-vlm" and (folder / "config.json").is_file()
        assert not (folder / "model.safetensors").exists()
        prepared.append("checked")

    monkeypatch.setattr(hub.chat_validation, "check", check)

    def run(command, stop):
        assert job.status()["phase"] == "download"
        for name in json.loads(command[-1])["allow_patterns"]:
            (Path(command[-2]) / name).write_text("{}")

    monkeypatch.setattr(hub, "_inspect", inspect)
    monkeypatch.setattr(hub.chat_runtimes, "prepare", prepare)
    monkeypatch.setattr(hub.setup, "run_command", run)
    job._run(SNAP.model_copy(update={"runtime": "unknown"}))
    assert job.status()["state"] == "error" and not prepared and not storage.exists()
    job._run(SNAP.model_copy(update={"runtime": "mlx-vlm"}))
    assert job.status()["state"] == "done" and prepared == ["mlx-vlm", "checked"]
    assert json.loads((storage / ".voice-source.json").read_text())["runtime"] == "mlx-vlm"


def test_runtime_repair_does_not_contact_hub_or_replace_weights(storage, monkeypatch):
    job = hub.Download()
    storage.mkdir(parents=True)
    weights = storage / "model.safetensors"
    weights.write_bytes(b"keep")
    prepared = []
    monkeypatch.setattr(hub, "_inspect", lambda *a: pytest.fail("unexpected metadata download"))
    monkeypatch.setattr(hub.chat_runtimes, "prepare", lambda runtime, stopped: prepared.append(runtime))
    job._run(hub.RuntimeSetup(runtime="mlx-vlm"))
    assert prepared == ["mlx-vlm"] and job.status()["state"] == "done"
    assert weights.read_bytes() == b"keep"


def test_incompatible_metadata_stops_before_weights(storage, monkeypatch):
    job = hub.Download()
    requested = []

    def run(command, stop):
        for name in json.loads(command[-1])["allow_patterns"]:
            requested.append(name)
            (Path(command[-2]) / name).write_text("{}")

    def reject(folder, runtime):
        raise ValueError("Update the runtime.")

    monkeypatch.setattr(hub, "_inspect", lambda *a: (dict(size=6, runtime="mlx-lm"), FILES))
    monkeypatch.setattr(hub.chat_runtimes, "prepare", lambda *a: None)
    monkeypatch.setattr(hub.setup, "run_command", run)
    monkeypatch.setattr(hub.chat_validation, "check", reject)
    job._run(SNAP)
    assert job.status()["error"] == "Update the runtime."
    assert requested == ["config.json", "tokenizer.json"]
    assert not storage.exists()


def test_chat_search_reports_the_same_memory_as_the_loaded_weights(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo import memory

    files = {"model-1-of-2.safetensors": 3 << 30, "model-2-of-2.safetensors": 4 << 30, "tokenizer.json": 1 << 30}
    monkeypatch.setattr(hub, "_inspect", lambda repo: (dict(repo=repo, size=sum(files.values())), files))
    monkeypatch.setattr(memory, "budget_gb", lambda: 8)
    app = FastAPI()
    hub.mount(app, lambda: None)
    with TestClient(app) as client:
        def fit():
            return client.get("/api/chat-hub/inspect", params={"repo": SNAP.repo}).json()["hardware"]

        assert fit()["memory_gb"] == hub.llm_builtin.estimate_gb(7 << 30)
        assert fit()["fit_label"]["en"] == "Tight on memory"
        files["model-2-of-2.safetensors"] = 12 << 30
        assert fit()["fit_label"]["en"] == "Exceeds memory budget"
        files["model-2-of-2.safetensors"] = 0
        assert fit()["fit"] is None
