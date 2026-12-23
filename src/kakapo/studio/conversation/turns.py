"""The client may present a ticket. It cannot manufacture an operation or substitute its arguments.

Only bounded, process-local state survives a turn. A render can return another proposal to accept
a particular take. Closing a panel or losing the connection never accepts it.

An approved action runs under a receipt (commits.py): its outcome comes from what is saved, it may
change only what its card claims inside the conversation's scope root, and a ticket presented
again returns the same job instead of running twice.
"""
from __future__ import annotations

import contextlib
import secrets
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from kakapo import activity, book_project, budgets, cancellation
from kakapo.project.model import ProjectError, ProjectNotFound

from . import commits, draft_log, drafts, goals, guards, memory, records, results
from .auditions import Auditions, preview_index
from .reference import evidence_text
from .sessions import Recording

# Explicit allowlist. In particular, state, operations, undo functions and server filenames stay private.
PUBLIC = ("action", "command", "commandArgs", "playback", "chapters", "queueRevision", "createdChapter", "openChapter", "title", "intro", "canPlan", "detail", "details", "subjects",
          "checked", "warning", "links", "choices", "stages", "usage", "refresh", "audio", "auditionRequired", "clip", "project", "scope", "used", "model",
          "draftBranches", "mode", "planReview", "goal", "chapterDrafts", "changed")
TIMEOUT = 30 * 60
# Host checks that refuse. Anything else that raises is a failure. Either way, evidence decides what changed.
_REFUSALS = (HTTPException, ProjectError, ValueError)
# Outcomes after which an action never runs again: it may have changed what is saved, or is still running.
AFTER_EFFECT = frozenset({"running", "ok", "applied", "unknown"})
# A receipt's outcome as its live activity step's status (activity.STEP_STATUSES).
STEP_OUTCOME = {"ok": "ok", "applied": "ok", "refused": "refused", "failed": "failed", "unknown": "unknown"}
UNVERIFIABLE = ("Studio could not read the saved state to check this action against its card, so it did not run. "
                "Nothing changed. Try again; if it repeats, tell the user the project could not be read.")
STOPPED_AFTER_CHANGES = ("The action stopped with an error after saving the changes listed. Whether its effect is complete "
                         "is unknown. Read those records before repeating anything; do not apply it again blindly.")


class Busy(HTTPException):
    """Another assistant action or audition is running. Raised before anything is consumed."""


class Failed(HTTPException):
    """A finished approved action that did not apply: the user's sentence and its receipt's outcome
    (refused, failed or unknown) with the records it changed, so each card reports its own result."""

    def __init__(self, status_code, detail, outcome="failed", changed=()):
        super().__init__(status_code, detail)
        self.outcome, self.changed = outcome, list(changed)

    def public(self):
        return dict(detail=self.detail, outcome=self.outcome, changed=self.changed)


# The conversation's own state that continues after an approved action: its chain, mode, stage list and goal.
CARRY = ("_chain", "mode", "stages", "goal", "goal_user_stopped")


def _keep_draft(recording, target, state):
    """Keep the pending timeline draft's change log for a restart, or forget this selection's kept draft.

    A chat keeps at most one draft: its newest turn's. A text reply carries the pending draft in its state,
    so it stays kept; a turn without one forgets it. A private chat keeps drafts in memory only.
    """
    if recording.private:
        # A private turn is a boundary a restore never crosses: an earlier kept draft is forgotten too.
        recording.drop_draft()
        return
    if (state or {}).get("draft_restore", {}).get("status") == draft_log.OTHER_SELECTION:
        # The chat reopened on another selection: the kept draft stays for the one it was made for.
        return
    draft = drafts.pending(state)
    log = getattr(draft, "log", None) if draft is not None and draft.kind == "timeline" else None
    if log is not None:
        try:
            recording.keep_draft(draft_log.address_key(log.address), log.dump())
            return
        except draft_log.LogError:
            pass
    recording.drop_draft()


def address(context):
    if context.get("project"):
        return "project", context["project"], context.get("clip"), context.get("rangeStart"), context.get("rangeEnd")
    if context.get("book"):
        return ("book", context["book"], context.get("chapter"), context.get("line"), context.get("enhance"),
                context.get("startLine"), context.get("endLine"))
    return "studio", context.get("voice")


def _document(context):
    """Only a regular chat in the same saved editor may follow another selection."""
    if context.get("direct") or context.get("dirty") or context.get("enhance") == "book":
        return None
    workspace = context.get("workspace")
    if context.get("project"):
        return workspace, "project", context["project"]
    if context.get("book") and context.get("chapter"):
        return workspace, "book", context["book"], context["chapter"]
    return None


# The waiting card of the approved job running in this thread: its poll shows the measured progress written here.
_waiting: ContextVar[dict | None] = ContextVar("kakapo_job_waiting", default=None)


def report_progress(frac):
    """Measured progress (0-1) of the approved job running in this thread, for its poll. A no-op elsewhere."""
    waiting = _waiting.get()
    if waiting is not None and frac is None:
        waiting.pop("progress", None)
    elif waiting is not None and isinstance(frac, (int, float)) and not isinstance(frac, bool):
        waiting["progress"] = round(min(max(float(frac), 0.0), 1.0), 4)


def expired(reason=None):
    """The refusal a user sees. `reason` says which check refused it, for the studio log: ids only, never text."""
    exc = HTTPException(409, "This conversation has expired or changed. Ask again to preview the current selection.")
    exc.reason = reason
    return exc


@dataclass(frozen=True)
class _Action:
    target: dict
    source: dict
    call: object
    render: bool
    dialogue: tuple | list
    auditions: Auditions | None = None
    refs: tuple = ()
    recording: Recording | None = None
    prompt: str = ""
    origin: dict = field(default_factory=dict)  # The turn that offered this approval, once registered.
    carry: dict = field(default_factory=dict)  # The conversation's state (CARRY) to continue after it runs.
    # The assistant conversation whose budgets this action is charged to. None for Actions forms and outside
    # agents' proposals: they are the user's own work and are never charged or refused by assistant budgets.
    budget: str | None = None
    # What the card claims and the conversation's scope root: the receipt's postcondition.
    root: commits.Root = commits.Root()
    claims: tuple = ()
    # An earlier stage's Undo offered beside this approval. Never this action's own.
    prior_undo: object = None
    # Its identity across re-issued tickets: a receipt keyed by it means it never runs twice.
    ident: str = field(default_factory=lambda: secrets.token_hex(12))
    # The assistant proposed it: it runs only when Studio can check its card's promise (fail closed).
    verified: bool = False
    # Effect kinds outside records its proposal declared (commits.declared): on its card and in its receipt.
    effects: tuple = ()
    revise: object = None  # optional continuation of the proposing model's bounded loop


@dataclass(frozen=True)
class _Pause:
    """A card and its suspended approval stay on the server while the user asks questions."""
    card: dict
    approval: _Action | None = None


@dataclass(frozen=True)
class _Exchange:
    target: tuple
    state: dict | None
    direct: bool
    card: dict
    paused: _Pause | None
    document: tuple | None
    recording: Recording | None = None


@dataclass
class _Job:
    waiting: dict
    cancelled: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    answer: dict | None = None
    failure: HTTPException | None = None
    done: float = 0
    # Which conversation started it. Public fields only: the job key itself can read the answer.
    target: tuple | None = None
    session: str | None = None
    chain: str | None = None
    title: str = ""
    created: float = field(default_factory=time.monotonic)
    # The receipt's outcome and the records it changed, once finished.
    outcome: str = ""
    changed: tuple = ()

    def public(self, ref):
        if not self.finished.is_set():
            state = "running"
        elif self.cancelled.is_set():
            state = "cancelled"
        elif self.failure is not None:
            state = "failed"
        else:
            state = "finished"
        row = dict(job=ref, title=self.title, state=state,
                   can_cancel=state == "running" and bool(self.waiting.get("cancelable")))
        if isinstance(self.waiting.get("progress"), (int, float)):
            row["progress"] = self.waiting["progress"]
        return row


class Turns:
    def __init__(self):
        self.workspace = None  # Set by the Studio that owns these turns: guards, hooks and commit evidence.
        self.scopes = commits.Scopes()  # Each conversation's scope root. Later phases narrow it here.
        self._lock = threading.RLock()
        self._entries = {}
        self._jobs = {}
        self._receipts = {}  # action identity -> the outcome of its receipt. An applied action never runs twice.
        self._undone = {}  # id(undo callable) -> (it, the records its action changed): what its Undo claims.
        self._listening = False

    def _snapshot(self):
        return records.snapshot(self.workspace) if self.workspace else None

    def root(self, context, conversation=None, snap=None):
        """The scope root Studio holds for this conversation."""
        return self.scopes.root(context, conversation, snap=snap if snap is not None else self._snapshot())

    def narrow(self, context, conversation, path, *, parent=None):
        """Narrow a conversation's scope root (for instance a subagent to one chapter). Never widens it.

        `parent`: a child conversation starts from its parent's root."""
        return self.scopes.narrow(context, conversation, path, snap=self._snapshot(), parent=parent)

    def offer_check(self, context, proposal, conversation=None):
        """A refusal for the model when the proposal claims a record outside the scope root, else None."""
        if not proposal.get("confirm") or not (proposal.get("execute") or proposal.get("render")):
            return None
        snap = self._snapshot()
        root = self.root(context, conversation, snap)
        claimed, _ = commits.claims(proposal, context, root, snap)
        return commits.offer_check(claimed, root, snap)

    def _put(self, kind, value):
        with self._lock:
            self._trim()
            key = secrets.token_urlsafe(24)
            self._entries[key] = time.monotonic(), kind, value
            return key

    def _trim(self):
        limit = time.monotonic() - TIMEOUT
        while self._entries and (len(self._entries) >= 128 or next(iter(self._entries.values()))[0] < limit):
            del self._entries[next(iter(self._entries))]
        for key, job in list(self._jobs.items()):
            if job.done and (job.done < limit or len(self._jobs) > 64):
                del self._jobs[key]
        while len(self._receipts) > 512:
            del self._receipts[next(iter(self._receipts))]
        while len(self._undone) > 256:
            del self._undone[next(iter(self._undone))]

    def _get(self, kind, key, *, consume=False):
        with self._lock:
            self._trim()
            if not isinstance(key, str) or key not in self._entries:
                raise expired(f"no live {kind}: expired, used or from before a restart")
            if self._entries[key][1] != kind:
                raise expired(f"a {self._entries[key][1]}, not a {kind}")
            return (self._entries.pop(key) if consume else self._entries[key])[2]

    def audio(self, data):
        with self._lock:
            if not isinstance(data, bytes):
                # A streaming handle holds a chapter's mixer, never a chapter-sized byte buffer.
                # Cycling through chapters must not evict the active approval or its first sample.
                from .mix_audio import Track

                if not isinstance(data, Track):
                    raise TypeError("Expected audio bytes or a chapter mix")
                streams = [k for k, (_, kind, v) in self._entries.items() if kind == "audio" and isinstance(v, Track)]
                for key in streams[:-8]:
                    del self._entries[key]
                return self._put("audio", data)
            previous = {k: len(v) for k, (_, kind, v) in self._entries.items() if kind == "audio" and isinstance(v, bytes)}
            size = sum(previous.values()) + len(data)
            for key, count in previous.items():
                if size <= 64 * 1024 * 1024:
                    break
                del self._entries[key]
                size -= count
            return self._put("audio", data)

    def read_audio(self, key):
        return self._get("audio", key)

    def _drop(self, key, exchange):
        # An audition or undo may also be suspended during discussion.
        for source in (exchange.card, exchange.paused.card if exchange.paused else {}):
            for field_name in ("token", "undo"):
                self._entries.pop(source.get(field_name), None)
        self._entries.pop(key, None)

    def check_session(self, key, session):
        """A live continuation must belong to the selected task, even within one document."""
        with self._lock:
            recording = self._get("turn", key).recording
            if (recording.id if recording and recording.id else "new") != session:
                raise expired(f"chat changed: turn in {recording.id if recording and recording.id else 'new'}, request in {session}")

    def history_from(self, context, key):
        """Carry conversation text only. Authorize the new request entirely from its own context."""
        with self._lock:
            exchange = self._get("turn", key)
            if not exchange.document or exchange.document != _document(context):
                raise expired(f"document changed: turn {exchange.document}, request {_document(context)}")
            if exchange.target == address(context):
                raise expired(f"history carried to the same selection {exchange.target}")
            self._drop(key, exchange)
            history = (exchange.state or {}).get("dialogue", ())
            out = dict(dialogue=memory.moved(history), editor_changed=True, selection_changed=True)
            if chain := (exchange.state or {}).get("_chain"):
                # The same conversation: its fixed tool list carries over. Nothing else does.
                out["_chain"] = chain
            return out

    def running_goal(self, key, mode=None):
        """Whether a live turn's goal may run another round by itself: active, in Autonomous mode.

        Checked before a goal round retires anything on the turn's card.
        """
        with self._lock:
            state = self._get("turn", key).state or {}
        goal = goals.load(state)
        from . import modes

        return bool(goal and goal["status"] == goals.ACTIVE and (mode or state.get("mode")) == modes.AUTONOMOUS)

    def previous(self, context, key, *, resume=False, history_only=False):
        if key is None:
            return None, None
        with self._lock:
            exchange = self._get("turn", key)
            target, state, card, paused = exchange.target, exchange.state, exchange.card, exchange.paused
            if resume and (not paused or context.get("dirty")):
                raise expired("nothing to resume" if not paused else "unsaved edits")
            if exchange.direct != bool(context.get("direct")):
                raise expired(f"Edit with AI changed: turn {exchange.direct}, request {bool(context.get('direct'))}")
            if target != address(context):
                # A successful add can select the newly produced clip. No other
                # selection inherits the old clip's preview or follow-up state.
                if not (target[0] == "project" and context.get("project") and context.get("clip") and state
                        and state.get("target") == context.get("clip") and
                        target == address(dict(context, clip=target[2]))):
                    raise expired(f"selection changed: turn {target}, request {address(context)}")
            if history_only:
                # A manual change may invalidate a draft, without ending the conversation.
                self._drop(key, exchange)
                return dict(dialogue=(state or {}).get("dialogue", ()), editor_changed=True, _refs=(state or {}).get("_refs", ())), None
            # As soon as a follow-up starts the old approval is invalid. Only
            # an uninterrupted discussion can bring an audition back for review.
            if state and state.get("setup_plugin"):
                # Keep the text-only retry and its original revision available,
                # but retire the one-use continuation on any follow-up.
                state = {k: v for k, v in state.items() if k not in ("advance", "setup_plugin")}
                created, kind, _ = self._entries[key]
                self._entries[key] = created, kind, replace(exchange, state={k: v for k, v in state.items() if k != "model_retry"}, card={}, paused=None)
            elif (paused or card.get("token") or card.get("canAdvance") or card.get("planReview")
                    or (state or {}).get("open_request")):
                del self._entries[key]
            if approval := card.get("token"):
                action = self._get("confirm", approval, consume=True)
                if card.get("audio") and not action.render:
                    paused = _Pause(card, action)
            elif card.get("undo"):
                paused = _Pause(card)
            return state, paused

    def resume(self, context, key):
        """Return an unchanged audition or receipt. This endpoint can never execute either."""
        with self._lock:
            state, paused = self.previous(context, key, resume=True)
            result = dict(paused.card)
            result.pop("refresh", None)
            if paused.approval:
                for sample in result["audio"]:
                    if sample["url"].startswith("/api/assistant/audio/"):
                        self.read_audio(sample["url"].rsplit("/", 1)[-1])
                action = replace(paused.approval, dialogue=(state or {}).get("dialogue", ()))
                result["token"] = self._put("confirm", action)
            else:
                # A receipt has a live undo. Keep its identity and original expiry.
                ticket = result["undo"]
                action = self._get("undo", ticket)
                created, kind, _ = self._entries[ticket]
                self._entries[ticket] = created, kind, replace(action, dialogue=(state or {}).get("dialogue", ()))
            return self._register(context, state, result, recording=action.recording)

    def dismiss(self, context, key):
        """The user dismissed a proposal. Retire its approval and tell the next turn it was declined."""
        with self._lock:
            exchange = self._get("turn", key)
            if exchange.target != address(context) or exchange.direct != bool(context.get("direct")):
                raise expired()
            card = exchange.card
            token = card.get("token")
            if not token or token not in self._entries or self._entries[token][1] != "confirm":
                # Already approved, retired or expired: there is nothing left to decline.
                raise expired()
            self._entries.pop(token, None)
            state = dict(drafts.retired(exchange.state) or {})
            state["dialogue"] = memory.with_outcome(state.get("dialogue", ()), "declined",
                                                    "The user dismissed this proposal. Nothing was applied.")
            goal, cont = None, False
            if goal := goals.load(state):
                # Declining answers the approval the goal was waiting for.
                goal, cont = goals.answered(goal, None, mode=state.get("mode"), event=self._event(exchange.recording))
                state["goal"] = goal
            # An earlier edit's Undo stays available; only this proposal is retired.
            card = {k: v for k, v in card.items() if k not in ("token", "canAdvance")}
            created, kind, _ = self._entries[key]
            self._entries[key] = created, kind, replace(exchange, state=state, card=card, paused=None)
        if exchange.recording:
            # A dismissed draft is not kept for a restart.
            exchange.recording.drop_draft()
        if exchange.recording and not exchange.recording.private:
            exchange.recording.event("approval/declined", title=str(card.get("title", ""))[:240])
            # The history snapshot carries the declined outcome across a restart.
            exchange.recording.event("turn/history", dialogue=memory.loggable(state["dialogue"]))
        return dict(dismissed=True, goal=goals.public(goal, cont=cont)) if goal else {"dismissed": True}

    def cancel_plan(self, context, key):
        """The user cancelled a proposed plan. Nothing ran; the next turn learns it was declined."""
        with self._lock:
            exchange = self._get("turn", key)
            if exchange.target != address(context) or exchange.direct != bool(context.get("direct")):
                raise expired()
            if not (exchange.state or {}).get("proposed_plan") or not exchange.card.get("planReview"):
                raise expired()
            state = {k: v for k, v in exchange.state.items() if k != "proposed_plan"}
            history = list(state.get("dialogue", ()))
            if history and history[-1].get("outcome") == "plan":
                history[-1] = dict(history[-1], outcome="declined", stage="plan cancelled by the user, nothing ran")
            state["dialogue"] = history
            card = {k: v for k, v in exchange.card.items() if k != "planReview"}
            created, kind, _ = self._entries[key]
            self._entries[key] = created, kind, replace(exchange, state=state, card=card)
        if exchange.recording and not exchange.recording.private:
            exchange.recording.event("plan/cancelled")
            exchange.recording.event("turn/history", dialogue=memory.loggable(state["dialogue"]))
        return {"cancelled": True}

    def advance(self, context, key, *, model=None):
        """Consume a pending preview, never an approval. Do not hold the lock while preparing it."""
        with self._lock:
            exchange = self._get("turn", key)
            state, card = exchange.state, exchange.card
            if context.get("dirty") or not card.get("canAdvance") or card.get("token"):
                raise expired()
            if model is not None and model not in state.get("model_retry", {}).get("choices", {}):
                raise expired()
            self.previous(context, key)
            prepare = state["model_retry"]["prepare"] if model else state["advance"]
        return prepare(context, state.get("dialogue", ()), model_name=model)

    def _register(self, target, state, result, paused=None, recording=None):
        if paused:
            result["resume"] = "preview" if paused.approval else "undo"
        card = dict(result) if any(result.get(k) for k in ("token", "undo", "canAdvance", "planReview")) else {}
        history = (state or {}).get("dialogue", ())
        bound = (state or {}).get("_refs") or (history and history[-1].get("selection_only"))
        document = None if bound else _document(target)
        result["turn"] = self._put("turn", _Exchange(address(target), state, bool(target.get("direct")),
                                                    card, paused, document, recording))
        return result

    def present(self, context, proposal, *, scope, used="rules", model="", dialogue=(), paused=None, refs=(), undone=False,
                recording=None, prompt="", budget=None, receipt=None, root=None, activity_summary=None):
        """Render and register one turn. A second or later confirmation has its own one-use ticket.

        `receipt` is (changed subjects, changed record paths, own undo) after an approved action applied.
        `scope` None: the card's scope line comes from the subjects Studio computed for it (commits.where).
        `root`: the root an approved action ran in. A further confirmation it returns (a rendered preview's
        Apply) stays inside it, whatever the conversation now holds.
        `activity_summary`: the turn's live activity summary (activity.Run.summary), shown on the card and saved with it.
        """
        snap = claimed = None
        held = root
        root = None
        if proposal.get("confirm") and (proposal.get("render") or proposal.get("execute")):
            # Studio computes what the card claims, and refuses a claim outside the scope root before any card.
            snap = self._snapshot()
            root = held or self.root(context, ((proposal.get("state") or {}).get("_chain")), snap)
            claimed, shown = commits.claims(proposal, context, root, snap)
            if refusal := commits.offer_check(claimed, root, snap):
                proposal = self._refused(context, proposal, refusal)
            elif shown:
                proposal = dict(proposal, subjects=shown)
        if scope is None:
            scope = commits.where(proposal.get("subjects"), context.get("lang") == "zh")
        if receipt is not None:
            changed, paths, own = receipt
            if changed:
                proposal = dict(proposal, changed=changed)
            if callable(own):
                self._undone[id(own)] = own, tuple(paths)
        target = dict(context)
        if proposal.get("createdChapter"):
            target = dict(book=book_project.OWN, chapter=proposal["createdChapter"], enhance="auto")
        elif proposal.get("openChapter") and context.get("book"):
            target = dict(book=context["book"], chapter=proposal["openChapter"], enhance="auto")
        elif proposal.get("project") and proposal["project"] != target.get("project"):
            target = dict(project=proposal["project"])
        if target != context and recording and (proposal.get("confirm") or proposal.get("undo")):
            # An approved workflow can create a new destination with its own
            # next step. Only that step belongs in the destination's chat.
            target["workspace"] = "timeline" if target.get("project") else "script"
            recording, _ = recording.store.bind("new", target, attachments=bool(refs))
            dialogue = ()
        state = proposal.get("state")
        if refs:
            state = dict(state or {}, _refs=refs)
        result = dict(scope=scope, used=used)
        if state and state.get("setup_plugin") and callable(state.get("advance")) and not proposal.get("confirm"):
            result.update(canAdvance=True, setupPlugin=state["setup_plugin"])
            if retry := state.get("model_retry"):
                result["modelAlternatives"] = [dict(name=name, label=label) for name, label in retry["choices"].items()]
        if state and state.get("step_revision"):
            result["canReviseStep"] = True
        if proposal.get("remaining"):
            result["remaining"] = proposal["remaining"]
            if state and callable(state.get("advance")) and not proposal.get("confirm"):
                result["canAdvance"] = True
        if model:
            result["model"] = model
        result.update({k: proposal[k] for k in PUBLIC if k in proposal})
        if activity_summary:
            result["activity"] = activity_summary
        source = {k: result[k] for k in ("scope", "used", "model") if k in result}
        # Carry only bounded text through render, apply and undo. Each stage
        # must provide its own revision, target, authorization and callbacks.
        if dialogue:
            facts = {k: value for k in ("title", "detail", "warning") if (value := evidence_text(result.get(k), 420))}
            if result.get("details"):
                facts["checks"] = [value for x in result["details"][:4] if (value := evidence_text(x, 120))]
            if result.get("changed"):
                # Studio's evidence of what the approved action changed, not the tool's description.
                facts["changed"] = result["changed"][:commits.MAX_FACTS]
            history = memory.with_result(dialogue, facts, pending=bool(proposal.get("confirm")),
                                         undone=undone, reversible=bool(proposal.get("undo")))
            state = dict(state or {}, dialogue=history)
        if result.get("audio") and proposal.get("confirm") and not proposal.get("render"):
            # The next question may be about this preview even after an aside.
            # Do not share callbacks, media URLs or approval handles with the model.
            preview = {k: value for k in ("action", "title", "detail") if (value := evidence_text(result.get(k), 320))}
            if check := proposal.get("mix_check"):
                preview["mix_check"] = check
            summary, items = preview_index(result, proposal.get("auditions"), target.get("lang") == "zh")
            if items:
                preview["preview_items"] = summary
            state = dict(state or {}, active_preview=preview, preview_items=items)
        for kind, field_name in [("confirm", "token"), ("undo", "undo")]:
            if kind == "confirm":
                call = proposal.get("render") or proposal.get("execute")
                if not call or not proposal.get("confirm"):
                    continue
                result["confirm"] = proposal["confirm"]
            else:
                call = proposal.get("undo")
                if not call:
                    continue
            render = kind == "confirm" and bool(proposal.get("render"))
            choices = None
            if kind == "confirm" and not render and result.get("audio") and isinstance(proposal.get("auditions"), Auditions):
                choices = proposal["auditions"]
                result["auditions"] = choices.menu()
            label = proposal.get("confirm") if kind == "confirm" else ("撤销" if target.get("lang") == "zh" else "Undo")
            carry = {k: (state or {})[k] for k in CARRY if k in (state or {})}
            if kind == "confirm":
                guarded = dict(root=root, claims=tuple(claimed), prior_undo=proposal.get("undo"),
                               revise=proposal.get("_revise") if render else None,
                               effects=commits.declared(proposal))
                if guarded["effects"]:
                    result["effect_kinds"] = list(guarded["effects"])
            else:
                # An Undo may change back exactly what its action changed; one from before receipts, its root.
                if snap is None:
                    snap = self._snapshot()
                undo_root = root or held or self.root(context, (proposal.get("state") or {}).get("_chain"), snap)
                known = self._undone.get(id(call))
                earlier = known[1] if known and known[0] is call else None
                guarded = dict(root=undo_root, claims=tuple(commits.claims(proposal, context, undo_root, snap, earlier=earlier)[0]
                                                            if earlier is not None else (commits.Claim(undo_root.path, within=True),)))
            action = _Action(target, source, call, render, (state or {}).get("dialogue", ()), choices, refs, recording, label,
                             carry=carry, budget=budget, verified=budget is not None, **guarded)
            result[field_name] = self._put(kind, action)
        if recording:
            recording.append(prompt, result)
            # Model-visible means logged: the history the next turn's model will see.
            if recording.private:
                recording.boundary()
            elif state and "dialogue" in state:
                recording.event("turn/history", dialogue=memory.loggable(state["dialogue"]))
            _keep_draft(recording, target, state)
        offered = [self._entries[result[name]][2] for name in ("token", "undo") if result.get(name) in self._entries]
        registered = self._register(target, state, result, paused if proposal.get("discussion") else None, recording)
        for action in offered:
            if isinstance(action, _Action):
                action.origin.update(turn=registered["turn"], chain=(state or {}).get("_chain"))
        return registered

    def card(self, key):
        """The public card of a live turn, for checks that must not retire its approval."""
        return dict(self._get("turn", key).card)

    @staticmethod
    def _refused(context, proposal, refusal):
        """The card for a proposal refused before approval: Studio's reason, no ticket."""
        zh = context.get("lang") == "zh"
        public = refusal.public()
        state = dict(drafts.retired(proposal.get("state")) or {})
        if state.get("dialogue"):
            facts = {k: public[k] for k in ("code", "scope", "outside") if k in public}
            state["dialogue"] = memory.with_outcome(state["dialogue"], "refused", public["reason"], facts,
                                                    stage="proposal refused before approval, nothing changed")
        card = dict(action="clarify", title="超出此对话的范围" if zh else "Outside this conversation's scope",
                    detail="此方案会更改此对话范围之外的内容。未做任何更改。" if zh else public["reason"], state=state)
        if proposal.get("undo"):
            card["undo"] = proposal["undo"]  # An earlier stage's Undo stays available.
        return card

    def _idle(self):
        if self._listening or any(not j.finished.is_set() for j in self._jobs.values()):
            raise Busy(409, "Another assistant action is in progress. Try again once it finishes.")

    def audition(self, context, key, index):
        """Read a different audition, keeping the exact approval and undo tickets in place."""
        with self._lock:
            self._idle()
            exchange = self._get("turn", key)
            card = exchange.card
            action = self._get("confirm", card.get("token"))
            if (context.get("dirty") or context.get("unsaved") or exchange.target != address(context)
                    or exchange.direct != bool(context.get("direct")) or not action.auditions):
                raise expired()
            self._listening = True
        try:
            audio = action.auditions.listen(index)
            with self._lock:
                # A follow-up may have superseded this draft during rendering.
                if self._get("confirm", card["token"]) is not action:
                    raise expired()
            return dict(audio=audio)
        except (ValueError, OSError, RuntimeError, KeyError, ProjectNotFound):
            raise expired() from None
        finally:
            with self._lock:
                self._listening = False

    def start(self, token, *, undo=False, autonomous=False):
        with self._lock:
            self._idle()
            # A ticket is single use. The receipt covers the action itself, whatever ticket presents it.
            action = self._get("undo" if undo else "confirm", token, consume=True)
            if self._receipts.get(action.ident) in AFTER_EFFECT:
                raise HTTPException(409, "This approved action already ran. Read the saved state before asking again.")
            self._receipts[action.ident] = "running"
            context, source, render = action.target, action.source, action.render
            key = secrets.token_urlsafe(24)
            zh = context.get("lang") == "zh"
            job = _Job(dict(**source, job=key, cancelable=render, title="正在处理" if zh else "Working",
                            detail="正在本机处理已批准的操作。" if zh else "Running the approved action locally."))
            job.target, job.title = address(context), action.prompt[:120]
            job.session = action.recording.id if action.recording else None
            job.chain = action.origin.get("chain")
            self._jobs[key] = job
            # The approval is spent. A follow-up from its card continues the conversation while the job runs.
            # Not logged: a restart reconciles an unfinished action from its receipt.
            self._note(action, "running", "The approved action is running.", log=False, undo=undo)
        if action.recording and not undo:
            # The approval is spent: the draft it covered is no longer pending anywhere.
            action.recording.drop_draft()

        kind = "undo" if undo else "render" if render else "apply"
        # The job's live activity, keyed like its poll. Followed from its turn's session; never a cancel of its own.
        run = activity.HUB.start(key, kind="job", session=job.session, title=job.title or None)
        threading.Thread(target=self._job, args=(run, action, job, key, kind, autonomous), name="studio-assistant",
                         daemon=True).start()
        job.finished.wait(0.12)
        return self.poll(key)

    def _job(self, run, action, job, key, kind, autonomous=False):
        """The job thread: the approved action as one step of its live activity run, ended by its real outcome.

        Only a private render can be cancelled; an apply or undo always runs to its end once started.
        """
        status, reply, error = "failed", None, None
        _waiting.set(job.waiting)  # this thread's own context
        try:
            with activity.running(run), activity.step("job", kind, label=kind.capitalize(), cancelable=kind == "render") as step:
                self._run(action, job, key, kind, autonomous)
                # The step shows the receipt's outcome, never the transport's: an action whose result could not be
                # verified is unknown even when its thread returned normally (docs/design/LIVE_ACTIVITY.md, Outcomes).
                if job.failure is not None and job.cancelled.is_set():
                    step.outcome("interrupted", code=job.outcome or None)
                elif job.failure is not None or job.outcome not in (None, "ok", "applied"):
                    step.outcome(STEP_OUTCOME.get(job.outcome, "failed"), code=job.outcome or None)
            if job.failure is not None:
                status = "cancelled" if job.cancelled.is_set() else "failed"
                error = job.failure.detail if isinstance(job.failure.detail, str) else None
            else:
                status = "completed"
                try:
                    reply = jsonable_encoder(job.answer)
                except (TypeError, ValueError):
                    reply = None
        finally:
            run.finish(status, reply=reply, error=error if status == "failed" else None)

    def _run(self, action, job, key, kind, autonomous=False):
        """Run one approved action under a receipt and report the outcome the evidence shows."""
        context, source, recording = action.target, action.source, action.recording
        zh = context.get("lang") == "zh"
        log = (lambda effect: recording.event("action/effect", action=key, **effect.public())) if recording else None
        receipt = commits.Receipt(self.workspace, action.root, action.claims, kind=kind, ident=key,
                                  effects=action.effects, log=log)
        if recording:
            # Logged before anything runs: a restart reconciles a receipt that has no outcome.
            recording.event("action/started", action=key, kind=kind, title=action.prompt[:240], prompt=action.prompt[:600],
                            receipt=receipt.public())
        event = dict(workspace=str(self.workspace) if self.workspace else None, session_id=getattr(recording, "id", None),
                     studio_workspace=context.get("workspace"), tool_name="studio_" + kind,
                     tool_input=dict(request=action.prompt[:600]))

        def finish(outcome, detail="", facts=None, stage=None):
            job.outcome, job.changed = outcome, tuple((facts or {}).get("changed", ()))
            if job.answer is not None:
                # The card reports its own receipt: rendered for a private render (nothing saved changed), else
                # applied or unknown.
                job.answer["outcome"] = "rendered" if outcome == "ok" else outcome
            with self._lock:
                self._receipts[action.ident] = outcome
            if outcome == "unknown":
                self._unverified(job, self._event(recording))
            if recording:
                recording.event("action/finished", action=key, outcome=outcome, **(facts or {}))
            if outcome not in ("ok", "applied"):
                self._note(action, outcome, detail, facts, stage=stage, undo=kind == "undo")

        if action.verified and self.workspace and receipt.before is None:
            # Fail closed: without the saved state Studio cannot hold the action to its card. It does not run.
            job.failure = HTTPException(409, "Studio could not read the saved project to check this action, so it did "
                                             "not run. Nothing changed. Try again." if not zh else
                                        "无法读取已保存的项目来检查此操作，因此未执行，未做任何更改。请重试。")
            finish("refused", UNVERIFIABLE, dict(code="unverifiable"))
            job.done = time.monotonic()
            job.finished.set()
            return
        evidence = ledger = None
        try:
            with receipt.watch():
                # A user hook or added check can still refuse the approved action before it runs.
                if (verdict := guards.run("before_action", event, recording=recording)).block:
                    raise HTTPException(409, verdict.block)
                if action.refs and kind != "undo":
                    self.resolve_refs(action.refs)
                # The assistant's approved work is charged and reported; only the hard limits can still refuse it.
                # Actions forms and outside agents' proposals carry no budget and are never charged or refused.
                ledger = budgets.ledger(action.budget, self.workspace or ".") if action.budget else None
                # A render the model started without a click is not approved work: soft budgets refuse and stop it.
                with (budgets.using(ledger, approved=not autonomous, recording=recording) if ledger
                      else contextlib.nullcontext()):
                    response = action.call(job.cancelled) if kind == "render" else action.call()
            response = self._carried(action, response)
            evidence = receipt.evidence()
            # Its own Undo, if it made one. After an undo, or beside an earlier stage, an Undo is an earlier action's.
            own = response.get("undo") if kind != "undo" and response.get("undo") is not action.prior_undo else None
            if evidence is not None and (outside := receipt.outside(evidence)):
                self._outside(action, job, receipt, evidence, outside, own, finish)
                return
            changes = evidence.changes if evidence else ()
            job.answer = self.present(context, response, dialogue=action.dialogue, undone=kind == "undo",
                                      refs=() if kind == "undo" else action.refs, recording=recording, prompt=action.prompt,
                                      budget=action.budget, receipt=(receipt.subjects(changes), [c.path for c in changes], own),
                                      root=action.root if kind != "undo" else None, **source)
            if ledger and (usage := ledger.usage()):
                job.answer["usage"] = usage
            if action.verified and self.workspace and evidence is None:
                # It ran, but Studio cannot read what it changed: never reported as applied.
                job.answer["warning"] = ("无法读取已保存的状态，此操作更改了什么未知。继续前请先检查。" if zh else
                                         "Studio could not read the saved state afterwards, so what this action changed "
                                         "is unknown. Check it before continuing.")
                finish("unknown", results._GENERIC[results.UNKNOWN])
            elif evidence is not None and evidence.uncertain and not changes and not evidence.effects:
                # It returned, but a declared area could not be read whole: Studio cannot show it saved nothing.
                facts = commits.facts(receipt, (), uncertain=evidence.uncertain)
                job.answer["effects"] = facts["effects"]
                job.answer["warning"] = ("无法完整检查此操作可能影响的位置，是否保存了内容未知。继续前请先检查。" if zh else
                                         "Studio could not fully check where this action may have saved files, so "
                                         "whether it saved anything is unknown. Check it before continuing.")
                finish("unknown", results._GENERIC[results.UNKNOWN], facts)
            else:
                effects = evidence.effects if evidence else ()
                if effects:
                    job.answer["effects"] = [e.public() for e in effects[:commits.MAX_FACTS]]
                # A render whose effects reached outside records saved something: it is applied, not private.
                private = kind == "render" and not changes and not effects
                finish("ok" if private else "applied",
                       facts=commits.facts(receipt, changes, effects=effects) if evidence else None)
            summary = {k: response[k] for k in ("action", "title", "detail") if isinstance(response.get(k), str)}
            done = guards.run("after_action", dict(event, kind=kind, tool_response=summary,
                                                   exported="export" in str(response.get("action", ""))),
                              recording=recording)
            self.add_context(job.answer.get("turn"), done.context)
        except Exception as ex:  # noqa: BLE001 - every outcome is decided from evidence, then reported
            if evidence is None:
                evidence = receipt.evidence()
            problem = results.from_exception(ex).public()
            public = problem.get("reason", "")
            if evidence is None or evidence.changed:
                # Something was saved before it stopped, or Studio cannot tell: never "nothing ran".
                changes = evidence.changes if evidence else ()
                facts = commits.facts(receipt, changes, effects=evidence.effects if evidence else (),
                                      uncertain=evidence.uncertain if evidence else ())
                named = commits.describe([*facts.get("changed", ()), *facts.get("effects", ())], zh)
                job.failure = HTTPException(409, ("操作在保存了部分更改后停止：" + "；".join(named) + "。请先检查这些内容再重试。")
                                            if zh and named else
                                            ("The action stopped after saving changes to " + "; ".join(named)
                                             + ". Check them before trying again.") if named else
                                            "The action stopped. Check the saved state before trying again.")
                if not isinstance(ex, _REFUSALS):
                    print(f"Assistant action stopped ({type(ex).__name__}).", flush=True)
                finish("unknown", STOPPED_AFTER_CHANGES if named else results._GENERIC[results.UNKNOWN], facts)
            elif (kind == "render" and problem.get("code") == "worker_error" and problem.get("worker")
                  and not job.cancelled.is_set()):
                # A failed private step is not a refusal. Preserve its receipt and structured evidence
                # even if the model cannot revise or the selection changes during recovery.
                job.failure = HTTPException(409, public)
                finish("failed", public, dict(problem=problem))
                if (action.verified and action.revise and not evidence.concurrent
                        and problem["worker"]["code"] in ("invalid", "unsupported", "out_of_memory")):
                    self._revise(action, job, problem, ledger)
            elif isinstance(ex, _REFUSALS):
                # A host check said no. The user's card keeps the host's sentence; the model gets the public one.
                job.failure = HTTPException(ex.status_code, ex.detail) if isinstance(ex, HTTPException) else HTTPException(409, str(ex))
                finish("refused", " ".join(filter(None, [public, "Nothing changed."])))
            else:
                # Plugin exceptions can contain user audio paths or private transcripts.
                print(f"Assistant action stopped ({type(ex).__name__}).", flush=True)
                job.failure = HTTPException(500, "The action stopped. Nothing was changed. Check the source, the model "
                                                 "and the available disk space.")
                finish("failed", " ".join(filter(None, [public, "Nothing changed."])))
        finally:
            job.done = time.monotonic()
            job.finished.set()

    def _revise(self, action, job, problem, ledger):
        """Return a fresh proposal for approval. Never reuse the spent ticket or retry an apply."""
        try:
            with cancellation.using(job.cancelled), budgets.using(ledger, recording=action.recording):
                if action.refs:
                    self.resolve_refs(action.refs)
                answer = action.revise(problem, action)
            if not answer or job.cancelled.is_set():
                return
            if ledger and (usage := ledger.usage()):
                answer["usage"] = usage
            job.answer, job.failure = answer, None
        except cancellation.Stopped:
            return
        except Exception as exc:  # the original failure remains authoritative if planning breaks
            print(f"Assistant recovery stopped ({type(exc).__name__}).", flush=True)

    def _outside(self, action, job, receipt, evidence, outside, own, finish):
        """The action changed a record its card did not claim, or one outside the scope root: undo it and refuse."""
        zh = action.target.get("lang") == "zh"
        undone = False
        if callable(own):
            try:
                own()
                undone = True
            except Exception:  # noqa: BLE001 - the evidence below decides what is left
                undone = False
        left = receipt.left_changed(evidence.changes) if undone else list(evidence.changes)
        # Undo restores records; whether the effects outside records went with them is checked, never assumed.
        kept = receipt.effects_left(evidence)
        facts = commits.facts(receipt, left, outside, effects=kept)
        if not left and not kept:
            detail = ("This action changed records outside what was approved, so Studio undid it. Nothing changed. "
                      "Propose a change whose card names every record it changes, inside this conversation's scope.")
            job.failure = HTTPException(409, "此操作更改了未经批准的内容，已撤销，未保留任何更改。" if zh else
                                        "This action changed records outside what was approved, so it was undone. Nothing was kept.")
            finish("refused", detail, dict(facts, code="outside_approval"),
                   stage="approved action changed records outside its approval and was undone, nothing changed")
            return
        named = commits.describe([*facts.get("changed", ()), *facts.get("effects", ())], zh)
        job.failure = HTTPException(409, ("此操作更改了未经批准的内容，且无法撤销：" + "；".join(named) + "。请检查这些内容。") if zh else
                                    ("This action changed records outside what was approved and could not be undone: "
                                     + "; ".join(named) + ". Check them."))
        finish("unknown", "The action changed records outside what was approved and could not be undone. "
               "Read the saved state before repeating anything.", dict(facts, code="outside_approval"))

    def _unverified(self, job, event):
        """What an approved action saved is unknown: a goal its result resumed waits for the user to check instead."""
        answer = job.answer
        if not isinstance(answer, dict) or not isinstance(answer.get("goal"), dict):
            return
        with self._lock:
            key = answer.get("turn")
            entry = self._entries.get(key) if isinstance(key, str) else None
            exchange = entry[2] if entry is not None and entry[1] == "turn" else None
            goal = goals.load(exchange.state if exchange is not None else answer.get("state"))
            if goal is None:
                return
            goal = goals.unverified(goal, event=event)
            if exchange is not None:
                self._entries[key] = entry[0], entry[1], replace(exchange, state=dict(exchange.state or {}, goal=goal))
        answer["goal"] = goals.public(goal, cont=False)

    @staticmethod
    def _event(recording):
        return recording.event if recording is not None and not recording.private else None

    def _carried(self, action, response):
        """The conversation continues after the approved action: its chain, mode, stages and goal.

        A goal paused for this approval is answered now; it resumes unless the result asks again.
        """
        if not isinstance(response, dict) or not action.carry:
            return response
        state = dict(response.get("state") or {})
        for key, value in action.carry.items():
            state.setdefault(key, value)
        response = dict(response, state=state)
        if goal := goals.load(state):
            goal, cont = goals.answered(goal, response, mode=state.get("mode"), event=self._event(action.recording))
            state["goal"] = goal
            response["goal"] = goals.public(goal, cont=cont)
        return response

    def goal_control(self, context, key, command):
        """The user's pause, resume or stop of the conversation's goal, from its turn. Never an approval."""
        with self._lock:
            exchange = self._get("turn", key)
            if exchange.target != address(context) or exchange.direct != bool(context.get("direct")):
                raise expired()
            goal = goals.load(exchange.state)
            if goal is None:
                raise expired()
            token = exchange.card.get("token")
            waiting = bool(token and token in self._entries) or bool(exchange.card.get("planReview"))
            try:
                goal, cont = goals.control(goal, command, mode=exchange.state.get("mode"), waiting=waiting,
                                           event=self._event(exchange.recording))
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            state = dict(exchange.state, goal=goal)
            if command == "stop":
                state[goals.USER_STOPPED] = True  # Until the user starts a goal again.
            elif command == "resume":
                state.pop(goals.USER_STOPPED, None)
            created, kind, _ = self._entries[key]
            self._entries[key] = created, kind, replace(exchange, state=state)
        return dict(goal=goals.public(goal, cont=cont))

    def held_goal(self, key):
        """The goal the user paused or stopped on this turn, if they did; a round that ran meanwhile keeps it."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry[1] != "turn":
                return None, False
            state = entry[2].state or {}
        goal = goals.load(state)
        return (goal if goals.held_by_user(goal) else None), bool(state.get(goals.USER_STOPPED))

    def add_context(self, key, notes):
        """Context from the user's hooks for the turn that follows this one. Never an approval."""
        notes = [note for note in notes if isinstance(note, str) and note.strip()]
        if not notes:
            return
        with self._lock:
            if key not in self._entries:
                return
            created, kind, exchange = self._entries[key]
            state = dict(exchange.state or {})
            state["hook_context"] = [*state.get("hook_context", ()), *notes][-8:]
            self._entries[key] = created, kind, replace(exchange, state=state)

    def _note(self, action, outcome, detail, facts=None, *, log=True, stage=None, undo=False):
        """Give the proposal's turn the outcome, so a follow-up continues the conversation and the model knows.

        The consumed approval is dropped from that turn; a new proposal needs a new approval.
        """
        with self._lock:
            key = action.origin.get("turn")
            if key not in self._entries:
                return
            created, kind, exchange = self._entries[key]
            # The approval is spent: nothing of this draft is pending any more.
            state = dict(drafts.retired(exchange.state) or {})
            state["dialogue"] = memory.with_outcome(state.get("dialogue", ()), outcome, detail, facts, stage=stage, undo=undo)
            card = {k: v for k, v in exchange.card.items() if k not in ("token", "undo")}
            self._entries[key] = created, kind, replace(exchange, state=state, card=card, paused=None)
        if log and action.recording and not action.recording.private:
            action.recording.event("turn/history", dialogue=memory.loggable(state["dialogue"]))

    def running(self):
        """Keys of approved actions still running in this process."""
        with self._lock:
            return {key for key, job in self._jobs.items() if not job.finished.is_set()}

    def jobs_for(self, context, session=None, chain=None):
        """This conversation's assistant jobs, oldest first, with public references job1, job2…

        A job belongs to the conversation that proposed it: the same chain of turns, or the same saved chat.
        """
        target = address(context)
        with self._lock:
            mine = [job for job in self._jobs.values()
                    if job.target == target and ((chain is not None and job.chain == chain)
                                                 or (session is not None and job.session == session))]
        mine.sort(key=lambda job: job.created)
        return [(f"job{i}", job) for i, job in enumerate(mine, 1)]

    def cancel_for(self, context, session, ref, chain=None):
        """Stop one running, cancellable job of this conversation. Never approves, applies or undoes."""
        job = dict(self.jobs_for(context, session, chain)).get(ref)
        if job is None:
            return None
        if job.finished.is_set() or not job.waiting.get("cancelable"):
            return False
        job.cancelled.set()
        return True

    def poll(self, key, *, cancel=False):
        with self._lock:
            self._trim()
            if key not in self._jobs:
                raise expired()
            job = self._jobs[key]
        if not job.finished.is_set():
            if cancel and job.waiting["cancelable"]:
                job.cancelled.set()
            return dict(job.waiting)  # a copy: the job thread may be writing its progress
        if job.failure:
            raise Failed(job.failure.status_code, job.failure.detail, job.outcome or "failed", job.changed)
        return job.answer

    def close(self):
        with self._lock:
            active = [j for j in self._jobs.values() if not j.finished.is_set()]
        for job in active:
            if job.waiting["cancelable"]:
                job.cancelled.set()
            job.finished.wait(10)
