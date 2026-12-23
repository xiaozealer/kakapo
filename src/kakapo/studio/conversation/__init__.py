"""One local, selection-aware assistant for Studio and its desktop shell."""
from __future__ import annotations

import contextlib
import ipaddress
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from kakapo import activity, book_project, budgets, cancellation
from kakapo.action_schema import MAX_MESSAGE_CHARS
from kakapo.project.model import ProjectError, ProjectNotFound
from kakapo.project.store import hidden
from kakapo.studio.assistant_books import BookAssistant
from kakapo.studio.review_session import Reviewer

from . import agent, attachments, book, dialogue, draft_log, drafts, goals, guards, harness, hooks, modes, planning, results, review, series, sessions, tasks, timeline_ops, views, workflows
from . import turns as turn_results
from .context import capabilities, say, suggestions
from .director import Director, conversing
from .memory import DEFAULT_TURNS, MAX_TURNS
from .preview import fingerprint
from .turns import CARRY, Busy, Turns


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Context(_Fields):
    workspace: Literal["script", "timeline", "review", "exports", "voices", "studio"] = "studio"
    lang: Literal["en", "zh"] = "en"
    project: str | None = Field(default=None, min_length=1, max_length=90)
    clip: str | None = Field(default=None, min_length=1, max_length=100)
    book: str | None = Field(default=None, pattern=r"^[a-f0-9]{12}$")
    chapter: int | None = Field(default=None, ge=1)
    line: int | None = Field(default=None, ge=1)
    voice: str | None = Field(default=None, min_length=1, max_length=200)
    dirty: bool = False
    direct: bool = False
    rangeStart: float | None = Field(default=None, ge=0, le=86400, allow_inf_nan=False)
    rangeEnd: float | None = Field(default=None, gt=0, le=86400, allow_inf_nan=False)
    enhance: Literal["auto", "scene", "chapter", "book"] | None = None
    playheadLine: int | None = Field(default=None, ge=1)
    reviewSession: int | None = Field(default=None, ge=1)
    castPool: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=2000)
    startLine: int | None = Field(default=None, ge=1)
    endLine: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def scoped(self):
        if self.reviewSession is not None and (not self.book or not self.chapter or self.project):
            raise ValueError("A session report belongs to an open chapter.")
        if self.castPool is not None and (self.workspace != "script" or not self.book or not self.chapter or self.project):
            raise ValueError("Casting preferences belong to an open script.")
        if self.rangeStart is not None or self.rangeEnd is not None:
            if not self.project or not self.clip or self.rangeStart is None or self.rangeEnd is None or self.rangeStart >= self.rangeEnd:
                raise ValueError("Select a valid range in one clip.")
        if self.direct and (self.enhance or self.startLine or self.endLine):
            raise ValueError("Direct edits are limited to the clicked item.")
        if self.direct and not ((self.project and self.clip) or (not self.project and self.book and self.chapter and self.line)):
            raise ValueError("Choose a clip or line for this edit.")
        if (self.book and self.chapter and not (self.project or self.direct) and self.enhance in (None, "auto")
                and (self.startLine or self.endLine)):
            if (self.line and self.enhance) or not self.startLine or not self.endLine or self.startLine > self.endLine:
                raise ValueError("Select one line or one contiguous passage.")
        return self

    def editor(self):
        """Use the same selected passage for action forms, model plans and turn identity."""
        ctx = self.model_dump(exclude_none=True)
        if self.book and self.chapter and not (self.project or self.direct) and (self.line or self.startLine):
            # Legacy clients left the cursor in line when selecting a passage.
            if self.startLine and not self.enhance:
                ctx.pop("line", None)
            ctx.setdefault("enhance", "auto")  # Still allows explicit chapter and book requests.
        return ctx


RUN_KEY = r"^[A-Za-z0-9_-]{12,100}$"  # a turn's requestId or an approved job's key: both name a live activity run
RequestId = Annotated[str, Field(pattern=RUN_KEY)]


class StopRequest(_Fields):
    requestId: RequestId


class Steer(_Fields):
    """A message for the running turn: the model reads it at its next decision. `id`: the sender's own id for it, so
    that sending it again (a lost answer, a retry) never adds it twice (docs/design/LIVE_ACTIVITY.md)."""

    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    id: str | None = Field(default=None, pattern=activity.INPUT_ID)

    @field_validator("message")
    @classmethod
    def written(cls, value):
        if not value.strip():
            raise ValueError("Write what you would like to do.")
        return value.strip()


class ChatSearch(sessions.Search):
    context: Context | None = None
    archived: bool = False


class OpenChat(_Fields):
    activate: bool = False
    context: Context
    id: sessions.SessionId | None = None


class Question(_Fields):
    session: sessions.SessionChoice | None = None
    requestId: RequestId | None = None
    attachments: list[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{16,100}$")]] | None = Field(default=None, max_length=attachments.MAX_REFERENCES)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    context: Context = Field(default_factory=Context)
    previous: str | None = Field(default=None, max_length=100)
    historyFrom: RequestId | None = None
    historyTurns: Annotated[int, Field(ge=1, le=MAX_TURNS)] | Literal["full"] = DEFAULT_TURNS
    historyOnly: bool = False
    controlLabels: dict[str, Annotated[str, Field(max_length=160)]] = Field(default_factory=dict, max_length=512)
    controls: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]] = Field(default_factory=list, max_length=512)
    intent: Literal["auto", "preview", "score"] = "auto"
    # The conversation's autonomy mode, chosen in the panel (modes.py). Omitted: the conversation's own, else interactive.
    mode: modes.Mode | None = None
    # The user clicked Approve plan on the previous turn's plan card.
    planDecision: Literal["approve"] | None = None
    # The panel continues an active goal in Autonomous mode: the next round, with no new words from the user.
    goalRound: bool = False

    @model_validator(mode="after")
    def history_source(self):
        if self.historyFrom and (self.previous is not None or self.historyOnly or self.attachments or self.intent != "auto"):
            raise ValueError("A selection change can carry chat history only.")
        if self.planDecision and (self.previous is None or self.intent != "auto"):
            raise ValueError("A plan is approved from its own card.")
        if self.goalRound and (self.previous is None or self.intent != "auto" or self.planDecision or self.attachments):
            raise ValueError("A goal continues from its own turn.")
        return self

    @field_validator("message")
    @classmethod
    def written(cls, value):
        if not value.strip():
            raise ValueError("Write what you would like to do.")
        return value.strip()


class Resume(_Fields):
    context: Context
    turn: str = Field(min_length=1, max_length=100)


class Advance(Resume):
    model: str | None = Field(default=None, min_length=1, max_length=120)


class Audition(Resume):
    index: int = Field(ge=0, strict=True)


class SwitchDraft(Resume):
    session: sessions.SessionChoice | None = None
    branch: str = Field(min_length=1, max_length=40, pattern=draft_log.BRANCH.pattern)


class GoalControl(Resume):
    command: Literal["pause", "resume", "stop"]


class TrustHooks(_Fields):
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class AssistantLimits(_Fields):
    """Overrides for the assistant's budgets. A missing or null value returns that limit to its default."""

    limits: dict[str, float | None] = Field(default_factory=dict, max_length=len(budgets.EDITABLE))


class Ticket(_Fields):
    token: str = Field(min_length=1, max_length=100)


def _bind_pending(result, project):
    """Pin the request when issued, including calls without a presentation layer."""
    state = (result or {}).get("state") or {}
    if project and (state.get("retry") or state.get("clarify")):
        # A follow-up can carry an older request. Never refresh its binding.
        if "revision" not in state:
            state["revision"] = fingerprint(project)
    return state


def _refused(body, exc):
    """One studio log line when a follow-up's earlier turn is refused: which check, and how it was carried."""
    if exc.status_code != 409 or not getattr(exc, "reason", None):
        return
    carried = ("historyFrom" if body.historyFrom else "previous, history only" if body.historyOnly else "previous")
    extra = ", ".join(k for k in ("planDecision", "goalRound") if getattr(body, k)) or body.intent
    print(f"assistant: follow-up refused ({exc.reason}); sent as {carried}, {extra}", flush=True)


def _check_pending(before, project, t):
    if project and before.get("revision") != fingerprint(project):
        raise dialogue.StaleSelection(t("The timeline changed. Ask again using the current selection.", "时间线已更改，请根据当前选择重新提出请求。"))


def _calls(decision):
    """The model's calls in a decision, by wire name and arguments, for guards and user hooks."""
    from kakapo.action_schema import function_name

    if isinstance(decision, planning.Plan):
        return [(function_name(step["op"]), {k: v for k, v in step.items() if k != "op"}) for step in decision.all_steps()]
    helpers = {agent.Review: "review", agent.Task: "task", agent.Sound: "sound", agent.Level: "level"}
    for kind, name in helpers.items():
        if isinstance(decision, kind):
            return [("assistant_" + name, decision.model_dump(exclude_defaults=True))]
    return []


def _described(chat, decision, calls):
    """A proposal's live activity step: its wire name and the labels its operations or helper tool declare."""
    if isinstance(decision, planning.Plan):
        operations = chat.planner.operations if chat.planner else {}
        labels = []
        for step in decision.all_steps():
            spec = operations.get(step["op"])
            labels.append(((spec.label if spec else "") or agent.words(step["op"]), (spec.label_zh if spec else "") or None))
        labels = list(dict.fromkeys(labels))
        name = calls[0][0] if len(calls) == 1 else "plan"
        zh = [z for _, z in labels if z]
        return name, ", ".join(label for label, _ in labels), "、".join(zh) if len(zh) == len(labels) else None
    name = calls[0][0]
    return (name, *agent.label_of(name.removeprefix("assistant_")))


def _proposed(step, result):
    """End a proposal's step with what came of it: a card, or a refusal that goes back to the model."""
    failure = result.get("_failure") if isinstance(result, dict) else None
    if result is None:
        step.outcome("refused", code="no_preview")
    elif isinstance(result, dict) and result.pop("_blocked", False):
        step.outcome("refused", code="blocked_by_hook")
    elif failure:
        harness.report(step, failure)


class Conversation:
    def __init__(self, workflow, url_of, *, models, voices, books, exports=None):
        self.workflow = workflow
        self.url_of = url_of
        self.models, self.select_model = models
        self.design_voice, self.voice_status = voices
        self.repairs, self.export_chapter = books
        self.exports = exports
        self.books = BookAssistant(self)
        self.reviewer = Reviewer(workflow.plans.store, workflow.plans)
        self.turns = Turns()
        self.turns.workspace = workflow.plans.store.workspace
        self.sessions = sessions.Sessions(workflow.plans.store.workspace)
        self.actions = workflows.registry.copy()

    def listen(self, label, data):
        return {"label": label, "url": "/api/assistant/audio/" + self.turns.audio(data)}

    def _resolve(self, ctx, t):
        project = None
        scope = ctx.get("voice") or "Studio"
        if ctx.get("project"):
            project = self.workflow.plans.store.load(ctx["project"])
            scope = project.name
            if ctx.get("clip"):
                c = project.clip(ctx["clip"])
                if hidden(project.track(c.track)):
                    raise ProjectError.refused(t("Select narration in the book.", "请在书籍中选择旁白。"))
                scope += " · " + (c.name or c.id)
            if ctx.get("book") and not book_project.linked(project, ctx["book"], ctx.get("chapter")):
                raise ProjectError.refused(t("Open the correct chapter timeline.", "请打开相应章节时间线。"))
            if ctx.get("enhance"):
                raise ProjectError.refused(t("Open the chapter first.", "请先打开章节。"))
        elif ctx.get("clip"):
            raise ProjectError.refused(t("Choose a project for this clip.", "请先选择片段所在项目。"))
        elif ctx.get("book"):
            try:
                b = self.workflow.shelf.get(ctx["book"])
                scope = b["title"] or t("My chapters", "我的章节")
                if ctx.get("chapter") and ctx.get("enhance") != "book":
                    chapter = self.workflow.shelf.chapter(b, ctx["chapter"])
                    scope += " · " + (chapter["title"] or str(chapter["n"]))
            except (ValueError, KeyError):
                raise ProjectNotFound(t("Reopen the selected chapter.", "请重新打开所选章节。")) from None
        return project, scope

    def scope_of(self, ctx, t):
        """The card's scope line for a selection, or empty when it cannot be read now."""
        try:
            return self._resolve(ctx, t)[1]
        except (ProjectError, HTTPException, ValueError, KeyError, OSError):
            return ""

    def tools_for(self, ctx):
        """The tool names bound for a selection, from the registry: the model planner's operations, the assistant's
        own tools and `task:<recipe>` for the clip's recipes. Reads the selection only; no model or plugin loads."""
        project, _ = self._resolve(ctx, say(ctx))
        chat = dialogue.Dialogue(self, Director(project), ctx, project, None, "", "auto")
        if chat.failed:
            return set()
        planner = workflows.planner(chat, for_model=True)
        menu = tasks.choices(self.workflow.plans, project, ctx, {})
        interface = agent.Interface(ctx, {}, tasks=menu, planner=planner)
        return {*(planner.operations if planner else ()), *(tool.name for tool in interface.tools),
                *(f"task:{recipe}" for recipe in menu)}

    def _respond(self, chat, supplied, previous, project, director, t, *, recovering=False):
        # Free text always reaches the available provider. The offline editor
        # owns its help, retry and short-answer shortcuts inside the fallback.
        while True:
            decision = chat.plan()
            if recovering and any(f.get("code") == "worker_error" and f["calls"] == harness.calls_of(chat.loop.turn, decision)
                                  for f in chat.loop.failures):
                # The worker already rejected this exact request. Keep the original failure visible.
                return None
            result = self._guarded(chat, supplied, previous, project, director, t, decision)
            if not chat.loop or chat.manual or chat.ctx.get("dirty"):
                break
            # A call that produced no card is a refusal like any other: it goes back to the model.
            failure = harness.failure(result) if result else results.ToolResult(
                results.REFUSED, "no_preview", "Studio has no preview for this call on the current selection. Nothing changed.").public()
            if not failure or not chat.loop.rejected(decision, failure):
                break
            if not chat.selection_current():
                return chat.stale()
            chat.proposed_settings = []
            chat.report = None
            chat.scanned = 0
        if (not recovering and chat.loop and not chat.manual and not chat.subagent and not chat.ctx.get("dirty")
                and result and result.get("render") and harness.calls_of(chat.loop.turn, decision)):
            # Keep the original tool calls and budget with their one-use approval. A failed private
            # preview can resume planning, never rendering, once the receipt proves no changes.
            def revise(problem, action):
                if not chat.selection_current() or not chat.loop.rejected(decision, problem):
                    return None
                chat.proposed_settings = []
                chat.report = None
                chat.scanned = 0
                proposal = self._respond(chat, supplied, previous, project, director, t, recovering=True)
                cancellation.checkpoint()
                if not proposal or not chat.selection_current():
                    return None
                if chat.goal:
                    self._held(chat, action.origin.get("turn"))
                proposal["warning"] = " ".join(filter(None, [problem["reason"], proposal.get("warning")]))
                return self.present(chat, proposal, action.source.get("scope"), continuation=action)

            result = dict(result, _revise=revise)
        if isinstance(decision, (planning.Plan, dict)):
            return result

        # Legacy typed calls and the offline editor share the same continuation.
        # Never ask a model to reinterpret the user's request on installation.
        def retry(fresh):
            return self._guarded(fresh, supplied, fresh.previous, fresh.project, fresh.model, fresh.t, decision)

        return series.after_setup(chat, result, retry=retry)

    def _guarded(self, chat, supplied, previous, project, director, t, decision):
        """Run the guards around one decision: before it is prepared (may refuse) and after.

        A decision with calls is one step of the turn's live activity: preparing its proposal or card."""
        calls = _calls(decision)
        if not calls:
            return self._checked(chat, supplied, previous, project, director, t, decision, calls)
        name, label, label_zh = _described(chat, decision, calls)
        with activity.step("tool", name, label=label, label_zh=label_zh) as step:
            result = self._checked(chat, supplied, previous, project, director, t, decision, calls)
            _proposed(step, result)
        return result

    def _checked(self, chat, supplied, previous, project, director, t, decision, calls):
        if calls:
            for name, args in calls:
                verdict = guards.run("before_call", chat.hook_event(tool_name=name, tool_input=args), recording=chat)
                if verdict.block:
                    # Refused before anything is prepared; the model sees the reason in the same turn.
                    card = dict(action="clarify", title=t("Blocked by a hook", "被钩子阻止"), detail=verdict.block)
                    if chat.loop:
                        card["_failure"] = results.from_exception(ProjectError.refused(verdict.block, code="blocked_by_hook")).public()
                    return dict(card, _blocked=True)
        result = self._dispatch(chat, supplied, previous, project, director, t, decision)
        if isinstance(result, dict) and (refusal := self.turns.offer_check(chat.ctx, result, chat.chain)):
            # Outside the conversation's scope root: refused before any card, as a result the model can act on.
            result = dict(action="clarify", title=t("Outside this conversation's scope", "超出此对话的范围"),
                          detail=t(refusal.reason, "此方案会更改此对话范围之外的内容。未做任何更改。"))
            if chat.loop:
                result["_failure"] = refusal.public()
        if calls and isinstance(result, dict):
            summary = {k: result[k] for k in ("action", "title", "detail") if isinstance(result.get(k), str)}
            summary["awaiting_approval"] = bool(result.get("confirm"))
            for name, args in calls:
                after = guards.run("after_call", chat.hook_event(tool_name=name, tool_input=args, tool_response=summary),
                                   recording=chat)
                chat.hook_notes.extend(after.context)
        return result

    def _dispatch(self, chat, supplied, previous, project, director, t, decision):
        ctx, before = chat.ctx, previous or {}
        if decision is None:
            # The assistant needs a local chat model. Without one, Studio Actions still work.
            return chat.requires_model()
        if isinstance(decision, dict):
            return decision
        try:
            if isinstance(decision, (planning.Plan, agent.Review, agent.Task, agent.Sound, agent.Level)):
                if chat.intent == "auto" and (before.get("retry") or before.get("clarify")):
                    _check_pending(before, project, t)
            if isinstance(decision, planning.Plan):
                return series.start(chat, decision)
            if isinstance(decision, (agent.Review, agent.Task)):
                if isinstance(decision, agent.Task):
                    return tasks.selected(self, project, ctx, previous, director, t, decision.recipe)
                if project:
                    # The review tool takes no arguments: the default checks on the editor's selection.
                    return review.review(self, project, ctx.get("clip"), t)
                if views.book(chat).name == views.DRAFT:
                    # The chapter Reviewer is an approved job on saved takes: it cannot read a pending chapter
                    # draft, and its card would replace the draft's approval. Say so; the draft stays pending.
                    raise ProjectError.refused(
                        "The chapter review checks saved takes as an approved job, so it cannot check a pending "
                        "chapter draft and would replace its approval. Ask the user to apply or dismiss the draft first.",
                        code="review_needs_saved", check="chapter_review", view=views.DRAFT)
                return book.check(self, ctx, before)
            if isinstance(decision, (agent.Sound, agent.Level)):
                if isinstance(decision, agent.Level) and drafts.can_revise(before):
                    return drafts.revise(before, delta_db=decision.delta_db)
                if project:
                    return tasks.sound(self, project, ctx, previous, director, t, decision)
                return book.sound(self, ctx, previous, decision, [chat.reference, *chat.observations])
            return chat.invalid()
        except (ProjectNotFound, HTTPException, cancellation.Stopped):
            raise
        except Exception as exc:  # noqa: BLE001 - every handler error becomes one public result
            # A host sentence reaches the user scrubbed. Any other error is reduced to the
            # public sentence for its class. The model gets the structured result.
            failure = results.from_exception(exc).public()
            detail = results.redact(str(exc)) if isinstance(exc, ValueError) else failure["reason"]
            card = dict(action="clarify", title=t("Check the request", "请检查请求"), detail=detail)
            if chat.loop and not isinstance(exc, dialogue.StaleSelection):
                card["_failure"] = failure
            return card

    def ask(self, body):
        ctx = body.context.editor()
        t = say(ctx)
        try:
            if body.session and (body.previous or body.historyFrom):
                self.turns.check_session(body.previous or body.historyFrom, body.session)
            if body.goalRound and not self.turns.running_goal(body.previous, body.mode):
                # Refused before the follow-up retires anything on the turn's card, such as a pending approval.
                raise HTTPException(409, t("The goal is not running.", "目标未在进行。"))
            previous, paused = self.turns.previous(ctx, body.previous, history_only=body.historyOnly)
        except HTTPException as exc:
            _refused(body, exc)
            raise
        prior_refs = (previous or {}).get("_refs", ())
        refs = tuple(body.attachments) if body.attachments is not None else prior_refs
        if len(set(refs)) != len(refs):
            raise HTTPException(422, "Duplicate attachment.")
        if refs != prior_refs:
            # Never resolve yesterday's ref1 to an unrelated new file.
            previous, paused = None, None
        try:
            items = self.attachments.resolve(refs) if refs else ()
            project, scope = self._resolve(ctx, t)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        recording, saved = self.sessions.bind(
            body.session, ctx, attachments=refs, limit=body.historyTurns,
            restore=not (body.previous or body.historyFrom) and body.intent == "auto", running=self.turns.running())
        if saved:
            previous = saved
            if kept := previous.pop("_kept_draft", None):
                # The chat's pending draft from before a restart, rebuilt by replaying its change log.
                # It comes back with no approval: nothing is applied and nothing is offered yet.
                previous.update(timeline_ops.restore(self, ctx, project, t, kept))
        if body.historyFrom:
            # Validate the new document and selection before retiring an old approval.
            try:
                previous = self.turns.history_from(ctx, body.historyFrom)
            except HTTPException as exc:
                _refused(body, exc)
                raise
        director = Director(project)
        controls = {k: body.controlLabels.get(k) or k.replace("_", " ") for k in body.controls}
        # A goal round carries no words from the user: the host's sentence stands in for them.
        message = t("Continue toward the goal.", "继续推进目标。") if body.goalRound else body.message
        chat = dialogue.Dialogue(self, director, ctx, project, previous, message, body.intent, controls,
                                 history_limit=body.historyTurns, mode=body.mode)
        chat.recording = recording
        if body.planDecision == "approve":
            if not chat.plan_review or chat.plan_review.get("status"):
                raise HTTPException(409, t("This plan is no longer awaiting review.", "此计划已不在待审阅状态。"))
            chat.approve_plan()
            chat.pending_events.append(("plan/approved", dict(stages=[s["title"] for s in chat.stages])))
        if body.goalRound:
            if not (chat.goal and chat.goal["status"] == goals.ACTIVE and chat.mode == modes.AUTONOMOUS):
                raise HTTPException(409, t("The goal is not running.", "目标未在进行。"))
        elif chat.goal and chat.goal["status"] == goals.PAUSED:
            # A new message answers what paused the goal (a question, or an approval it retires).
            chat.goal, _ = goals.answered(chat.goal, None, mode=chat.mode, event=chat.event)
        if chat.mode != (previous or {}).get("mode"):
            # Logged when a conversation starts and whenever the user switches it.
            chat.pending_events.append(("mode/change", dict(mode=chat.mode, previous=(previous or {}).get("mode"))))
        chat.attachments = {f"ref{i}": item for i, item in enumerate(items, 1)}
        if recording is not None and recording.id is None and not previous:
            chat.hook_context.extend(guards.run("session_start", chat.hook_event(source="startup"), recording=chat).context)
        submitted = guards.run("prompt", chat.hook_event(prompt=message), recording=chat)
        if submitted.block:
            # A user hook refused the message before the model saw it.
            result = dict(action="clarify", title=t("Blocked by a hook", "被钩子阻止"), detail=submitted.block,
                          discussion=True, state=chat.previous.copy())
            return self.present(chat, result, scope, paused)
        chat.hook_context.extend(submitted.context)
        # A goal running when the round starts: the user may pause or stop it from the panel while it runs.
        running = bool(chat.goal and chat.goal["status"] == goals.ACTIVE)
        try:
            # Work the assistant's own turn starts is charged to the conversation's budgets; none of it is approved
            # yet. Actions forms and outside agents' proposals are the user's own work: no budget scope.
            with budgets.using(chat.budget, recording=chat) if not chat.manual else contextlib.nullcontext():
                result = self._respond(chat, body.context, chat.previous if previous else None, project, director, t)
        except ProjectNotFound as exc:
            raise HTTPException(409, str(exc)) from None
        cancellation.checkpoint()
        if running and body.previous:
            self._held(chat, body.previous)
        return self.present(chat, result, scope, paused)

    def _held(self, chat, previous):
        """The user paused or stopped the goal while this round ran: their pause or stop stands, not the round's.
        The round's card then carries the held goal (Dialogue.present) and nothing continues by itself."""
        held, stopped = self.turns.held_goal(previous)
        if held is not None:
            # Nothing more starts by itself in this round, not even its draft render.
            chat.goal, chat.goal_continue, chat.goal_held_now = held, False, True
            chat.goal_user_stopped = chat.goal_user_stopped or stopped

    def switch_draft(self, body):
        """The panel's alternative selector: offer another alternative of the card's draft, without the model.

        A typed draft_switch, like the model's: the card's approval is retired and the chosen alternative
        gets a fresh one. Nothing is applied.
        """
        ctx = body.context.editor()
        t = say(ctx)
        if body.session:
            self.turns.check_session(body.turn, body.session)
        try:
            project, scope = self._resolve(ctx, t)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        # Check the name against the card before the follow-up retires its approval.
        offered = {item.get("name") for item in self.turns.card(body.turn).get("draftBranches") or ()}
        if body.branch not in offered:
            raise HTTPException(409, t("This draft has no such alternative now.", "此草稿已没有该备选方案。"))
        previous, _ = self.turns.previous(ctx, body.turn)
        message = t("Switch to alternative: ", "切换备选方案：") + body.branch
        chat = dialogue.Dialogue(self, Director(project), ctx, project, previous, message, "preview",
                                 caller=planning.Caller.action(external=False))
        if chat.failed:
            raise HTTPException(409, "Reopen the saved selection before switching.")
        chat.recording, _ = self.sessions.bind(body.session, ctx)
        chat.planner = planning.Planner(timeline_ops.branch_operations(chat))
        try:
            plan = chat.planner.validate({"steps": [dict(op="draft_switch", branch=body.branch)]})
            card = series.start(chat, plan)
        except (ValueError, KeyError) as exc:
            if isinstance(exc, ProjectError):
                raise HTTPException(409, str(exc)) from None
            raise HTTPException(409, t("This draft has no such alternative now.", "此草稿已没有该备选方案。")) from None
        if not card:
            raise HTTPException(409, t("This draft has no such alternative now.", "此草稿已没有该备选方案。"))
        # The panel's switch is the user's click, not a new conversation: its mode, stages and goal continue.
        carried = {k: previous[k] for k in CARRY if k in (previous or {})}
        card = dict(card, state={**carried, **(card.get("state") or {})})
        return self.present(chat, card, scope)

    def present(self, chat, result, scope, paused=None, *, continuation=None):
        """The model, action form and reviewed external proposals share one approval boundary."""
        ctx, project, director = chat.ctx, chat.project, chat.model
        result = chat.present(result)
        state = _bind_pending(result, project)
        target = state.get("target")
        if project and target in project.clips and target != ctx.get("clip"):
            scope = project.name + " · " + (project.clip(target).name or target)
        model = director.credit if director.calls else ""
        used = "model" if director.produced else "rules"
        # Autonomous mode: a private render the model proposed runs without a click. Never an apply or export.
        autonomous = (continuation is None and chat.mode == modes.AUTONOMOUS and director.produced and not chat.manual and not ctx.get("dirty")
                      and not chat.goal_held_now
                      and callable(result.get("render")) and bool(result.get("confirm")))
        # Only the assistant's own turns are charged to its budgets; Actions forms and outside agents are not.
        budget = None if chat.manual else chat.chain
        # What this turn did, saved with the exchange: labels, outcomes, counts and durations only.
        run = activity.current()
        summary = run.summary() if run is not None and run.kind == "turn" else None
        presented = self.turns.present(ctx, result, scope=scope, used=used, model=model, paused=paused, budget=budget,
                                       recording=chat.recording, prompt=chat.message, root=continuation.root if continuation else None,
                                       refs=tuple(item.id for item in chat.attachments.values()), activity_summary=summary)
        if chat.recording:
            # Model-visible means logged: the reads and refused calls the model saw this turn, and the messages
            # the user sent while it worked.
            frame = chat.loop.turn.frame if chat.loop else {}
            for key, kind, field in (("user_updates", "user/update", "text"), ("observations", "tool/result", "result"),
                                     ("rejected", "tool/refused", "result")):
                items = frame.get(key, ())
                for item in items[chat.logged.get(key, 0):]:
                    chat.recording.event(kind, **{field: item})
                chat.logged[key] = len(items)
        stop = guards.run("stop", chat.hook_event(), recording=chat)
        if chat.recording:
            for kind, item in chat.pending_events:
                chat.recording.event(kind, **item)
        chat.pending_events.clear()
        if notes := [*chat.hook_notes, *stop.context]:
            # Context from the user's hooks after this turn reaches the model in the next one.
            self.turns.add_context(presented.get("turn"), notes)
        if (autonomous and presented.get("token") and chat.autonomous_renders < modes.AUTONOMOUS_RENDERS_PER_TURN
                and budgets.allow("render_s", ledger_=chat.budget) and budgets.allow("audio_s", ledger_=chat.budget)):
            return self._render_now(chat, presented)
        return presented

    def _render_now(self, chat, presented):
        """Start the private render the user would otherwise click, on the same path: guards and hooks still run.

        The model sees the render's result as it would after a click, and can revise. Applying still asks.
        """
        if self.turns.running():
            # Another action is running: leave the preview for the user to click.
            return presented
        chat.autonomous_renders += 1
        if chat.recording:
            chat.recording.event("mode/draft_without_click", title=str(presented.get("title", ""))[:240])
        # A hook that refuses the render answers here as it would after a click.
        try:
            return self.turns.start(presented["token"], autonomous=True)
        except Busy:
            # An action or audition started since the check above: the preview, still unspent, waits for a click.
            return presented


_FAILED = "The assistant stopped with an error. Try again."


def _turn_run(question):
    """The live activity run a request names. None without a requestId, or when that run is already working."""
    if question.requestId is None:
        return None
    existing = activity.HUB.get(question.requestId)
    if existing is not None and existing.ended is None:
        return None  # The same requestId twice: the second is refused as stopped, and the first run is untouched.
    session = question.session if question.session not in (None, "new") else None
    return activity.HUB.start(question.requestId, session=session)


def _public(card):
    """The card as JSON for the run's last event, or None when it cannot be encoded."""
    try:
        return jsonable_encoder(card)
    except (TypeError, ValueError):
        return None


def _local_only(request, sentence):
    """Refuse a request from another device or passed on by a proxy: settings only a person at this computer changes."""
    from kakapo.studio.server import passed_on

    host = request.client.host if request.client else ""
    try:
        remote = not ipaddress.ip_address(host).is_loopback
    except ValueError:
        remote = False  # Not an address: an in-process client.
    if remote or passed_on(request):
        raise HTTPException(403, sentence)


def mount(app, workflow, url_of, **services):
    service = Conversation(workflow, url_of, **services)
    app.state.studio_actions = service.actions
    service.note_history = getattr(app.state, "note_history", None)
    turns = service.turns
    service.attachments = attachments.mount(app, service)
    turns.resolve_refs = service.attachments.resolve
    router = APIRouter(prefix="/api/assistant")

    @router.post("/sessions")
    def search_sessions(body: ChatSearch):
        return service.sessions.search(body, body.context.editor() if body.context else None, archived=body.archived)

    @router.post("/sessions/flag")
    def flag_chat(body: sessions.Flag):
        return service.sessions.flag(body)

    @router.post("/sessions/open")
    def open_chat(body: OpenChat):
        return service.sessions.read(body.context.editor(), body.id, activate=body.activate)

    @router.post("/sessions/rename")
    def rename_chat(body: sessions.Manage):
        return service.sessions.manage(body)

    @router.post("/sessions/delete")
    def delete_chat(body: sessions.Manage):
        return service.sessions.manage(body, delete=True)

    @router.post("/sessions/retention")
    def retention(body: sessions.Preference):
        return service.sessions.preference(body)

    @router.get("/hooks")
    def list_hooks():
        """The hooks files Studio considers, and whether each may run. Commands are shown to the user only."""
        return dict(sources=hooks.sources(workflow.plans.store.workspace), events=list(hooks.EVENTS))

    @router.post("/hooks/trust")
    def trust_hooks(body: TrustHooks, request: Request):
        # Only a person in the Settings panel on this computer trusts a workspace file; the model has no tool for
        # this, and a phone with the studio's key cannot turn it into commands on this computer.
        _local_only(request, "Trust hooks on the computer that runs the studio.")
        try:
            hooks.trust(workflow.plans.store.workspace, body.sha256)
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None
        return dict(sources=hooks.sources(workflow.plans.store.workspace))

    @router.get("/limits")
    def assistant_limits():
        """The assistant's resource budgets: in force, defaults and the user's changes (kakapo/budgets.py)."""
        return budgets.describe(workflow.plans.store.workspace)

    @router.post("/limits")
    def save_assistant_limits(body: AssistantLimits, request: Request):
        # Settings only: the model has no tool that changes its own budgets. The soft budgets are the only bound on
        # renders the assistant starts without a click, so a phone with the studio's key cannot raise them.
        _local_only(request, "Change the assistant's limits on the computer that runs the studio.")
        try:
            return budgets.save(workflow.plans.store.workspace, body.limits)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get("")
    def guide(lang: str = "en"):
        return dict(model=conversing(), capabilities=capabilities(lang))

    @router.get("/suggestions")
    def options(project: str | None = None, clip: str | None = None, book: str | None = None, chapter: int | None = None,
                line: int | None = None, lang: Literal["en", "zh"] = "en", rangeStart: float | None = None,  # noqa: N803
                rangeEnd: float | None = None):  # noqa: N803
        # The same selection the panel would ask about: a chip is offered only when a bound tool can do it.
        ctx = dict(workspace="timeline" if project else "script" if book else "studio", lang=lang)
        ctx.update({k: v for k, v in dict(project=project, clip=clip, book=book, chapter=chapter, line=line).items()
                    if v is not None})
        if project and clip and rangeStart is not None and rangeEnd is not None:
            ctx.update(rangeStart=rangeStart, rangeEnd=rangeEnd)
        try:
            offered = service.tools_for(ctx) if project or book else set()
            return suggestions(workflow.plans.store, dict(ctx, interval="rangeStart" in ctx), offered)
        except (ProjectError, ProjectNotFound, ValueError, KeyError) as exc:
            raise HTTPException(404, str(exc)) from None

    pending = cancellation.Requests()

    @router.post("")
    def ask(question: Question):
        run = _turn_run(question)
        try:
            with pending.track(question.requestId), (activity.running(run) if run else contextlib.nullcontext()):
                card = service.ask(question)
        except cancellation.Stopped:
            if run:
                run.finish("cancelled")
            raise HTTPException(409, "Request stopped.") from None
        except HTTPException as exc:
            if run:
                run.finish("failed", error=exc.detail if isinstance(exc.detail, str) else _FAILED)
            raise
        except BaseException:
            if run:
                run.finish("failed", error=_FAILED)
            raise
        if run is None or not isinstance(card, dict):
            return card
        if run.session is None and isinstance(card.get("session"), str):
            run.session = card["session"]  # a new chat has its id once its first exchange is saved
        card = dict(card, activity=run.summary())
        run.finish("completed", reply=_public(card))
        return card

    @router.get("/runs")
    def active_runs(session: str = Query(pattern=r"^[a-f0-9]{32}$")):
        """Runs still working for a saved chat, so a reopened panel can follow them again."""
        return [dict(run=run.key, kind=run.kind, title=run.state.get("title")) for run in activity.HUB.active(session)]

    @router.get("/runs/{key}/events")
    async def follow_run(key: str, after: int | None = Query(default=None, ge=0),
                         last_event_id: str | None = Header(default=None, alias="Last-Event-ID")):
        """The run's live activity as Server-Sent Events, resuming after the last event seen. Reading runs nothing."""
        if not re.fullmatch(RUN_KEY, key):
            raise HTTPException(404, "No such run.")
        resume = int(last_event_id) if last_event_id and last_event_id.isdigit() else after or 0
        run = await activity.HUB.wait_for(key, 10)
        if run is None:
            return Response(status_code=204)

        async def events():
            async for event in run.follow(resume):
                yield activity.encode(event)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.post("/runs/{key}/steer")
    def steer(key: str, body: Steer):
        """A message for the running turn. It never starts work by itself; unread, it comes back when the turn ends.

        Idempotent on the message's id: the answer says what became of it (queued, received, returned). 409 when the
        run did not accept it (it ended, it is a job, or it is full); 404 when there is no such run (any more)."""
        run = activity.HUB.get(key) if re.fullmatch(RUN_KEY, key) else None
        if run is None:
            raise HTTPException(404, "This request is not running.")
        ident, status = run.steer(body.message, body.id)
        if ident is None:
            raise HTTPException(409, "This request is not running.")
        return {"input": ident, "status": status}

    @router.post("/stop")
    async def stop(body: StopRequest):
        pending.stop(body.requestId)
        return {"stopped": True}

    @router.post("/resume")
    def resume(body: Resume):
        return turns.resume(body.context.editor(), body.turn)

    @router.post("/draft/switch")
    def switch_draft(body: SwitchDraft):
        return service.switch_draft(body)

    @router.post("/dismiss")
    def dismiss(body: Resume):
        return turns.dismiss(body.context.editor(), body.turn)

    @router.post("/plan/cancel")
    def cancel_plan(body: Resume):
        return turns.cancel_plan(body.context.editor(), body.turn)

    @router.post("/goal")
    def goal_control(body: GoalControl):
        # The user's pause, resume or stop. The model has no tool that resumes a goal the user paused.
        # Open to the phone with the studio's key, unlike /limits: pausing and stopping only ever do less, and
        # resuming continues a goal this user started, still bounded by the soft budgets only this computer sets.
        return turns.goal_control(body.context.editor(), body.turn, body.command)

    @router.post("/advance")
    def advance(body: Advance):
        return turns.advance(body.context.editor(), body.turn, model=body.model)

    @router.post("/audition")
    def audition(body: Audition):
        return turns.audition(body.context.editor(), body.turn, body.index)

    def outcome(run):
        # A failed job answers with its own receipt outcome beside the user's sentence.
        try:
            return run()
        except turn_results.Failed as exc:
            return JSONResponse(exc.public(), status_code=exc.status_code)

    @router.post("/confirm")
    def confirm(body: Ticket):
        return outcome(lambda: turns.start(body.token))

    @router.post("/undo")
    def undo(body: Ticket):
        return outcome(lambda: turns.start(body.token, undo=True))

    @router.get("/jobs/{key}")
    def poll(key: str):
        return outcome(lambda: turns.poll(key))

    @router.post("/jobs/{key}/cancel")
    def cancel(key: str):
        return outcome(lambda: turns.poll(key, cancel=True))

    @router.get("/audio/{key}")
    def get_audio(key: str, byte_range: str | None = Header(default=None, alias="Range")):
        # WKWebView probes a new media resource with a two-byte range.
        data = turns.read_audio(key)
        if not isinstance(data, bytes):
            return data.response(byte_range)
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
        if byte_range:
            match = re.fullmatch(r"bytes=(\d{1,12})-(\d{0,12})", byte_range)
            if not match or int(match[1]) >= len(data):
                return Response(status_code=416, headers={"Content-Range": f"bytes */{len(data)}"})
            start = int(match[1])
            end = min(int(match[2] or len(data)), len(data) - 1)
            if start > end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{len(data)}"})
            headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            return Response(data[start:end + 1], status_code=206, media_type="audio/wav", headers=headers)
        return Response(data, media_type="audio/wav", headers=headers)

    from . import actions_api

    app.include_router(router)
    actions_api.mount(app, service)
    return service
