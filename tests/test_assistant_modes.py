"""Autonomy modes decide only which tier of tool asks. Reads run, commits always ask, and the tool list never changes."""
import json
import time

import pytest

from kakapo.studio.conversation import guards, modes, planning
from kakapo.studio.conversation.guards import Verdict
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chat_sessions import post
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def ask(desk, message, *, previous=None, mode=None, session=None, status=200, **extra):
    body = dict(context=context(desk), message=message)
    if previous:
        body["previous"] = previous["turn"]
    if mode:
        body["mode"] = mode
    if session:
        body["session"] = session
    return post(desk, "", status=status, **body, **extra)


def helper(name, **arguments):
    return dict(kind="tool", name=name, arguments=arguments)


GAIN = plan(dict(op="timeline_clip", gain_change_db=-3))
PLAN = helper("propose_plan", summary="Lower the interview, then check the mix.",
              stages=[dict(title="Lower the interview", detail="Preview a -3 dB change on the clip; you apply it."),
                      dict(title="Check the mix", detail="Read the levels and report.")])


def wait(desk, reply):
    start = time.monotonic()
    while reply.get("job"):
        assert time.monotonic() - start < 20
        time.sleep(.02)
        reply = desk.client.get("/api/assistant/jobs/" + reply["job"]).json()
    return reply


@pytest.fixture
def render(monkeypatch):
    """Make the timeline edit a private draft render whose result carries a measurement, like a mix preview."""
    calls = dict(render=0, apply=0)
    original = planning.Planner.prepare

    def prepare(self, chat, plan):
        card = original(self, chat, plan)
        if not card or not card.get("execute"):
            return card
        apply = card.pop("execute")

        def applied():
            calls["apply"] += 1
            return apply()

        def rendered(cancel):
            calls["render"] += 1
            return dict(card, confirm="Apply to timeline", execute=applied,
                        mix_check=dict(summary="Peak -6 dBFS", peak_db=-6.0))

        return dict(card, confirm="Render preview", render=rendered)

    monkeypatch.setattr(planning.Planner, "prepare", prepare)
    return calls


def test_the_frame_shows_the_mode_and_the_tool_list_is_the_same_in_every_mode(desk, model):
    queue, log = model
    lists = []
    for mode in (*modes.MODES, None):
        queue.append(KEEP)
        ask(desk, "How loud is the interview?", mode=mode)
        frame = log[-1][0]
        assert frame["mode"]["name"] == (mode or "interactive")
        lists.append((list(frame["tools"]), sorted(frame["tools"]["plan"]["operations"])))
    assert all(item == lists[0] for item in lists)
    assert "propose_plan" in lists[0][0]


def test_plan_mode_runs_reads_and_refuses_drafts_and_commits(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([GAIN, helper("sound", description="Soft rain", role="ambience", source="generate"),
                  plan(dict(op="list")), PLAN])
    card = ask(desk, "Lower the interview and add rain.", mode="plan")
    refused = log[-1][0]["rejected"]
    assert [(r["status"], r["code"]) for r in refused[:2]] == [("refused", "unavailable_here")] * 2
    assert all("Plan mode" in r["reason"] and r["nothing_ran"] for r in refused[:2])
    assert log[-1][0]["observations"], "the read ran"
    assert card["action"] == "plan" and not card.get("token") and not card.get("confirm")
    assert [s["title"] for s in card["planReview"]] == ["Lower the interview", "Check the mix"]
    assert stamp(desk) == before


def test_plan_mode_drops_a_speculative_edit_after_a_read(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="list"), dict(op="timeline_clip", gain_change_db=-3)), PLAN])
    card = ask(desk, "Read, then lower it.", mode="plan")
    assert card["action"] == "plan" and "pending_proposal" not in log[-1][0] and not card.get("token")


def test_approving_a_plan_switches_to_interactive_and_keeps_the_stages(desk, model):
    queue, log = model
    queue.append(PLAN)
    card = ask(desk, "Plan the edit.", mode="plan", session="new")
    assert card["mode"] == "plan" and card["planReview"]
    queue.append(GAIN)
    approved = ask(desk, "Approve plan", previous=card, mode="plan", session=card["session"], planDecision="approve")
    frame = log[-1][0]
    assert frame["mode"]["name"] == "interactive" and frame["proposed_plan"]["status"].startswith("approved")
    assert [s["title"] for s in frame["stages"]] == ["Lower the interview", "Check the mix"]
    assert frame["stages"][0]["status"] == "in_progress"
    # Approving the plan approved no edit: the model's first proposal still asks.
    assert approved["mode"] == "interactive" and approved["token"] and approved["confirm"]
    assert [s["title"] for s in approved["stages"]] == ["Lower the interview", "Check the mix"]
    events = [e["event"] for e in desk.service.sessions.events(card["session"])]
    assert "plan/approved" in events and events.count("mode/change") == 2
    # A plan is approved once.
    ask(desk, "Approve plan", previous=card, mode="plan", planDecision="approve", status=409)


def test_cancel_and_revise_a_plan(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.append(PLAN)
    card = ask(desk, "Plan the edit.", mode="plan", session="new")
    revise = dict(turn=card["turn"], context=context(desk))
    # Revise: a follow-up with feedback. The model sees its plan and the user's words.
    queue.append(PLAN)
    revised = ask(desk, "Leave the music alone.", previous=card, mode="plan")
    assert log[-1][0]["proposed_plan"]["status"] == "awaiting review" and revised["planReview"]
    # The first card was superseded by the follow-up; only the current plan can be cancelled.
    assert desk.client.post("/api/assistant/plan/cancel", json=revise).status_code == 409
    current = dict(turn=revised["turn"], context=context(desk))
    assert desk.client.post("/api/assistant/plan/cancel", json=current).json() == {"cancelled": True}
    assert desk.client.post("/api/assistant/plan/cancel", json=current).status_code == 409
    queue.append(KEEP)
    ask(desk, "Never mind.", previous=revised, mode="plan")
    assert any(e.get("outcome") == "declined" for e in log[-1][0]["history"])
    assert "proposed_plan" not in log[-1][0]
    assert stamp(desk) == before


def test_interactive_asks_before_a_draft_render(desk, model, render):
    queue, _ = model
    queue.append(GAIN)
    card = ask(desk, "Lower this clip by 3 dB.", mode="interactive")
    assert card["confirm"] == "Render preview" and card["token"] and render == dict(render=0, apply=0)


def test_autonomous_runs_a_draft_without_a_click_but_applying_still_asks(desk, model, render):
    queue, log = model
    before = stamp(desk)
    queue.append(GAIN)
    reply = wait(desk, ask(desk, "Lower this clip by 3 dB.", mode="autonomous", session="new"))
    # The draft rendered without a click; no host-run review pass asks the model again in the same turn.
    assert render == dict(render=1, apply=0) and len(log) == 1 and not queue
    assert reply["confirm"] == "Apply to timeline" and reply["token"] and stamp(desk) == before
    events = [e["event"] for e in desk.service.sessions.events(reply["session"])]
    assert "mode/draft_without_click" in events and "action/started" in events
    act(desk, reply)
    assert render["apply"] == 1 and stamp(desk) != before


@pytest.mark.parametrize("mode", modes.MODES)
def test_a_commit_never_runs_without_a_click(desk, model, mode):
    queue, _ = model
    before = stamp(desk)
    queue.extend([GAIN, PLAN] if mode == "plan" else [GAIN])
    card = ask(desk, "Lower this clip by 3 dB.", mode=mode)
    time.sleep(.2)
    assert stamp(desk) == before and not card.get("job")
    if mode != "plan":
        assert card["confirm"] == "Apply to timeline" and card["token"]


def test_hooks_still_block_an_autonomous_draft(desk, model, render):
    queue, _ = model
    seen = []

    def block(point, event, **private):
        seen.append(event["tool_name"])
        return Verdict(block="Rendering is paused by your hook.")

    remove = guards.register("before_action", block)
    try:
        queue.append(GAIN)
        r = desk.client.post("/api/assistant", json=dict(context=context(desk), message="Lower it.", mode="autonomous"))
        start = time.monotonic()
        while r.is_success and r.json().get("job") and time.monotonic() - start < 20:
            time.sleep(.02)
            r = desk.client.get("/api/assistant/jobs/" + r.json()["job"])
        assert r.status_code == 409 and "paused by your hook" in r.text
        assert seen == ["studio_render"] and render["render"] == 0
    finally:
        remove()


def test_the_autonomous_cap_is_per_message(desk, model, render, monkeypatch):
    monkeypatch.setattr(modes, "AUTONOMOUS_RENDERS_PER_TURN", 0)
    queue, _ = model
    queue.append(GAIN)
    card = ask(desk, "Lower this clip by 3 dB.", mode="autonomous")
    assert card["confirm"] == "Render preview" and render["render"] == 0


def test_an_autonomous_render_needs_render_budget_left(desk, model, render, monkeypatch):
    from kakapo import budgets

    # Every conversation's render time is used up: the preview waits for a click instead.
    monkeypatch.setattr(budgets.Ledger, "left", lambda self, kind: 0.0 if kind == "render_s" else 1e9)
    queue, _ = model
    queue.append(GAIN)
    card = ask(desk, "Lower this clip by 3 dB.", mode="autonomous")
    assert card["confirm"] == "Render preview" and card["token"] and render["render"] == 0


def test_an_autonomous_render_that_loses_the_race_waits_for_a_click(desk, model, render, monkeypatch):
    # Another action starts between the check and the render (here: an audition is loading).
    turns = desk.service.turns
    monkeypatch.setattr(type(turns), "running", lambda self: set())
    monkeypatch.setattr(turns, "_listening", True)
    queue, _ = model
    queue.append(GAIN)
    card = ask(desk, "Lower this clip by 3 dB.", mode="autonomous")
    assert card["confirm"] == "Render preview" and card["token"] in turns._entries and render["render"] == 0


def test_a_mode_change_is_logged_and_carried(desk, model):
    queue, log = model
    queue.append(KEEP)
    first = ask(desk, "Hello.", mode="autonomous", session="new")
    queue.append(KEEP)
    second = ask(desk, "And now?", previous=first, session=first["session"])
    assert log[-1][0]["mode"]["name"] == "autonomous" and second["mode"] == "autonomous"
    queue.append(KEEP)
    ask(desk, "Slower please.", previous=second, mode="interactive", session=first["session"])
    changes = [e for e in desk.service.sessions.events(first["session"]) if e["event"] == "mode/change"]
    assert [(c["mode"], c["previous"]) for c in changes] == [("autonomous", None), ("interactive", "autonomous")]


def test_native_propose_plan_and_plan_mode_refusal(desk, provider):
    queue, sent = provider
    args = json.dumps(PLAN["arguments"])
    queue.extend([response(call("studio_timeline_clip", {"gain_change_db": -3})), response(call("assistant_propose_plan", args))])
    card = desk.client.post("/api/assistant", json=dict(context=context(desk), message="Plan it.", mode="plan")).json()
    assert card["action"] == "plan"
    names = [t["function"]["name"] for t in sent[0]["tools"]]
    assert names == [t["function"]["name"] for t in sent[-1]["tools"]] and "assistant_propose_plan" in names
    result = json.loads([m for m in sent[-1]["messages"] if m["role"] == "tool"][0]["content"])
    assert result["code"] == "unavailable_here" and result["mode"] == "plan"


def test_an_unknown_mode_is_refused(desk):
    r = desk.client.post("/api/assistant", json=dict(context=context(desk), message="x", mode="reckless"))
    assert r.status_code == 422
