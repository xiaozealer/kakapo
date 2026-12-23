"""The draft workspace: one protocol for a pending, private change before the user approves it.

A draft is a before/after pair bound to the saved revision it was made from. The timeline
draft (preview.Edit) and the chapter draft (score_edit.Draft) both provide:

- ``kind``: "timeline" or "chapter";
- ``subjects()``: what would change, as public approval subjects;
- ``compare()``: listening samples of the change;
- ``offer(...)``: the card with one approval bound to exact before/after fingerprints;
- ``revise(**change)``: a typed revision (a level change in dB) when ``can_revise``;
- ``summary()``: the public description the model sees;
- ``current(project)``: True while the saved state is still the one the draft was made from;
- ``view(project)``: the draft's after-state of that saved project, or None if it leaves it unchanged;
- ``revision()``: the after-state's content revision.

Reads resolve against one view (views.py): the after-state of a current pending draft, or the saved
state. Handles carry that view's revision, so a draft handle and a saved handle never pass for each other.

A pending draft travels in the turn's server-side state under ``draft``. The model only ever
receives ``public(state)``: no approval, callback, media URL or path.

A timeline draft made by timeline edits can be extended (``stackable``): the model's next
timeline edit on the same selection builds on its after-state, and one fresh approval covers
every change. A timeline draft from timeline edits also keeps a change log (draft_log.py), so it survives a restart.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from . import draft_log

MAX_SUBJECTS = 12
_PREVIEW = ("action", "title", "detail", "mix_check", "preview_items")


@runtime_checkable
class Draft(Protocol):
    kind: str
    can_revise: bool

    def subjects(self) -> list: ...

    def compare(self, *args, **kwargs) -> list: ...

    def offer(self, *args, **kwargs) -> dict: ...

    def revise(self, **change) -> dict: ...

    def summary(self) -> dict: ...

    def current(self, project) -> bool: ...

    def view(self, project): ...

    def revision(self) -> str: ...


def pending(state):
    """The pending draft carried by a turn's state, or None."""
    draft = (state or {}).get("draft")
    return draft if isinstance(draft, Draft) else None


def describe(kind, subjects, *, revisable=False, stackable=False):
    """The shared public summary. Both kinds read the same way to the model."""
    out = dict(kind=kind, changes=len(subjects), subjects=list(subjects[:MAX_SUBJECTS]))
    if len(subjects) > MAX_SUBJECTS:
        out["omitted_subjects"] = len(subjects) - MAX_SUBJECTS
    actions = ["apply", "dismiss"]
    if revisable:
        actions.append("level")
    if stackable:
        actions.append("add timeline edits")
    out["user_can"] = "Apply or dismiss it in the panel."
    out["model_can"] = [a for a in actions if a not in ("apply", "dismiss")]
    return out


def public(state):
    """What the model sees of the previous turn's pending draft: frame["draft"]."""
    state = state or {}
    draft = pending(state)
    preview = state.get("active_preview")
    restore = state.get("draft_restore")
    if draft is None and not preview:
        if restore and restore.get("status") == draft_log.OTHER_SELECTION:
            # A kept draft for another selection: nothing is pending here, and it stays kept for that selection.
            return dict(restored=restore, pending=False,
                        instruction="The draft kept in this chat was made for another selection (kept_for). Nothing "
                                    "from it is pending here. It continues when the chat is reopened on that "
                                    "selection.")
        if restore:
            # A kept draft from before a restart that no longer applies at all. Nothing is pending.
            return dict(restored=restore, pending=False,
                        instruction="The draft kept in this chat could not be rebuilt on the saved project. "
                                    "Nothing from it is pending. Make the edits again if they are still wanted.")
        return None
    out = dict(draft.summary()) if draft is not None else {}
    if preview:
        # A listening preview's own facts. The audition is heard in the panel, never sent here.
        out.update({k: preview[k] for k in _PREVIEW if k in preview})
        out["audition"] = True
    out["pending"] = True
    out["instruction"] = ("This change is not applied. Nothing in it is saved until the user approves it. "
                          + ("A timeline edit now adds to this same draft, with one new approval for all of it."
                             if "add timeline edits" in out.get("model_can", ()) else
                             "A new proposal replaces it."))
    if restore:
        # Rebuilt from the chat's change log: "as saved", "rebased" onto a changed project, or "stale"
        # with the edits that no longer apply. It has no approval until it is offered again.
        out["restored"] = restore
        if restore.get("needs_offer"):
            out["instruction"] += " It has no approval yet: offer it with draft_switch before the user can approve it."
    return out


def can_revise(state):
    """A typed level revision is available: on a pending draft, or on an applied audition that keeps one."""
    draft = pending(state)
    if draft is not None:
        return draft.can_revise
    return callable((state or {}).get("level"))


def revise(state, **change):
    draft = pending(state)
    if draft is not None and draft.can_revise:
        return draft.revise(**change)
    return state["level"](**change)


def current(state, project=None):
    """The pending draft, if it was made from the saved state that is current now; else None."""
    draft = pending(state)
    return draft if draft is not None and draft.current(project) else None


def stack_base(state, project):
    """The pending draft the next timeline edit may extend: stackable and current on this project.

    It is the same draft the reads show (views.timeline), so an edit builds on what the model read.
    Anything else starts a fresh draft from the saved project.
    """
    draft = current(state, project)
    if draft is None or not getattr(draft, "stackable", False) or draft.view(project) is None:
        return None
    return draft


# What makes a turn's state a pending draft: the draft, its listening preview and its revision hooks.
_PENDING = ("draft", "active_preview", "preview_items", "pending", "revise", "level", "check_scope", "draft_restore")


def retired(state):
    """The state without its draft: after approval, dismissal or failure nothing pending remains."""
    if not state or not any(key in state for key in _PENDING):
        return state
    return {k: v for k, v in state.items() if k not in _PENDING}
