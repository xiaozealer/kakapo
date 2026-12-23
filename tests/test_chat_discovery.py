"""Local chat evidence belongs to the actual model files, platform and worker version only."""
import json
from types import SimpleNamespace

import pytest

from kakapo import config, director_profile
from kakapo.runtime import chat_discovery as chat
from kakapo.runtime import chat_runtimes, discovery


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "workspace", lambda: tmp_path)
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "config.json").write_text('{"model_type":"qwen3","max_position_embeddings":8192}')
    (folder / "tokenizer.json").write_text("{}")
    (folder / ".voice-source.json").write_text('{"revision":"one"}')
    (folder / "model.safetensors").write_bytes(b"weights")
    monkeypatch.setattr(chat_runtimes, "label", lambda _: "mlx-lm")
    binding = dict(version="1", python="/tmp/runtime/python")
    monkeypatch.setattr(chat.manager, "binding", lambda *args: binding)
    monkeypatch.setattr(chat.manager, "cached_support", lambda *args: True)
    monkeypatch.setattr(chat.manager, "load_state", lambda: {})
    monkeypatch.setattr(chat, "current_platform", lambda: "darwin-arm64")
    worker = SimpleNamespace(settings={"runtime": "mlx-lm"}, command=[binding["python"]])
    return folder, binding, {"engine": "worker", "model": worker}


def task(folder):
    return discovery.chat_folder(folder)["tasks"][0]


@pytest.mark.parametrize("change", ["revision", "weights", "platform", "runtime", "environment", "schema"])
def test_success_is_specific_to_the_loaded_checkpoint_and_runtime(model, monkeypatch, change):
    folder, binding, state = model
    before = task(folder)
    assert before["state"] == "expected"  # config support is not inference
    assert before["capabilities"]["architecture"]["state"] == "verified"
    assert before["capabilities"]["context_length"]["value"] == 8192
    evidence = chat.loaded(folder, director_profile.identity(folder), state)
    evidence.observe_reply(("Reply", {}))
    assert task(folder)["state"] == "verified" and "tools" not in task(folder)["capabilities"]
    tools = [dict(type="function", function=dict(name="test", parameters={"type": "object", "required": ["ok"]}))]
    call = dict(type="function", function=dict(name="test", arguments={"ok": True}))
    for bad in (dict(name="unexpected", arguments={}), dict(name="test", arguments="{}")):
        evidence.observe_reply({"tool_calls": [call, dict(type="function", function=bad)]}, tools)
        assert "tools" not in task(folder)["capabilities"]
    evidence.observe_reply({"tool_calls": [call]}, tools)
    assert task(folder)["capabilities"]["tools"]["state"] == "verified"
    assert discovery.supports(chat.inspect(folder), "chat/1", ["tools"])["state"] == "verified"
    if change == "revision":
        (folder / ".voice-source.json").write_text('{"revision":"two"}')
    elif change == "weights":
        (folder / "model.safetensors").write_bytes(b"different weights")
    elif change == "platform":
        monkeypatch.setattr(chat, "current_platform", lambda: "linux-x86_64")
    elif change == "environment":
        binding["python"] = "/tmp/different/python"
    elif change == "runtime":
        binding["version"] = "2"
    else:
        monkeypatch.setattr(discovery, "SCHEMA", "test/2")
    assert task(folder)["state"] == "expected" and "tools" not in task(folder)["capabilities"]


def test_candidate_and_failed_probe_do_not_verify_active_version(model, monkeypatch):
    folder, binding, state = model
    state["model"].command[0] = "/another/build/python"
    assert chat.loaded(folder, director_profile.identity(folder), state) is None
    monkeypatch.setattr(chat.manager, "cached_support", lambda *args: False)
    assert task(folder)["state"] == "unsupported"
    assert "quantization" in task(folder)["why"]["en"]


def test_preview_uses_only_the_active_versions_cached_loader_check(monkeypatch):
    cfg = {"model_type": "new"}
    state = {"probes": {"mlx-lm": {"one": {chat.manager.config_digest(cfg): {"architecture": True}}}}}
    monkeypatch.setattr(chat.manager, "load_state", lambda: state)
    for version, expected in (("one", "verified"), ("two", "expected")):
        monkeypatch.setattr(chat.manager, "active_version", lambda *args: version)
        report = chat.preview("test/new", "rev", cfg, ["mlx-lm"], True)
        assert report["subject"]["runtime"]["version"] == version
        assert report["tasks"][0]["state"] == "expected"
        assert report["tasks"][0]["capabilities"]["architecture"]["state"] == expected


def test_no_model_load_or_code_execution_for_a_preview():
    report = chat.preview("test/model", "v1", {"model_type": "gemma", "text_config": {"max_position_embeddings": 4096}},
                          ["mlx-lm"], True)
    result = report["tasks"][0]
    assert result["state"] == "expected"
    assert result["capabilities"]["context_length"]["value"] == 4096
    assert result["capabilities"]["chat_template"]["value"]
    assert "tools" not in result["capabilities"]


def test_empty_reply_does_not_verify(model):
    folder, _, state = model
    evidence = chat.loaded(folder, director_profile.identity(folder), state)
    for reply in (NotImplemented, ("", {}), {"content": " ", "tool_calls": [{}]}):
        evidence.observe_reply(reply)
    assert task(folder)["state"] == "expected"


def test_unrecognized_architecture_has_no_implied_support(model, monkeypatch):
    folder, _, _ = model
    (folder / "config.json").write_text('{"model_type":"future_llm"}')
    monkeypatch.setattr(chat.manager, "cached_support", lambda *args: None)
    assert task(folder)["state"] == "unknown"


def test_corrupt_evidence_is_a_cache_miss(model):
    folder, _, state = model
    key = chat.inspect(folder)["identity"]
    cache = folder.parent.joinpath(*discovery.FILE)
    cache.parent.mkdir(exist_ok=True, parents=True)
    broken = {"plugin": "local", "ops": {"chat/1": {"run": ["partial"]}}}
    cache.write_text(json.dumps({"schema": discovery.SCHEMA, "entries": {key: broken, "old": None}}))
    assert task(folder)["state"] == "expected"
    chat.loaded(folder, director_profile.identity(folder), state).observe_reply("Hello")
    assert task(folder)["state"] == "verified"


def test_discovery_requires_a_ready_chat_runtime(model, monkeypatch):
    from kakapo import llm_builtin
    from kakapo.studio import plugins_api

    folder, _, _ = model
    monkeypatch.setattr(config, "llm_folders", lambda: [folder])
    monkeypatch.setattr(llm_builtin, "problem", lambda folder: "missing runtime")
    reg = SimpleNamespace(plugins=lambda: [])
    row, = plugins_api.discovery_view(reg, folder.parent, "chat/1")["models"]
    assert row["subject"]["id"] == folder.name and not row["ready"]


def test_settings_verified_by_successful_use_only_for_current_runtime(model):
    from kakapo.runtime import model_options

    folder, binding, state = model
    evidence = chat.loaded(folder, director_profile.identity(folder), state)

    def states():
        return next(model_options.catalog([], [folder], workspace=folder.parent))["states"]

    evidence.observe_reply(("", {}), options=["temperature"])
    assert states()["temperature"] == "expected"
    evidence.observe_reply(("ok", {}), options=["temperature"])
    evidence.observe_reply(("ok", {}), options=["top_p"])
    assert states()["temperature"] == states()["top_p"] == "verified"
    assert states()["top_k"] == "expected"
    # A recommendation change should not discard working model and tool checks.
    (folder / "generation_config.json").write_text('{"top_k": 10}')
    assert states()["temperature"] == "verified"
    assert task(folder)["state"] == "verified"
    binding["version"] = "other"
    assert states()["temperature"] == "expected"
