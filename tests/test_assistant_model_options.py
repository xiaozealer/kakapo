"""Per-run controls are scoped to real plugin declarations and the approved preview."""
import json

import pytest

from kakapo.action_schema import data_schema
from kakapo.runtime import model_options
from kakapo.studio.conversation import function_calls
from tests.test_agent_tools import Client
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, TRIES, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_music import music
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_pool import install_plugins, make_registry


def configure(folder, minimum=1, maximum=7):
    with (folder / "plugin.toml").open("a") as f:
        f.write(f"""
[op.options]
steps = {{type = "integer", minimum = {minimum}, maximum = {maximum}}}
meter = {{type = "string", enum = ["3/4", "4/4"]}}
enabled = {{type = "boolean"}}
quality = {{type = "integer", enum = [1, 2]}}
advanced_mode = {{enum = ["auto", true, false]}}
secret_key = {{type = "string"}}
""")
    worker = folder / "worker.py"
    code = worker.read_text().replace('    items = params.get("items")', '''
    with open(__file__ + ".sent", "a") as output:
        print(json.dumps(params.get("options") or {}), file=output)
    items = params.get("items")''')
    worker.write_text(code)
    return folder / "worker.py.sent"


@pytest.fixture
def tuned(model, studio, tmp_path):
    plans = studio.workflow.plans
    plans.reload = lambda: make_registry(tmp_path)
    observations = configure(tmp_path / "work/plugins/test.music")
    plans.refresh()
    return observations


@pytest.mark.parametrize("workspace", ["project", "chapter"])
def test_options_are_discovered_previewed_and_sent_only_after_approval(tuned, desk, studio, model, workspace):
    queue, calls = model
    queue.extend([music(model="Test Music", setting_steps=3, setting_meter="3/4", setting_enabled=False, setting_advanced_mode="true"), KEEP])
    before = stamp(desk)
    if workspace == "chapter":
        card = book(desk, studio, "Add music on this line", line=2)
    else:
        card = ask(desk, "Add music", clip=None)
    frame, schema = calls[0]
    fields = frame["tools"]["plan"]["operations"]["music/1"]["arguments"]
    assert fields["setting_steps"]["maximum"] == 7 and fields["setting_meter"]["enum"] == ["3/4", "4/4"]
    assert "setting_secret_key" not in fields
    menu = function_calls.Menu(frame, schema)
    name = next(name for name, op in menu.operations.items() if op == "music/1")
    native = next(t["function"] for t in menu.request["tools"] if t["function"]["name"] == name)
    assert native["parameters"]["properties"]["settings"]["properties"]["steps"]["maximum"] == 7
    call = dict(type="function", function=dict(name=name, arguments={"settings": {"steps": 3}}))
    assert menu.decision(dict(role="assistant", content="", tool_calls=[call]))["arguments"]["steps"][0]["setting_steps"] == 3
    assert card.get("token") and "steps=3" in str(card["details"]) and not tuned.exists(), card
    draft = act(desk, card)
    assert draft["audio"] and stamp(desk) == before
    assert json.loads(tuned.read_text()) == {"steps": 3, "meter": "3/4", "enabled": False, "advanced_mode": True}
    act(desk, act(desk, draft), undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("overrides", [dict(setting_steps=8), dict(setting_quality=True), dict(setting_enabled=1), dict(setting_secret_key="bad")])
def test_unsupported_settings_do_not_fall_back_silently(tuned, desk, studio, model, overrides):
    queue, _ = model
    queue.extend([music(**overrides)] * TRIES)
    card = book(desk, studio, "Add music", line=2)
    assert "token" not in card and not tuned.exists()


def test_numeric_step_count_is_not_an_operation_list():
    def schema(name, kind):
        return data_schema("add", dict(type="object", properties={name: dict(type=kind)}))

    assert schema("setting_num_steps", "integer")
    assert not schema("steps", "integer")
    assert not schema("setting_steps", "array")
    assert not schema("setting_steps", "string")
    assert not schema("setting_token_steps", "integer")


def test_settings_follow_current_project_and_changed_defaults_invalidate_a_preview(tuned, desk, studio, model, tmp_path):
    queue, _ = model
    plans = studio.workflow.plans
    plugin = plans.registry.get("test.music")
    entry = next(model_options.catalog([plugin], []))
    model_options.save(tmp_path, entry, scope="project", project=desk.p.id, values={"steps": 5})
    queue.extend([music(), KEEP])
    card = ask(desk, "Add music", clip=None)
    assert "steps=5" in str(card["details"])
    model_options.save(tmp_path, entry, scope="project", project=desk.p.id, values={"steps": 2})
    act(desk, card, status=409)
    assert not tuned.exists()


def test_mcp_keeps_distinct_provider_ranges_and_rejects_wrong_provider(tmp_path):
    bundled = install_plugins(tmp_path, ("test.b", "test.music", []))
    sent = configure(bundled / "test.music")
    configure(bundled / "test.b", 9, 16)
    client = Client(str(bundled), str(tmp_path / "session"), str(tmp_path))
    try:
        tools = client.request("tools/list")["result"]["tools"]
        schema = next(t["inputSchema"] for t in tools if t["name"] == "music")
        providers = {s["title"]: s["properties"] for s in schema["properties"]["options"]["anyOf"]}
        assert providers["test.music"]["steps"]["maximum"] == 7
        assert providers["test.b"]["steps"]["minimum"] == 9
        assert "secret_key" not in str(providers)
        args = dict(model="test.music", prompt="solo piano", dur_s=1)
        refused = client.call("music", dict(args, options={"steps": 10}))
        assert refused["result"]["isError"] and not sent.exists()
        result = client.call("music", dict(args, options={"steps": 6}))
        assert not result["result"]["isError"] and json.loads(sent.read_text()) == {"steps": 6}
    finally:
        client.close()


def test_audiobook_sfx_options_go_to_effect_worker(desk, studio, model, tmp_path):
    observed = configure(tmp_path / "work/plugins/test.sfx")
    studio.workflow.plans.reload = lambda: make_registry(tmp_path)
    queue, _ = model
    queue.extend([plan(dict(op="sfx/1", role="ambience", description="Distant surf over a pebble beach",
                            model="Test Effects", setting_steps=4)), KEEP])
    card = book(desk, studio, "Add distant surf to this line")
    assert card.get("token") and "steps=4" in str(card["details"]) and not observed.exists(), card
    assert act(desk, card)["audio"]
    assert json.loads(observed.read_text()) == {"steps": 4}


def test_retry_reports_missing_inputs_in_native_settings_schema(tuned, desk, studio, model):
    queue, calls = model
    queue.extend([plan(dict(op="music/1", wrong_field="irrelevant")), music()])
    book(desk, studio, "Add a quiet interlude", line=2)
    frame, schema = calls[1]
    attempt, result = function_calls.Menu(frame, schema).request["messages"][-2:]
    sent, = attempt["tool_calls"]
    assert json.loads(sent["function"]["arguments"]) == {"wrong_field": "irrelevant"}
    failed, = json.loads(result["content"])["problems"]
    assert failed["missing_required"] == ["prompt"] and failed["unknown_fields"] == ["wrong_field"]
    assert "settings" in failed["allowed_fields"] and "setting_steps" not in failed["allowed_fields"]


def test_refused_settings_are_replayed_in_native_names():
    issue = {"index": 0, "field": "setting_scale", "code": "greater_than_equal"}
    attempt = dict(status="invalid", code="invalid_arguments", issues=[issue], nothing_ran=True,
                   calls=[dict(op="music/1", prompt="rain", setting_scale=99)], after_reads=0)
    messages = function_calls._messages(dict(user="Try that again", rejected=[attempt]))
    call, result = messages[-2:]
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"prompt": "rain", "settings": {"scale": 99}}
    assert "settings.scale" in result["content"] and "setting_scale" not in result["content"]
    assert issue["field"] == "setting_scale"


def test_installed_controls_can_expand_while_resuming_without_rewriting_the_plan(tuned, desk, studio, model):
    from tests.test_agent_loop import advance

    plans = studio.workflow.plans
    installed = set()
    plans.installed = lambda: installed
    queue, calls = model
    queue.extend([music(dur_s=2), KEEP])
    card = ask(desk, "Add two seconds of piano")
    assert card["setupPlugin"] == "test.music"
    installed.add("test.music")
    before = len(calls)
    resumed = advance(desk, card)
    assert resumed["token"] and "Test Music" in str(resumed["details"])
    assert len(calls) == before and not plans.jobs and not tuned.exists()


def test_timeline_music_renderer_change_preserves_request_and_settings(desk, studio, model, tmp_path):
    plans = studio.workflow.plans
    folder = install_plugins(tmp_path, ("test.score", "test.music", [])) / "test.score"
    manifest = folder / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("Test Music", "Local Score")
                        .replace("[[op]]", "[[op]]\nauto = false"))
    worker = folder / "worker.py"
    worker.write_text(worker.read_text().replace("test.music@", "test.score@"))
    sent = configure(folder)
    configure(folder.parent / "test.music")
    plans.reload = lambda: make_registry(tmp_path)
    queue, calls = model
    queue.extend([music(model="Test Music", dur_s=2, setting_steps=5),
                  plan(dict(op="retry_with_model", model="Local Score")), KEEP])
    before = stamp(desk)
    first = ask(desk, "Preview piano for two seconds", clip=None)
    assert first.get("token") and "Test Music" in str(first["details"]), first
    next_card = ask(desk, "Try Local Score instead", previous=first, clip=None)
    assert next_card.get("token") and "Local Score" in str(next_card["details"]), next_card
    assert not plans.jobs and not sent.exists() and len(calls) == 2
    assert act(desk, next_card)["audio"] and stamp(desk) == before
    assert json.loads(sent.read_text())["steps"] == 5
