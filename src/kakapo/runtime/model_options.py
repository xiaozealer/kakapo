"""User preferences, project overrides and one-run options share a worker's public scalar schema.

Only an explicit value crosses the worker boundary. An absent field always means the
worker chooses, including for downloaded models without any option declarations.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from kakapo import storage
from kakapo.runtime import chat_options, option_discovery

# Native text inference, shared by compatible local folders. Audio listening uses a
# different decoder. A zero temperature preserves the runtime's greedy sampler.
CHAT = {
    "temperature": dict(type="number", minimum=0, maximum=2, step=0.05, default=0,
                        about={"en": "Sampling applies to free text. On PyTorch, only the model test uses it. Structured agent replies always use greedy decoding.",
                               "zh": "采样只影响自由文本。PyTorch 目前仅在测试模型时使用采样。结构化智能体回复始终使用贪心解码。"},
                        label={"en": "Temperature (0 for deterministic decoding)", "zh": "温度（0 为贪心解码）"}),
    "top_p": dict(type="number", minimum=0, maximum=1, step=0.01, default=0, advanced=True,
                  label={"en": "Top p (0 disables, requires temperature)", "zh": "Top p（需启用温度，0 为关闭）"}),
    "min_p": dict(type="number", minimum=0, maximum=1, step=0.01, default=0, advanced=True,
                  label={"en": "Min p (0 disables, requires temperature)", "zh": "Min p（需启用温度，0 为关闭）"}),
    "top_k": dict(type="integer", minimum=0, maximum=256, default=0, advanced=True,
                  label={"en": "Top k (0 disables, requires temperature)", "zh": "Top k（需启用温度，0 为关闭）"}),
}

_PRIVATE = re.compile(r"password|token|secret|credential|authorization|api_?key|endpoint|url|path|file|folder|directory|command|headers|proxy|cookie", re.I)
_METADATA = {"type", "label", "about", "default", "minimum", "maximum", "enum", "step", "advanced"}


def _number(x):
    return type(x) in (int, float) and -1e308 <= x <= 1e308 and math.isfinite(x)


def _accepts(spec, value):
    kind = spec.get("type")
    if kind == "integer" and type(value) is not int:
        return False
    if kind == "boolean" and type(value) is not bool:
        return False
    if kind == "number" and not _number(value):
        return False
    if kind == "string" and type(value) is not str:
        return False
    if type(value) is str:
        if not value.strip() or len(value) > 256 or any(ord(c) < 32 for c in value):
            return False
    elif type(value) is not bool:
        if not _number(value) or not spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf):
            return False
    if "enum" in spec:
        # JSON.stringify turns 3.0 into 3. Only numeric schemas can equate them.
        return any((type(x) is type(value) or (kind == "number" and _number(x))) and value == x
                   for x in spec["enum"])
    return True


def _public(name, raw, variant):
    if not re.fullmatch("[a-z][a-z0-9_]{0,47}", name) or _PRIVATE.search(name) or not isinstance(raw, dict):
        return None
    if "variants" in raw and (not isinstance(raw["variants"], list) or variant not in raw["variants"]):
        return None
    kind = raw.get("type")
    if kind not in ("integer", "number", "boolean", "string", None) or (not kind and "enum" not in raw):
        return None
    if any(k in raw and not _number(raw[k]) for k in ("minimum", "maximum", "step")):
        return None
    if raw.get("minimum", -math.inf) > raw.get("maximum", math.inf) or raw.get("step", 1) <= 0:
        return None
    spec = {k: v for k, v in raw.items() if k in _METADATA}
    choices = spec.get("enum", [])
    if "enum" in spec and (not isinstance(choices, list) or not 1 <= len(choices) <= 256):
        return None
    if not all(_accepts(spec, v) for v in choices) or ("default" in spec and not _accepts(spec, spec["default"])):
        return None
    if not isinstance(spec.get("label"), dict):
        spec.pop("label", None)
    elif not all(isinstance(v, str) for v in spec["label"].values()):
        return None
    if not isinstance(spec.get("about"), str):
        spec.pop("about", None)
    return spec


def schema(plugin, op, *, workspace=None):
    """Resolve a single operation on a single variant. Never union incompatible ranges."""
    fields = {}
    variant = getattr(plugin, "variant", None)
    if variant and not getattr(plugin, "remote", False):
        operations = getattr(plugin.manifest, "ops", ())
        for item in operations:
            if op != "load/1" and item.contract != op:
                continue
            for name, raw in (item.options or {}).items():
                if not isinstance(raw, dict) or raw.get("scope", "run") != ("load" if op == "load/1" else "run"):
                    continue
                if spec := _public(name, raw, variant.name):
                    fields[name] = spec
        if op != "load/1":  # a runtime model's own spec: its safe tuning controls, under what its manifest declares
            from kakapo.runtime import runtime_settings

            for name, raw in runtime_settings.fields(plugin, op, workspace).items():
                if name not in fields and (spec := _public(name, raw, variant.name)):
                    fields[name] = {**spec, "source": "runtime"}
    return {"type": "object", "properties": fields, "additionalProperties": False}


def _checked(fields, values):
    if not isinstance(values, dict):
        raise ValueError("Model settings must be an object.")
    for key, value in values.items():
        if key not in fields:
            raise ValueError("This model does not support the requested setting.")
        if not _accepts(fields[key], value):
            raise ValueError(f"Invalid value for {key}. Check the model's allowed values.")
    return dict(values)


def validate(plugin, op, values, *, workspace=None):
    return _checked(schema(plugin, op, workspace=workspace)["properties"], values)


def _path(workspace):
    return Path(workspace) / "studio" / "custom" / "model-options.json"


def _read(workspace):
    data = storage.read_json(_path(workspace), {})
    if not isinstance(data, dict):
        raise ValueError("Cannot read model preferences.")
    return data


def _mapping(value):
    if not isinstance(value, dict):
        raise ValueError("Cannot read model preferences.")
    return value


def _profile(data, model, op, fields, project=None):
    # After a plugin upgrade only still-valid overrides should affect the next take.
    row = _mapping(_mapping(data.get(model, {})).get(op, {}))

    def valid(values):
        return {k: v for k, v in _mapping(values).items() if k in fields and _accepts(fields[k], v)}

    return dict(defaults=valid(row.get("defaults", {})),
                project=valid(_mapping(row.get("projects", {})).get(project, {})) if project else {},
                presets={k: valid(v) for k, v in _mapping(row.get("presets", {})).items()})


def resolve(workspace, plugin, op, *, project=None, overrides=None):
    """Return validated non-default arguments only. Do not materialize absent defaults."""
    if overrides is None and not _path(workspace).exists():
        return {}
    fields = schema(plugin, op, workspace=workspace)["properties"]
    explicit = _checked(fields, {} if overrides is None else overrides)
    if not fields:
        return {}
    saved = _profile(_read(workspace), plugin.id, op, fields, project)
    return {**saved["defaults"], **saved["project"], **explicit}


def _template_fields(folder):
    from kakapo import llm_builtin

    return chat_options.fields(folder) if llm_builtin.capabilities().native_tools else {}


def chat_settings(workspace, folder):
    if not folder:
        return {}
    return _chat_defaults(workspace, folder, _template_fields(folder))


def _chat_defaults(workspace, folder, fields):
    return _profile(_read(workspace), str(Path(folder).resolve()), "chat/1", {**CHAT, **fields})["defaults"]


def assistant_settings(workspace, folder):
    fields = _template_fields(folder)
    defaults = {key: spec["default"] for key, spec in fields.items() if "default" in spec}
    return {**defaults, **_chat_defaults(workspace, folder, fields)}


def observe(workspace, plugin, client, op, options):
    """Record only public option names accepted in a successful worker run, once per loaded worker."""
    from kakapo.runtime import discovery

    try:
        seen = getattr(client, "observed_options", set())
        for contract, given in ((op, options), ("load/1", getattr(client, "loaded_option_names", ()))):
            pending = {k for k in given or () if (contract, k) not in seen}
            if not pending:
                continue
            accepted = sorted(pending & schema(plugin, contract, workspace=workspace)["properties"].keys())
            if accepted:
                discovery.record_observation(workspace, plugin.id, discovery.identity(plugin), contract, "reported",
                                             {"options": accepted})
            seen.update((contract, key) for key in pending)
        client.observed_options = seen
    except Exception:
        pass  # Optional evidence must never discard a successful render.


def catalog(plugins, folders, *, workspace=None):
    from kakapo import config
    from kakapo.runtime import chat_discovery, discovery

    workspace = workspace or config.workspace()
    evidence = discovery.option_observations(workspace)
    for plugin in plugins:
        if not plugin.variant or plugin.remote or plugin.manifest.protocol != 1:
            continue
        metadata = None
        for op in [*plugin.ops, "load/1"]:
            spec = schema(plugin, op, workspace=workspace)
            fields = spec["properties"]
            if not fields:
                continue
            if metadata is None:
                metadata = option_discovery.plugin_data(plugin, workspace)
                observed = evidence.get(discovery.identity(plugin), {}) if evidence else {}
            origin, layers = metadata
            sources = {key: field.get("source", "plugin") for key, field in fields.items()}
            yield dict(model=plugin.id, name=plugin.name, op=op, schema=spec, sources=sources, **origin,
                       **option_discovery.describe(fields, layers, observed, op))
    for folder in folders:
        fields = {**CHAT, **_template_fields(folder)}
        sources = {key: spec.get("source", "runtime") for key, spec in fields.items()}
        origin, layers = option_discovery.chat(folder)
        observed = evidence.get(chat_discovery.option_key(folder), {}) if evidence else {}
        yield dict(model=str(folder), name=Path(folder).name, op="chat/1", sources=sources,
                   schema=dict(type="object", properties=fields, additionalProperties=False), **origin,
                   **option_discovery.describe(fields, layers, observed, "chat/1"))


def _identity(row):
    return str(Path(row["model"]).resolve()) if row["op"] == "chat/1" and Path(row["model"]).is_absolute() else row["model"]


def profiles(workspace, entries, project):
    data = _read(workspace)
    return [{**entry, **_profile(data, _identity(entry), entry["op"], entry["schema"]["properties"], project)}
            for entry in entries]


def save(workspace, entry, *, values, scope, project=None, preset=None):
    checked = _checked(entry["schema"]["properties"], {} if values is None else values)
    if scope == "project" and (not project or entry["op"] in ("load/1", "chat/1")):
        raise ValueError("Select a project for operation overrides.")
    if scope == "preset":
        preset = (preset or "").strip()
        if not 1 <= len(preset) <= 64 or not preset.isprintable() or preset in ("__proto__", "constructor", "prototype"):
            raise ValueError("Choose a preset name of 1 to 64 printable characters.")
    if scope not in ("defaults", "project", "preset"):
        raise ValueError("Unknown scope.")
    path = _path(workspace)
    with storage.locked_update(path):
        data = _read(workspace)
        row = _mapping(_mapping(data.setdefault(_identity(entry), {})).setdefault(entry["op"], {}))
        if scope == "defaults":
            target, key = row, "defaults"
        elif scope == "project":
            target, key = _mapping(row.setdefault("projects", {})), project
        else:
            target, key = _mapping(row.setdefault("presets", {})), preset
        if values is None:
            target.pop(key, None)
        else:
            target[key] = checked
        storage.write_json(path, data)
