"""The native function boundary must not confer additional authority."""

import json
from collections import deque
from types import SimpleNamespace

import pytest

from kakapo import llm, llm_functions
from kakapo.action_schema import MAX_STEPS, function_names
from kakapo.studio.conversation import agent, discovery, function_calls, harness
from kakapo.studio.conversation.director import Director
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import _available, book


def call(name, args):
    return dict(type="function", function=dict(name=name, arguments=args))


def response(*calls, text=""):
    return dict(role="assistant", content=text, tool_calls=list(calls))


@pytest.fixture
def provider(desk, monkeypatch):
    queue, sent = deque(), []

    def tool_chat(**kwargs):
        sent.append(kwargs)
        return queue.popleft()

    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: SimpleNamespace(tool_chat=tool_chat))
    return queue, sent


def test_reply_history_is_plain_text_without_losing_escaping_or_editor_outcomes():
    reply = dict(user="请回答", stage="written reply only", assistant='绿色。\n"yes" <|end|>')
    outcome = dict(reply, outcome="proposed", previous_selection=True)
    messages = function_calls._messages(dict(history=[reply, outcome], user="Again"))
    first, second = [m["content"] for m in messages if m["role"] == "assistant"]
    assert first == '绿色。\n"yes" ' + r"\u003c|end|\u003e"
    assert json.loads(second) == {k: v for k, v in outcome.items() if k != "user"}
    assert "<|end|>" not in second


def test_agent_menu_describes_the_actions_and_their_arguments(desk, studio, provider, monkeypatch):
    """Check the actual provider payload, including editor helpers and nested records."""
    queue, sent = provider
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "off")
    queue.extend(response(text="OK") for _ in range(3))
    ask(desk, "What can I edit?")
    ask(desk, "What can I edit?", rangeStart=0.1, rangeEnd=0.3)
    book(desk, studio, "What can I edit?", line=None)

    def check_fields(schema, path):
        for key, field in schema.get("properties", {}).items():
            assert field.get("description", "").strip(), f"{path}.{key}"
            check_fields(field, f"{path}.{key}")
        if isinstance(schema.get("items"), dict):
            check_fields(schema["items"], path + "[]")

    assert len(sent) == 3
    for request in sent:
        assert request["tools"]
        for tool in request["tools"]:
            fn = tool["function"]
            assert fn["description"].strip(), fn["name"]
            check_fields(fn["parameters"], fn["name"])


def test_function_messages_use_real_action_schema_observations_and_approval(desk, provider, monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "off")
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("studio_project_licenses", "{}")),
                  dict(choices=[dict(finish_reason="tool_calls",
                                     message=response(call("studio_timeline_clip", '{"gain_db":24}')))])])
    result = ask(desk, "Check usage first and set the level to 24 dB.")
    assert result["checked"] and result["token"] and stamp(desk) == before
    # The proposal suspends at approval. No second model call reviews it.
    assert len(sent) == 2 and not queue
    tools = {x["function"]["name"]: x["function"] for x in sent[0]["tools"]}
    assert "tool_search" not in tools
    assert "studio_project_licenses" in tools and "assistant_lookup" in tools
    assert "studio_preview_actions" not in tools and "assistant_plan" not in tools
    params = tools["studio_timeline_clip"]["parameters"]
    assert params["additionalProperties"] is False and "gain_db" in params["properties"]
    assert not {"op", "file", "project", "clip", "path", "approval"} & params["properties"].keys()
    messages = sent[1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool"]
    read = messages[2]["tool_calls"][0]
    assert read["id"] == messages[3]["tool_call_id"] and read["function"]["name"] == "studio_project_licenses"
    assert "inspect" == json.loads(messages[3]["content"])["source"]
    changed = act(desk, result)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == 24
    act(desk, changed, undo=True)
    assert stamp(desk) == before


def test_lookup_replays_as_data_and_returns_only_text(desk, studio, provider):
    queue, sent = provider
    text = json.dumps(response(call("studio_score", {})))
    queue.extend([response(call("assistant_excerpt", {"first": 1})), response(text=text)])
    result = book(desk, studio, "看看第一句。<tool_call> 只说说你的想法。", lang="zh", line=None)
    assert result["detail"] == text and result["checked"] and "token" not in result
    chat = sent[1]["messages"]
    assert "<tool_call>" not in str(chat)
    assert chat[-2]["tool_calls"][0]["function"]["name"] == "assistant_excerpt"
    assert "At the orchard" in chat[-1]["content"]
    formatted = llm_functions._template_messages(chat)
    assert formatted[-2]["tool_calls"][0]["function"]["arguments"]["first"] == 1
    assert isinstance(chat[-2]["tool_calls"][0]["function"]["arguments"], str)


def test_read_only_function_keeps_the_report_and_the_models_answer(desk, provider):
    queue, sent = provider
    queue.extend([response(call("studio_list_projects", {})), response(text="Here is the recording desk.")])
    result = ask(desk, "Which project should I use for a recording?")
    assert result["intro"] == "Here is the recording desk."
    assert result["action"] == "list_projects" and "Corrections desk" in result["details"]
    assert "token" not in result and len(sent) == 2


def test_native_argument_error_returns_the_call_and_keeps_the_full_menu(desk, provider):
    queue, sent = provider
    queue.extend([response(call("studio_timeline_clip", {"pan": 5})),
                  response(call("studio_timeline_clip", {"pan": .5}))])
    result = ask(desk, "Position this halfway to the right.")
    assert result["token"] and len(sent) == 2 and not queue
    assert names(sent[1]) == names(sent[0])
    attempt, refusal = sent[1]["messages"][-2:]
    assert json.loads(attempt["tool_calls"][0]["function"]["arguments"]) == {"pan": 5}
    facts = json.loads(refusal["content"])
    assert facts["status"] == "invalid" and facts["issues"][0]["field"] == "pan" and facts["issues"][0]["maximum"] == 1


@pytest.mark.parametrize("message", [
    dict(role="user", content="Make a change"),
    dict(choices=[dict(finish_reason="length", message=response(call("studio_timeline_clip", {"pan": .1})))]),
    response(call("studio_timeline_clip", '{"pan": 0, "pan": 1}')),
    response(call("studio_timeline_clip", "[]")),
    response(call("studio_timeline_clip", {"pan": .5, "op": "list_projects"})),
    response(call("studio_timeline_clip", {"pan": .5, "file": "other.wav"})),
    response(call("studio_timeline_clip", {"pan": .5}), call("assistant_lookup", {"source": "models"})),
    response(call("studio_timeline_clip", {"pan": .5}), call("studio_unregistered", {})),
    response(call("studio_timeline_clip", {"pan": .5}), dict(type="other", command="execute")),
    response(*[call("studio_timeline_clip", {"pan": .5})] * (MAX_STEPS + 1)),
    response(call("studio_timeline_clip", {"pan": float("nan")})),
])
def test_invalid_or_incomplete_batches_never_run_a_prefix(desk, provider, message):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([message, message, response(text="I could not do that.")])
    result = ask(desk, "Pan the clip right.")
    # The same refused response twice ends tool use. No prefix of the batch ran.
    assert len(sent) == 3 and result["detail"] == "I could not do that." and "token" not in result
    assert stamp(desk) == before
    # The limit is a result the model sees, with no tools left to call.
    assert sent[2]["tools"] == [] and "turn_limit" in str(sent[2]["messages"])
    replay = sent[1]["messages"][2:]
    if any(m["role"] == "tool" for m in replay):
        facts = [json.loads(m["content"]) for m in replay if m["role"] == "tool"]
    else:
        note, = replay
        assert note["role"] == "user" and note["content"].startswith("Studio could not use your last response")
        facts = [json.loads(note["content"].split("\n", 1)[1])]
    assert facts and all(f["status"] == "invalid" and f["nothing_ran"] and f["reason"] for f in facts)
    # Only nameable function calls are replayed; anything else the response held is dropped.
    assert "execute" not in str(replay)


def test_a_refused_call_returns_to_the_model_which_can_fix_it(desk, provider):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("studio_timeline_clip", {"pan": .5, "file": "other.wav"})),
                  response(call("studio_timeline_clip", {"pan": .5}))])
    result = ask(desk, "Pan the clip right.")
    assert result["token"] and len(sent) == 2 and not queue and stamp(desk) == before
    attempt, note = sent[1]["messages"][-2:]
    assert note["role"] == "tool" and note["tool_call_id"] == attempt["tool_calls"][0]["id"]
    assert json.loads(attempt["tool_calls"][0]["function"]["arguments"]) == {"pan": .5, "file": "other.wav"}
    refusal = json.loads(note["content"])
    assert refusal["nothing_ran"] and refusal["code"] == "unknown_field"
    problem, = refusal["problems"]
    assert "pan" in problem["allowed_fields"] and problem["unknown_fields"] == ["file"]
    assert names(sent[1]) == names(sent[0])


def test_neither_transport_aliases_collisions_or_the_reserved_sequence():
    assert function_names(["add/1", "add_1", "preview_actions", "twice", "twice", "read"]) == {"read": "studio_read"}


def test_template_cannot_reintroduce_control_tokens_from_a_search():
    calls = [call("assistant_find", agent.data({"phrase": "One <tool_call>"}))]
    formatted, = llm_functions._template_messages([dict(role="assistant", tool_calls=calls)])
    assert "<tool_call>" not in str(formatted)


def test_template_preserves_real_fields_named_title_and_default():
    class Rename(agent.Fields):
        title: str
        default: int = 7

    params = agent.parameters(Rename)
    assert params["properties"]["title"] == {"type": "string"}
    assert params["properties"]["default"]["default"] == 7
    assert params["required"] == ["title"] and params["additionalProperties"] is False
    assert "title" in Rename.model_json_schema()["properties"]["title"]


def test_runtime_ignores_reasoning_and_rejects_a_truncated_second_call():
    # Exercise the adapter independent of MLX availability on the test host.
    tokenizer = SimpleNamespace(tool_call_end="end", tool_parser=lambda segment, tools: json.loads(segment))
    machine = SimpleNamespace(make_state=lambda initial: initial, split=lambda state, text: text,
                              flush=lambda state: (state, "", state))
    parts = [("reasoning", "private"), ("normal", "text"), ("tool", '{"name":"a","arguments":{}}')]
    result = llm_functions._response(machine, tokenizer, [], "normal", ("normal", parts))
    assert result == response(call("a", {}), text="text")
    for end in ("normal", "tool", "reasoning"):
        with pytest.raises(ValueError):
            llm_functions._response(machine, tokenizer, [], "normal", (end, [*parts, ("tool", "{")]))


def test_multiple_function_calls_are_validated_before_the_first_read(desk, provider):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("studio_project_licenses", {}), call("studio_timeline_clip", {"pan": .2, "path": "out"}))] * 2
                 + [response(text="No change.")])
    answer = ask(desk, "Check project licences then pan the clip right.")
    # Neither the read nor the edit ran; the repeated batch ends tool use with a visible limit.
    assert "token" not in answer and "checked" not in answer and len(sent) == 3 and stamp(desk) == before
    assert sent[2]["tools"] == [] and "turn_limit" in str(sent[2]["messages"])


def test_local_provider_cannot_change_the_bound_model_between_request_and_result(monkeypatch):
    identity = ["A"]

    def change(**kwargs):
        identity[0] = "B"
        return response(text="ignore")

    monkeypatch.setattr(llm, "selection_identity", lambda: identity[0])
    monkeypatch.setattr(llm, "local_completion", lambda project: SimpleNamespace(tool_chat=change))
    with pytest.raises(ValueError, match="changed"):
        Director().assistant_turn({"user": "Help", "tools": {}}, {})


def test_a_reasoning_turn_retains_its_effort_and_explicit_token_limit(monkeypatch):
    from kakapo.runtime import model_options
    asked = []

    def complete(messages, schema, tokens, **options):
        asked.append((tokens, options["thinking"]))
        if len(asked) == 1:
            raise llm_functions.Unfinished("The chat model did not finish its function response")
        return response(text="Done")

    chat = llm._FolderCompletion.__new__(llm._FolderCompletion)
    chat.folder, chat.identity = "folder", "identity"
    monkeypatch.setattr(chat, "_reserve", lambda: None, raising=False)
    monkeypatch.setattr(llm.llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setattr(llm.llm_builtin, "complete", complete)
    options = {"reasoning_effort": "high"}
    monkeypatch.setattr(model_options, "assistant_settings", lambda *a: options)
    assert chat.tool_chat(messages=[], tools=[])["content"] == "Done"
    assert len(asked) == 2 and asked[0][0] < asked[1][0] and all(a[1] == "high" for a in asked)
    asked.clear()
    options["response_tokens"] = 3072
    with pytest.raises(llm_functions.Unfinished):
        chat.tool_chat(messages=[], tools=[])
    assert asked == [(3072, "high")]


def test_the_assistant_can_talk_through_its_own_model_while_the_director_keeps_its_tasks(desk, monkeypatch):
    sent, directed = [], []
    queue = deque([response(call("studio_timeline_clip", '{"gain_db":-3}'))])

    def tool_chat(**kwargs):
        sent.append(kwargs)
        return queue.popleft()

    def direct(prompt, schema, *, max_tokens):
        directed.append(prompt)
        return json.dumps(dict(direction="Slow down.")), {}

    direct.tool_chat = lambda **kwargs: pytest.fail("The Director must not hold the conversation")
    general = SimpleNamespace(tool_chat=tool_chat)  # any provider: a folder, a plugin's worker or a local server
    monkeypatch.setattr(llm, "assistant_label", lambda: "General 9B")
    monkeypatch.setattr(llm, "assistant_completion", lambda project: general)
    # The conversation needs only its own model. The desk starts without a Director.
    result = ask(desk, "Set the level to -3 dB.")
    assert result["token"] and result["model"] == "General 9B" and not queue and not directed
    # A Director task in the same studio still reaches the chat model, under its own name.
    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: direct)
    director = Director(desk.p)
    assert director.conversing and director.ask("How should this line sound?", dict(type="object")) == dict(direction="Slow down.")
    assert directed and director.credit == director.model != "General 9B"


def test_a_project_that_cannot_run_the_assistants_folder_keeps_the_chat_model(desk, provider, monkeypatch):
    queue, sent = provider
    monkeypatch.setattr(llm, "assistant_completion", lambda project: None)
    queue.append(response(text="Keep this."))
    result = ask(desk, "What would you change?")
    assert len(sent) == 1 and result["model"] == Director(desk.p).model


def test_a_provider_that_only_answers_prompts_holds_the_conversation_through_ordinary_chat(desk, monkeypatch):
    asked = []

    def answer(prompt, schema, *, max_tokens):
        asked.append((prompt, max_tokens))
        return json.dumps(dict(answer="Try a slower read.")), {}

    monkeypatch.setattr(llm, "assistant_completion", lambda project: answer)
    monkeypatch.setattr(llm, "assistant_label", lambda: "Acme Writer")
    director = Director(desk.p)
    # No function calling and no native turn: the adapter falls back to schema prompts on the same provider.
    assert director.conversing and director.assistant_turn(dict(tools={}), {}) is NotImplemented
    assert agent._ask(director, "How should this sound?", agent._field("answer"), 64) == dict(answer="Try a slower read.")
    assert asked == [("How should this sound?", 64)] and director.credit == "Acme Writer" and director.produced


@pytest.mark.parametrize("budget", [1, 6])
def test_closed_reads_keep_proposal_and_approval(desk, provider, monkeypatch, budget):
    queue, sent = provider
    monkeypatch.setattr(harness, "MAX_READS", budget)
    read = response(call("assistant_lookup", {"source": "voices"}))
    before = stamp(desk)
    queue.append(read)
    if budget > 1:
        queue.append(read)  # A repeat runs again and comes back unchanged.
    queue.append(response(call("studio_timeline_clip", {"gain_db": -3})))
    card = ask(desk, "Check available voices then set this clip to -3 dB.")
    final = sent[-1]
    names = {tool["function"]["name"] for tool in final["tools"]}
    results = [json.loads(m["content"]) for m in final["messages"] if m["role"] == "tool"]
    assert "studio_timeline_clip" in names
    # The session's tool list stays fixed: closed reads stay listed and are refused if called.
    order = [t["function"]["name"] for t in final["tools"]]
    assert order[:len(sent[0]["tools"])] == [t["function"]["name"] for t in sent[0]["tools"]]
    if budget == 1:
        assert len(results) == 1
    else:
        # Reads stay open. The repeat is reported compactly, not hidden or skipped.
        assert len(results) == 2
        assert results[1]["unchanged"] and results[1]["status"] == "ok" and "local_names" not in results[1]
    assert card["token"] and stamp(desk) == before and not queue
    done = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -3
    act(desk, done, undo=True)
    assert stamp(desk) == before


def names(request):
    return {t["function"]["name"] for t in request["tools"]}


def test_discovery_loads_only_bound_tools_and_preserves_reads_and_approval(desk, provider, monkeypatch):
    # Force a cold start. Exact-name discovery must still work without any keyword hits.
    monkeypatch.setattr(discovery, "_rank", lambda *_: [])
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("tool_search", {"query": "studio_project_licenses studio_timeline_clip"})),
                  response(call("studio_project_licenses", {})),
                  response(call("studio_timeline_clip", {"gain_db": 24}))])
    result = ask(desk, "Check usage first and set the level to 24 dB.")
    assert result["checked"] and result["token"] and stamp(desk) == before and not queue
    initial, loaded, observed = sent
    assert "tool_search" in names(initial)
    assert "studio_project_licenses" not in names(initial)
    assert {"studio_project_licenses", "studio_timeline_clip"} <= names(loaded)
    assert names(observed) == names(loaded)
    assert all("studio_preview_actions" not in names(request) for request in sent)
    query, report = loaded["messages"][-2:]
    assert query["tool_calls"][0]["id"] == report["tool_call_id"]
    assert "studio_project_licenses" in json.loads(report["content"])["loaded"]
    assert json.loads(observed["messages"][-1]["content"])["source"] == "inspect"
    changed = act(desk, result)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == 24
    act(desk, changed, undo=True)
    assert stamp(desk) == before


def test_direct_calls_load_live_definitions_on_read_and_field_retry(desk, provider, monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "on")  # Exercise the smaller menu.
    monkeypatch.setattr(discovery, "_rank", lambda *_: [])
    queue, sent = provider
    before = stamp(desk)
    read, edit = "studio_project_licenses", "studio_timeline_clip"
    queue.extend([response(call(read, {})),
                  response(call(edit, {"not_public": "private.wav"})),
                  response(call(edit, {"gain_db": 24}))])
    card = ask(desk, "Review usage, then raise this substantially.")
    initial, after_read, retry = sent
    assert not {read, edit} & names(initial)
    assert read in names(after_read) and edit not in names(after_read)
    assert {read, edit} <= names(retry)
    attempt, result = retry["messages"][-2:]
    note = json.loads(result["content"])
    assert note["code"] == "unknown_field" and note["nothing_ran"]
    assert json.loads(attempt["tool_calls"][0]["function"]["arguments"]) == {"not_public": "private.wav"}
    assert card["token"] and stamp(desk) == before
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == 24
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_a_followup_keeps_the_previously_used_operation_only_in_its_conversation(desk, provider, monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "on")  # Exercise the smaller menu.
    monkeypatch.setattr(discovery, "_rank", lambda *_: [])
    queue, sent = provider
    name = "studio_timeline_track"
    queue.append(response(call(name, {"track": "Theme", "gain_change_db": -2})))
    before = stamp(desk)
    receipt = act(desk, ask(desk, "Lower the backing a little.", clip=None))
    assert name not in names(sent[0])
    queue.extend([response(text="OK"), response(text="OK")])
    ask(desk, "再调一点。", previous=receipt, clip=None)
    ask(desk, "再调一点。", clip=None)
    assert name in names(sent[-2]) and name not in names(sent[-1])
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_default_menu_surfaces_current_edits_without_keyword_matches(desk, studio, provider, monkeypatch):
    monkeypatch.delenv("KAKAPO_TOOL_DISCOVERY", raising=False)
    monkeypatch.setattr(discovery, "_rank", lambda *_: [])
    queue, sent = provider
    queue.extend(response(text="OK") for _ in range(5))
    before = stamp(desk)
    ask(desk, "What next?", clip=None)
    ask(desk, "What next?")
    ask(desk, "What next?", rangeStart=.1, rangeEnd=.3)
    book(desk, studio, "下一步呢？", line=None)
    book(desk, studio, "下一步呢？")
    project, clip, region, chapter, line = map(names, sent)
    assert {"studio_timeline_track", "tool_search"} <= project
    assert "studio_timeline_clip" in clip - project
    assert "studio_range" in region
    assert not {"studio_timeline_clip", "studio_timeline_track"} & region
    assert {"studio_backing_track", "studio_cues"} <= chapter
    assert "studio_chapter_settings" in chapter - line
    assert "studio_copy_performance" in line - chapter
    assert stamp(desk) == before


def test_selection_menu_uses_bound_registry_metadata_and_history_cannot_expand_scope(monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "selection")
    monkeypatch.setattr(discovery, "_rank", lambda *_: [])
    operations = {f"studio_op{i}": f"op{i}" for i in range(40)}
    tools = [dict(function=dict(name=n, description="Test", parameters={"properties": {}})) for n in operations]
    planner = SimpleNamespace(operations={key: SimpleNamespace(
        label="Edit", label_zh="编辑", group="new_plugin", field_labels={}, scope="studio" if i > 2 else "clip",
        navigation=i == 1, read_only=i == 2) for i, key in enumerate(operations.values())})
    history = [{"tool": "op21"}, {"tool": "op22"}, {"tool": "outside"},
               {"tool": "transaction", "proposed_settings": [{"op": f"op{i}"} for i in range(5, 20)]}]
    index = discovery.Discovery(planner, history=history)
    visible, more = index.open(tools, operations, "Make an edit")
    shown = names({"tools": visible})
    assert more and {"studio_op0", "tool_search"} <= shown
    assert len(shown) == 2 + discovery.PAGE_SIZE
    assert not {"studio_op1", "studio_op2", "studio_op21", "studio_outside"} & shown
    narrowed, _ = index.open(tools[15:], operations, "Again")
    assert "studio_op0" not in str(narrowed) and "studio_op5" not in str(narrowed)


def test_tools_the_request_words_loaded_follow_the_tools_every_request_shares(monkeypatch):
    # A runtime's prefix cache reuses a new conversation's prompt only up to the first definition that differs.
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "selection")
    matches = {"first": ["studio_op30", "studio_op10", "studio_op1"], "second": ["studio_op20"]}
    monkeypatch.setattr(discovery, "_rank", lambda functions, labels, query: matches[query])
    operations = {f"studio_op{i}": f"op{i}" for i in range(40)}
    tools = [dict(function=dict(name=n, description="Test", parameters={"properties": {}}))
             for n in [*operations, "assistant_ask_user"]]
    planner = SimpleNamespace(operations={key: SimpleNamespace(
        label="Edit", label_zh="编辑", group="new_plugin", field_labels={}, scope="clip" if i < 3 else "studio",
        navigation=False, read_only=False) for i, key in enumerate(operations.values())})
    first, _ = discovery.Discovery(planner).open(tools, operations, "first")
    second, _ = discovery.Discovery(planner).open(tools, operations, "second")
    first, second = ([t["function"]["name"] for t in menu] for menu in (first, second))
    shared = ["studio_op0", "studio_op1", "studio_op2", "assistant_ask_user"]
    # A match that is pinned anyway keeps its place; the others keep registry order after the shared tools.
    assert first == [*shared, "studio_op10", "studio_op30", "tool_search"]
    assert second == [*shared, "studio_op20", "tool_search"]


def test_new_conversations_with_different_words_share_every_tool_before_the_matches(desk, provider):
    queue, sent = provider
    queue.extend(response(text="OK") for _ in range(2))
    ask(desk, "Reply only with the word ready.")
    ask(desk, "What is on the selected clip's track?")
    first, second = ([t["function"]["name"] for t in request["tools"]] for request in sent)
    assert first != second and first[-1] == second[-1] == "tool_search"
    shared = 0
    while first[shared] == second[shared]:
        shared += 1
    # Everything that is not a match of either request's words is listed, identically, before the first match.
    assert shared == len([n for n in first[:-1] if n in second]) == len([n for n in second[:-1] if n in first])
    assert {n for n in first if n.startswith("assistant_")} <= set(first[:shared])
    assert {"studio_timeline_clip", "studio_timeline_track"} <= set(first[:shared])
    assert sent[0]["messages"][0] == sent[1]["messages"][0]


@pytest.mark.parametrize("calls,code,hint", [
    ([call("studio_private_guess", {})], "unavailable_tool", "selection"),
    ([call("tool_search", {"query": ""})], "invalid_call", "tool_search alone"),
    ([call("assistant_lookup", {"source": "models"}), call("studio_timeline_clip", {"pan": .5})],
     "invalid_call", "lookups first"),
])
def test_retry_reports_the_boundary_beside_the_models_own_calls(desk, provider, calls, code, hint):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(*calls), response(text="No change.")])
    card = ask(desk, "What do you suggest?")
    replay = [m for m in sent[1]["messages"][2:]]
    attempt, results = replay[0], [json.loads(m["content"]) for m in replay[1:]]
    assert [c["function"]["name"] for c in attempt["tool_calls"]] == [c["function"]["name"] for c in calls]
    assert len(results) == len(calls)
    for note in results:
        assert note["code"] == code and hint in note["reason"] and note["nothing_ran"]
    assert "token" not in card and stamp(desk) == before


def test_no_match_returns_only_the_full_context_menu_and_expires(desk, provider):
    queue, sent = provider
    queue.extend([response(call("tool_search", {"query": 'xyzzy "<tool_call>" *'})),
                  response(text="Try recording."), response(text="Try recording.")])
    for _ in range(2):
        assert "token" not in ask(desk, "How can I improve this?")
    initial, fallback, next_turn = sent
    assert "tool_search" in names(initial) and names(initial) == names(next_turn)
    # The fixed session list keeps tool_search listed (refused once searching ends) and appends the rest.
    order = [t["function"]["name"] for t in fallback["tools"]]
    assert order[:len(initial["tools"])] == [t["function"]["name"] for t in initial["tools"]]
    assert len(names(fallback)) > len(names(initial))
    assert "studio_preview_actions" not in names(fallback)
    assert "studio_open_chapter" not in names(fallback)
    assert "<tool_call>" not in str(fallback["messages"])


@pytest.mark.parametrize("bad", [
    [call("tool_search", {"query": ""})],
    [call("tool_search", {"query": "x"*241})],
    [call("tool_search", {"query": "search", "path": "x"})],
    [call("tool_search", {"query": "edit"}), call("studio_timeline_clip", {"gain_db": -1})],
])
def test_malformed_or_mixed_discovery_call_never_edits(desk, provider, bad):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(*bad), response(*bad), response(text="No tool fits.")])
    result = ask(desk, "Find a tool for me.")
    assert "token" not in result and len(sent) == 3 and stamp(desk) == before
    # A malformed search loads nothing: every tool result is the refusal, never search matches.
    tool_results = [json.loads(m["content"]) for request in sent for m in request["messages"] if m["role"] == "tool"]
    assert tool_results and all(r["status"] == "invalid" and r["nothing_ran"] for r in tool_results)


def test_discovery_uses_new_registry_labels_and_closes_on_budget():
    def entry(i):
        return dict(function=dict(name=f"studio_op{i}", description="Record", parameters={"properties": {}}))

    tools = [entry(i) for i in range(48)]
    operations = {t["function"]["name"]: str(i) for i, t in enumerate(tools)}
    label = SimpleNamespace(label="Subtitles", label_zh="导出字幕", group="video", field_labels={}, scope="studio")
    index = discovery.Discovery(SimpleNamespace(operations={"29": label}))
    visible, can_search = index.open(tools, operations, "请帮我导出字幕")
    assert can_search and names({"tools": visible}) == {"tool_search", "studio_op29"}
    for i in range(discovery.MAX_SEARCHES):
        name = f"studio_op{47-i}"
        visible, can_search, result = index.search(tools, operations, name)
        if can_search:
            assert name in result["loaded"]
    assert not can_search and visible == tools
    limited = tools[:3]
    assert index.open(limited, operations, "studio_op29") == (limited, False)


def test_missing_fts_support_falls_back_to_ordinary_menu(desk, provider, monkeypatch):
    def unavailable(*args):
        raise discovery.sqlite3.OperationalError("No FTS5")

    monkeypatch.setattr(discovery, "_rank", unavailable)
    queue, sent = provider
    queue.append(response(text="Try a fade."))
    ask(desk, "What sounds better?")
    assert len(sent) == 1 and "tool_search" not in names(sent[0])
    assert {"studio_timeline_clip", "studio_project_licenses"} <= names(sent[0])


def test_shared_labels_index_only_public_arguments():
    labels = {"sample_rate": ("Sample rate", "采样率"), "channels": ("Channels", "声道")}
    common = SimpleNamespace(label="", label_zh="", group="audio", field_labels=labels, scope="studio")
    ops = {f"studio_entry{i}": str(i) for i in range(32)}
    index = discovery.Discovery(SimpleNamespace(operations=dict.fromkeys(ops.values(), common)))
    tools = [dict(function=dict(name=name, description="Audio", parameters={
        "properties": {"sample_rate" if key == "25" else "channels": {"type": "number"}}}))
        for name, key in ops.items()]
    visible, _ = index.open(tools, ops, "修改采样率")
    assert {t["function"]["name"] for t in visible} == {"tool_search", "studio_entry25"}


def test_stalled_decoder_uses_the_tokenizers_markers_and_keeps_repetitive_content():
    tokenizer = SimpleNamespace(think_start="<begin>")
    assert llm_functions._stalled(tokenizer, ["partial tool"] + ["<begin>", "x", "<end>"] * 20)
    assert not llm_functions._stalled(tokenizer, ["<begin>", "some reasoning", "<end>"] + ["chorus"] * 120)
    assert not llm_functions._stalled(tokenizer, [f"<begin>{i}<end>" for i in range(64)])
    assert not llm_functions._stalled(SimpleNamespace(), ["word"] * 128)


@pytest.mark.parametrize("period", [1, 3, 37, 121, 241, 509])
def test_exact_decoder_cycles_only_stop_during_private_reasoning(period):
    class Reader:
        def __init__(self, state):
            self.state = state

        def feed(self, text):
            for marker, state in (("<start>", "reasoning"), ("<end>", "normal"), ("<call>", "tool")):
                if marker in text:
                    self.state = state
            return SimpleNamespace(reasoning=text if self.state == "reasoning" else "")

    machine = SimpleNamespace(reader=Reader)
    repeating = [f" {n % period}" for n in range(4096)]
    check = llm_functions._repeating_reasoning
    assert check(machine, "reasoning", repeating)
    assert check(machine, "normal", ["<start>"] + repeating)
    assert not check(machine, "normal", repeating)
    assert not check(machine, "reasoning", ["<end>"] + repeating)
    assert not check(machine, "reasoning", ["<call>"] + repeating)
    assert not check(machine, "reasoning", repeating[:1023])
    assert not check(machine, "reasoning", repeating[:-1] + ["new"])
    assert not check(SimpleNamespace(), "reasoning", repeating)


def test_native_stream_detects_a_reasoning_loop_before_length_retry(monkeypatch):
    import sys

    class Reader:
        def __init__(self, state):
            self._state = state

        def feed(self, text):
            return SimpleNamespace(reasoning=text if self._state == "reasoning" else "")

    emitted = []

    def stream(*_, **options):
        for _ in range(options["max_tokens"]):
            emitted.append("x")
            yield SimpleNamespace(text="x", finish_reason=None)

    machine = SimpleNamespace(reader=Reader)
    module = SimpleNamespace(stream_generate=stream,
                             TextStateMachine=SimpleNamespace(from_tokenizer=lambda t: machine))
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", module)
    tokenizer = SimpleNamespace(tool_parser=lambda *args: None, has_thinking=True,
                                rfind_think_start=lambda p: 1, rfind_think_end=lambda p: -1,
                                response_initial_state=None, apply_chat_template=lambda *a, **kw: [])
    with pytest.raises(llm_functions.RepeatedReasoning):
        llm_functions.chat(None, tokenizer, [], [], 2048, float("inf"))
    assert len(emitted) == 1024
    # A template may mark the response as normal despite an earlier reasoning marker.
    tokenizer.response_initial_state = "normal"
    emitted.clear()
    with pytest.raises(llm_functions.Unfinished):
        llm_functions.chat(None, tokenizer, [], [], 2048, float("inf"))
    assert len(emitted) == 2048


def test_a_stalled_reply_can_be_retried_without_replaying_a_prefix(desk, monkeypatch):
    sent = []

    def tool_chat(**payload):
        sent.append(payload)
        if len(sent) == 1:
            raise llm_functions.RepeatedReasoning("Never expose these diagnostics.")
        return response(text="Let's confirm the intended duration.")

    monkeypatch.setattr(llm, "assistant_completion", lambda project: SimpleNamespace(tool_chat=tool_chat))
    monkeypatch.setattr(llm, "assistant_label", lambda: "Local")
    before = stamp(desk)
    card = ask(desk, "Suggest an edit here.")
    assert len(sent) == 2 and "token" not in card and stamp(desk) == before
    assert "repeated_response" in str(sent[-1]) and "Never expose" not in str(sent[-1])


def test_grouped_helper_reads_feed_one_answer_without_editing(desk, studio, provider):
    queue, sent = provider
    queue.extend([response(call("assistant_excerpt", {"first": 1, "count": 30}),
                           call("assistant_lookup", {"source": "actions"})), response(text="No edit.")])
    answer = book(desk, studio, "Read the chapter and check what tools you have.", line=None)
    assert answer["detail"] == "No edit." and "token" not in answer
    assert [json.loads(m["content"])["source"] for m in sent[1]["messages"] if m["role"] == "tool"] == ["chapter", "actions"]


def test_batch_rejects_invalid_lookup_before_reading_anything(desk, studio, provider):
    queue, sent = provider
    queue.extend([response(call("assistant_excerpt", {"first": 1}), call("assistant_lookup", {"source": "unsafe"})),
                  response(text="No edit.")])
    answer = book(desk, studio, "Review the chapter.", line=None)
    assert "token" not in answer and "checked" not in answer
    assert not any(m["role"] == "tool" for m in sent[1]["messages"])


def test_more_than_six_distinct_reads_before_deciding(desk, studio, provider):
    queue, sent = provider
    for i in range(1, 10):
        queue.append(response(call("assistant_excerpt", {"first": i})))
    queue.append(response(text="Finished reading."))
    answer = book(desk, studio, "Read the available script.", line=None)
    assert len(sent) == 10 and "token" not in answer
    assert sum(m["role"] == "tool" for m in sent[-1]["messages"]) == 9


def test_streaming_reader_does_not_finalize_a_truncated_call():
    machine = SimpleNamespace()
    response_part = SimpleNamespace(content="", tool_calls=())
    class Reader:
        _state = "tool"

        def feed(self, text):
            return self

        def finish(self):
            self._state = "normal"
            return response_part

        def __add__(self, other):
            return other

    machine.reader = lambda state: Reader()
    with pytest.raises(llm_functions.Unfinished):
        llm_functions._response(machine, SimpleNamespace(tool_call_end="end"), [], "normal", "unfinished")


def test_native_runtime_reuses_the_prompt_prefix_across_steps(monkeypatch):
    """A later step of the same turn processes only its new tokens. An unfinished answer is never cached."""
    import sys

    class Cache:
        def __init__(self, tokens=()):
            self.tokens = list(tokens)
            self.nbytes = 1

    class Store:
        def __init__(self, *_):
            self.saved = {}

        def fetch_nearest_cache(self, _, tokens):
            # mlx-lm's rules: an exact key, else the longest stored prefix, else a longer key trimmed to the overlap.
            if tuple(tokens) in self.saved:
                return Cache(tokens), []
            shorter = max((k for k in self.saved if list(k) == tokens[:len(k)]), key=len, default=())
            common = max((next((i for i, (a, b) in enumerate(zip(k, tokens)) if a != b), min(len(k), len(tokens)))
                          for k in self.saved if len(k) >= len(tokens)), default=0)
            if common > len(shorter):
                prefix = min(len(tokens) - 1, common)
                return Cache(tokens[:prefix]), tokens[prefix:]
            return (Cache(shorter), tokens[len(shorter):]) if shorter else (None, tokens)

        def insert_cache(self, _, tokens, cache):
            self.saved[tuple(tokens)] = cache

    def trim(cache, n):
        del cache.tokens[-n:]

    fed = []
    finish = ["stop"]

    def stream(model, tokenizer, prompt, **options):
        fed.append((list(prompt), list(options["prompt_cache"].tokens)))
        yield SimpleNamespace(text="ok", token=99, finish_reason=finish[0])

    cache_module = SimpleNamespace(LRUPromptCache=Store, make_prompt_cache=lambda model: Cache(),
                                   can_trim_prompt_cache=lambda cache: True, trim_prompt_cache=trim)
    machine = SimpleNamespace(split=lambda state, text: (state, [("normal", text)]), make_state=lambda s: s,
                              flush=lambda state: (state, "", "normal"))
    generate = SimpleNamespace(stream_generate=stream, TextStateMachine=SimpleNamespace(from_tokenizer=lambda t: machine))
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", generate)
    monkeypatch.setitem(sys.modules, "mlx_lm.models.cache", cache_module)
    monkeypatch.setattr(llm_functions, "_CACHES", {})
    prompts = iter([[1, 2, 3], [1, 2, 3, 99, 4, 5], [1, 2, 3, 99, 4, 5], [1, 2, 3, 99, 4, 5, 6]])
    tokenizer = SimpleNamespace(tool_parser=lambda *a: None, has_thinking=False, tool_call_end="",
                                response_initial_state=None, apply_chat_template=lambda *a, **kw: next(prompts))
    class Model:  # mlx.nn.Module accepts weak references; SimpleNamespace does not.
        pass

    model = Model()

    def call():
        return llm_functions.chat(model, tokenizer, [], [], 64, float("inf"))

    assert call()["content"] == "ok"
    assert fed[-1] == ([1, 2, 3], [])
    call()  # The next step's prompt extends the first prompt and its answer.
    assert fed[-1] == ([4, 5], [1, 2, 3, 99])
    call()  # The same prompt again reprocesses at least its last token.
    assert fed[-1] == ([5], [1, 2, 3, 99, 4])
    finish[0] = None
    with pytest.raises(llm_functions.Unfinished):
        call()
    assert fed[-1] == ([6], [1, 2, 3, 99, 4, 5])
    store = llm_functions._prompt_cache(model)
    assert (1, 2, 3, 99, 4, 5, 6, 99) not in store.saved
    # An exact match keeps logits by reprocessing the final token.
    store.saved[(7, 8, 9)] = Cache([7, 8, 9])
    cache, rest = llm_functions._cached(model, store, [7, 8, 9])
    assert (cache.tokens, rest) == ([7, 8], [9])
    # Another model never sees these entries.
    assert llm_functions._prompt_cache(Model()) is not store
