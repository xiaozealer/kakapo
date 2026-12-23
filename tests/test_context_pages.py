"""Long selections must stay grounded and earn one approval, even for a newly registered operation."""
import json
from types import SimpleNamespace

import pytest
from pydantic import Field

from kakapo import llm, llm_functions
from kakapo.studio.conversation import agent, context_pages, function_calls, harness, planning, reference, registry


class Mark(planning.Args):
    position: int
    comment: str


class Markers(planning.Args):
    markers: list[Mark] = Field(min_length=1, max_length=6)


def marker(i):
    return {"position": i, "comment": "note"}


def proposal(*items):
    return dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="annotate", markers=list(items))]))


def collect(responses, *, overflow=False):
    pages = [[dict(position=i, text=f"item {i}")] for i in (10, 20, 30)]
    spec = planning.Operation("Preview notes", Markers, lambda *_: pytest.fail("must not execute"),
                              collection=planning.Collection("items", "markers", "position"))
    menu = planning.Planner(dict(annotate=spec, other=planning.Operation("Other", planning.Args, lambda: None)))
    tools = agent.Interface({}, {}, planner=menu)
    frame = dict(language="en", user="Propose notes", workspace="timeline", selection={},
                 reference=dict(items=pages[0], overflow=overflow))
    calls = []

    def turn(frame, schema):
        calls.append(frame)
        assert "other" not in frame["tools"]["plan"]["operations"] or len(calls) == 1
        return responses.pop(0)

    plan = harness.run(SimpleNamespace(assistant_turn=turn), tools, frame, None, pages=pages)
    return plan, calls


def test_operation_can_collect_nonbook_records_without_any_editor_branch():
    plan, calls = collect([proposal(marker(i)) for i in (10, 20, 30)])
    assert [c["reference"]["items"][0]["position"] for c in calls] == [10, 20, 30]
    assert plan.all_steps() == [dict(op="annotate", markers=[marker(i) for i in (10, 20, 30)])]


def test_explicit_empty_page_is_not_end_of_scan():
    plan, _ = collect([proposal(marker(10)), dict(kind="tool", name="skip_page", arguments={}), proposal(marker(30))])
    assert plan.steps[0]["markers"] == [marker(10), marker(30)]


def test_no_implicit_partial_plan_or_cross_page_item():
    with pytest.raises(context_pages.Incomplete):
        collect([proposal(marker(10)), proposal(marker(30))])
    with pytest.raises(context_pages.Incomplete):
        collect([proposal(marker(10)), dict(kind="reply", text="done")])
    with pytest.raises(context_pages.Incomplete):
        collect([proposal(marker(10))], overflow=True)
    with pytest.raises(context_pages.Incomplete):
        collect([proposal(*[marker(i)] * 3) for i in (10, 20, 30)])


def test_windows_have_no_gaps_or_duplicate_positions():
    rows = [dict(position=i, text="声音" * (i % 6)) for i in range(47)]
    pages, overflow = context_pages.windows(rows)
    assert not overflow and len(pages) > 1
    assert [x for page in pages for x in page] == rows
    pages, overflow = context_pages.windows(rows, budget=40, limit=2)
    assert overflow and len(pages) == 2


def test_page_guidance_reaches_the_model_without_changing_the_shared_description():
    spec = planning.Operation("Preview notes", Markers, lambda: None,
                              collection=planning.Collection("items", "markers", "position"))
    offer = planning.Planner(dict(annotate=spec)).offer()
    op = offer["operations"]["annotate"]
    assert op["purpose"] == registry.describe("annotate", spec, "en")["description"]
    menu = function_calls.Menu(dict(user="Mark highlights", tools=dict(plan=offer)), {})
    tool, = menu.request["tools"]
    assert op["page_guidance"] in tool["function"]["description"]


def test_one_call_per_record_can_still_get_one_preview():
    spec = planning.Operation("Preview notes", Markers, lambda: None,
                              collection=planning.Collection("items", "markers", "position"))
    planner = planning.Planner(dict(annotate=spec))
    steps = [dict(op="annotate", markers=[marker(i)]) for i in range(3)]
    result = planner.propose({"steps": steps})
    assert result.all_steps() == [dict(op="annotate", markers=[marker(i) for i in range(3)])]
    with pytest.raises(ValueError):
        planner.propose({"steps": [*steps, dict(op="annotate", markers=[])]})


def test_provider_truncation_never_executes_prefix(monkeypatch):
    asked = []
    provider = llm._FolderCompletion.__new__(llm._FolderCompletion)
    provider.folder, provider.identity = "local", "pin"
    monkeypatch.setattr(provider, "_reserve", lambda: None)
    monkeypatch.setattr(llm.llm_builtin, "engine", lambda: "mlx")

    def generate(messages, schema, tokens, **options):
        asked.append(tokens)
        if len(asked) == 1:
            raise llm_functions.Unfinished("token limit")
        return "complete"

    monkeypatch.setattr(llm.llm_builtin, "complete", generate)
    assert provider.tool_chat(messages=[], tools=[{}]) == "complete"
    assert len(asked) == 2 and asked[1] > asked[0]


def test_local_parser_failure_returns_only_safe_feedback():
    calls = []

    def turn(frame, schema):
        calls.append(frame)
        if len(calls) == 1:
            raise llm_functions.InvalidCall("private raw output")
        return dict(kind="reply", text="Recovered")

    frame = dict(user="Explain", language="en", selection={}, workspace="studio")
    answer = harness.run(SimpleNamespace(assistant_turn=turn), agent.Interface({}, {}), frame, None)
    assert answer.text == "Recovered"
    rejection, = calls[1]["rejected"]
    assert rejection["nothing_ran"] and "private" not in json.dumps(rejection)


def test_more_than_ten_clips_are_visible_and_hidden_tracks_stay_private():
    tracks = [SimpleNamespace(id=str(i), name=str(i), layout="free", gain_db=0, mute=False, solo=False,
                              kind="music", extra={}) for i in range(23)]
    tracks.append(SimpleNamespace(id="23", name="Private", extra={"hidden": True}))
    clips = {t.id: SimpleNamespace(id=t.id, name=t.name, track=t.id, extra={}, payload={}, kind="music") for t in tracks}
    project = SimpleNamespace(tracks=tracks, clips=clips, name="Interview", track=lambda k: tracks[int(k)])
    facts = reference.timeline(project, {}, None)
    assert len(facts["clips"]) == len(facts["tracks"]) == 23


def test_page_retry_names_the_nested_field_and_returns_only_the_models_own_call():
    bad = {"position": "untrusted input", "comment": "note"}
    result, calls = collect([proposal(marker(10)), proposal(bad), proposal(marker(20)), proposal(marker(30))])
    assert len(result.steps[0]["markers"]) == 3
    refusal, = calls[2]["rejected"]
    assert refusal["status"] == "invalid" and refusal["nothing_ran"]
    issue, = refusal["issues"]
    assert issue["field"] == "markers" and issue["item"] == 0 and issue["property"] == "position"
    # The retry shows the model what it sent on this page, and nothing from other pages.
    assert refusal["calls"] == [dict(op="annotate", markers=[bad])]
    assert calls[2]["reference"]["items"][0]["position"] == 20


def test_schema_only_backend_can_scan_records_and_abstain():
    spec = planning.Operation("Preview notes", Markers, lambda: None,
                              collection=planning.Collection("items", "markers", "position"))
    planner = planning.Planner(dict(annotate=spec))
    pages = [[dict(position=i, text=f"item {i}")] for i in range(3)]
    frame = dict(user="Mark lines", selection={}, workspace="timeline", language="en", history=[],
                 reference=dict(items=pages[0]))
    replies = iter([{"route": "plan"}, {"name": "annotate"}, {"markers": [marker(0)]},
                    {"route": "skip_page"}, {"route": "plan"}, {"markers": [marker(2)]}])
    prompts = []

    def ask(prompt, schema, **kwargs):
        prompts.append(prompt)
        return next(replies)

    plan = harness.run(SimpleNamespace(ask=ask), agent.Interface({}, {}, planner=planner), frame, None, pages=pages)
    assert plan.steps[0]["markers"] == [marker(0), marker(2)]
    assert "item 0" in prompts[2] and "item 2" in prompts[-1] and "item 0" not in prompts[-1]
