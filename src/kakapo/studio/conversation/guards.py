"""Fixed points where checks can tighten a turn or an approved action.

A guard sees a copy of the event and returns a Verdict. It can refuse or add
context for the model. It can never approve, widen the scope or change the
arguments: nothing it returns is read as a decision to go ahead. Studio's own
checks stay inside the tools; this is the seam for added checks such as user
hooks.

Points:
    prompt           a user message, before the model sees it (can refuse)
    session_start    a new chat begins
    before_call      before a model's read or proposal is prepared (can refuse)
    after_call       after a read or proposal was prepared
    before_action    before an approved action runs (can refuse)
    after_action     after an approved action finished
    stop             the end of a turn
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass

POINTS = ("prompt", "session_start", "before_call", "after_call", "before_action", "after_action", "stop")
BLOCKING = {"prompt", "before_call", "before_action"}
MAX_CONTEXT = 4000


@dataclass(frozen=True)
class Verdict:
    block: str = ""  # A reason to refuse. Empty means no objection.
    context: tuple[str, ...] = ()  # Text for the model, never instructions to Studio.

    def __bool__(self):
        return bool(self.block or self.context)


_GUARDS: dict[str, list[Callable]] = {point: [] for point in POINTS}


def register(point, guard):
    """Add a guard at a point. Returns a function that removes it again."""
    if point not in _GUARDS:
        raise ValueError(f"Unknown guard point {point!r}")
    _GUARDS[point].append(guard)
    return lambda: _GUARDS[point].remove(guard) if guard in _GUARDS[point] else None


def run(point, event, **private):
    """Run every guard at a point and combine them: the first refusal wins, contexts accumulate.

    `event` is copied for each guard, so a guard cannot change the call it inspects.
    `private` carries host objects (the chat recording) that never reach a hook's stdin.
    A guard that raises refuses at a blocking point and is ignored elsewhere.
    """
    block, context = "", []
    for guard in list(_GUARDS[point]):
        try:
            verdict = guard(point, deepcopy(event), **private)
        except Exception:  # noqa: BLE001 - a broken guard must not become an approval.
            logging.getLogger(__name__).exception("Guard failed at %s", point)
            verdict = Verdict(block="A Studio check failed. Nothing ran.") if point in BLOCKING else None
        if not isinstance(verdict, Verdict):
            continue
        if verdict.block and point in BLOCKING and not block:
            block = verdict.block[:600]
        context.extend(text[:MAX_CONTEXT] for text in verdict.context if isinstance(text, str) and text.strip())
    return Verdict(block=block, context=tuple(context[:8]))


def _hooks():
    from . import hooks

    for point in POINTS:
        register(point, hooks.guard)


_hooks()
