"""One view for every read: the saved state, or the conversation's pending draft on top of it.

The model generates, evaluates and refines before the user approves. So the reads (``list``,
``read``, ``measure``, a run_code program's reads and audio, the timeline snapshot in the frame)
resolve against one view: the after-state of the conversation's pending draft when it is still
current, otherwise the saved state. Draft edits extend that same draft (drafts.stack_base), so an
edit builds on exactly what the model read. ``view: saved`` reads what is saved now, for comparison.
A view is rendered and measured privately; nothing here saves anything.

Handles carry the revision of the view they were read from. One rule decides what a handle may do:

- A read (``View.admit``) changes nothing, so it resolves the handle's object in the view it was asked
  for, whatever revision or view the handle came from, and returns that object's current record with
  fresh handles. When the handle came from another revision or view, the read's public ``view`` says so.
- An edit (``View.check``: set, place, split, remove, and anything else at draft or commit tier) needs a
  handle of exactly the view it changes. Any other handle is refused as stale, with a reason that says
  which view it came from, and the model reads again.

An object that no longer exists in the view is refused for both, with a public reason (``View.missing``).
The Reviewer reads a view too (``ViewStore``): a pending draft is rendered and checked privately.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore

from . import drafts, handles

DRAFT, SAVED = "draft", "saved"
NAMES = (DRAFT, SAVED)
DESCRIPTION = ("Which state to read when a draft is pending: draft (default) is the pending draft's after-state, "
               "saved is what is saved now, for comparison. Without a pending draft both are the saved state.")

_CROSSED = {
    DRAFT: "This handle was read from the saved state, but this call uses the pending draft. "
           "Read again to get draft handles.",
    SAVED: "This handle was read from the pending draft, but this call uses the saved state. "
           "Read the saved state again to get its handles.",
}
# What a read says when it resolved a handle from another view or revision. It never names the object.
_ADMITTED = {
    DRAFT: "A handle from the saved state was used. This read shows the same object in the pending draft. "
           "Use the handles returned here.",
    SAVED: "A handle from the pending draft was used. This read shows the same object in the saved state. "
           "Use the handles returned here.",
}
_EARLIER = ("A handle from an earlier revision was used. This read shows the same object as it is now. "
            "Use the handles returned here.")
_MISSING = {
    DRAFT: "Nothing with this handle exists in the pending draft. List again to get current handles.",
    SAVED: "Nothing with this handle exists in the saved state. List again to get current handles.",
}


@dataclass(frozen=True)
class View:
    name: str                     # DRAFT or SAVED
    revision: str | None = None   # a timeline view's handle revision; None for a book
    project: object = None        # the timeline as this view shows it
    draft: object = None          # the pending draft this view shows, or None
    tag: str | None = None        # the draft's revision, mixed into a book draft view's content revisions
    alternate: View | None = None  # the other view, while a current draft exists
    stale: bool = False           # a pending draft no longer matches the saved state
    notes: list = field(default_factory=list, compare=False)  # what admit told the reader, for public()

    def stamp(self, content=None):
        """The handle revision of this view: of the timeline, or of some content such as a chapter's lines."""
        if content is None:
            return self.revision
        return handles.content_revision(content if self.tag is None else [content, self.tag])

    def admit(self, handle, content=None):
        """A read's handle: any revision or view of the object is admitted; the read shows it in this view.

        Returns the public note when the handle came from elsewhere (also added to ``public()``), else None.
        The caller still resolves the object here and refuses with ``missing()`` when it is gone.
        """
        if handle.revision == self.stamp(content):
            return None
        crossed = self.alternate is not None and handle.revision == self.alternate.stamp(content)
        note = _ADMITTED[self.name] if crossed else _EARLIER
        if note not in self.notes:
            self.notes.append(note)
        return note

    def missing(self):
        """The refusal for a handle whose object does not exist in this view."""
        return ProjectError.refused(_MISSING[self.name], code="unknown_handle", view=self.name)

    def check(self, handle, content=None):
        """An edit's handle: refuse one read from another state. A handle from the other view says so."""
        if handle.revision == self.stamp(content):
            return
        if self.alternate is not None and handle.revision == self.alternate.stamp(content):
            raise ProjectError.refused(_CROSSED[self.name], code="stale_handle", view=self.name)
        handles.check(handle, self.stamp(content))

    def chapter(self, project):
        """A saved chapter project as this view shows it."""
        if self.draft is None or project is None:
            return project
        return self.draft.view(project) or project

    def public(self):
        """What a read tells the model about the state it shows."""
        out = dict(state=self.name)
        if self.name == DRAFT:
            out["note"] = "The pending draft's after-state. Nothing in it is saved. Read with view saved to compare."
        elif self.stale:
            out["note"] = ("The pending draft was made from an older saved state and can no longer be applied. "
                           "This is the saved state.")
        elif self.alternate is not None:
            out["note"] = "The saved state. A pending draft differs from it."
        if self.notes:
            out["handles"] = " ".join(self.notes)
        return out


class ViewStore(ProjectStore):
    """The project store as one view shows it, for readers such as the Reviewer. It never saves.

    ``load`` derives the view again on every call, so a reader that re-checks its snapshot at the end
    (review_media.Media.verify) sees a saved change or a revised draft as a changed revision.
    """

    def __init__(self, chat, name, store):
        super().__init__(store.workspace, store.artifacts)
        self.chat, self.name = chat, name

    def load(self, pid):
        view = timeline(self.chat, self.name)
        if view.project is None or view.project.id != pid:
            raise ProjectError.refused("The project changed.", code="stale_view")
        return deepcopy(view.project)

    def save(self, p):
        raise ProjectError.refused("Reads never save.", code="read_only")


def _pending(chat):
    return drafts.pending(getattr(chat, "previous", None))


def timeline(chat, name=DRAFT):
    """The open project as the reads see it: the pending draft's after-state, or saved with ``name="saved"``."""
    p = getattr(chat, "project", None)
    if p is None:
        raise ProjectError.refused("Open a project to use timeline handles.", code="no_timeline")
    saved = handles.project_revision(p)
    draft = _pending(chat)
    after = draft.view(p) if draft is not None else None
    if after is None or not draft.current(p):
        return View(SAVED, saved, p, stale=after is not None)
    shown = View(DRAFT, handles.project_revision(after), after, draft)
    plain = View(SAVED, saved, p, alternate=shown)
    if name == SAVED:
        return plain
    return View(DRAFT, shown.revision, after, draft, alternate=plain)


def book(chat, name=DRAFT):
    """The open book as the reads see it. A pending chapter draft changes its chapters' projects."""
    draft = _pending(chat)
    if draft is None or not draft.current(None):
        return View(SAVED, stale=draft is not None and draft.kind == "chapter")
    shown = View(DRAFT, draft=draft, tag=draft.revision()[:8])
    plain = View(SAVED, alternate=shown)
    if name == SAVED:
        return plain
    return View(DRAFT, draft=draft, tag=shown.tag, alternate=plain)


def describe(chat):
    """The frame's note on how reads see the pending draft, or None."""
    try:
        view = timeline(chat) if getattr(chat, "project", None) is not None else book(chat)
    except (ProjectError, ValueError, KeyError, OSError):
        return None
    if view.name == DRAFT:
        out = dict(reads="Reads (list, read, measure) show this draft's after-state and return draft handles. "
                         "Draft edits build on it. Read with view saved to see what is saved.")
        if view.revision:
            out["revision"] = view.revision
        return out
    if view.stale:
        return dict(reads="This draft was made from an older saved state and can no longer be applied. "
                          "Reads show the saved state.")
    return None
