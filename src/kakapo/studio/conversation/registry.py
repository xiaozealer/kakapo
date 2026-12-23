"""Bind trusted Studio actions to one saved editor selection.

A provider declares availability, its public schema and its preview builder once.
There is no second model, command palette or transport dispatch table. A bound
planner is short lived. Rebuild it before every proposal, including queued ones.
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Literal, get_args

from kakapo.action_schema import data_schema, inline

from .planning import Args, Collection, Operation, Planner

Scope = Literal["studio", "project", "clip", "book", "line", "range"]


def _matches(scope, chat):
    ctx = chat.ctx
    if "rangeStart" in ctx:
        return scope == "range"
    if scope == "studio":
        return True
    if chat.project:
        return scope == "project" or (scope == "clip" and bool(ctx.get("clip")))
    return ctx.get("book") and (scope == "book" or (scope == "line" and ctx.get("line")))


def _check(name, spec):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,46}(?:/[0-9]{1,4})?", name):
        raise ValueError(f"Invalid action id {name!r}")
    if (not isinstance(spec, Operation) or not callable(spec.prepare)
            or spec.resolve is not None and not callable(spec.resolve)
            or not isinstance(spec.purpose, str) or not spec.purpose.strip()
            or not isinstance(spec.fields, type) or not issubclass(spec.fields, Args) or "op" in spec.fields.model_fields
            or spec.fields.model_config.get("extra") != "forbid"
            or not set(spec.changes) <= spec.fields.model_fields.keys()
            or spec.read_only and spec.mode != "alone"
            or spec.requires_previous and spec.mode not in ("chain", "last")
            or spec.transaction and (spec.composable or spec.finish)):
        raise ValueError(f"Invalid definition for {name}")
    if spec.partition:
        records, label = spec.partition
        fields = inline(spec.fields.model_json_schema())["properties"]
        if spec.mode != "alone" or label not in fields.get(records, {}).get("items", {}).get("properties", {}):
            raise ValueError(f"Invalid approval groups for {name}")
    if spec.collection is not None:
        batch = spec.collection
        if not isinstance(batch, Collection) or not batch.source or spec.mode != "alone" or spec.read_only:
            raise ValueError(f"Invalid collection for {name}")
        fields = inline(spec.fields.model_json_schema())["properties"]
        records = fields.get(batch.field, {})
        item = records.get("items", {})
        extra = set(fields) - {batch.field}
        if spec.model_options:
            extra = {k for k in extra if k != "model" and not k.startswith("setting_")}
        if (extra or records.get("type") != "array" or batch.key not in item.get("required", ())
                or item["properties"][batch.key].get("type") not in ("integer", "string")):
            raise ValueError(f"Missing collection key for {name}")


class ActionRegistry:
    """Trusted extensions register on their own Studio instance, never via HTTP."""

    def __init__(self, providers=()):
        self._providers = tuple(providers)

    def copy(self):
        return ActionRegistry(self._providers)

    def provider(self, group, *, scope: Scope = "studio", direct=False, field_labels=None):
        """A provider may narrow availability further, e.g. on a locked track."""
        if not isinstance(group, str) or not group.strip() or scope not in get_args(Scope):
            raise ValueError("An action provider needs a group and a known selection scope")

        def register(factory):
            if not callable(factory):
                raise ValueError("An action provider must be callable")
            self._providers += ((group, scope, direct, factory, field_labels),)
            return factory
        return register

    def action(self, name, fields=Args, *, description, group, scope: Scope = "studio",
               direct=False, available=None, **options):
        """Register a single action. Its callback may prepare a card, never commit."""
        def register(prepare):
            spec = Operation(description, fields, prepare, group=group, **options)
            _check(name, spec)

            @self.provider(group, scope=scope, direct=direct)
            def provide(chat):
                return {name: spec} if available is None or available(chat) else {}

            return prepare
        return register

    def bind(self, chat, *, for_model=False):
        if chat.ctx.get("dirty"):
            return None
        tools = {}
        ready = None
        for group, scope, direct, factory, field_labels in self._providers:
            if (chat.ctx.get("direct") and not direct) or not _matches(scope, chat):
                continue
            for name, spec in factory(chat).items():
                if name in tools:
                    raise ValueError(f"Conflicting action for this selection: {name}")
                if spec.model_options:
                    from . import model_parameters
                    executor = chat.studio.workflow.plans
                    if ready is None:
                        ready = executor.ready() if hasattr(executor, "ready") else set()
                    if ready:
                        spec = replace(spec, fields=model_parameters.fields(executor, spec.model_contract or name, spec.fields, ready))
                _check(name, spec)
                if for_model and not data_schema(name, spec.fields.model_json_schema()):
                    continue
                tools[name] = replace(spec, group=spec.group or group, scope=scope, field_labels=spec.field_labels or field_labels)
        if for_model and ready:
            from . import recipe_ops
            recipe_ops.prefer_pickers(tools, chat.studio.workflow.plans, ready)
        if for_model and getattr(chat, "previous", {}).get("step_revision"):
            from .series import revision_tool
            revision_tool(chat, tools)
        return Planner(tools) if tools else None


def label(name, spec, lang):
    return ((spec.label_zh if lang == "zh" else "") or spec.label
            or name.split("/")[0].replace("_", " ").replace("-", " ").capitalize())


def describe(name, spec, lang):
    """The web editor and external clients consume closed, data-only schemas."""
    parameters = inline(spec.fields.model_json_schema())
    for key, labels in (spec.field_labels or {}).items():
        if key in parameters["properties"]:
            parameters["properties"][key]["title"] = labels[lang == "zh"]
    return dict(id=name, label=label(name, spec, lang),
                description=spec.summary()["purpose"], group=spec.group, scope=spec.scope, mode=spec.mode,
                transaction=spec.transaction,
                parameters=parameters, changes=spec.changes, external=spec.external, read_only=spec.read_only,
                needs_message=spec.needs_message, preset=spec.shortcut,
                **({"requires_previous": True} if spec.requires_previous else {}))
