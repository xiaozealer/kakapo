"""Autonomy modes: a preset over which tier of tool asks the user. Never a loop or prompt branch.

Every tool declares an effect. Reads always run. Commits (apply, export, delete) always ask.
A mode only decides what happens to drafts, the private previews in between:

- plan: drafts and commits are refused with a reason; the model reads and presents a plan for review.
- interactive: each draft asks before it renders (the default).
- autonomous: a draft that changes nothing saved renders without a click, within the per-turn cap.

The mode belongs to one conversation. The panel sends it with every message; the default comes
from Settings. Actions forms, MCP and the editor's own shortcuts never pass through a mode.
"""
from __future__ import annotations

from typing import Literal

PLAN, INTERACTIVE, AUTONOMOUS = "plan", "interactive", "autonomous"
MODES = (PLAN, INTERACTIVE, AUTONOMOUS)
DEFAULT = INTERACTIVE
Mode = Literal["plan", "interactive", "autonomous"]

# How many private renders one message may start without a click in autonomous mode. Each also needs
# render time and audio left in the conversation's budget (budgets.allow), and stops when render time runs out.
AUTONOMOUS_RENDERS_PER_TURN = 1

# What the model is told about the current mode, in the frame. Short and fixed.
_FRAME = {
    PLAN: ("Plan mode. Read what you need, then present the work with propose_plan. Tools that draft or change "
           "the project are refused in this mode; the user approves the plan first."),
    INTERACTIVE: "Interactive mode. Each preview asks the user before it renders; applying always asks.",
    AUTONOMOUS: ("Autonomous mode. A private preview that changes nothing saved renders without a click and its "
                 "result returns to you; applying, exporting and deleting still ask the user."),
}


def resolve(requested, previous):
    """The conversation's mode for this message: the panel's choice, else the conversation's, else the default."""
    if requested in MODES:
        return requested
    carried = (previous or {}).get("mode")
    return carried if carried in MODES else DEFAULT


def frame(mode):
    return dict(name=mode, rules=_FRAME[mode])
