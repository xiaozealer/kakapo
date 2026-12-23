"""Offline recommendations for controls the selected local worker can actually accept.

Only a validated scalar can reach the settings panel. No downloads, imports of model
packages, template rendering, or inference. A recommendation never writes a preference.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from kakapo.runtime import chat_options

_LIMIT = 1 << 20
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")


def _read(path):
    try:
        if not path.is_file() or path.stat().st_size > _LIMIT:
            return {}
        with path.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
        value = json.loads(data) if len(data) <= _LIMIT else None
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _origin(repo, revision):
    if not isinstance(repo, str) or ".." in repo or not _REPO.fullmatch(repo):
        return {}
    if revision and (not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{40}", revision)):
        return {}  # never substitute the latest card for an unresolvable pin
    return {"repo": repo, "revision": revision or None}


def _layers(folder):
    config = _read(folder / "config.json")
    nested = config.get("generation_config")
    yield "config.json", config
    if isinstance(nested, dict):
        yield "config.json", nested
    yield "generation_config.json", _read(folder / "generation_config.json")


def chat(folder):
    folder = Path(folder)
    source = _read(folder / ".voice-source.json")
    origin = _origin(source.get("repo"), source.get("revision"))
    layers = list(_layers(folder))
    if preferred := chat_options.recommendation(folder):
        value, name = preferred
        layers.append((name, {"reasoning_effort": value}))
    return origin, layers


def plugin_data(plugin, workspace):
    from kakapo.runtime import setup

    # Multi-component pipelines often have extra encoders, aligners and vocoders.
    # Do not attribute the auxiliary model's metadata to the primary one.
    weights = [w for w in plugin.variant.weights if not w.owner]
    main = next((w for w in weights if w.name == "main"), weights[0] if len(weights) == 1 else None)
    if not main:
        return {}, []
    origin = _origin(main.repo, main.revision) if main.source == "huggingface" and not main.gated else {}
    if main.source not in ("huggingface", "script") or main.shared:
        return origin, []
    try:
        folder = Path(setup.weights_paths(plugin, workspace)[main.name])
    except (OSError, KeyError, ValueError, RuntimeError):
        return origin, []
    if folder.parent.name == "snapshots" and origin:
        origin = _origin(main.repo, main.revision or folder.name)
    return origin, list(_layers(folder))


def describe(fields, layers, observed, op):
    from kakapo.runtime.model_options import _accepts

    # A later, more specific file supersedes an earlier one. Never fall back
    # to stale sampling values when a model explicitly disables sampling.
    values = {}
    for filename, data in layers:
        for key in fields.keys() & data.keys():
            values[key] = (filename, data[key])
        if "do_sample" in data:
            values["do_sample"] = (filename, data["do_sample"])
    if values.get("do_sample", (None, True))[1] is not True:
        for key in ("temperature", "top_k", "top_p", "min_p"):
            values.pop(key, None)
    recommendations = {}
    for key, spec in fields.items():
        if key not in values:
            continue
        filename, value = values[key]
        if _accepts(spec, value) and (not isinstance(value, str) or "enum" in spec):
            recommendations[key] = dict(value=value, source=filename, state="expected")
    used = observed.get(op, {}).get("reported", {}).get("options", [])
    states = {k: "verified" if isinstance(used, list) and k in used else "expected" for k in fields}
    return dict(recommendations=recommendations, states=states)
