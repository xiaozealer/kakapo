"""Keep independent previews separate while preserving the original request and selection.

The next step lives only on the server. Continuation is a new preview against the
saved result, never a callback that can accept an edit, launch a worker or export.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import create_model

from kakapo import llm
from kakapo.action_schema import MAX_STEPS, versioned
from kakapo.project.model import ProjectError
from kakapo.runtime.registry import plugin_stamp

from . import dialogue, harness, model_catalog_ops, model_parameters, planning, registry, results, workflows
from .director import Director
from .turns import expired


def _stages(chat, plan):
    """Expand only explicitly labelled groups, keeping dependent calls atomic."""
    groups = []
    for group in (plan.steps, *plan.later):
        step = group[0]
        spec = chat.planner.operations[step["op"]]
        if len(group) != 1 or not spec.partition:
            groups.append(group)
            continue
        field, label = spec.partition
        by_stage = {}
        for row in step[field]:
            by_stage.setdefault(row.get(label), []).append(row)
        groups.extend([{**step, field: rows}] for rows in by_stage.values())
    if len(groups) > MAX_STEPS:
        raise ProjectError("Split this plan into fewer approval steps.")
    return planning.Plan(groups[0], partial=plan.partial, later=tuple(groups[1:]))


def _label(chat, step):
    spec = chat.planner.operations[step["op"]]
    if spec.partition:
        field, label = spec.partition
        if name := step[field][0].get(label):
            return f"{name} ({len(step[field])})"
    return registry.label(step["op"], spec, chat.ctx["lang"])


@dataclass(frozen=True)
class _Revision:
    """Private queue behind a live proposal. Only the public current call is model-visible."""
    current: dict
    fields: type
    pending: tuple
    completed: tuple
    undo: object
    binding: tuple
    snapshot: str
    labels: list
    request: str

    def replace(self, chat, step):
        from .actions_api import selection_revision

        groups = ([self.current], *self.pending)
        if self.snapshot != selection_revision(chat.studio, chat.ctx, chat.project):
            raise expired()
        # Ordinary follow-ups can hide saved-clip tools while an audition is
        # pending. A replacement must start from the saved selection afresh.
        chat = copy(chat)
        chat.plan_request = self.request
        chat.previous = {"dialogue": chat.history}
        chat.planner = workflows.planner(chat, for_model=True)
        if (not chat.planner or any(s["op"] not in chat.planner.operations for g in groups for s in g)
                or self.binding != _binding(chat, groups)):
            raise expired()
        args = dict(self.current, **step)
        args["op"] = self.current["op"]
        if args == self.current:
            raise ProjectError("No change to this step. Describe the adjustment to preview.")
        validated = chat.planner.validate({"steps": [args]})
        first = _stages(chat, validated)
        if first.later:
            raise ProjectError("Revise just the current step, or propose a new plan.")
        return _prepare(chat, planning.Plan(first.steps, later=self.pending), self.completed, self.undo)


def revision_tool(chat, tools):
    """Use the live editor schema. The model cannot supply callbacks or choose a different queue."""
    revision = chat.previous.get("step_revision")
    if not isinstance(revision, _Revision):
        return
    name = revision.current["op"]

    def prepare(*args):
        raise ProjectError("Request a revision on its own.")

    # Omitted fields retain their original, validated value, including model
    # options. Revalidate the complete operation before staging any replacement.
    fields = {}
    for key, field in revision.fields.model_fields.items():
        optional = deepcopy(field)
        optional.default = None
        optional.default_factory = None
        fields[key] = (field.annotation, optional)
    patch = create_model("StepRevision", __base__=planning.Args, **fields)
    tools["revise_step"] = planning.Operation(
        f"Replace just the current {name} preview from feedback. Send changed fields only. Include the entire list when changing a list. "
        "Preserve later steps. Use this function alone. For a new task use the ordinary operation.",
        patch, prepare, group="continuation", external=False)


def start(chat, decision):
    if any(s["op"] == "revise_step" for s in decision.all_steps()):
        if len(decision.all_steps()) != 1 or not chat.model_plan:
            raise ProjectError("Request a revision on its own.")
        return chat.previous["step_revision"].replace(chat, decision.steps[0])
    plan = _stages(chat, decision)
    revision = chat.previous.get("step_revision")
    # Providers can return a full replacement for a named step instead of
    # calling the patch tool. Its identity is the operation and stage, never
    # the wording of the request or the number of records.
    if chat.model_plan and isinstance(revision, _Revision) and not plan.later and len(plan.steps) == 1:
        step = plan.steps[0]
        partition = chat.planner.operations[step["op"]].partition
        if partition and step["op"] == revision.current["op"]:
            field, label = partition
            key = step[field][0].get(label)
            if key and key == revision.current[field][0].get(label):
                return revision.replace(chat, step)
    return _prepare(chat, plan, chat.completed, chat.prior_undo)


def _prepare(chat, plan, completed=(), previous_undo=None):
    # Handlers can normalize their arguments in place. Preserve the original
    # validated groups, including later approvals, across a setup interruption.
    card = harness.stage(chat, deepcopy(plan), accounted=completed)
    if _missing(card):
        pending = (plan.steps, *plan.later)
        card = after_setup(chat, card, pending=pending, completed=completed, undo=previous_undo)
        if (chat.model_plan and len(plan.steps) == 1 and not chat.attachments
                and chat.planner.operations[plan.steps[0]["op"]].partition and not chat.ctx.get("dirty")):
            revision = _revision(chat, plan.steps[0], plan.later, completed, previous_undo)
            return dict(card, state=dict(card.get("state") or {}, step_revision=revision), remaining=revision.labels)
        return card
    if (card and card.get("confirm") and chat.model_plan and len(plan.steps) == 1
            and not chat.attachments and (plan.later or completed or chat.planner.operations[plan.steps[0]["op"]].partition)):
        return _carry(chat, card, plan.later, (*completed, *plan.steps), previous_undo, revisable=True)
    if not plan.later and not completed and len(plan.steps) == 1:
        if card and card.get("render") and not previous_undo:
            card = _model_choice(chat, card, (plan.steps,))
        return card
    if not card or not (plan.later or previous_undo):
        return card
    read = chat.planner.operations[plan.steps[0]["op"]].read_only
    if not card.get("confirm") and not read:
        return dict(card, undo=previous_undo) if previous_undo else card
    return _carry(chat, card, plan.later, (*completed, *plan.steps), previous_undo)


def _missing(card):
    if not card or any(card.get(k) for k in ("confirm", "command", "render", "execute", "discussion")):
        return None
    return next((item["plugin"] for item in card.get("links", ())
                 if item.get("target") == "models" and item.get("plugin")), None)


def after_setup(chat, card, *, pending=(), completed=(), undo=None, retry=None):
    """Only the server can suspend an actual proposal. A library link alone is inert."""
    plugin = _missing(card)
    if not plugin or chat.ctx.get("dirty"):
        return card
    try:
        binding = _binding(chat, pending, setup=True)
        advance = _continuation(chat, pending, completed, undo, binding, plugin=plugin, retry=retry)
    except (HTTPException, ValueError, OSError, KeyError):
        return card
    card = dict(card, undo=undo, state=dict(card.get("state") or {}, advance=advance, setup_plugin=plugin))
    if card.get("provider_target") or (not completed and not undo):
        return _model_choice(chat, card, pending, advance)
    return card


def _model_choice(chat, card, pending, advance=None):
    """Retarget one pending operation. Never repeat a sequence or an applied edit."""
    target = card.pop("provider_target", None)
    if not pending or len(pending[0]) != 1 or chat.manual or chat.attachments or chat.ctx.get("dirty"):
        return card
    step = pending[0][0]
    spec = chat.planner.operations[step["op"]]
    if not target and (len(pending) != 1 or not spec.model_options):
        return card
    op, field = target or (spec.model_contract or step["op"], "model")
    if field not in spec.fields.model_fields:
        return card
    executor = chat.studio.workflow.plans
    t = chat.t
    ready = executor.ready()
    try:
        ready = model_parameters.eligible(executor, op, ready, model_parameters.options(step), t)
    except ProjectError:
        return card
    choices = {}
    providers = {}
    for p in executor.candidates(op):
        name = model_catalog_ops._label(p.name)
        if not name or p.id not in ready or name == step.get(field):
            continue
        if not executor.local_proposal(op, [], ready, chat.model.project, requested=p.id):
            continue
        lic = p.manifest.licence
        label = t(f"Try {name}", f"试用 {name}")
        if lic.commercial_use == "no" or lic.outputs == "non-commercial":
            label += t(" · non-commercial only", " · 仅限非商业用途")
        choices[name] = label
        providers[name] = (p.id, plugin_stamp(p))
    if not choices:
        return card
    if advance:
        card = dict(card, title=t("Choose a model for this preview", "为此次试听选择模型"),
                    detail=t("Try an installed model with the same plan, or review the suggested setup.",
                             "使用已安装的模型试听原方案，或查看建议的安装选项。"))
    else:
        try:
            advance = _continuation(chat, pending, (), None, _binding(chat, pending))
        except (HTTPException, ValueError, OSError, KeyError):
            return card

    def prepare(context, history, *, model_name, proposal_only=False):
        executor.refresh()
        pid, stamp = providers[model_name]
        if pid not in executor.ready() or plugin_stamp(executor.registry.get(pid)) != stamp:
            raise expired()
        return advance(context, history, model_name=model_name, model_field=field, proposal_only=proposal_only)

    retry = dict(choices=choices, operation=step["op"], prepare=prepare)
    return dict(card, state=dict(card.get("state") or {}, model_retry=retry))


def _binding(chat, pending, *, setup=False):
    """Pin just the tools still needed. Unrelated registry additions do not invalidate work."""
    names = dict.fromkeys(step["op"] for group in pending for step in group)
    tools = [registry.describe(name, chat.planner.operations[name], chat.ctx["lang"]) for name in names]
    if setup:
        # Installing a provider can add optional controls. Validate all saved
        # arguments against the new schema below, keeping the base tool pinned.
        for tool in tools:
            if chat.planner.operations[tool["id"]].model_options:
                fields = tool["parameters"]
                fields.pop("title", None)
                fields["properties"] = {k: v for k, v in fields["properties"].items() if not k.startswith("setting_")}
    return llm.selection_identity(), llm.assistant_identity(), versioned(tools)["schema_hash"]


def _revision(chat, current, pending, completed, undo):
    from .actions_api import selection_revision

    labels = [" → ".join(_label(chat, s) for s in group) for group in pending]
    return _Revision(current, chat.planner.operations[current["op"]].fields, pending, completed, undo,
                     _binding(chat, ([current], *pending)),
                     selection_revision(chat.studio, chat.ctx, chat.project), labels, chat.plan_request)


def _carry(chat, card, pending, completed, previous_undo, *, revisable=False):
    """Follow the existing preview → audition → receipt lifecycle, including nested approvals."""
    revision = _revision(chat, completed[-1], pending, completed[:-1], previous_undo) if revisable else None
    labels = revision.labels if revision else [" → ".join(_label(chat, s) for s in group) for group in pending]
    binding = _binding(chat, pending) if pending else None

    def attach(result):
        if not result:
            return result
        if result.get("confirm") and (result.get("render") or result.get("execute")):
            key = "render" if result.get("render") else "execute"
            call = result[key]

            def approved(*args):
                return attach(call(*args))

            if revision:
                result = dict(result, state=dict(result.get("state") or {}, step_revision=revision))
            return dict(result, **{key: approved}, remaining=labels, undo=previous_undo)
        if result.get("undo"):
            revert = _undo_once(result["undo"], previous_undo)
            result = dict(result, undo=revert)
        elif result is not card:
            # A failed render, setup prompt, navigation or irreversible operation
            # provides no reversible receipt to bind the subsequent request to.
            return dict(result, undo=previous_undo) if previous_undo else result
        else:
            revert = previous_undo
        if not pending:
            return dict(result, undo=revert) if revert else result
        try:
            advance = _continuation(chat, pending, completed, revert, binding)
        except (HTTPException, ValueError, OSError, KeyError):
            # A newly removed clip, for instance, must not invalidate the receipt.
            return dict(result, warning=chat.t("The selection changed. Ask again for the remaining steps.",
                                               "选区已改变，请重新请求余下的操作。"))
        return dict(result, undo=revert, remaining=labels, state=dict(result.get("state") or {}, advance=advance))

    return attach(card)


def _undo_once(undo, earlier):
    """A receipt and a later preview can expose the same undo. Only one can consume it."""
    used = False

    def revert():
        nonlocal used
        if used:
            raise expired()
        result = undo()
        used = True
        return dict(result, undo=earlier) if earlier else result

    return revert


def _continuation(chat, pending, completed, undo, binding, *, plugin=None, retry=None):
    from .actions_api import selection_revision

    studio, ctx, t = chat.studio, dict(chat.ctx), chat.t
    refs = tuple(item.id for item in chat.attachments.values())
    # Feedback applies to this preview. The remaining steps still belong
    # to the original request, including its measurements and model credit.
    message = chat.message if plugin else chat.plan_request
    plan_request = chat.plan_request
    caller, recording = chat.caller, chat.recording
    credit = chat.plan_model or (chat.model.credit if chat.model_plan else "")
    intent = chat.intent if plugin else "auto"
    prior = {k: v for k, v in chat.previous.items() if k != "model_retry"} if plugin else {}
    executor = studio.workflow.plans
    stamp = plugin_stamp(executor.registry.get(plugin)) if plugin else None
    project, _ = studio._resolve(ctx, t)
    snapshot = selection_revision(studio, ctx, project)

    def advance(context, history, *, model_name=None, model_field="model", proposal_only=False):
        if context != ctx:
            raise expired()
        try:
            current, scope = studio._resolve(context, t)
            if selection_revision(studio, context, current) != snapshot:
                raise expired()
            if plugin and not model_name:
                executor.refresh()
                if plugin not in executor.ready() or plugin_stamp(executor.registry.get(plugin)) != stamp:
                    raise expired()
            fresh = dialogue.Dialogue(studio, Director(current), context, current, dict(prior, dialogue=history),
                                      message, intent, caller=caller)
            fresh.recording = recording
            fresh.plan_request, fresh.plan_model = plan_request, credit
            if refs:
                fresh.attachments = {f"ref{i}": item for i, item in enumerate(studio.attachments.resolve(refs), 1)}
            fresh.planner = workflows.planner(fresh, for_model=not fresh.manual) if pending else None
            if fresh.failed or (pending and not fresh.planner) or _binding(fresh, pending, setup=bool(plugin)) != binding:
                raise expired()
            def ask_model(refused=None):
                """The model proposes the next stage with what is already applied, never a replay."""
                fresh.completed, fresh.prior_undo = completed, undo
                fresh.begin()
                frame = fresh.loop.turn.frame
                if refused is not None:
                    plan, exc = refused
                    problem = results.from_exception(exc).public()
                    if not problem or not fresh.loop.rejected(plan, problem):
                        raise exc
                    planned = plan.all_steps()
                else:
                    planned = [step for group in pending for step in group]
                frame["progress"] = dict(
                    completed=[s["op"] for s in completed],
                    planned=[_label(fresh, s) for s in planned],
                    planned_steps=planned,
                    instruction=("Earlier stages are applied. Propose the next stage now: keep, revise or replace "
                                 "your planned steps, or ask the user. Nothing runs without the user's approval."))
                answer = studio._respond(fresh, None, fresh.previous, current, fresh.model, t)
                if answer and undo and not answer.get("undo"):
                    answer = dict(answer, undo=undo)
                return studio.present(fresh, answer, scope)

            # A model's later stages were its plan at proposal time. After an approval the
            # model sees what was applied and proposes the next stage itself. Manual forms,
            # external proposals, setup retries and pinned model retries replay their steps.
            if (not retry and not plugin and not model_name and not proposal_only and completed
                    and fresh.model_plan and fresh.model.conversing and fresh.selection_current()):
                return ask_model()
            if retry:
                result = after_setup(fresh, retry(fresh), retry=retry)
            else:
                source = pending
                if model_name:
                    # Revalidate the original arguments and exact editor revision.
                    # No model call is needed to transcribe or reconstruct the plan.
                    source = ([{**pending[0][0], model_field: model_name}], *pending[1:])
                groups = [fresh.planner.validate({"steps": steps}).steps for steps in source]
                plan = planning.Plan(groups[0], later=tuple(groups[1:]))
                try:
                    result = _prepare(fresh, plan, completed, undo)
                except ProjectError as exc:
                    # Only the next, still unapproved proposal can be reconsidered.
                    # Setup, pinned model retries and stale bindings never replan.
                    if (not completed or not fresh.model_plan or plugin or model_name or proposal_only
                            or not fresh.selection_current() or not fresh.model.conversing):
                        raise
                    return ask_model((plan, exc))
            if not result:
                raise expired()
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, KeyError, OSError):
            raise expired() from None
        if proposal_only:
            return result
        model = caller == planning.Caller.ASSISTANT
        return studio.turns.present(context, result, scope=scope, used="model" if model else "rules",
                                    model=credit, dialogue=history, refs=refs,
                                    budget=None if caller.manual else fresh.chain,
                                    recording=fresh.recording, prompt=t(f"Try {model_name}", f"试用 {model_name}") if model_name else
                                    t("Resume after setup", "安装后继续") if plugin else
                                    t("Preview next step", "预览下一步"))

    return advance
