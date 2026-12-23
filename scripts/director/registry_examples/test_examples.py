"""Offline regression tests for the release replay exporter."""
import json

import examples as ex
import pytest

from kakapo.action_schema import versioned


def test_previous_drafts_only_use_normalized_user_text(tmp_path):
    path = tmp_path / "previous.jsonl"
    rows = [
        {"prompt": "  LＯWER　by 5% "},
        {"messages": [
            {"role": "user", "content": ex.wire({"contract": "assistant/1", "user": "你好！"})},
            {"role": "assistant", "content": "This is a response."},
        ]},
    ]
    path.write_text("".join(ex.wire(row) + "\n" for row in rows), encoding="utf-8")
    assert ex.blocked_prompts([path]) == {ex.identity("lower by 5%"), ex.identity("你好")}
    assert ex.identity("5%") != ex.identity("-5%")


@pytest.mark.parametrize("value", [
    {"accessToken": "placeholder"}, {"API_KEY": "placeholder"}, {"localPath": "x"},
    {"data": ["/home/demo/audio.wav"]}, {"url": "example"}, {"ticket": "x"},
    "file:///music/recording.wav", "a" * 64, "data:audio/wav;base64,AAA", "https://example.invalid/audio",
])
def test_private_data_stays_out_of_exports(value):
    assert not ex.public({"details": [value]})


@pytest.fixture
def sample(monkeypatch):
    monkeypatch.setattr(ex, "families", lambda: {1: "Level"})
    spec = dict(name="Level", route="tool.level", status="direct")
    inventory = dict(families_by_area=[spec], counts={"direct": 1}, issues=[])
    records = []
    for split in ex.SPLITS:
        for language in ex.LANGUAGES:
            args = {"db": {"type": "number", "maximum": 12}}
            menu = versioned([dict(id="level", description="Level", mode="alone", transaction="",
                                   parameters=dict(properties={"db": dict(args["db"], title="电平")}))])
            assert ex.schema_hash(menu) == menu["schema_hash"]
            op = dict(purpose="Level", mode="alone", arguments=args)
            tools = dict(plan=dict(operations={"level": op}))
            frame = dict(contract="assistant/1", language=language, user=f"<turn> {language} {split}", tools=tools)
            answer = dict(kind="tool", name="plan", arguments={"steps": [dict(op="level", db=-2)]})
            records.append(dict(family=1, frame=frame, answer=answer, menu=menu, stage="change",
                                command=None, confirmation=True, lang=language, split=split))
    return records, inventory


def test_function_replay_verifies_advertised_arguments_and_discovers_controls():
    from cases.function_provider import FunctionProvider

    provider = FunctionProvider()
    provider.start(dict(kind="tool", name="control", arguments=dict(command="open")))
    search = dict(function=dict(name="tool_search", description="Available: assistant_control.",
                                parameters=dict(properties={"query": {}})))
    result = provider.tool_chat(messages=[], tools=[search])
    assert result["tool_calls"][0]["function"]["name"] == "tool_search"
    control = dict(function=dict(name="assistant_control", parameters=dict(properties={"command": {}})))
    actual = provider.tool_chat(messages=[], tools=[control])
    assert actual["tool_calls"][0]["function"]["name"] == "assistant_control"

    provider.start(dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="level", gain_db=-2)])))
    with pytest.raises(AssertionError, match="unadvertised argument"):
        provider.tool_chat(messages=[], tools=[dict(function=dict(name="studio_level", parameters={}))])


def test_model_only_tools_preserve_form_parity_and_cannot_label_cases(sample):
    rows, _ = sample
    row = rows[0]
    operations = row["frame"]["tools"]["plan"]["operations"]
    operations.update(read=dict(read_only=True, arguments={}), place=dict(transaction="timeline", arguments={}))
    ex.validate_decision(row)
    operations["place"]["transaction"] = "other"
    with pytest.raises(ValueError, match="Unexpected planner operation"):
        ex.validate_decision(row)
    operations.pop("place")
    operations["unknown"] = operations["read"]
    with pytest.raises(ValueError, match="Unexpected planner operation"):
        ex.validate_decision(row)
    operations.pop("unknown")
    row["answer"]["arguments"]["steps"] = [dict(op="read")]
    with pytest.raises(ValueError, match="unlisted operation"):
        ex.validate_decision(row)
    operations.pop("level")
    with pytest.raises(ValueError, match="different operations"):
        ex.validate_decision(row)


def test_archive_uses_the_decoding_schema_without_weakening_current_checks(sample):
    rows, _ = sample
    row = rows[0]
    row["menu"]["actions"][0]["parameters"]["required"] = ["db"]
    with pytest.raises(ValueError, match="decoding schema mismatch"):
        ex.validate_decision(row, release=ex.BASELINE)
    row["wire_required"] = {"level": ["db"]}
    ex.validate_decision(row, release=ex.BASELINE)
    with pytest.raises(ValueError, match="schema mismatch"):
        ex.validate_decision(row, release="current")
    row["wire_required"]["level"] = []
    with pytest.raises(ValueError, match="decoding schema mismatch"):
        ex.validate_decision(row, release=ex.BASELINE)


def test_function_report_counts_requests_including_controls_but_excludes_replies(sample):
    rows, _ = sample
    native = [dict(r, searches=int(r["lang"] == "zh")) for r in rows]
    native.extend([
        dict(lang="en", menu={"actions": [{"id": "uncovered"}]}, answer={"kind": "reply"}),
        dict(rows[0], searches=2, answer=dict(name="control", arguments=dict(command="open"))),
    ])
    report = ex.function_report(iter(native), "selection")
    assert report["operations_without_cases"] == ["uncovered"]
    assert report["by_language"] == {
        "en": dict(requests=3, first_menu=2, lookups=2, max_lookups=2),
        "zh": dict(requests=2, first_menu=0, lookups=2, max_lookups=1),
    }


def test_compact_fields_keep_non_null_defaults_and_required_arguments(sample):
    rows, _ = sample
    row = rows[0]
    params = row["menu"]["actions"][0]["parameters"]
    params["properties"]["db"]["default"] = None
    ex.validate_decision(row)
    params["properties"]["db"]["default"] = 0
    with pytest.raises(ValueError, match="schema mismatch"):
        ex.validate_decision(row)
    params["properties"]["db"]["default"] = None
    params["required"] = ["db"]
    with pytest.raises(ValueError, match="schema mismatch"):
        ex.validate_decision(row)


def test_export_checks_input_requirements_on_both_surfaces(sample):
    row = sample[0][0]
    spec = row["menu"]["actions"][0]
    op = row["frame"]["tools"]["plan"]["operations"]["level"]
    spec["mode"] = op["mode"] = "chain"
    op["requires_previous"] = True
    with pytest.raises(ValueError, match="schema mismatch"):
        ex.validate_decision(row)
    spec["requires_previous"] = True
    with pytest.raises(ValueError, match="previous output"):
        ex.validate_decision(row)


def test_record_list_captions_are_not_arguments(sample):
    row = sample[0][0]
    form = row["menu"]["actions"][0]["parameters"]["properties"]
    plan = row["frame"]["tools"]["plan"]["operations"]["level"]["arguments"]
    fields = {"title": {"type": "string", "maxLength": 40}, "default": {"type": "boolean"}}
    plan["db"] = dict(type="array", items=dict(type="object", properties=fields, required=["title"]))
    form["db"] = json.loads(json.dumps(plan["db"]))
    item = form["db"]["items"]
    item["properties"]["title"].update(title="标题", default=None)
    ex.validate_decision(row)
    for name, change in [("title", {"maxLength": 39}), ("default", {"default": False})]:
        original = item["properties"][name]
        item["properties"][name] = dict(original, **change)
        with pytest.raises(ValueError, match="schema mismatch"):
            ex.validate_decision(row)
        item["properties"][name] = original
    item["required"] = []
    with pytest.raises(ValueError, match="schema mismatch"):
        ex.validate_decision(row)


def test_replay_envelope_and_checksums(sample, tmp_path):
    records, inventory = sample
    stats = ex.publish(records, tmp_path, "a" * 40, inventory, set())
    assert stats["routed_operations"] == 1 and stats["menus"] == 1
    for name, digest in stats["files"].items():
        assert ex.digest((tmp_path / name).read_bytes()) == digest
    train = list(ex.read_rows(tmp_path / "train.jsonl"))
    assert [row["lang"] for row in train] == ["en", "zh"]
    row = train[0]
    assert row["trace"]["server_approval_pending"] is True
    assert row["trace"]["schema_hash"] == records[0]["menu"]["schema_hash"]
    body = row["messages"][0]["content"]
    assert "<turn>" not in body and json.loads(body) == records[0]["frame"]
    assert ex.identity(records[0]["frame"]["user"]) in ex.blocked_prompts([tmp_path / "train.jsonl"])


@pytest.mark.parametrize("issue", [
    "menu", "revision", "arguments", "private", "duplicate", "unlisted", "incomplete", "wrong_route",
    "changed_constraints", "blocked", "unknown_command", "unavailable_with_approval",
])
def test_invalid_replay_does_not_leave_examples(sample, tmp_path, issue):
    rows, inventory = sample
    row = rows[-1]
    blocked = set()
    if issue == "menu":
        row["menu"]["max_steps"] += 1
    elif issue == "revision":
        row["menu"]["revision"] = "local"
    elif issue == "arguments":
        row["answer"]["arguments"]["steps"][0]["unsupported"] = 1
    elif issue == "private":
        row["frame"]["reference"] = {"audio": "/home/demo/test.wav"}
    elif issue == "duplicate":
        row["frame"]["user"] = rows[0]["frame"]["user"]
    elif issue == "unlisted":
        row["frame"]["tools"]["plan"]["operations"].clear()
    elif issue == "incomplete":
        rows.pop()
    elif issue == "wrong_route":
        inventory["families_by_area"][0]["route"] = "tool.unrelated"
    elif issue == "changed_constraints":
        row["frame"]["tools"]["plan"]["operations"]["level"]["arguments"]["db"]["maximum"] = 99
    elif issue == "blocked":
        blocked.add(ex.identity(row["frame"]["user"]))
    elif issue == "unknown_command":
        row.update(family="controls", stage="control", command="unavailable", confirmation=False,
                   answer=dict(kind="tool", name="control", arguments=dict(command="unavailable")))
    elif issue == "unavailable_with_approval":
        row.update(family="no-write", answer=dict(kind="unavailable", text="No edits."))
    with pytest.raises(ValueError):
        ex.publish(rows, tmp_path, "a" * 40, inventory, blocked)
    assert not list(tmp_path.iterdir())
