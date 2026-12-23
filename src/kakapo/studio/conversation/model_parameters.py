"""Adapt the runtime's model option schemas to Studio's flat, closed action fields."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from pydantic import Field, create_model

from kakapo.action_schema import data_schema
from kakapo.project.model import ProjectError
from kakapo.runtime import model_options, select

from . import model_catalog_ops

_PREFIX = "setting_"
_TYPES = {"string": str, "integer": int, "number": float, "boolean": bool}


def options(step):
    return {name.removeprefix(_PREFIX): value for name, value in step.items() if name.startswith(_PREFIX)}


def _choice(value):
    return value if isinstance(value, str) else json.dumps(value)


def _validate(plugin, op, overrides):
    normalized = dict(overrides)
    if normalized:
        fields = model_options.schema(plugin, op)["properties"]
        for key, value in overrides.items():
            spec = fields.get(key, {})
            # A shared numeric control may be a float for another provider.
            if type(value) is float and value.is_integer() and (
                spec.get("type") == "integer" or any(type(v) is int and v == value for v in spec.get("enum", ()))
            ):
                normalized[key] = int(value)
            if "type" not in spec and isinstance(value, str):
                matches = [v for v in spec.get("enum", ()) if _choice(v) == value]
                if len(matches) == 1:
                    normalized[key] = matches[0]
    return model_options.validate(plugin, op, normalized)


def _public(spec):
    """Do not include arbitrary plugin prose, endpoints or paths in the model prompt."""
    enum = tuple(spec.get("enum") or ())
    if any(isinstance(value, str) and not (model_catalog_ops._label(value.replace("#", "")) or
            re.fullmatch(r"[0-9]+/[0-9]+", value)) for value in enum):
        return None
    kind = spec.get("type")
    if kind is None and enum:
        # Studio forms accept one scalar type. Encode mixed enum choices as
        # unambiguous labels and restore their exact type before validation.
        kind, enum = "string", tuple(_choice(v) for v in enum)
        if len(set(enum)) != len(enum):
            return None
    if kind not in _TYPES:
        return None
    return kind, enum, spec.get("minimum"), spec.get("maximum")


def fields(executor, op, base, ready):
    """Bind only the currently available local options; keep menus provider-specific."""
    if not hasattr(executor, "candidates"):
        return base
    declarations = []
    descriptions = {}
    choices = []
    for plugin in executor.candidates(op):
        if plugin.id not in ready or not plugin.variant or plugin.remote or plugin.variant.network == "run":
            continue
        label = model_catalog_ops._label(plugin.name) or model_catalog_ops._label(plugin.id)
        if label:
            choices.append(plugin)
            for key, spec in model_options.schema(plugin, op)["properties"].items():
                if description := _public(spec):
                    declarations.append((key, label, description))
                    # Only shipped manifests may supply prose to the system tool menu.
                    if getattr(plugin, "source", None) == "bundled":
                        title = spec.get("label", {}).get("en", "")
                        about = spec.get("about", "")
                        if title or about:
                            descriptions[key, label] = " ".join(filter(None, (title, about)))[:260]
    # A worker need not provide any custom settings to be chosen by name.
    # Keep a parameterless action parameterless when there is only one automatic choice.
    selectable = len(choices) > 1 or any(not plugin.op(op).auto for plugin in choices)
    if not declarations and (not selectable or "model" in base.model_fields):
        return base
    return _extend(base, tuple(declarations), tuple(descriptions.items()), selectable)


@lru_cache(maxsize=128)
def _extend(base, declarations, descriptions=(), selectable=False):
    descriptions = dict(descriptions)
    # Display a shared control once. Its envelope is only a hint; the selected
    # provider's exact rules are authoritative at preflight and execution.
    by_key = defaultdict(list)
    for key, label, declaration in declarations:
        by_key[key].append((label, declaration))
    extra = {}
    for key, variants in by_key.items():
        kinds = {spec[0] for _, spec in variants}
        if kinds <= {"integer", "number"}:
            kind = "number" if "number" in kinds else "integer"
        elif len(kinds) == 1:
            kind, = kinds
        else:
            continue
        name = _PREFIX + key
        if not data_schema("settings", dict(type="object", properties={name: dict(type=kind)})):
            continue
        typ = _TYPES[kind]
        specs = [spec for _, spec in variants]
        hint = []
        for label, (_, choices, lo, hi) in variants:
            limits = ", ".join(map(str, choices)) if choices and len(variants) > 1 else ""
            if not limits and (lo is not None or hi is not None):
                limits = f"{lo if lo is not None else '…'}–{hi if hi is not None else '…'}"
            info = f"{label} ({limits})" if limits else label
            if explanation := descriptions.get((key, label)):
                info += " — " + explanation
            hint.append(info)
        bounds = {}
        if all(spec[1] for spec in specs):
            # Keep strict scalar validation (Literal can coerce True into 1).
            choices = list(dict.fromkeys(x for spec in specs for x in spec[1]))
            bounds["json_schema_extra"] = {"enum": choices}
        if kind in ("number", "integer"):
            if all(spec[2] is not None for spec in specs):
                bounds["ge"] = min(spec[2] for spec in specs)
            if all(spec[3] is not None for spec in specs):
                bounds["le"] = max(spec[3] for spec in specs)
        extra[name] = typ, Field(default=None, description=(
            f"Override {key} for this run only. Omit to keep preferences. Supported by " + ", ".join(hint)), **bounds)
    if not extra and not selectable:
        return base
    if "model" not in base.model_fields:
        extra["model"] = str, Field(default=None, min_length=1, max_length=120,
                                    description="Installed local provider name. Omit for automatic choice.")
    return create_model(base.__name__, __base__=base, **extra)


@dataclass(frozen=True)
class Settings:
    """A preview's effective configuration, independent of later preference edits."""
    plugin: object
    op: str
    project: str
    overrides: dict
    values: dict
    startup: dict

    def check(self, executor, t):
        if self != bind(executor, self.plugin, self.op, self.project, self.overrides, t):
            raise ProjectError(t("Model settings changed. Request a new preview.", "模型设置已更改。请重新生成试听。"))

    def summary(self):
        return summary(self.values)


def summary(values):
    return ", ".join(f"{k}={v}" for k, v in sorted(values.items()))


def _setting_limits(plugin, op, overrides):
    """Describe the selected provider's bounds when the combined menu allowed a wider range."""
    fields = {}
    for key, spec in model_options.schema(plugin, op)["properties"].items():
        if key not in overrides or not (description := _public(spec)):
            continue
        kind, choices, lo, hi = description
        name = _PREFIX + key
        if data_schema("settings", dict(type="object", properties={name: dict(type=kind)})):
            fields[key] = {k: v for k, v in dict(type=kind, enum=list(choices), minimum=lo, maximum=hi).items()
                           if v is not None and v != []}
    return fields


def eligible(executor, op, ready, overrides, t):
    """An automatic choice must support every requested control."""
    if not overrides:
        return ready
    permitted, limits = set(), {}
    for plugin in executor.candidates(op):
        if plugin.id in ready:
            try:
                _validate(plugin, op, overrides)
            except ValueError:
                if label := model_catalog_ops._label(plugin.name):
                    limits[label] = _setting_limits(plugin, op, overrides)
                continue
            permitted.add(plugin.id)
    if not permitted:
        raise ProjectError.refused(t("No available model supports those settings. Check model names and ranges.",
                             "没有可用模型支持这些设置。请检查模型名称和参数范围。"),
                                   code="model_settings", operation=op, settings_by_model=limits)
    return permitted


def resolve(executor, project, op, needs, t, *, ready=None, args=None, overrides=None, name=None, owner=None, recipe=False):
    """Return either a runnable local worker or a link to its setup, never both."""
    if ready is None:
        executor.refresh()
        ready = executor.ready()
    candidates = {p.id for p in executor.candidates(op)}
    named = model_catalog_ops.requested_worker(executor, op, name, candidates, t)
    if named and owner and named != owner:
        raise ProjectError.refused(t("The requested model cannot run this preset.", "所选模型不支持该预设。"))
    if pin := owner or named:
        candidates &= {pin}
    candidates = model_catalog_ops.eligible_workers(executor, op, args or {}, candidates)
    candidates = eligible(executor, op, candidates, overrides, t)
    # Choosing a specific installed menu action names its own provider.
    # Unowned steps and ordinary automatic selection still exclude auto=false.
    requested = named or (owner if recipe else None)
    request = {"requested": requested} if requested else {}
    choice = executor.local_proposal(op, needs, ready & candidates, project, eligible=candidates, **request)
    if named and not choice and getattr(choice, "reason", None):
        plugin = executor.registry.get(named)
        raise ProjectError.refused(t(choice.reason["en"], choice.reason["zh"]), code="model_unavailable",
                                   operation=op, model=model_catalog_ops._label(plugin.name),
                                   constraints=model_catalog_ops.constraints(plugin.op(op)))
    if not choice and needs and not named and ready & candidates:
        local = [p for p in executor.candidates(op) if p.id in ready & candidates
                 and p.variant and not p.remote and p.variant.network != "run"]
        if local and not any(select.supports(p, op, needs) for p in local):
            limits = {label: model_catalog_ops.constraints(p.op(op)) for p in local
                      if (label := model_catalog_ops._label(p.name))}
            raise ProjectError.refused(t("The installed models do not support these inputs. Check their limits.",
                                         "已安装的模型不支持这些输入，请检查模型限制。"),
                                       code="model_constraints", operation=op, constraints_by_model=limits)
    if choice and choice.plugin.id in candidates:
        plugin = choice.plugin.using(choice.variant)
        if not plugin.remote and plugin.variant.network != "run":
            if plugin.id in ready:
                return plugin, None
            return None, model_catalog_ops.setup_link(t, executor, plugin)
    return None, model_catalog_ops.setup_link(t, executor, None)


def bind(executor, plugin, op, project, overrides, t):
    try:
        explicit = _validate(plugin, op, overrides)
        startup = model_options.resolve(executor.workspace, plugin, "load/1")
        effective = model_options.resolve(executor.workspace, plugin, op, project=project, overrides=explicit)
    except ValueError:
        raise ProjectError.refused(t("Check the chosen model's supported settings and ranges.",
                             "请检查所选模型支持的设置和范围。")) from None
    return Settings(plugin, op, project, explicit, effective, startup)
