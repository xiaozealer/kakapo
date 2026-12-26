"""One contract for the Models panel, cache and worker. No model download required."""
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import llm_builtin
from kakapo.runtime import model_options as mo
from kakapo.runtime.executor import PlanError
from kakapo.studio import model_options_api
from tests.test_executor import ExecutorCase
from tests.test_pool import install_plugins, make_registry

FIELDS = """
[op.options]
quality = {type = "integer", minimum = 1, maximum = 5, default = 3}
style = {enum = [true, false, "auto"]}
strength = {type = "number", minimum = 0.0, maximum = 2.0, enum = [0.0, 1.0, 2.0]}
filter = {type = "boolean", default = false, scope = "load"}
keys_path = {type = "string"}
secret = {type = "string"}
speaker_audio = {type = "array"}
other = {type = "number", variants = ["bogus"]}
"""


def configure(root):
    with (root / "test.split/plugin.toml").open("a") as f:
        f.write(FIELDS)


def test_preferences_validate_and_survive_reopen(tmp_path, monkeypatch):
    configure(install_plugins(tmp_path))
    reg = make_registry(tmp_path)
    monkeypatch.setattr(model_options_api.registry, "load", lambda **kw: reg)
    monkeypatch.setattr(model_options_api.config, "llm_folders", lambda: [])
    monkeypatch.setattr(model_options_api.ProjectStore, "exists", lambda self, pid: pid in ("one", "two"))

    def open_app():
        app = FastAPI()
        model_options_api.mount(app, tmp_path)
        return TestClient(app)

    url = "/api/model-options"
    client = open_app()
    plugin = reg.get("test.split")
    row = dict(model=plugin.id, op="separate/1", project="one")
    options = mo.schema(plugin, row["op"])["properties"]
    assert mo.validate(plugin, row["op"], {"strength": 2}) == {"strength": 2}
    assert set(options) == {"quality", "strength", "style"}
    assert mo.resolve(tmp_path, plugin, row["op"]) == {}
    assert client.get(url + "?project=missing").status_code == 404
    assert client.post(url, json=dict(row, model="missing", scope="defaults", values={})).status_code == 404
    for values in ({"quality": 6}, {"quality": True}, {"quality": "4"}, {"style": 0}, {"secret": "key"},
                   {"speaker_audio": []}, {"other": 2}, {"filter": False}, {"nonsense": 4}):
        assert client.post(url, json=dict(row, scope="defaults", values=values)).status_code == 422
    for value in (float("inf"), float("nan"), -1):
        with pytest.raises(ValueError):
            mo.validate(plugin, row["op"], {"strength": value})
    for args in (dict(scope="defaults", values={"quality": 2, "style": False}),
                 dict(scope="project", values={"quality": 4}),
                 dict(scope="preset", preset="柔和", values={"quality": 1, "style": "auto"})):
        assert client.post(url, json={**row, **args}).is_success
    result = open_app().get(url + "?project=one").json()
    profile = next(p for p in result["profiles"] if p["model"] == plugin.id and p["op"] == row["op"])
    assert profile["sources"] == dict.fromkeys(options, "plugin")
    assert profile["presets"]["柔和"]["quality"] == 1
    assert profile["project"] == {"quality": 4}
    assert mo.resolve(tmp_path, plugin, row["op"], project="two") == {"quality": 2, "style": False}
    assert mo.resolve(tmp_path, plugin, row["op"], project="one") == {"quality": 4, "style": False}
    assert mo.resolve(tmp_path, plugin, row["op"], project="one", overrides={"quality": 5})["quality"] == 5
    assert client.post(url, json=dict(row, scope="project", values=None)).is_success
    assert mo.resolve(tmp_path, plugin, row["op"], project="one")["quality"] == 2
    assert client.post(url, json=dict(row, scope="preset", preset="柔和", values=None)).is_success
    assert client.post(url, json=dict(row, scope="defaults", values=None)).is_success
    assert mo.resolve(tmp_path, plugin, row["op"]) == {}
    assert mo.resolve(tmp_path, reg.get("test.music"), "music/1") == {}


def test_mlx_sampling_is_scoped_to_exact_local_folder(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    folders = [tmp_path / sub / "demo" for sub in ("a", "b")]
    a, b = mo.catalog([], folders)
    monkeypatch.setattr(llm_builtin.config, "workspace", lambda: tmp_path)
    monkeypatch.setitem(llm_builtin._STATE, "path", folders[0])
    monkeypatch.setitem(sys.modules, "mlx_lm.sample_utils", SimpleNamespace(make_sampler=lambda **kw: kw))
    assert llm_builtin._sampler() is None
    mo.save(tmp_path, a, scope="defaults", values={"temperature": .4, "top_k": 15, "min_p": .08})
    assert llm_builtin._sampler() == dict(temp=.4, top_k=15, top_p=0, min_p=.08)
    assert llm_builtin._sampler({"type": "object"}) is None
    monkeypatch.setitem(llm_builtin._STATE, "path", folders[1])
    assert llm_builtin._sampler() is None
    with pytest.raises(ValueError):
        mo.save(tmp_path, b, scope="defaults", values={"top_k": -2})


class SettingsExecution(ExecutorCase):
    def test_profile_changes_invalidate_cached_takes_and_reach_worker(self):
        plugins = Path(self.ws) / "work/plugins"
        configure(plugins)
        worker = plugins / "test.split/worker.py"
        worker.write_text(worker.read_text().replace('    items = params.get("items")', '''
    global LEVEL
    LEVEL = (params.get("options") or {}).get("quality", 1) / 10
    with open(__file__ + ".runs", "a") as f:
        print(json.dumps(params.get("options")), file=f)
    items = params.get("items")'''))
        self.ex.registry = make_registry(self.ws)
        plugin = self.ex.registry.get("test.split")
        run, load = mo.catalog([plugin], [])
        step = dict(op=run["op"], plugin=plugin.id, clip=self.clip)

        def render(**extra):
            state = self.run_plan([{**step, **extra}])
            assert state["state"] == "done", state
            return state["steps"][0]

        with pytest.raises(PlanError):
            render(options={"quality": 42})
        first = render()
        assert not first["cache_hit"] and render()["cache_hit"]
        mo.save(self.ws, run, scope="defaults", values={"quality": 2})
        mo.save(self.ws, run, scope="project", project=self.p.id, values={"quality": 4})
        second = render()
        assert not second["cache_hit"] and render()["cache_hit"]
        third = render(options={"quality": 5})
        assert not third["cache_hit"]
        # A silent stem may be byte-identical and retain the first artifact's provenance.
        changed = set(third["artifacts"]) - set(second["artifacts"])
        assert changed and all(self.artifacts.record(key)["args"]["model_options"] == {"quality": 5} for key in changed)
        assert [json.loads(line) for line in Path(str(worker) + ".runs").read_text().splitlines()][-2:] == [
            {"quality": 4}, {"quality": 5}]
        assert render()["cache_hit"]
        previous = self.pool.client(plugin)
        mo.save(self.ws, load, scope="defaults", values={"filter": True})
        assert self.pool.known_settings(plugin) is None
        assert self.pool.client(plugin) is not previous
        assert self.pool.load_params(plugin)["options"] == {"filter": True}
        assert not render()["cache_hit"]
        run, load = mo.catalog([plugin], [], workspace=self.ws)
        assert run["states"]["quality"] == load["states"]["filter"] == "verified"
        assert run["states"]["style"] == "expected"


def test_reasoning_is_derived_per_template_and_checked_on_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    from kakapo.runtime import chat_options

    a, b = [tmp_path / prefix / "local" for prefix in ("first", "second")]
    for folder in (a, b):
        folder.mkdir(parents=True)
    template = a / "chat_template.jinja"
    template.write_text("""{% if reasoning_effort not in ('high','low','off','xhigh') %}invalid{% endif %}
    {% generation %}{{ message }}{% endgeneration %}""")
    (b / "tokenizer_config.json").write_text(json.dumps({"chat_template": "{% if enable_thinking %}think{% endif %}"}))
    first, second = mo.catalog([], [a, b])
    assert first["schema"]["properties"]["reasoning_effort"]["enum"] == ["off", "low", "high", "xhigh"]
    assert mo.assistant_settings(tmp_path, a)["reasoning_effort"] == "low"
    assert second["schema"]["properties"]["reasoning_effort"]["enum"] == ["off", "on"]
    assert mo.assistant_settings(tmp_path, b)["reasoning_effort"] == "off"
    mo.save(tmp_path, first, values={"reasoning_effort": "xhigh", "response_tokens": 16384}, scope="defaults")
    assert mo.assistant_settings(tmp_path, a) == {"reasoning_effort": "xhigh", "response_tokens": 16384}
    assert chat_options.template_options("xhigh") == {"reasoning_effort": "xhigh", "enable_thinking": True}
    assert chat_options.template_options("off") == {"enable_thinking": False}
    assert chat_options.template_options("off", template.read_text()) == {"reasoning_effort": "off"}
    assert chat_options.template_options(None) == {}
    for invalid in [{"reasoning_effort": "high"}, {"response_tokens": -1}, {"response_tokens": True}]:
        with pytest.raises(ValueError):
            mo.save(tmp_path, second, values=invalid, scope="defaults")
    template.write_text("{{ messages[0] }}")
    assert "reasoning_effort" not in mo.assistant_settings(tmp_path, a)
    assert chat_options.fields(a) == {}


def test_custom_effort_and_setting_origins_follow_template(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    from kakapo.runtime import chat_options

    template = """{% if reasoning_effort not in ['off', 'quick', 'thorough'] %}invalid{% endif %}"""
    (tmp_path / "chat_template.jinja").write_text(template)
    profile, = mo.catalog([], [tmp_path])
    assert profile["sources"]["reasoning_effort"] == "template"
    assert profile["sources"]["min_p"] == "runtime"
    assert profile["schema"]["properties"]["reasoning_effort"]["enum"] == ["off", "quick", "thorough"]
    assert chat_options.template_options("quick", template) == {"reasoning_effort": "quick"}
    with pytest.raises(ValueError):
        mo.save(tmp_path, profile, values={"reasoning_effort": "other"}, scope="defaults")
