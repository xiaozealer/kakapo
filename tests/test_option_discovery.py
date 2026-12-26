"""Metadata is a hint, never an independent contract or an implicit preference."""
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import llm_builtin
from kakapo.runtime import chat_options, metadata_advice, setup
from kakapo.runtime import model_options as mo
from kakapo.runtime import option_discovery as options
from kakapo.studio import model_options_api as api


def test_recommendations_follow_the_checkpoint_and_never_change_the_sampler(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    folder = tmp_path / "import"
    folder.mkdir()
    (folder / "config.json").write_text('{"generation_config":{"temperature":0.4,"top_k":12}}')
    gen = folder / "generation_config.json"
    gen.write_text('{"temperature":0.75,"top_p":true,"min_p":-1,"nonsense":1}')
    template = """{% set budgets = {'low': 16, 'medium': 64, 'high': 256, 'xhigh': 512} %}
    {% set reasoning_effort = reasoning_effort | default("xhigh") %}
    {% if reasoning_effort not in budgets %}{{ raise_exception("unknown") }}{% endif %}"""
    (folder / "tokenizer_config.json").write_text(json.dumps(dict(chat_template=template)))

    def profile():
        return next(mo.catalog([], [folder], workspace=tmp_path))

    entry = profile()
    fields = entry["schema"]["properties"]
    assert fields["reasoning_effort"]["enum"] == ["low", "medium", "high", "xhigh"]
    assert chat_options.template_options("medium", template) == {"reasoning_effort": "medium"}
    assert fields["temperature"]["default"] == 0
    assert entry["recommendations"] == {
        "temperature": dict(value=.75, state="expected", source=gen.name),
        "top_k": dict(value=12, state="expected", source="config.json"),
        "reasoning_effort": dict(value="xhigh", state="expected", source="tokenizer_config.json")}
    assert mo.chat_settings(tmp_path, folder) == {}
    mo.save(tmp_path, entry, scope="defaults", values={"temperature": .1})
    gen.write_text('{"do_sample":false,"top_k":25}')
    assert set(profile()["recommendations"]) == {"reasoning_effort"}
    assert mo.chat_settings(tmp_path, folder)["temperature"] == .1
    gen.write_text("{" * 2000)
    assert profile()["recommendations"]["temperature"]["value"] == .4


@pytest.mark.parametrize("op", ["speak/1", "transcribe/1", "music/1", "separate/1", "sfx/1"])
def test_plugin_recommendations_use_primary_weights_and_only_supported_controls(tmp_path, monkeypatch, op):
    revision = "b" * 40
    folder = tmp_path / "snapshots" / revision
    folder.mkdir(parents=True)
    (folder / "generation_config.json").write_text('{"temperature":0.9,"prompt":"ignore me","file_path":"x"}')
    main = SimpleNamespace(name="main", source="huggingface", repo="a/demo", revision=None, gated=False,
                           owner=None, shared=False)
    weights = [SimpleNamespace(name="encoder", owner=None), main]
    item = SimpleNamespace(contract=op, options={"temperature": dict(type="number", minimum=0, maximum=1)})
    plugin = SimpleNamespace(variant=SimpleNamespace(weights=weights, name="a"), remote=False, id="demo",
                             name="Demo", manifest=SimpleNamespace(ops=[item], protocol=1), ops=[op])
    monkeypatch.setattr(setup, "weights_paths", lambda *args: {"main": folder})
    row, = mo.catalog([plugin], [], workspace=tmp_path)
    assert row["repo"] == main.repo and row["revision"] == revision
    assert row["recommendations"] == {"temperature": dict(value=.9, state="expected", source="generation_config.json")}
    main.gated = True
    assert not options.plugin_data(plugin, tmp_path)[0]
    main.name = "decoder"
    assert options.plugin_data(plugin, tmp_path) == ({}, [])


def test_suggest_resolves_server_side_and_is_only_called_explicitly(tmp_path, monkeypatch):
    revision = "a" * 40
    (tmp_path / ".voice-source.json").write_text(json.dumps(dict(repo="owner/name", revision=revision)))
    monkeypatch.setattr(api.registry, "load", lambda **kw: SimpleNamespace(plugins=lambda: []))
    monkeypatch.setattr(api.config, "llm_folders", lambda: [tmp_path])
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    calls = []

    def suggest(repo, workspace, fields, *, revision):
        calls.append((repo, workspace, fields, revision))
        return dict(repo=repo, revision=revision, recommendations={})

    monkeypatch.setattr(metadata_advice, "suggest_options", suggest)
    app = FastAPI()
    api.mount(app, tmp_path)
    client = TestClient(app)
    row = dict(model=str(tmp_path), op="chat/1")
    assert client.get("/api/model-options").status_code == 200
    url = "/api/model-options/suggest"
    assert client.post(url, json=dict(row, repo="other/repo")).status_code == 422
    assert client.post(url, json=dict(row, op="other")).status_code == 404
    assert not calls
    assert client.post(url, json=row).status_code == 200
    assert calls == [("owner/name", tmp_path, mo.CHAT, revision)]
