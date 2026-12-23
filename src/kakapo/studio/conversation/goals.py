"""Goals: an objective that continues across rounds (docs/ASSISTANT_MODELS.md, Goals).

The goal belongs to one conversation and travels in its state, beside the stage list (todo), which
is its plan. A round is one assistant turn. What a goal does depends on the conversation's mode:

- autonomous: after a round that leaves nothing for the user to answer, the reply says `continue`
  and the panel sends the next round at once. Work stays on drafts: any card that asks the user
  (a preview to render, an apply, a question) pauses the goal until it is answered.
- interactive and plan: the goal only persists. The model proposes the next step each turn.

A goal stops when the model marks it done (set_goal), the user stops it, a budget runs out, or no
round made progress (no new finished stage and no new draft) for IDLE_ROUNDS rounds. Every change
is logged as a goal/* event with the goal's public snapshot; after a restart the goal comes back
paused (sessions.py).
"""
from __future__ import annotations

import hashlib
import json

from kakapo import budgets

from . import modes

ACTIVE, PAUSED, DONE, STOPPED = "active", "paused", "done", "stopped"
# Rounds in a row without a new finished stage or a new draft before the goal stops.
IDLE_ROUNDS = 3
MAX_OBJECTIVE = 400

# Why a goal is paused or stopped. Host words; the model and the panel read the same.
AWAITING_APPROVAL = "awaiting approval"
AWAITING_ANSWER = "awaiting the user's answer"
PAUSED_BY_USER = "paused by the user"
# An approved action ran but what it saved could not be read: nothing builds on it until the user checks.
AWAITING_CHECK = "an approved action's result is unknown; waiting for the user to check the saved state"
STOPPED_BY_USER = "stopped by the user"
RESTARTED = "Studio restarted; the user resumes it"
# After the user stopped a goal, a goal the model sets waits for the user to start it (the panel's Resume).
STARTS_BY_USER = "waiting for the user to start it"
# Carried in the conversation's state once the user stops a goal, until the user starts one again.
USER_STOPPED = "goal_user_stopped"
OUT_OF_BUDGET = "a budget ran out"
NO_PROGRESS = f"no new finished stage or draft in {IDLE_ROUNDS} rounds"

_RULES = {
    modes.AUTONOMOUS: ("Autonomous mode: you keep working toward the goal round after round, on drafts only. Each "
                       "round, take the next step; the stage list is your plan. Any preview or apply asks the user "
                       "and pauses the goal until it is answered. Call set_goal with status done when the "
                       "objective is met."),
    modes.INTERACTIVE: ("Interactive mode: the goal persists but nothing continues on its own. Each turn, do or "
                        "propose the next step toward it. Call set_goal with status done when the objective is met."),
    modes.PLAN: ("Plan mode: the goal persists. Present the next steps toward it with propose_plan. Call set_goal "
                 "with status done when the objective is met."),
}


def new(objective):
    return dict(objective=objective.strip()[:MAX_OBJECTIVE], status=ACTIVE, rounds=0, idle=0, done_stages=0, reason="")


def load(state):
    """The goal carried by a turn's state, or None."""
    goal = (state or {}).get("goal")
    if not isinstance(goal, dict) or not goal.get("objective"):
        return None
    return dict(goal)


def snapshot(goal):
    """The public goal: what the panel shows, the log keeps and the model reads."""
    out = {k: goal[k] for k in ("objective", "status", "rounds") if k in goal}
    if goal.get("reason"):
        out["reason"] = goal["reason"]
    return out


def frame(goal, mode):
    out = snapshot(goal)
    if goal["status"] == ACTIVE:
        out["rules"] = _RULES[mode]
    elif goal["status"] == PAUSED:
        out["rules"] = "The goal is paused. Answer the user's message; it continues when the user resumes it."
    return out


def public(goal, *, cont=False):
    out = snapshot(goal)
    out["continue"] = bool(cont)
    return out


def log(event, kind, goal, **extra):
    """goal/<kind> with the goal's snapshot. `event` is the conversation's or recording's event method."""
    if event is not None:
        event("goal/" + kind, goal=snapshot(goal), **extra)


def asks_approval(result):
    """Whether a card offers the user an approval: a preview to render, an apply, or chapter drafts."""
    return bool(result.get("token") or result.get("chapterDrafts")
                or (result.get("confirm") and (callable(result.get("render")) or callable(result.get("execute")))))


def _waits(result):
    """Whether a card asks the user something: an approval, a question or a plan to review."""
    return bool(asks_approval(result) or result.get("planReview") or result.get("choices")
                or result.get("action") == "clarify")


def _draft_print(result):
    """What the user would approve: the card's words and subjects, and each chapter draft's. Never a token."""
    chapters = [(item.get("chapters"), item.get("title"), item.get("detail"), item.get("subjects"))
                for item in result.get("chapterDrafts") or () if isinstance(item, dict)]
    body = [result.get("action"), result.get("title"), result.get("detail"), result.get("subjects"), chapters]
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def after_round(goal, result, *, mode, stages, budget, observations, event):
    """Account one finished round of an active goal and decide whether the next round starts by itself.

    Returns (goal, continue). Progress is a new finished stage or a new draft for the user.
    """
    goal = dict(goal, rounds=goal.get("rounds", 0) + 1)
    done = sum(1 for stage in stages if stage.get("status") == "done")
    # A draft counts once: the same draft offered again round after round is no progress.
    draft = _draft_print(result) if asks_approval(result) else None
    progress = done > goal.get("done_stages", 0) or (draft is not None and draft != goal.get("draft"))
    if draft is not None:
        goal["draft"] = draft
    goal["done_stages"] = max(done, goal.get("done_stages", 0))
    goal["idle"] = 0 if progress else goal.get("idle", 0) + 1
    exhausted = any(budget.left(kind) <= 0 for kind in budgets.SOFT) or any(
        item.get("code") == "budget_exceeded" for item in observations if isinstance(item, dict))
    if exhausted:
        goal.update(status=STOPPED, reason=OUT_OF_BUDGET)
        log(event, "stopped", goal)
        return goal, False
    if goal["idle"] >= IDLE_ROUNDS:
        goal.update(status=STOPPED, reason=NO_PROGRESS)
        log(event, "stopped", goal)
        return goal, False
    if _waits(result):
        goal.update(status=PAUSED, reason=AWAITING_APPROVAL if asks_approval(result) else AWAITING_ANSWER)
        log(event, "paused", goal)
        return goal, False
    goal["reason"] = ""
    log(event, "progress", goal)
    return goal, mode == modes.AUTONOMOUS


def answered(goal, result, *, mode, event):
    """The user answered what paused the goal (approved a draft or apply, or dismissed it).

    `result` is the card that follows: when it asks again (a rendered preview's Apply) the goal stays paused.
    Returns (goal, continue).
    """
    if goal["status"] != PAUSED or goal.get("reason") not in (AWAITING_APPROVAL, AWAITING_ANSWER):
        return goal, False
    if result is not None and _waits(result):
        goal = dict(goal, reason=AWAITING_APPROVAL)
        return goal, False
    goal = dict(goal, status=ACTIVE, reason="")
    log(event, "resumed", goal)
    return goal, mode == modes.AUTONOMOUS


def unverified(goal, *, event):
    """An approved action of this goal ran, but its outcome is unknown: the goal pauses until the user resumes it."""
    if goal["status"] != ACTIVE:
        return goal
    goal = dict(goal, status=PAUSED, reason=AWAITING_CHECK)
    log(event, "paused", goal)
    return goal


def control(goal, command, *, mode, waiting, event):
    """The user's pause, resume or stop from the panel. Returns (goal, continue)."""
    if goal["status"] in (DONE, STOPPED):
        raise ValueError("This goal has ended.")
    if command == "stop":
        goal = dict(goal, status=STOPPED, reason=STOPPED_BY_USER)
        log(event, "stopped", goal)
        return goal, False
    if command == "pause":
        goal = dict(goal, status=PAUSED, reason=PAUSED_BY_USER)
        log(event, "paused", goal)
        return goal, False
    if waiting:
        # Resuming would retire the card's approval: the user answers it first.
        raise ValueError("Answer the pending approval first.")
    goal = dict(goal, status=ACTIVE, reason="", idle=0)
    log(event, "resumed", goal)
    return goal, mode == modes.AUTONOMOUS


def held_by_user(goal):
    """Whether the user paused or stopped this goal (not a pause for an approval or an answer)."""
    return bool(goal) and (goal.get("status"), goal.get("reason")) in ((PAUSED, PAUSED_BY_USER), (STOPPED, STOPPED_BY_USER))


def waiting_for_user(objective):
    """A goal the model set after the user stopped the last one: it runs once the user starts it."""
    goal = new(objective)
    goal.update(status=PAUSED, reason=STARTS_BY_USER)
    return goal


def restored(goal):
    """A goal from the log after a restart: an unfinished one comes back paused."""
    if not isinstance(goal, dict) or goal.get("status") not in (ACTIVE, PAUSED) or not goal.get("objective"):
        return None
    out = new(str(goal["objective"]))
    out.update(status=PAUSED, reason=RESTARTED, rounds=int(goal.get("rounds") or 0))
    return out
