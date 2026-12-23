"""Tool input requirements affect discovery, feedback and execution equally."""
import json

import pytest

from kakapo.studio.conversation import agent, planning, registry
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import local as local
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider

ADJUST = dict(op="mix", gain_db=-3)
EDIT = dict(op="timeline_track", track="Room tone", gain_change_db=-3)


@pytest.mark.parametrize("text", ["Tuck the distant sounds behind the guest.", "把远处的环境声往后收一点。"])
def test_missing_input_allows_a_different_operation_before_approval(desk, model, text):
    queue, calls = model
    original = stamp(desk)
    queue.extend([plan(ADJUST), plan(EDIT), KEEP])
    card = ask(desk, text, clip=None)
    assert card.get("token") and card["action"] == "timeline_track", card
    assert stamp(desk) == original
    first = calls[0][0]["tools"]["plan"]["operations"]
    assert first["mix"]["requires_previous"] and not first["timeline_track"].get("requires_previous")
    rejected, = calls[1][0]["rejected"]
    assert rejected["code"] == "missing_input" and rejected["nothing_ran"]
    assert "previous" in rejected["reason"] and rejected["calls"][0]["op"] == "mix"
    assert not desk.service.workflow.plans.jobs
    assert [(s["kind"], s["id"]) for s in card["subjects"]] == [("track", "t3")]
    receipt = act(desk, card)
    assert desk.store.load(desk.p.id).track("t3").gain_db == -3
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


def test_provider_observes_missing_input_without_guessed_values(desk, sfx, provider, monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "off")
    queue, sent = provider
    original = stamp(desk)
    queue.extend([response(call("studio_mix", {"pan": .37321})),
                  response(call("studio_timeline_track", {"track": "Theme", "mute": True})),
                  response(text="Leave for review.")])
    card = ask(desk, "Silence the accompaniment.", clip=None)
    assert card.get("token") and card["detail"] == "Theme", card
    functions = {item["function"]["name"]: item["function"] for item in sent[0]["tools"]}
    assert "Only after" in functions["studio_mix"]["description"]
    assert "Only after" not in functions["studio_timeline_track"]["description"]
    note = sent[1]["messages"][-1]
    assert note["role"] == "tool" and ".37321" not in str(sent[1])
    assert json.loads(note["content"])["code"] == "missing_input"
    assert sent[1]["messages"][-2]["tool_calls"][0]["id"] == note["tool_call_id"]
    assert not desk.service.workflow.plans.jobs and stamp(desk) == original


def test_ordinary_provider_can_see_and_recover_from_the_same_condition(desk, sfx, local):
    queue, log = local
    queue.extend(["plan", "plan", {"steps": ["mix"]},
                  "plan", "plan", {"steps": ["sfx/1", "mix"]}, {"fields": ["mix.pan"]},
                  {"prompt": "Shingle shifting", "dur_s": 2}, {"pan": .3}, "keep"])
    before = stamp(desk)
    card = ask(desk, "放一小段石子声，稍微偏右。", clip=None)
    assert card.get("token") and stamp(desk) == before, card
    assert "Only after" in log[1][1]
    assert [key for key, _ in log[:4]] == ["route", "name", "steps", "route"]
    assert "missing_input" in log[3][1] and "missing_input" in log[4][1]
    assert not desk.service.workflow.plans.jobs
    draft = act(desk, card)
    assert draft.get("audio") and stamp(desk) == before
    saved = act(desk, draft)
    current = desk.store.load(desk.p.id)
    assert current.clip("c4").pan == .3
    assert all(current.clip(cid) == clip for cid, clip in desk.p.clips.items())
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_forms_and_external_requests_cannot_bypass_an_unbound_input(desk, sfx):
    context = dict(workspace="timeline", project=desk.p.id)
    before = stamp(desk)
    actions = post(desk, "list", context)["actions"]
    assert next(a for a in actions if a["id"] == "mix")["requires_previous"]
    for external in (False, True):
        post(desk, "preview", context, status=422, message="Adjust levels.", steps=[ADJUST], external=external)
    actions = post(desk, "list", dict(context, clip="c1"))["actions"]
    assert not next(a for a in actions if a["id"] == "mix").get("requires_previous")
    assert stamp(desk) == before


def test_declared_requirement_cannot_borrow_an_unrelated_prior_approval():
    # No app operation names or language checks. Only a compatible, ordered
    # producer in the same group can supply the consumer's input.
    def render(*args):
        pytest.fail("Planning must be side-effect free")

    ops = {
        "make": planning.Operation("Make a sound", planning.Args, render, composable=True),
        "balance": planning.Operation("Balance the output", planning.Args, render, composable=True, requires_previous=True),
        "read": planning.Operation("Inspect", planning.Args, render, read_only=True),
        "other": planning.Operation("Something separate", planning.Args, lambda *_: None),
    }
    planner = planning.Planner(ops)
    for spec in ops.values():
        offered = spec.describe()
        for language in ("en", "zh"):
            form = registry.describe("example", spec, language)
            assert offered.get("requires_previous") == form.get("requires_previous")
            assert offered["purpose"] == form["description"]
    for group in (["balance"], ["read", "balance"], ["other", "balance"], ["make", "other", "balance"]):
        with pytest.raises(agent.MissingInput):
            planner.propose(dict(steps=[dict(op=name) for name in group]))
    steps = [dict(op="make"), dict(op="balance")]
    assert planner.propose(dict(steps=steps)).steps == steps
