"""Selection-bound discovery and proposals for the editor, keyboard and local MCP.

External requests enqueue data only. Even inspecting a queued item rechecks the
target, revision and schema before the regular assistant approval flow starts.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from threading import Lock
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException
from pydantic import Field, ValidationError, model_validator

from kakapo import book_project
from kakapo.action_schema import MAX_MESSAGE_CHARS, MAX_STEPS, public_schema, versioned
from kakapo.project.model import ProjectError
from kakapo.studio import scene_copy
from kakapo.studio.timeline_plan import revision

from . import Context, _Fields, dialogue, history_ops, library_ops_voices, plugin_ops, series, workflows
from .context import say
from .director import Director
from .planning import Caller
from .preview import fingerprint
from .registry import describe
from .sessions import SessionChoice
from .turns import address

LIFETIME = 10 * 60


class Discovery(_Fields):
    context: Context
    external: bool = False

    @model_validator(mode="after")
    def local_preferences(self):
        if self.external and self.context.castPool is not None:
            raise ValueError("Casting preferences are available inside Studio only.")
        return self


class Proposal(Discovery):
    session: SessionChoice | None = None
    message: str = Field(default="", max_length=MAX_MESSAGE_CHARS)
    steps: list[dict] = Field(min_length=1, max_length=MAX_STEPS)
    revision: str | None = Field(default=None, max_length=64)


class Inspect(_Fields):
    context: Context
    dismiss: bool = False



def _target(ctx):
    # The UI uses "auto" for an implicit chapter. Older launchers omit the key.
    view = {**ctx, "enhance": None} if ctx.get("enhance") == "auto" else ctx
    # A voice-bank command without a selected voice is still a different
    # destination from the Studio-wide settings surface.
    workspace = ctx.get("workspace") if not (ctx.get("project") or ctx.get("book")) else None
    return address(view), bool(ctx.get("direct")), ctx.get("book"), ctx.get("chapter"), workspace


def _anchor(ctx):
    # An explicit line or passage has priority over the moving playback cursor.
    if ctx.get("book") and not any(ctx.get(k) for k in ("project", "line", "startLine", "endLine")):
        return ctx.get("playheadLine")
    return None


@dataclass(frozen=True)
class _Pending:
    expires: float
    target: tuple
    anchor: int | None
    version: str
    proposal: Proposal
    title: str

    def matches(self, ctx):
        # A launcher that did not supply a playhead cannot inherit the app's
        # playhead. Inspection always rebuilds from the original context.
        return self.target == _target(ctx) and (self.anchor is None or self.anchor == _anchor(ctx))


class _Inbox:
    """A separate, bounded queue cannot evict Studio's approvals or audio."""

    def __init__(self):
        self.items = {}
        self.lock = Lock()

    def _prune(self):
        now = time.monotonic()
        while self.items and next(iter(self.items.values())).expires <= now:
            del self.items[next(iter(self.items))]

    def add(self, ctx, version, proposal, title):
        with self.lock:
            self._prune()
            if len(self.items) >= 32:
                raise HTTPException(429, "Review pending Studio proposals first.")
            key = secrets.token_urlsafe(18)
            self.items[key] = _Pending(time.monotonic() + LIFETIME, _target(ctx), _anchor(ctx), version, proposal, title)
            return dict(id=key, status="pending", expires_in=LIFETIME)

    def visible(self, ctx):
        with self.lock:
            self._prune()
            return [dict(id=k, title=p.title, message=p.proposal.message, steps=p.proposal.steps)
                    for k, p in self.items.items() if p.matches(ctx)]

    def take(self, ctx, key):
        with self.lock:
            self._prune()
            if key not in self.items or not self.items[key].matches(ctx) or ctx.get("dirty"):
                raise HTTPException(409, "Reopen the original selection or request a fresh proposal.")
            return self.items.pop(key)


def _cast_revision(engine):
    """Bind reference ordinals and implicit narration to the same loaded and persisted cast."""
    bank = getattr(engine, "bank_name", None)
    try:
        state = library_ops_voices._state(engine) if bank and getattr(engine, "root", None) else None
        narrator = getattr(engine, "narrator", None)
        return revision([bank, state, getattr(engine, "bank", None), getattr(engine, "removed_clips", None),
                         narrator() if callable(narrator) else None])
    except (AttributeError, OSError, ValueError, TypeError, RuntimeError):
        raise HTTPException(409, "Reopen the voice library before preparing this action.") from None


def _chapter_request_revision(project):
    """The transcription queue can finish between a question and its answer.

    Ignore only that cache and its write timestamps for completing user intent.
    Saved takes, mix settings, review decisions, permissions and locks stay bound.
    Previews and approvals still use their own full, current snapshots.
    """
    data = project.to_dict()
    data.pop("updated", None)
    data.pop(book_project.HEARD, None)
    data.pop(book_project.MIRROR, None)
    metadata = dict(data.get(book_project.CHAPTER) or {})
    metadata.pop("updated", None)
    data[book_project.CHAPTER] = metadata
    for clip in book_project.narration_clips(project):
        data["clips"][clip.id].pop("checks", None)
    return revision(data)


def selection_revision(service, ctx, project, *, request=False):
    """Shared snapshot for the action palette, external proposals and agent reads."""
    # Selection identity is part of the stamp. Two lines, clips or time ranges
    # can share the same saved project fingerprint but cannot share a proposal.
    target = _target(ctx)
    if project:
        return revision(target, fingerprint(project))
    engine = getattr(service.workflow, "engine", None)
    if bid := ctx.get("book"):
        cast = _cast_revision(engine)
        shelf = service.workflow.shelf
        with shelf.lock, shelf.chapters.store.lock:
            book = shelf.get(bid)
            chapter = ctx.get("chapter")
            # The editor scope decides which chapters the stamp covers. Previews and
            # approvals bind every chapter they touch with their own snapshots.
            if ctx.get("enhance") == "book":
                numbers = [c["n"] for c in book["chapters"] if c.get("include")]
            else:
                numbers = [chapter] if chapter else []
            contents = []
            stamp = _chapter_request_revision if request else fingerprint
            for n in numbers:
                _, saved, _ = scene_copy._saved(shelf, bid, n)
                contents.append(stamp(saved) if saved else shelf.text(bid, n))
            return revision(target, [book, _anchor(ctx), contents, cast, ctx.get("castPool"), getattr(engine, "version", None)])
    if ctx.get("workspace") == "exports" and getattr(service, "exports", None):
        try:
            return history_ops.stamp(service.exports)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
    if ctx.get("workspace") == "voices":
        return revision(target, _cast_revision(engine))
    return revision(target, getattr(engine, "bank_name", None))


def _fixed_scope(ctx):
    """The broadest target an outside proposal may address. Never a model argument."""
    if ctx.get("project"):
        return "clip" if ctx.get("clip") else "project"
    if ctx.get("book"):
        if ctx.get("line") or ctx.get("startLine"):
            return "passage"
        return "book" if ctx.get("enhance") == "book" else "chapter"
    return "voice" if ctx.get("voice") else "studio"


def _resolve(service, body):
    ctx = body.context.editor()
    if isinstance(body, Discovery) and body.external:
        ctx["_fixed_selection"] = _fixed_scope(ctx)
    first, last = ctx.get("startLine"), ctx.get("endLine")
    if ctx.get("voice") and (ctx.get("project") or ctx.get("book")):
        raise HTTPException(422, "Select a voice or an editor target.")
    if ctx.get("chapter") and not ctx.get("book"):
        raise HTTPException(422, "Select the book for this chapter.")
    if any((ctx.get("line"), first, last, ctx.get("playheadLine"))) and (
            not ctx.get("chapter") or ctx.get("project")):
        raise HTTPException(422, "Select a passage in one chapter.")
    if ctx.get("enhance") and not ctx.get("book"):
        raise HTTPException(422, "Select a book to enhance.")
    if ctx.get("book") and not ctx.get("project") and not ctx.get("direct"):
        scope = ctx.setdefault("enhance", "auto")
        if ctx.get("line") and (scope != "auto" or first or last):
            raise HTTPException(422, "Use one selection at a time.")
        if (first or last) and (
                not first or not last or first > last or scope not in {"scene", "auto"}):
            raise HTTPException(422, "Select one contiguous passage.")
    try:
        project, title = service._resolve(ctx, say(ctx))
        return ctx, project, title
    except (ProjectError, KeyError, OSError):
        raise HTTPException(409, "Reopen the selected item in Studio.") from None


def _catalog(service, ctx, project):
    if ctx.get("enhance") == "scene" and not ctx.get("startLine"):
        return None  # The user is still selecting the scene.
    try:
        binding = SimpleNamespace(studio=service, ctx=ctx, project=project, previous={})
        return workflows.planner(binding)
    except ProjectError:
        return None


def _validate(planner, body, ctx):
    t = say(ctx)
    if not planner:
        raise HTTPException(409, t("Save your edits and reopen the selection.", "请先保存修改并重新选择。"))
    try:
        plan = planner.validate({"steps": body.steps})
    except (ValidationError, ValueError):
        raise HTTPException(422, t("Check the action, fields and step order for this selection.",
                                   "请检查当前选区的操作、参数和步骤顺序。")) from None
    message = body.message.strip()
    items = [describe(s["op"], planner.operations[s["op"]], ctx["lang"]) for s in plan.steps]
    if body.external and any(not public_schema(item) for item in items):
        raise HTTPException(403, "This action is available inside Studio only.")
    # The description is shown with the proposal. Its words never decide what runs.
    if not message and (body.external or any(i["needs_message"] for i in items)):
        raise HTTPException(422, t("Describe the change to preview.", "请说明要预览的修改。"))
    return plan, " → ".join(i["label"] for i in items)


def mount(app, service):
    inbox = _Inbox()
    router = APIRouter(prefix="/api/actions")

    @router.post("/list")
    def discover(body: Discovery):
        ctx, project, title = _resolve(service, body)
        planner = _catalog(service, ctx, project)
        actions = [describe(name, spec, ctx["lang"]) for name, spec in (planner.operations.items() if planner else ())]
        if body.external:
            # Never include titles, selections, user text, pending requests or approval handles.
            return versioned([item for item in actions if public_schema(item)])
        for item in actions:
            # The form offers only successors the same planner could approve as one draft.
            item["next"] = [other for other in planner.operations
                            if planner.compatible([item["id"], other])]
        return dict(versioned(actions), scope=title, pending=inbox.visible(ctx),
                    revision=selection_revision(service, ctx, project) if actions else None)

    @router.post("/plugins")
    def plugins(body: Discovery):
        """Installed operations, recipes and workflows with their parameters. The network is never used."""
        return {"plugins": plugin_ops.directory(service.workflow)}

    @router.post("/workflow")
    def workflow_progress(body: Discovery):
        """The book workflow job. A context with a book sees that book's job only; any other fixed selection sees none."""
        ctx = body.context.editor()
        if ctx.get("book") is None and (ctx.get("project") or ctx.get("voice")):
            raise HTTPException(422, "Select a book.")
        return plugin_ops.progress(service.workflow, ctx.get("book"))

    def stage(body, ctx, project, scope, *, accepted=False):
        planner = _catalog(service, ctx, project)
        plan, title = _validate(planner, body, ctx)
        version = selection_revision(service, ctx, project) if body.external or body.revision else None
        if body.revision and body.revision != version:
            raise HTTPException(409, "The selection changed. Reopen Actions and check the preview.")
        if body.external and not accepted:
            return inbox.add(ctx, version, body, title)
        director = Director(project)
        message = body.message.strip()
        # Typed parameters are data. Never parse a script, title or track name as instructions.
        heading = " ".join(step["op"].split("/")[0].replace("_", " ") for step in plan.steps)
        origin = Caller.action(external=body.external)
        chat = dialogue.Dialogue(service, director, ctx, project, None, message or heading, "preview", caller=origin)
        if chat.failed:
            raise HTTPException(409, "Reopen the saved selection before previewing.")
        if not body.external:
            chat.recording, _ = service.sessions.bind(body.session, ctx)
        chat.planner = planner
        chat.action_revision = version
        try:
            card = series.start(chat, plan)
        except (ValueError, KeyError, OSError) as exc:
            if isinstance(exc, ProjectError):
                raise HTTPException(409, str(exc)) from None
            if type(exc) is ValueError or hasattr(exc, "setup"):
                raise HTTPException(422, str(exc)) from None
            raise HTTPException(409, "This action could not be prepared. Check the selection.") from None
        if not card:
            raise HTTPException(422, "This action could not be prepared for the selected material.")
        return service.present(chat, card, scope)

    @router.post("/preview")
    def preview(body: Proposal):
        return stage(body, *_resolve(service, body))

    @router.post("/pending/{key}")
    def inspect(key: str, body: Inspect):
        ctx, project, scope = _resolve(service, body)
        pending = inbox.take(ctx, key)
        if body.dismiss:
            return dict(status="dismissed")
        # Don't accept replacement steps, a different language, or a broader selection from the client.
        ctx, project, scope = _resolve(service, pending.proposal)
        proposal = pending.proposal.model_copy(update={"revision": pending.version})
        return stage(proposal, ctx, project, scope, accepted=True)

    app.include_router(router)
