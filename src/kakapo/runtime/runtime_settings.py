"""Settings a runtime's own model specs offer for a model it runs (a data-only plugin with [model] runtime and family).

A runtime whose families file names where its specs are (`specs`, a folder inside its weights entry `specs_in`, one
<family>.json per family, each listing `options.request` as {name, type, description, default, min, max, values}) has
those read at the time they are asked for: a model added before this existed, or a family added by a newer runtime
version, gets its settings with no new install and no table of models here. The same rules hold for every family:

  - only a scalar the request takes (int, float, bool): never a path, audio, text, list or enum route;
  - only a tuning control of a kind the studio knows how to offer safely (CONTROLS: steps, guidance, seed, sampling,
    automatic pitch alignment outside conversion), never one that routes the work, sets conversion pitch or names an input;
  - never one the operation itself fills from the item (OWNED: an item's seed, the family's pitch option `pitch_as`,
    its description option `prompt_as`, its `route`);
  - ranges and defaults are the spec's own; a value absent stays absent, so the runtime keeps choosing.

The audio.cpp worker applies what the studio validated against these same fields (its convert, speak, generate and
transcribe requests), after its own defaults and before what the item owns.
"""
from __future__ import annotations

import json
import math
import re
import tomllib
from functools import lru_cache
from pathlib import Path

LIMIT = 1 << 20  # a spec larger than this is not read
TYPES = {"int": "integer", "float": "number", "bool": "boolean"}
# the kinds of tuning control offered, by name: (kind, pattern, advanced)
CONTROLS = (
    ("steps", re.compile(r"(num_)?([a-z0-9]+_)?steps"), False),
    ("guidance", re.compile(r"([a-z0-9]+_)*(guidance|cfg)(_scale|_strength)?"), False),
    ("seed", re.compile(r"seed"), False),
    ("sampling", re.compile(r"temperature|top_k|top_p|min_p|repetition_penalty"), True),
    ("pitch_alignment", re.compile(r"(auto|use)_([a-z0-9]+_)*(pitch|f0)(_[a-z0-9]+)*"), False),
)
NEVER = re.compile(r"shift_steps|semitone|^route$|path|file|dir|url|text|lyrics|prompt|voice|speaker|audio", re.I)
# what an operation's item gives the worker itself, whatever its family takes
OWNED = {"speak/1": {"seed"}, "music/1": {"seed"}, "sfx/1": {"seed"}}


ZH_LABELS = {
    "num_steps": "步数", "num_inference_steps": "推理步数", "guidance_scale": "引导强度",
    "seed": "随机种子", "auto_pitch_shift": "自动匹配音高", "use_pitch_shift": "匹配音高",
    "auto_f0_adjust": "自动调整基频", "temperature": "温度", "repetition_penalty": "重复惩罚",
}


def _number(x):
    return type(x) in (int, float) and -math.inf < x < math.inf


def _kind(name, kind):
    for what, pattern, advanced in CONTROLS:
        if pattern.fullmatch(name) and not NEVER.search(name):
            if (what == "pitch_alignment") != (kind == "boolean") or (what in ("steps", "seed") and kind != "integer"):
                return None  # a count of steps or a seed is a whole number; only an alignment is on or off
            return what, advanced
    return None


def label(name):
    words = re.sub(r"^num_", "", name).replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def project(spec, contract, row=None):
    """{name: field} of a family spec's request options that are safe tuning controls for `contract`, in
    model_options' scalar schema. row: the family's row of the runtime's families file (what it owns)."""
    row = row or {}
    owned = set(OWNED.get(contract, ())) | {x for x in (row.get("pitch_as"), row.get("prompt_as")) if isinstance(x, str)} | {"route"}
    out = {}
    options = spec.get("options") if isinstance(spec, dict) else None
    request = options.get("request") if isinstance(options, dict) else None
    for raw in request if isinstance(request, list) else ():
        if not isinstance(raw, dict) or not isinstance(raw.get("type"), str) or raw.get("required") is True:
            continue
        name, kind = raw.get("name"), TYPES.get(raw.get("type"))
        if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]{0,47}", name) or kind is None or name in owned:
            continue
        found = _kind(name, kind)
        if found is None:
            continue
        # A multi-task family can also expose autoregressive text controls. The shared
        # request schema alone does not establish that conversion consumes those.
        # The conversion operation owns pitch. Old auto-alignment defaults are
        # ignored by profile resolution rather than re-applied to every window.
        if contract == "convert_voice/1" and found[0] in ("sampling", "pitch_alignment"):
            continue
        field = {"type": kind, "label": {"en": label(name)}}
        if name in ZH_LABELS:
            field["label"]["zh"] = ZH_LABELS[name]
        if isinstance(raw.get("description"), str) and raw["description"].strip():
            field["about"] = raw["description"].strip()[:400]
        if kind != "boolean":
            low, high = raw.get("min"), raw.get("max")
            if _number(low):
                field["minimum"] = low
            if _number(high):
                field["maximum"] = high
            if "minimum" in field and "maximum" in field and field["minimum"] > field["maximum"]:
                continue
            if kind == "integer" and any(k in field and type(field[k]) is not int for k in ("minimum", "maximum")):
                continue
            if kind == "integer":
                field["step"] = 1
        default = raw.get("default")
        if default is not None:
            if kind == "number" and type(default) is int:
                default = float(default)
            if kind == "integer" and type(default) is float and default.is_integer():
                default = int(default)
            fits = (type(default) is bool) if kind == "boolean" else (
                type(default) is int if kind == "integer" else _number(default) and type(default) is not bool)
            if fits and (kind == "boolean" or field.get("minimum", -math.inf) <= default <= field.get("maximum", math.inf)):
                field["default"] = default
        if found[1]:
            field["advanced"] = True
        out[name] = field
    return out


@lru_cache(maxsize=64)
def _read_json(path, stamp):
    try:
        with open(path, "rb") as f:
            data = f.read(LIMIT + 1)
        if len(data) > LIMIT:
            return None
        value = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


@lru_cache(maxsize=16)
def _read_toml(path, stamp):
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None


def _stamped(path):
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return str(path), (st.st_mtime_ns, st.st_size)


def spec_for(plugin, contract, workspace=None):
    """(spec, row) of the family a runtime model is of, from the runtime's own specs; (None, None) when it has none."""
    model = getattr(plugin.manifest, "model", None)
    if model is None or not getattr(model, "family", "") or plugin.variant is None:
        return None, None
    folder = Path(plugin.code_folder)  # a runtime model runs from its runtime's folder
    stamped = _stamped(folder / "plugin.toml")
    families = _runtime_families(*stamped) if stamped else ""
    if not families:
        return None, None
    stamped = _stamped(folder / families)
    table = _read_toml(*stamped) if stamped else None
    if not table or not isinstance(table.get("specs"), str) or not isinstance(table.get("specs_in"), str):
        return None, None
    row = (table.get(str(contract).split("/")[0]) or {}).get(model.family)
    if not isinstance(row, dict):
        return None, None
    family = row.get("family") or model.family
    if not re.fullmatch("[A-Za-z0-9_.-]{1,96}", family) or ".." in table["specs"] or Path(table["specs"]).is_absolute():
        return None, None
    from kakapo.runtime import setup

    base = setup.weights_paths(plugin, workspace).get(table["specs_in"])
    if not base:
        return None, None
    stamped = _stamped(Path(base) / table["specs"] / f"{family}.json")
    return (_read_json(*stamped) if stamped else None), row


@lru_cache(maxsize=16)
def _runtime_families(manifest, stamp):
    """The families file a runtime plugin's manifest names ([runtime] families), "" for none."""
    table = _read_toml(manifest, stamp) or {}
    families = (table.get("runtime") or {}).get("families") if isinstance(table.get("runtime"), dict) else None
    return families if isinstance(families, str) and ".." not in families and not Path(families).is_absolute() else ""


def fields(plugin, contract, workspace=None):
    """The safe settings of a runtime model for one operation (run scope), {} for anything else."""
    if contract == "load/1" or contract not in (getattr(plugin, "ops", None) or ()):
        return {}
    try:
        spec, row = spec_for(plugin, contract, workspace)
    except Exception:  # noqa: BLE001 - settings are optional: a spec that cannot be read offers none
        return {}
    return project(spec, contract, row) if spec else {}
