"""Compile installed menu tasks to typed, local assistant operations.

Only host-defined fields, validated presets and public provider labels enter
discovery. The model cannot provide clip references, paths or a plan graph.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from typing import Literal, get_origin

from pydantic import ValidationError, create_model
from pydantic_core import PydanticUndefined

from kakapo import book_project, recipes
from kakapo.ops.bindings import MOST_STEMS, STEM_ID
from kakapo.project.model import ProjectError

from . import model_catalog_ops, pipeline, tasks
from .context import editable
from .planning import MAX_STEPS, Args, Operation


def _id(item):
    # Include the declaration, so an edited or removed recipe expires its previous tool.
    data = json.dumps(item, sort_keys=True, allow_nan=False).encode()
    digest = hashlib.sha256(data).hexdigest()[:24]
    # The human-readable part helps distinguish tools with the same contract.
    # Retain the entire declaration fingerprint, including for colliding labels.
    provider = model_catalog_ops._label(item["plugin"]["name"])
    action = model_catalog_ops._label(item["id"].rsplit(":", 1)[-1])
    words = re.findall(r"[a-z0-9]+", f"{provider} {action}".casefold())
    slug = "_".join(dict.fromkeys(words))[:15].strip("_")
    return "_".join(filter(None, ("recipe", slug, digest)))


def _constant(key, value, field):
    """No baked-in script, voice, reference, policy, placement destination or arbitrary objects."""
    if key == "prompt":
        if not isinstance(value, str) or not re.fullmatch(r"[\w ,，、-]{1,120}", value):
            raise ValueError("Unsupported sound preset")
    elif key not in {"lang", "to", "start_s", "dur_s", "pitch_mode", "pitch_shift"}:
        raise ValueError("Unsupported preset")
    check = create_model("Preset", __base__=Args, value=(field.annotation, field))
    return check.model_validate({"value": value}).value


@dataclass(frozen=True)
class _Call:
    op: str
    fields: dict[str, str]
    fixed: dict

    def bind(self, values):
        args = {key: values[name] for key, name in self.fields.items() if name in values}
        # Revalidate the complete call, including all defaults, under the host schema.
        _, fields = pipeline._contracts()[self.op]
        checked = fields.model_validate({**self.fixed, **args}).model_dump(exclude_none=True)
        return dict(op=self.op, **checked)


def _choices(param, key, field):
    """Narrow a public input to a small menu of scalar values. Keep plugin descriptions private."""
    values = param["choices"]
    if not 1 <= len(values) <= 64 or len(set(values)) != len(values):
        raise ValueError("Invalid preset list")
    for value in values:
        if not isinstance(value, str) or not value or len(value) > 64 or model_catalog_ops._label(value) != value:
            raise ValueError("Invalid preset")
        _constant(key, value, field)
    if "default" in param and param["default"] not in values:
        raise ValueError("Invalid preset default")
    return Literal[tuple(values)]


def _arguments(index, step, host, schema, params, exposed, used):
    op = step["op"]
    supplied = step.get("args", {})
    allowed = host["steps"][0].get("args", {})
    if set(supplied) - set(allowed):
        raise ValueError("Unexpected operation arguments")
    fields, fixed = {}, {}
    kinds = {param["name"]: param["type"] for param in host["params"]}
    for key, template in allowed.items():
        value = supplied.get(key)
        if key not in kinds:
            # Host constants (e.g. the precise set of separation stems) stay host-owned.
            if value != template:
                raise ValueError("Unsupported fixed arguments")
            continue
        field = deepcopy(schema.model_fields[key])
        if key not in supplied:
            if field.is_required():
                raise ValueError("Missing operation input")
            continue
        if kinds[key] == "voice":
            # Accept only a public bank name. The host supplies the actual reference.
            if not isinstance(value, dict) or set(value) != {"refs"} or not isinstance(value["refs"], list):
                raise ValueError("Invalid voice")
            [value] = value["refs"]
        if not isinstance(value, str) or not value.startswith("$"):
            fixed[key] = _constant(key, value, field)
            continue
        alias = value[1:]
        param = params[alias]
        annotation = field.annotation
        picker = param["type"] == "choice" or param["type"] == "lang" and param.get("choices")
        if key == "dur_s":
            field.description = "Length in seconds"
        if picker:
            annotation = _choices(param, key, field)
            if key == "prompt":
                field.description = "Use exactly one listed preset, without adding descriptive words."
        elif param["type"] != kinds[key] and {param["type"], kinds[key]} != {"text", "longtext"}:
            raise ValueError("Unsupported parameter mapping")
        if "default" in param:
            default = _constant(key, param["default"], field)
            if key == "prompt" and not picker:
                # Keep preset prose out of model-visible schemas.
                fixed[key], field.default = default, None
            else:
                field.default = default
        elif param["required"]:
            field.default = PydanticUndefined
        if alias in used:
            source, name = used[alias]
            if source != key:
                raise ValueError("Incompatible shared parameter")
            fields[key] = name
            continue
        # "prompt" invites a phrase even when the worker takes a single
        # enumerated key. Keep the public picker distinct from free text.
        public = "preset" if picker and key == "prompt" else key
        name = public if public not in exposed else f"step_{index + 1}_{public}"
        used[alias] = key, name
        fields[key] = name
        exposed[name] = annotation, field
    return _Call(op, fields, fixed)


def _split(step):
    args = step.get("args", {})
    names = args.get("stems", ["speech", "music"])
    if (set(args) - {"stems", "original"} or args.get("original", "mute") not in ("mute", "keep")
            or not isinstance(names, list) or not 1 <= len(names) <= MOST_STEMS
            or any(not isinstance(n, str) or not STEM_ID.fullmatch(n) for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("Invalid separation")
    return tuple(names)


def _source(ref, index, split):
    """Resolve the closed set of legal edges, never a plugin-supplied project ID."""
    if not index:
        if ref != "$clip":
            raise ValueError("Selection required")
        return None
    if not isinstance(ref, dict) or type(ref.get("step")) is not int or set(ref) - {"step", "pick"}:
        raise ValueError("Invalid step reference")
    if split and ref["step"] == 0:
        pick = ref.get("pick")
        if type(pick) is int and 0 <= pick < len(split):
            pick = split[pick]
        if pick not in split:
            raise ValueError("Unknown stem")
        return {"step": 0, "pick": pick}
    if set(ref) != {"step"} or not 0 <= ref["step"] < index:
        raise ValueError("Expected an earlier output")
    return {"step": ref["step"]}


def _composite(item, params, exposed, used):
    """Reuse a trusted multi-step task when its data flow matches exactly.

    Compare references and constants, ignoring filenames, titles, provider
    metadata and the spelling of public arguments. Only the host template
    can supply derived references such as a translated speaker's voice.
    """
    steps = item["steps"]
    for host in tasks.templates().values():
        if (len(steps) < 2 or host["needs"] != item["needs"] or len(host["params"]) != len(params)
                or [s["op"] for s in steps] != [s["op"] for s in host["steps"]]):
            continue
        aliases = {p["name"]: "$" + alias for p, alias in zip(host["params"], params, strict=True)}
        for step, template in zip(steps, host["steps"], strict=True):
            actual = {k: step[k] for k in ("clip", "args") if k in step}
            if step["op"] == "separate/1" and actual.get("args", {}).get("original") == "mute":
                actual["args"] = {k: v for k, v in actual["args"].items() if k != "original"}
            expected = {k: recipes.fill(template[k], "$clip", aliases) for k in ("clip", "args") if k in template}
            if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
                break
        else:
            # Reuse the ordinary projection for the composite's public fields.
            form = dict(host, steps=[{"args": aliases}])
            _arguments(0, {"op": host["id"], "args": aliases}, form, pipeline._fields(host), params, exposed, used)
            return host
    return None


def _operation(item):
    """Project a parsed declaration without loading a worker or requiring a project."""
    steps = item["steps"]
    if not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError("Recipe length")
    name = _id(item)
    owner = item["plugin"]["id"]
    params = {p["name"]: p for p in item["params"]}
    exposed, providers, used = {}, {}, {}
    calls, titles, sources = [], [], []
    split = _split(steps[0]) if steps[0]["op"] == "separate/1" else ()
    composite = _composite(item, params, exposed, used)
    if composite:
        titles.append(composite["title"])
    for index, step in enumerate(steps):
        op = step["op"]
        if "plugin" in step:
            if step["plugin"] != owner:
                raise ValueError("A recipe may pin only its own worker")
            providers[op] = owner
        if composite:
            continue
        if op not in pipeline._contracts():
            raise ValueError("This operation requires a supported Studio workflow")
        host, schema = pipeline._contracts()[op]
        if host["needs"] == "clip":
            if not index and item["needs"] != "clip":
                raise ValueError("Selection required")
            sources.append(_source(step.get("clip"), index, split))
        else:
            if item["needs"] != "none" or "clip" in step:
                raise ValueError("Unexpected layer target")
            sources.append(None)
        if op == "separate/1":
            if index:
                raise ValueError("Separation requires the original selection")
            calls.append(_Call(op, {}, {}))
            titles.append({"en": "Separate tracks", "zh": "分离音轨"})
        else:
            calls.append(_arguments(index, step, host, schema, params, exposed, used))
            titles.append(host["title"])
    keep = bool(split and steps[0].get("args", {}).get("original") == "keep")
    presets = frozenset(i for i, call in enumerate(calls)
                        if call.fields.get("prompt") in exposed
                        and get_origin(exposed[call.fields["prompt"]][0]) is Literal)
    route = pipeline.RecipeRoute(tuple(sources), split, keep=keep, presets=presets)
    if not providers or set(used) != set(params):
        raise ValueError("Missing provider or unused parameters")
    schema = create_model(name, __base__=Args, **exposed)
    label = " → ".join(row["en"].rstrip("…") for row in titles)
    label_zh = " → ".join(row["zh"].rstrip("…") for row in titles)
    purpose = "Process the whole selected clip in order" if item["needs"] == "clip" else "Create new timeline layers"
    # Same operation, different plugin: let tool search distinguish them.
    display = model_catalog_ops._label(item["plugin"]["name"])
    action = model_catalog_ops._label(item["id"].rsplit(":", 1)[-1].replace("-", " "))
    if action and action.casefold() not in display.casefold():
        display = " · ".join(filter(None, (display, action)))
    if display:
        label, label_zh = f"{display} · {label}", f"{display} · {label_zh}"
    purpose = f"Installed plugin action · {label}. {purpose}."
    picker = (calls[0].op, owner) if len(calls) == 1 and presets else None
    if picker:
        purpose += " Select the closest matching preset, or ask if none fits."
    operation = Operation(purpose, schema, partial(_prepare, calls, providers, route, composite),
                          preset_provider=picker,
                          external=False, label="Plugin · " + label, label_zh="插件 · " + label_zh)
    return name, operation


def _prepare(calls, providers, route, composite, chat, steps):
    [step] = steps
    name = step["op"]
    t = chat.t

    def current():
        chat.studio.workflow.plans.refresh()
        spec = catalog(chat).get(name)
        if spec is None:
            raise ProjectError(t("This recipe changed. Request a new preview.", "此任务已更改，请重新生成试听。"))
        return spec

    values = current().fields.model_validate({k: v for k, v in step.items() if k != "op"}).model_dump(exclude_none=True)
    if composite:
        card = tasks.propose(chat.studio, chat.project, chat.ctx, chat.previous, getattr(chat, "model", None), t,
                             recipe=composite["id"], recipe_args=values, providers=providers)
    else:
        steps = [call.bind(values) for call in calls]
        card = pipeline.prepare(chat, steps, providers=providers, route=route)
    if render := card.get("render"):
        def checked(cancel):
            current()
            preview = render(cancel)
            apply = preview["execute"]

            def checked_apply():
                current()
                return apply()

            return dict(preview, execute=checked_apply)

        card["render"] = checked
    return card


def prefer_pickers(tools, executor, ready):
    """Avoid offering a duplicate free-text action when only named pickers can run."""
    by_contract = {}
    for spec in tools.values():
        if spec.preset_provider:
            op, owner = spec.preset_provider
            by_contract.setdefault(op, set()).add(owner)
    for op, owners in by_contract.items():
        if op not in tools or not tools[op].model_options:
            continue
        local = [p for p in executor.candidates(op) if p.id in ready and p.variant and tasks._local(p)]
        if local and all(p.id in owners and not p.op(op).auto for p in local):
            del tools[op]


def compatibility(item):
    """Static feedback for plugin authors. Runtime eligibility still depends on the project."""
    try:
        _operation(item)
    except (ValidationError, TypeError, KeyError, RecursionError):
        return "Menu only. Check the argument types, defaults and references."
    except ValueError as exc:
        return f"Menu only. {exc}."
    return "Compatible recipe. Requires eligible local workers and a matching project selection."


def _entries(executor, project, ctx, previous, *, legacy=False):
    if (not project or ctx.get("dirty") or "rangeStart" in ctx
            or any((previous or {}).get(key) for key in ("pending", "revise", "speaker", "span", "level"))):
        return {}
    clip = None
    if cid := ctx.get("clip"):
        try:
            clip = editable(project, cid)
        except ProjectError:
            return {}
        if not clip.take or clip.status != "ok" or project.track(clip.track) is book_project.narration_track(project):
            return {}
    elif ctx.get("direct"):
        return {}
    if not getattr(executor, "bindings", None):
        return {}
    try:
        entries = recipes.everything(executor.registry)
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RecursionError):
        return {}
    available = None
    tools = {}
    for item in entries:
        if not item.get("plugin") or legacy and (item["needs"] != "clip" or item["params"]):
            continue
        if ctx.get("direct") and item["needs"] != "clip":
            # A preset may bake in project-clock placement. Only explicit
            # host layers expose a selection-relative placement contract.
            continue
        if item["needs"] == "clip" and (not clip or clip.kind not in item["kinds"]):
            continue
        if available is None:
            available = pipeline.catalog(executor, clip, direct=ctx.get("direct"))
        try:
            first = item["steps"][0]["op"]
            if first not in available:
                continue
            for step in item["steps"]:
                op = step["op"]
                if op not in executor.bindings or not executor.candidates(op):
                    raise ValueError("Missing operation")
                if owner := step.get("plugin"):
                    if not any(p.id == owner and tasks._local(p) for p in executor.candidates(op)):
                        raise ValueError("No local provider")
            name, spec = _operation(item)
        except (KeyError, TypeError, ValueError, RecursionError):
            # A malformed extension cannot remove ordinary Studio controls.
            continue
        tools[item["id"]] = (name, spec)
    return tools


def catalog(chat) -> dict[str, Operation]:
    return dict(_entries(chat.studio.workflow.plans, chat.project, chat.ctx, chat.previous).values())


def legacy(executor, project, context, previous):
    """Keep parameterless Task IDs without exposing unchecked plugin templates."""
    return _entries(executor, project, context, previous, legacy=True)
