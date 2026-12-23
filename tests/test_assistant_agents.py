"""Subagents (delegate) and goals (set_goal), with a scripted model. Workers, approvals and the event log are real."""
import json
import threading
import time
from dataclasses import replace

import pytest

from kakapo import budgets
from kakapo.studio.conversation import agent, goals, records, subagents
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_modes import GAIN, ask, helper, wait
from tests.test_assistant_modes import render as render
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk

SURF = plan(dict(op="sfx/1", role="ambience", description="Distant surf over a pebble beach"))


def book(desk, studio, message, *, mode=None, status=200):
    body = dict(message=message, context=dict(studio.context, enhance="auto", playheadLine=1))
    if mode:
        body["mode"] = mode
    response = desk.client.post("/api/assistant", json=body)
    assert response.status_code == status, response.text
    return response.json()


def finish(summary, **extra):
    return helper("finish", summary=summary, **extra)


def frames(log, *, sub=None):
    """The frames the model saw: the parent's (sub=None) or one subagent's."""
    return [frame for frame, _ in log if (frame.get("subagent") or {}).get("id") == sub]


def delegated(frame):
    return next(item for item in reversed(frame["observations"]) if item.get("helper") == "delegate")


def events(desk, session):
    return desk.service.sessions.events(session)


def goal_round(desk, reply, *, mode="autonomous", status=200):
    return ask(desk, "Continue toward the goal.", previous=reply, mode=mode, session=reply.get("session"),
               status=status, goalRound=True)


def control(desk, reply, command, status=200):
    context = dict(workspace="timeline", project=desk.p.id, clip="c1")
    response = desk.client.post("/api/assistant/goal", json=dict(turn=reply["turn"], context=context, command=command))
    assert response.status_code == status, response.text
    return response.json()


# ---------------------------------------------------------------- delegate


def test_delegate_returns_one_result_with_facts_and_its_own_frame(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([helper("delegate", kind="reviewer", task="Check the interview's level and timing."),
                  plan(dict(op="list")),
                  finish("The interview is level with the theme.",
                         findings=[dict(title="Peak is safe", detail="Read from the clip list.", severity="info")],
                         handles=["track:t1", "clip:c99"]),
                  KEEP])
    reply = ask(desk, "Have a reviewer check the interview.", session="new")
    parent = frames(log)
    child = frames(log, sub="sub1")
    assert len(child) == 2 and len(parent) == 2
    # Its own small frame: the task, its selection, no conversation history, and a restricted tool list.
    assert child[0]["user"] == "Check the interview's level and timing." and not child[0]["history"]
    assert child[0]["subagent"]["kind"] == "reviewer" and "mode" not in child[0]
    # Reads only (derived from each tool's declared effect), including review of the current view, plus finish.
    assert set(child[0]["tools"]) <= {"plan", "inspect", "lookup", "find", "excerpt", "review", "skill", "finish"}
    assert "review" in child[0]["tools"]
    assert "finish" in child[0]["tools"]
    result = delegated(parent[-1])
    assert result["status"] == "ok" and result["code"] == "delegated" and result["subagent"] == "sub1"
    assert result["summary"] == "The interview is level with the theme."
    assert result["findings"] == [dict(title="Peak is safe", detail="Read from the clip list.", severity="info")]
    # Only handles the subagent actually read come back as facts.
    assert result["handles"] == ["track:t1"] and result["reads"] == 1
    assert reply["checked"][-1].startswith("Reviewer subagent") and stamp(desk) == before
    logged = events(desk, reply["session"])
    mine = [e for e in logged if e.get("subagent") == "sub1"]
    assert [e["event"] for e in mine][0] == "subagent/started" and mine[-1]["event"] == "subagent/finished"
    assert any(e["event"] == "tool/result" for e in mine)
    assert not any(e["event"] == "turn/history" for e in mine)


def test_the_subagent_budget_is_carved_from_the_parent_and_rolls_up(desk, model):
    queue, log = model
    queue.extend([helper("delegate", kind="reviewer", task="Check the levels."), plan(dict(op="list")),
                  finish("Fine."), KEEP])
    reply = ask(desk, "Review it.")
    parent, child = frames(log)[0], frames(log, sub="sub1")[0]
    used, limit = parent["budget"]["decisions"]
    # A quarter of what the parent had left when it delegated (its first decision is already charged).
    assert child["budget"]["decisions"] == [0.0, pytest.approx((limit - used - 1) * subagents.SHARE["reviewer"])]
    # Two parent decisions and two subagent decisions, all on the conversation's ledger.
    assert {u["budget"]: u["used"] for u in reply["usage"]}["decisions"] == 4


def test_a_subagent_cannot_delegate_and_the_depth_limit_holds(desk, model):
    queue, log = model
    queue.extend([helper("delegate", kind="reviewer", task="Check it."),
                  helper("delegate", kind="reviewer", task="Delegate again."),
                  finish("Checked without help."), KEEP])
    ask(desk, "Review it.")
    child = frames(log, sub="sub1")
    assert "delegate" not in child[0]["tools"] and "set_goal" not in child[0]["tools"]
    assert child[-1]["rejected"][0]["code"] == "unavailable_tool"
    assert delegated(frames(log)[-1])["summary"] == "Checked without help."
    assert not frames(log, sub="sub2")
    # And the tool's own check, for a Dialogue marked as a subagent.
    refusal = subagents.run(type("Sub", (), dict(subagent="sub1"))(), agent.Delegate(kind="reviewer", task="x"))
    assert refusal["code"] == "no_nested_delegation" and refusal["nothing_ran"]


def test_the_concurrency_limit_refuses_a_subagent_when_slots_are_taken(desk, model, monkeypatch):
    queue, log = model
    monkeypatch.setattr(subagents, "_live", subagents.MAX_CONCURRENT)
    queue.extend([helper("delegate", kind="reviewer", task="Check it."), KEEP])
    ask(desk, "Review it.")
    result = delegated(frames(log)[-1])
    assert result["status"] == "refused" and result["code"] == "subagent_busy" and result["nothing_ran"]
    assert not frames(log, sub="sub1")


def test_the_reviewer_is_read_only(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([helper("delegate", kind="reviewer", task="Lower the interview if it is loud."),
                  GAIN, finish("It would need -3 dB; I cannot change it."), KEEP])
    reply = ask(desk, "Review and fix it.")
    child = frames(log, sub="sub1")
    offered = child[0]["tools"]["plan"]["operations"]
    assert "timeline_clip" not in offered and offered
    assert child[-1]["rejected"][0]["code"] == "unavailable_tool"
    assert delegated(frames(log)[-1])["status"] == "ok"
    assert not reply.get("token") and not reply.get("chapterDrafts") and stamp(desk) == before


def test_plan_mode_runs_a_reviewer_and_refuses_chapter_subagents(desk, studio, model):
    queue, log = model
    queue.extend([helper("delegate", kind="chapter", task="Add surf.", chapters=[1]),
                  helper("delegate", kind="reviewer", task="Check chapter 2.", chapters=[2]),
                  finish("Chapter 2 reads cleanly."), KEEP])
    book(desk, studio, "Plan the surf.", mode="plan")
    parent = frames(log)
    assert parent[1]["rejected"][0]["code"] == "unavailable_here" and "Plan mode" in parent[1]["rejected"][0]["reason"]
    assert frames(log, sub="sub1")[0]["subagent"]["kind"] == "reviewer"
    assert frames(log, sub="sub1")[0]["reference"]["chapter_number"] == 2


# ---------------------------------------------------------------- chapter fan-out


def test_chapter_fan_out_returns_per_chapter_drafts_that_the_user_approves_one_by_one(desk, studio, model):
    queue, log = model
    first, second = rows(studio, 1), rows(studio, 2)
    queue.extend([helper("delegate", kind="chapter", task="Add distant surf under each chapter."),
                  SURF, SURF, KEEP])
    reply = book(desk, studio, "Add surf to the whole book.")
    result = delegated(frames(log)[-1])
    assert [c["chapter"] for c in result["chapters"]] == [1, 2] and result["drafts"] == 2
    assert all(c["status"] == "draft" and c["awaiting"] for c in result["chapters"])
    assert [frames(log, sub=s)[0]["subagent"]["chapter"] for s in ("sub1", "sub2")] == [1, 2]
    # A subagent cannot approve: the model never receives an approval, and nothing changed.
    drafts = reply["chapterDrafts"]
    assert [d["chapters"] for d in drafts] == [[1], [2]] and all(d["token"] and d["confirm"] for d in drafts)
    # Each card is labelled from the subjects Studio computed for it.
    assert [d["scope"] for d in drafts] == ["Chapter 1", "Chapter 2"]
    assert not reply.get("token") and rows(studio, 1) == first and rows(studio, 2) == second
    seen = json.dumps([frame for frame, _ in log])
    assert all(d["token"] not in seen and d["turn"] not in seen for d in drafts)
    # The user approves chapter 1 only, through the normal cards: render, then apply.
    queue.append(KEEP)
    preview = act(desk, drafts[0])
    assert preview["audio"] and preview["token"]
    applied = act(desk, preview)
    assert applied.get("undo") and rows(studio, 2) == second
    # Chapter 2's draft is still waiting for its own approval.
    assert drafts[1]["token"] in desk.service.turns._entries
    # The approved chapter work was charged to this conversation's budgets, not a subagent's own ledger.
    chain = desk.service.turns._entries[reply["turn"]][2].state["_chain"]
    assert preview["usage"] and budgets.ledger(chain, desk.service.turns.workspace or ".").used.get("audio_s", 0) > 0


def test_chapter_subagents_run_in_parallel_only_when_the_runtime_allows(desk, studio, model, monkeypatch):
    queue, log = model
    state = dict(now=0, most=0)
    lock = threading.Lock()

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        log.append((frame, schema))
        if not frame.get("subagent"):
            return queue.popleft()
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(.2)
        with lock:
            state["now"] -= 1
        return finish(f"Chapter {frame['subagent']['chapter']} needs nothing.")

    monkeypatch.setattr(Director, "assistant_turn", turn)
    queue.extend([helper("delegate", kind="chapter", task="Check each chapter.", parallel=True), KEEP])
    book(desk, studio, "Look at every chapter.")
    assert state["most"] == 1, "one model at a time unless the runtime declares more"
    assert delegated(frames(log)[-1])["parallel"] is False
    monkeypatch.setattr(Director, "parallel_calls", property(lambda self: 4))
    queue.extend([helper("delegate", kind="chapter", task="Check each chapter.", parallel=True), KEEP])
    book(desk, studio, "Look at every chapter again.")
    result = delegated(frames(log)[-1])
    assert result["parallel"] is True and state["most"] == subagents.MAX_CONCURRENT
    assert [c["summary"] for c in result["chapters"]] == ["Chapter 1 needs nothing.", "Chapter 2 needs nothing."]
    assert subagents.running() == 0


def test_unknown_or_too_many_chapters_are_refused(desk, studio, model):
    queue, log = model
    queue.extend([helper("delegate", kind="chapter", task="Add surf.", chapters=[1, 9]), KEEP])
    book(desk, studio, "Add surf.")
    result = delegated(frames(log)[-1])
    assert result["code"] == "unknown_chapter" and result["unknown"] == [9] and result["nothing_ran"]


# ---------------------------------------------------------------- goals


def test_an_autonomous_goal_continues_round_after_round_until_the_model_marks_it_done(desk, model):
    queue, log = model
    stages = [dict(title="Check levels", status="in_progress"), dict(title="Report", status="pending")]
    queue.extend([helper("set_goal", objective="Tidy the interview's levels."), helper("todo", items=stages), KEEP])
    reply = ask(desk, "Keep working until the interview is tidy.", mode="autonomous", session="new")
    assert reply["goal"] == dict(objective="Tidy the interview's levels.", status="active", rounds=1, **{"continue": True})
    done = [dict(stages[0], status="done"), dict(stages[1], status="in_progress")]
    queue.extend([helper("todo", items=done), KEEP])
    second = goal_round(desk, reply)
    frame = frames(log)[-1]
    assert frame["user"] == "Continue toward the goal." and frame["goal"]["status"] == "active"
    assert "round after round" in frame["goal"]["rules"]
    assert second["goal"]["rounds"] == 2 and second["goal"]["continue"]
    queue.extend([helper("set_goal", status="done", note="Levels checked and reported."), KEEP])
    third = goal_round(desk, second)
    assert third["goal"]["status"] == "done" and not third["goal"]["continue"]
    goal_round(desk, third, status=409)
    kinds = [e["event"] for e in events(desk, reply["session"]) if e["event"].startswith("goal/")]
    assert kinds == ["goal/set", "goal/progress", "goal/progress", "goal/done"]


def test_a_goal_pauses_on_a_commit_until_the_user_answers(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([helper("set_goal", objective="Make the interview quieter."), GAIN])
    card = ask(desk, "Keep going until it is quieter.", mode="autonomous", session="new")
    # Applying always asks; the goal waits for the answer and does not continue by itself.
    assert card["token"] and card["goal"]["status"] == "paused" and not card["goal"]["continue"]
    assert card["goal"]["reason"] == goals.AWAITING_APPROVAL and stamp(desk) == before
    goal_round(desk, card, status=409)
    control(desk, card, "resume", status=409)
    applied = act(desk, card)
    assert stamp(desk) != before
    assert applied["goal"]["status"] == "active" and applied["goal"]["continue"]
    queue.extend([helper("set_goal", status="done"), KEEP])
    assert goal_round(desk, applied)["goal"]["status"] == "done"
    # Dismissing also answers it.
    queue.extend([helper("set_goal", objective="Make it quieter again."), GAIN])
    again = ask(desk, "Again.", mode="autonomous")
    response = desk.client.post("/api/assistant/dismiss", json=dict(
        turn=again["turn"], context=dict(workspace="timeline", project=desk.p.id, clip="c1"))).json()
    assert response["dismissed"] and response["goal"]["status"] == "active" and response["goal"]["continue"]


def test_a_goal_stops_when_a_budget_runs_out(desk, model, monkeypatch):
    queue, log = model
    queue.extend([helper("set_goal", objective="Render every variant."), KEEP])
    original = budgets.Ledger.left
    monkeypatch.setattr(budgets.Ledger, "left", lambda self, kind: 0.0 if kind == "render_s" else original(self, kind))
    reply = ask(desk, "Keep rendering variants.", mode="autonomous")
    assert reply["goal"]["status"] == "stopped" and reply["goal"]["reason"] == goals.OUT_OF_BUDGET
    assert not reply["goal"]["continue"]


def test_a_goal_stops_without_progress(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Find a better take."), KEEP])
    reply = ask(desk, "Keep looking for a better take.", mode="autonomous")
    for _ in range(goals.IDLE_ROUNDS - 1):
        assert reply["goal"]["continue"]
        queue.append(KEEP)
        reply = goal_round(desk, reply)
    assert reply["goal"]["status"] == "stopped" and reply["goal"]["reason"] == goals.NO_PROGRESS
    assert reply["goal"]["rounds"] == goals.IDLE_ROUNDS and not reply["goal"]["continue"]


def test_offering_the_same_draft_every_round_is_no_progress(desk, model):
    queue, log = model
    context = dict(workspace="timeline", project=desk.p.id, clip="c1")
    queue.extend([helper("set_goal", objective="Make it quieter."), GAIN])
    card = ask(desk, "Keep going until it is quieter.", mode="autonomous", session="new")
    assert card["goal"]["reason"] == goals.AWAITING_APPROVAL  # a new draft: progress
    for round_ in range(goals.IDLE_ROUNDS):
        # The user declines; the goal continues and the model offers the very same draft again.
        declined = desk.client.post("/api/assistant/dismiss", json=dict(turn=card["turn"], context=context)).json()
        assert declined["goal"]["continue"]
        queue.append(GAIN)
        card = goal_round(desk, card)
    assert card["goal"]["status"] == "stopped" and card["goal"]["reason"] == goals.NO_PROGRESS


def test_the_user_pauses_resumes_and_stops_a_goal(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Tidy it."), helper("todo", items=[dict(title="A", status="done")]),
                  KEEP])
    reply = ask(desk, "Keep tidying.", mode="autonomous", session="new")
    assert control(desk, reply, "pause")["goal"] == dict(objective="Tidy it.", status="paused", rounds=1,
                                                         reason=goals.PAUSED_BY_USER, **{"continue": False})
    goal_round(desk, reply, status=409)
    # The model cannot resume a goal the user paused.
    queue.extend([helper("set_goal", objective="Tidy it now."), KEEP])
    answer = ask(desk, "What is left?", previous=reply, mode="autonomous", session=reply["session"])
    assert frames(log)[-1]["observations"][-1]["code"] == "goal_paused"
    assert answer["goal"]["status"] == "paused"
    assert control(desk, answer, "resume")["goal"]["continue"]
    stopped = control(desk, answer, "stop")["goal"]
    assert stopped["status"] == "stopped" and stopped["reason"] == goals.STOPPED_BY_USER
    control(desk, answer, "resume", status=409)
    queue.append(KEEP)
    ask(desk, "Thanks.", previous=answer, mode="autonomous", session=answer["session"])
    assert "goal" not in frames(log)[-1]


@pytest.mark.parametrize("command", ["pause", "stop"])
def test_a_pause_or_stop_while_a_round_runs_holds_after_the_round(desk, model, monkeypatch, command):
    queue, log = model
    queue.extend([helper("set_goal", objective="Tidy it."), KEEP])
    reply = ask(desk, "Keep tidying.", mode="autonomous", session="new")
    assert reply["goal"]["continue"]
    original = type(desk.service)._respond

    def respond(self, *args):
        # The user's click lands on the turn the round started from, while the model is still working.
        self.turns.goal_control(dict(workspace="timeline", project=desk.p.id, clip="c1"), reply["turn"], command)
        return original(self, *args)

    monkeypatch.setattr(type(desk.service), "_respond", respond)
    queue.append(helper("todo", items=[dict(title="A", status="done")]))
    queue.append(KEEP)
    after = goal_round(desk, reply)
    monkeypatch.undo()
    assert after["goal"]["status"] == ("paused" if command == "pause" else "stopped") and not after["goal"]["continue"]
    goal_round(desk, after, status=409)


def test_only_the_user_starts_a_goal_after_any_pause_or_their_stop(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Tidy it."), helper("ask_user", question="Which part?",
                                                                    options=["Start", "End"])])
    reply = ask(desk, "Keep tidying.", mode="autonomous", session="new")
    assert reply["goal"]["reason"] == goals.AWAITING_ANSWER
    # Stop it; the model's next goal waits for the user to start it. A paused goal, whatever paused it (the user,
    # a restart, or this wait), cannot be replaced by the model.
    stopped = control(desk, reply, "stop")["goal"]
    assert stopped["reason"] == goals.STOPPED_BY_USER
    queue.extend([helper("set_goal", objective="Start over."), KEEP])
    answer = ask(desk, "Thanks.", previous=reply, mode="autonomous", session=reply["session"])
    assert frames(log)[-1]["observations"][-1]["code"] == "user_starts_goals"
    assert answer["goal"] == dict(objective="Start over.", status="paused", rounds=0, reason=goals.STARTS_BY_USER,
                                  **{"continue": False})
    goal_round(desk, answer, status=409)
    queue.extend([helper("set_goal", objective="Replace it."), KEEP])
    again = ask(desk, "Hm.", previous=answer, mode="autonomous", session=answer["session"])
    assert frames(log)[-1]["observations"][-1]["code"] == "goal_paused" and again["goal"]["objective"] == "Start over."
    desk.service.turns._entries.clear()  # Studio restarted.
    queue.extend([helper("set_goal", objective="After restart."), KEEP])
    back = ask(desk, "Where were we?", mode="autonomous", session=reply["session"])
    assert frames(log)[-1]["observations"][-1]["code"] == "goal_paused"
    # The user starts it; from then on the model sets goals again.
    assert control(desk, back, "resume")["goal"]["continue"]
    queue.extend([helper("set_goal", objective="A new one."), KEEP])
    fresh = goal_round(desk, back)
    assert fresh["goal"]["objective"] == "A new one." and fresh["goal"]["status"] == "active"


def test_a_users_stop_survives_a_restart(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Tidy it."), KEEP])
    reply = ask(desk, "Keep tidying.", mode="autonomous", session="new")
    control(desk, reply, "stop")
    desk.service.turns._entries.clear()  # Studio restarted.
    queue.extend([helper("set_goal", objective="Tidy it again."), KEEP])
    back = ask(desk, "Where were we?", mode="autonomous", session=reply["session"])
    assert frames(log)[-1]["observations"][-1]["code"] == "user_starts_goals"
    assert back["goal"]["status"] == "paused" and not back["goal"]["continue"]


def test_an_interactive_goal_persists_but_does_not_continue_by_itself(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Prepare the episode."), KEEP])
    reply = ask(desk, "Work toward preparing the episode.", mode="interactive", session="new")
    assert reply["goal"]["status"] == "active" and not reply["goal"]["continue"]
    goal_round(desk, reply, mode="interactive", status=409)
    queue.append(KEEP)
    ask(desk, "What next?", previous=reply, mode="interactive", session=reply["session"])
    frame = frames(log)[-1]
    assert frame["goal"]["objective"] == "Prepare the episode." and "nothing continues on its own" in frame["goal"]["rules"]


def test_a_goal_persists_and_resumes_paused_after_a_restart(desk, model):
    queue, log = model
    stages = [dict(title="Check", status="done"), dict(title="Fix", status="in_progress")]
    queue.extend([helper("set_goal", objective="Tidy the interview."), helper("todo", items=stages), KEEP])
    reply = ask(desk, "Keep tidying the interview.", mode="autonomous", session="new")
    assert reply["goal"]["continue"]
    # Studio restarted: live turns and their approvals are gone, the log is not.
    desk.service.turns._entries.clear()
    queue.append(KEEP)
    back = ask(desk, "Where were we?", mode="autonomous", session=reply["session"])
    frame = frames(log)[-1]
    assert frame["goal"]["status"] == "paused" and frame["goal"]["reason"] == goals.RESTARTED
    assert frame["stages"] == stages
    assert back["goal"]["status"] == "paused" and not back["goal"]["continue"]
    goal_round(desk, back, status=409)
    assert control(desk, back, "resume")["goal"]["continue"]
    queue.extend([helper("set_goal", status="done"), KEEP])
    assert goal_round(desk, back)["goal"]["status"] == "done"
    assert "goal/resumed" in [e["event"] for e in events(desk, reply["session"])]


def test_a_render_in_autonomous_mode_keeps_the_goal_paused_until_apply(desk, model, render):
    queue, log = model
    queue.extend([helper("set_goal", objective="Lower the interview."), GAIN, KEEP])
    reply = wait(desk, ask(desk, "Keep going until it is lower.", mode="autonomous", session="new"))
    # The draft rendered without a click; its Apply still asks, so the goal stays paused.
    assert render == dict(render=1, apply=0)
    assert reply["token"] and reply["goal"]["status"] == "paused" and not reply["goal"]["continue"]
    applied = act(desk, reply)
    assert render["apply"] == 1 and applied["goal"]["status"] == "active" and applied["goal"]["continue"]


def test_goal_events_are_logged_and_a_question_pauses_the_goal(desk, model):
    queue, log = model
    queue.extend([helper("set_goal", objective="Choose a theme."), helper("ask_user", question="Which mood?",
                                                                          options=["Calm", "Tense"])])
    reply = ask(desk, "Keep going until we have a theme.", mode="autonomous", session="new")
    assert reply["goal"]["status"] == "paused" and reply["goal"]["reason"] == goals.AWAITING_ANSWER
    queue.append(KEEP)
    answer = ask(desk, "Calm", previous=reply, mode="autonomous", session=reply["session"])
    # The user's answer resumes it and the round counts.
    assert answer["goal"]["status"] == "active" and answer["goal"]["continue"]
    kinds = [e["event"] for e in events(desk, reply["session"]) if e["event"].startswith("goal/")]
    assert kinds == ["goal/set", "goal/paused", "goal/resumed", "goal/progress"]
    assert all("objective" in e["goal"] for e in events(desk, reply["session"]) if e["event"].startswith("goal/"))


def test_undoing_one_approved_chapter_draft_restores_only_that_chapters_records(desk, studio, model):
    """Approve all is a sequence of single approvals: each row keeps its own receipt and its own Undo."""
    queue, log = model

    def saved(n):
        """Every saved record of chapter n (its lines, and its backing tracks and clips), as Studio fingerprints them."""
        snap = records.snapshot(desk.service.turns.workspace)
        return snap.units(("book", studio.context["book"], "chapter", str(n)))

    first, second = saved(1), saved(2)
    queue.extend([helper("delegate", kind="chapter", task="Add distant surf under each chapter."), SURF, SURF, KEEP])
    drafts = book(desk, studio, "Add surf to the whole book.")["chapterDrafts"]
    applied = []
    for draft in drafts:
        queue.append(KEEP)
        preview = act(desk, draft)
        assert preview["token"] and preview["outcome"] == "rendered"  # a render: its own Apply stays pending
        done = act(desk, preview)
        assert done["outcome"] == "applied" and done["undo"]
        assert {s["chapter"] for s in done["changed"]} == {draft["chapters"][0]}
        applied.append(done)
    two = saved(2)
    assert saved(1) != first and two != second
    undone = act(desk, applied[0], undo=True)
    assert undone["outcome"] == "applied" and {s["chapter"] for s in undone["changed"]} == {1}
    assert saved(1) == first and saved(2) == two


def test_a_failed_row_reports_its_own_outcome_and_the_next_row_still_runs(desk, studio, model):
    queue, log = model
    queue.extend([helper("delegate", kind="chapter", task="Add distant surf under each chapter."), SURF, SURF, KEEP])
    drafts = book(desk, studio, "Add surf to the whole book.")["chapterDrafts"]
    turns = desk.service.turns
    created, kind, action = turns._entries[drafts[0]["token"]]

    def broken(*args):
        raise RuntimeError("worker stopped")

    turns._entries[drafts[0]["token"]] = (created, kind, replace(action, call=broken))
    response = desk.client.post("/api/assistant/confirm", json=dict(token=drafts[0]["token"]))
    while response.is_success and response.json().get("job"):
        response = desk.client.get("/api/assistant/jobs/" + response.json()["job"])
    # The row's own receipt: nothing changed, so failed, with no changed records.
    assert response.status_code == 500 and response.json()["outcome"] == "failed" and response.json()["changed"] == []
    queue.append(KEEP)
    # The next row still runs: its preview renders privately, and its own Apply is offered.
    assert act(desk, drafts[1])["outcome"] == "rendered"
