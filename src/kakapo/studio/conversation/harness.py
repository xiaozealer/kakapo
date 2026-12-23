"""Run a small, bounded PocketFlow graph per request: one loop, one recovery path.

Every model call ends in a result that goes back to the model, which decides
the next step. Reads always run and report the current saved state. A read the
model already saw, repeated with an identical result, comes back compactly as
unchanged and counts toward the turn's limits. A limit is itself a result: the
model sees it and answers in words. A proposal suspends at the user's approval.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from pocketflow import Flow, Node

from kakapo import activity, budgets, cancellation
from kakapo.action_schema import ToolError
from kakapo.project.model import ProjectError

from . import agent, memory, planning, results
from .context_pages import Incomplete
from .feedback import MAX_FAILURES as MAX_FAILURES
from .feedback import Limits

# Count executed reads, including unchanged repeats. A multi-read may cross the
# soft text budget by one complete observation, never by an unbounded batch.
MAX_READS = 64
MAX_OBSERVATION_CHARS = 96000  # for a model that declares no context window
OBSERVATION_SHARE = .5


def observation_chars():
    """Characters of observations one turn may gather: a share of the selected model's declared context window."""
    return memory.context_chars(OBSERVATION_SHARE, MAX_OBSERVATION_CHARS)

_UNCHANGED = "Same result as your earlier identical call. Nothing it reads has changed since."
_READ_LIMIT = results.ToolResult(results.INTERRUPTED, "read_limit", "Not run. The read limit for this turn was reached.")
_NOT_RUN = ("Not run. A call after a read in the same message waits for that read's result. "
            "Check the new data and call it again if it still fits.")


# A tool result's status as the outcome of its live activity step (activity.py). Nothing ran for invalid or refused.
_OUTCOMES = {results.OK: "ok", results.INVALID: "refused", results.REFUSED: "refused", results.FAILED: "failed",
             results.UNKNOWN: "failed", results.INTERRUPTED: "interrupted"}
# Keys of the result envelope, not the data a tool returned.
_ENVELOPE = frozenset({"status", "code", "reason", "source", "query", "label", "helper", "hook_context", "unchanged"})


def shape(facts):
    """A short, tool-independent count of what a result returned: `N items` for its one list, `N lines` for its
    one multi-line text. None otherwise. Fixed forms, so a client can localise them."""
    if isinstance(facts, dict):
        values = [v for k, v in facts.items() if k not in _ENVELOPE]
        lists = [v for v in values if isinstance(v, (list, tuple))]
        if len(lists) == 1 and (lists[0] or len(values) == 1):  # an empty list beside other data says nothing
            facts = lists[0]
        elif not lists and len(texts := [v for v in values if isinstance(v, str) and "\n" in v.strip()]) == 1:
            facts = texts[0]
        else:
            return None
    if isinstance(facts, (list, tuple)):
        return f"{len(facts)} item" if len(facts) == 1 else f"{len(facts)} items"
    if isinstance(facts, str) and facts.strip():
        n = facts.strip().count("\n") + 1
        return f"{n} line" if n == 1 else f"{n} lines"
    return None


def report(step, facts):
    """End a live activity step with the outcome its result states: status, error code and a generic count."""
    status = facts.get("status") if isinstance(facts, dict) else None
    status = status if status in results.STATUSES else results.OK
    if status == results.OK:
        step.outcome("ok", detail=shape(facts))
    else:
        step.outcome(_OUTCOMES[status], code=facts.get("code") if isinstance(facts.get("code"), str) else None)


def _write(director, frame, evidence):
    """The model answers in words: a `write` step of the live activity."""
    with activity.step("model", "write"):
        return agent.write(director, frame, evidence=evidence)


def call(query):
    """The model's own call for a read, in the vocabulary of its tools."""
    if isinstance(query, agent.Inspection):
        return dict(query.step)
    name = "find" if isinstance(query, agent.Find) else "excerpt" if isinstance(query, agent.Excerpt) else "lookup"
    return dict(helper=name, arguments=query.model_dump(exclude_defaults=isinstance(query, agent.Lookup)))


@dataclass
class _Turn:
    director: object
    tools: agent.Interface
    frame: dict
    read: Callable
    reads: int = 0
    shown: dict[str, str] = field(default_factory=dict)  # read call -> the result the model last saw for it
    pending: tuple[agent.Query, ...] = ()
    deferred: list[dict] = field(default_factory=list)  # calls after a read in the same message
    decision: object = None
    limits: Limits = field(default_factory=Limits)
    failed: set[str] = field(default_factory=set)
    final: bool = False
    stopped: dict | None = None
    steer: bool = False  # the user's turn, not a subagent's: messages sent while it works reach its next decision
    retry: int = 0  # decisions in a row that went back to the model refused

    def close_reads(self):
        self.final = True
        self.tools = self.tools.without_reads()
        self.frame["evidence"] = {"status": "Use the available observations. No more lookups."}

    def at_limit(self):
        return (self.reads >= MAX_READS
                or len(agent.data(self.frame.get("observations", []))) >= observation_chars())

    def _transcript(self, result, calls):
        self.frame.setdefault("rejected", []).append(
            dict(result, calls=calls, after_reads=len(self.frame.get("observations", ()))))

    def stop(self, result):
        """End tool use for this turn. The limit is a result; the model answers in words next."""
        if self.stopped is None:
            self.stopped = results.ToolResult(results.REFUSED, "turn_limit", (
                "This turn reached its limit of failed or repeated calls. Nothing more will run. "
                "Say what was done, what failed and what remains."), dict(last=result.get("code", ""))).public()

    def progress(self, key):
        """Count a call that made no progress. A second identical one ends the turn."""
        if key in self.failed or not self.limits.take():
            return False
        self.failed.add(key)
        return True

    def record(self, result, calls):
        """Return one failed call to the model, paired with its own calls. Limits apply."""
        self._transcript(result, calls)
        if not self.progress(agent.data([calls, result.get("code")])):
            self.stop(result)

    def observe(self, query, result):
        """A read's current result. An identical repeat of what the model saw comes back compactly."""
        key = query.model_dump_json()
        seen = agent.data(result)
        self.reads += 1
        if self.shown.get(key) != seen:
            self.shown[key] = seen
            return result
        compact = results.ToolResult(results.OK, "unchanged", _UNCHANGED).public(
            query=result.get("query"), source=result.get("source"), unchanged=True)
        if not self.progress(agent.data([call(query), "unchanged"])):
            self.stop(compact)
        return compact


class _Decide(Node):
    def prep(self, turn):
        if turn.steer and (run := activity.current()) is not None and (updates := run.take_inputs()):
            # Messages the user sent while the turn works, in the order sent. The model sees them from this decision on.
            turn.frame.setdefault("user_updates", []).extend(updates)
        attempt = turn.retry + 1 if turn.retry else None
        return turn.director, turn.tools, turn.frame, turn.limits, turn.stopped, attempt

    def exec(self, args):
        cancellation.checkpoint()
        director, tools, frame, limits, stopped, attempt = args
        if stopped:
            return _write(director, frame, stopped)
        if not limits.decide():
            # The turn has used its decisions. The model answers in words with what it has.
            return _write(director, frame, results.ToolResult(
                results.REFUSED, "turn_limit", "The step limit for this request was reached. Nothing more will run. "
                "Say what was done and what remains.").public())
        if not budgets.allow("decisions"):
            # The conversation's model-decision budget is used up (Settings › AI › Assistant limits).
            return _write(director, frame, results.ToolResult(
                results.REFUSED, "budget_exceeded", "This conversation's budget of model decisions is used up. Nothing more "
                "will run. Say what was done and what remains, and that the limit can be raised in Settings.").public())
        budgets.charge("decisions", 1)
        with activity.step("model", "decide", attempt=attempt) as step:
            try:
                decision = agent.decide(director, tools, frame)
            except agent.Rejected as refusal:
                step.outcome("refused", code=refusal.attempt.get("code"))
                return refusal
            except planning.InvalidArguments as error:
                if not tools.planner:
                    raise
                step.outcome("refused", code=results.from_exception(error).code)
                return error
        return decision

    def post(self, turn, _, decision):
        if isinstance(decision, agent.Rejected):
            attempt = dict(decision.attempt)
            turn.record(attempt, attempt.pop("calls", []))
            turn.retry += 1
            return "again"
        if isinstance(decision, planning.InvalidArguments):
            turn.record(results.from_exception(decision).public(), decision.calls)
            turn.retry += 1
            return "again"
        turn.retry = 0
        # A read sent through plan is still a read. Its result returns to the model,
        # and the editor keeps the report to show beside the model's answer.
        if isinstance(decision, planning.Plan) and not decision.later and len(decision.steps) == 1:
            step = decision.steps[0]
            if turn.tools.planner.operations[step["op"]].read_only:
                decision = agent.Report(step=step)
        turn.decision = decision
        if not isinstance(decision, agent.Query):
            return "finish"
        queries = list(decision.reads())
        deferred = list(decision.candidate) if isinstance(decision, planning.ReadAhead) else []
        if turn.final or turn.at_limit():
            # Reads are closed. Every call still gets its result.
            for query in queries:
                turn._transcript(_READ_LIMIT.public(), [call(query)])
            if deferred:
                turn._transcript(results.ToolResult(results.INTERRUPTED, "awaiting_reads", _NOT_RUN).public(), deferred)
            turn.close_reads()
            return "again"
        turn.deferred = deferred
        turn.pending = tuple(queries)
        return "inspect"


class _Inspect(Node):
    def prep(self, turn):
        return turn.read, turn.pending, len(agent.data(turn.frame.get("observations", []))), MAX_READS - turn.reads

    def exec(self, args):
        read, queries, used, allowed = args
        limit = observation_chars()
        done = []
        for query in queries[:max(allowed, 0)]:
            cancellation.checkpoint()
            result = read(query)
            done.append(result)
            used += len(agent.data(result)) + 1
            if used >= limit:
                break
        return done

    def post(self, turn, _, facts):
        observations = turn.frame.setdefault("observations", [])
        unchanged = True
        for query, result in zip(turn.pending, facts):
            shown = turn.observe(query, result)
            unchanged = unchanged and bool(shown.get("unchanged"))
            observations.append(shown)
        skipped = turn.pending[len(facts):]
        for query in skipped:
            turn._transcript(_READ_LIMIT.public(), [call(query)])
        if skipped or turn.at_limit():
            turn.close_reads()
            if skipped:
                turn.frame["evidence"]["incomplete"] = "Only the returned reads were inspected. Report missing coverage."
        deferred, turn.deferred = turn.deferred, []
        if deferred and unchanged and not skipped and turn.stopped is None:
            # Every read in the message returned what the model had already seen, so the
            # call after them was chosen on current data. It is the model's own proposal.
            turn.decision = turn.tools.planner.propose({"steps": deferred})
            return "finish"
        if deferred:
            turn._transcript(results.ToolResult(results.INTERRUPTED, "awaiting_reads", _NOT_RUN).public(), deferred)
        return None


def _graph():
    decide, inspect, finish = _Decide(), _Inspect(), Node()
    decide.next(decide, "again")
    decide.next(inspect, "inspect")
    decide.next(finish, "finish")
    inspect.next(decide)
    inspect.next(finish, "finish")
    return Flow(start=decide)


_GRAPH = _graph()


class _EmptyPage(agent.Fields):
    """An explicit abstention for this window. Plain replies cannot stand in for a completed page."""


def _collect(director, planner, frame, decision, pages):
    """Continue one declared collection. A failed page discards the entire private draft."""
    if not (pages and planner and isinstance(decision, planning.Plan)):
        return decision
    steps = decision.all_steps()
    if not any(planner.operations[step["op"]].collection for step in steps):
        return decision
    if len(steps) != 1 or decision.partial or frame["reference"].get("overflow"):
        raise Incomplete
    step, = steps
    name = step["op"]
    collection = planner.operations[name].collection
    if frame["reference"].get(collection.source) != pages[0] or any(
            row.get("truncated") or collection.key not in row for page in pages for row in page):
        raise Incomplete
    scoped = planner.subset([name])
    interface = agent.Interface({}, {}, planner=scoped)
    interface.tools = [scoped, agent.Tool("skip_page", "No applicable items on this page. Continue scanning.", _EmptyPage)]
    # The model may already have fetched later pages through read tools.
    # Credit only unchanged, complete rows in this exact bound selection.
    key = collection.key
    saved = {row[key]: row for page in pages for row in page}
    seen = {row[key] for row in pages[0]}
    for observation in frame.get("observations", ()):
        if observation.get("chapter_number") != frame["reference"].get("chapter_number"):
            continue
        for row in observation.get(collection.source, ()):
            if isinstance(row, dict) and isinstance(row.get(key), (int, str)) and saved.get(row[key]) == row:
                seen.add(row[key])
    items = []
    merged = {collection.field: items}
    for index, page in enumerate(pages):
        cancellation.checkpoint()
        allowed = seen
        if index:
            rows = [row for row in page if row[key] not in seen]
            if not rows:
                continue
            allowed = {row[key] for row in rows}
            # Send only public evidence. Never repeat previous calls, approval
            # tickets, or observations from a different part of the source.
            reference = dict(frame["reference"], **{collection.source: rows})
            reference.pop("next_line", None)
            prompt = {k: frame[k] for k in ("workspace", "language", "selection", "user")}
            prompt.update(reference=reference, history=frame.get("history", ()), page=index + 1, pages=len(pages), instructions=(
                "Continue the same proposal on this page only. Keep the original positions. "
                "Call the listed operation once with all matching items, or use skip_page if none qualify. "
                "Never invent items to fill a page. Nothing has been applied."))
            answer = run(director, interface, prompt, None)
            if isinstance(answer, _EmptyPage):
                continue
            if not isinstance(answer, planning.Plan) or len(answer.all_steps()) != 1 or answer.partial:
                raise Incomplete
            step = answer.steps[0]
        for item in step[collection.field]:
            if item[key] not in allowed:
                raise Incomplete
        try:
            collection.append(merged, step)
        except ValueError as error:
            raise Incomplete from error
    try:
        order = {position: i for i, position in enumerate(saved)}
        items.sort(key=lambda item: order[item[key]])
        return scoped.validate({"steps": [merged]})
    except ValueError as error:
        raise Incomplete from error


def failure(card):
    """Only pure refusals. An approval, continuation, setup or undo belongs to the user."""
    failure = card.pop("_failure", None)
    if any(k in card for k in ("execute", "render", "confirm", "command", "undo", "state", "advance", "resume")):
        return None
    if failure:
        return failure
    if isinstance(card.get("tool_error"), ToolError):
        return results.ToolResult(results.REFUSED, "tool_rejected", card["tool_error"].value).public()
    return None


def calls_of(turn, decision):
    """The model's own calls, with their arguments, for its next decision. None for other replies."""
    if isinstance(decision, planning.Plan):
        return [dict(step) for step in decision.all_steps()]
    if isinstance(decision, (agent.Sound, agent.Level, agent.Review, agent.Task)):
        helper = next((tool.name for tool in turn.tools.tools
                       if isinstance(tool, agent.Tool) and isinstance(decision, tool.arguments)), None)
        if helper:
            return [dict(helper=helper, arguments=decision.model_dump(exclude_defaults=True))]
    return None


class Loop:
    """One turn, including preflight. Keep discovery, observed facts and limits across proposals."""

    def __init__(self, director, tools, frame, read, *, pages=(), limits=None, steer=False):
        from .discovery import Discovery

        self.turn = _Turn(director, tools, frame, read, limits=limits or Limits(), steer=steer)
        self.pages = pages
        if hasattr(director, "tool_search"):
            self.search = Discovery(tools.planner, frame.get("installed_local_models_by_operation"),
                                    history=frame.get("history", ()))

    @property
    def failures(self):
        """Calls in this turn that a check refused or a tool failed."""
        return [item for item in self.turn.frame.get("rejected", ())
                if item.get("status") in (results.INVALID, results.REFUSED, results.FAILED)]

    def decide(self):
        turn = self.turn
        director = turn.director
        if hasattr(director, "tool_search"):
            director.tool_search = self.search
        try:
            _GRAPH.run(turn)
        finally:
            if hasattr(director, "tool_search"):
                director.tool_search = None
        return _collect(director, turn.tools.planner, turn.frame, turn.decision, self.pages)

    def rejected(self, decision, failure):
        """A refused proposal returns to the model as a result, paired with its calls."""
        calls = calls_of(self.turn, decision)
        if calls is None:
            return False
        self.turn.record(failure, calls)
        self.turn.decision = None
        self.turn.retry += 1
        return True


def run(director, tools, frame, read, **options):
    return Loop(director, tools, frame, read, **options).decide()


def stage(chat, plan, *, accounted=()):
    """Suspend at the editor's approval boundary. Arguments are the model's reading of the request:
    Studio never checks them against the words; the approval card shows the values so the user can."""
    card = chat.planner.prepare(chat, plan)
    if not card:
        return None
    if plan.partial:
        card = dict(card, intro=chat.t("Some operations require separate approvals. Only the listed steps are included.",
                                      "部分操作需要单独确认，此计划只包含列出的步骤。"))
    if card.get("render"):
        render = card["render"]

        def approved(cancel):
            if cancel.is_set():
                raise ProjectError("Preview cancelled.")
            try:
                return render(cancel)
            except (RuntimeError, OSError):
                if cancel.is_set():
                    raise
                # Worker messages can contain paths and plugin output. The user gets Studio's sentence.
                raise ProjectError(chat.t("The preview failed. Check the local worker.", "试听失败，请检查本机模型。")) from None

        return dict(card, render=approved)
    return card
