"""Shared external action contract. Also used by the standard-library MCP launcher."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from enum import Enum


class ToolError(Enum):
    """Safe preflight observations. Never send exception text to the model."""

    DURATION = "selection_too_long"
    SCOPE = "tool_cannot_cover_requested_scope"
    SPEAKER = "unknown_speaker"


VERSION = "studio.actions/1"
# Shared transport bounds for the editor, MCP and local assistant. Models
# still enforce their own context windows. These are not prompt truncation.
MAX_MESSAGE_CHARS = 64 * 1024
MAX_STEPS = 64
SEQUENCE = "studio_preview_actions"


def function_name(operation):
    """One wire name for an editor action in MCP and local function calling."""
    return "studio_" + operation.replace("/", "_")


def function_names(operations):
    """Never alias two operations after adapting version separators for model APIs."""
    names = [(key, function_name(key)) for key in operations]
    counts = Counter(name for _, name in names)
    return {key: name for key, name in names if counts[name] == 1 and name != SEQUENCE}


def versioned(actions):
    """A stable schema fingerprint, independent of selection IDs, project revisions and inbox contents."""
    menu = dict(contract=VERSION, max_steps=MAX_STEPS, actions=actions)
    data = json.dumps(menu, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return dict(menu, schema_hash=hashlib.sha256(data.encode()).hexdigest())


# Declarations come from trusted Studio adapters. Refuse an operation as a
# whole if it would give an outside caller control over files or permissions.
_PRIVATE = set("api apikey auth authorization bearer consent context credential credentials endpoint external file filename files "
               "folder directory header headers key op message password path paths permission permissions remote rights root secret "
               "steps token uri url approve approval confirm execute undo attest attestation".split())
_FIELD_KEYS = set("type description enum const minimum maximum exclusiveMinimum exclusiveMaximum minLength maxLength "
                  "pattern minItems maxItems title default items".split())


def _safe_field(name, field):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][a-zA-Z0-9_]{0,63}", name):
        return False
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower().split("_")
    private = _PRIVATE.intersection(words)
    # Numeric inference steps are a model control, never a nested operation list.
    if private == {"steps"} and name.startswith("setting_") and isinstance(field, dict) and field.get("type") in ("integer", "number"):
        private = set()
    if name.lower() == "out" or private:
        return False
    if not isinstance(field, dict) or not field.keys() <= _FIELD_KEYS:
        return False
    if field.get("type") == "array":
        items = field.get("items")
        if isinstance(items, dict) and items.get("type") == "object":
            return _safe_record(items)
        return _safe_field(name, items)
    return "items" not in field and field.get("type") in ("string", "integer", "boolean", "number")


def _safe_record(item):
    """A list may hold small closed records of plain values, so one call can name several things.

    One level only: no lists or records inside a record, and never an open one.
    """
    if not item.keys() <= {"type", "properties", "required", "additionalProperties", "title", "description"}:
        return False
    props, required = item.get("properties"), item.get("required", [])
    return (item.get("additionalProperties") is False and isinstance(props, dict) and 0 < len(props) <= 12
            and all(_safe_field(k, v) and v.get("type") != "array" for k, v in props.items())
            and isinstance(required, list) and all(isinstance(k, str) and k in props for k in required))


def inline(schema):
    """Write out the local record definitions of list items. Anything else that refers elsewhere stays as it is."""
    if not isinstance(schema, dict) or not isinstance(schema.get("$defs"), dict) or not isinstance(schema.get("properties"), dict):
        return schema
    defs, props = schema["$defs"], {}
    for key, field in schema["properties"].items():
        items = field.get("items") if isinstance(field, dict) else None
        if isinstance(items, dict) and set(items) == {"$ref"} and isinstance(items["$ref"], str):
            record = defs.get(items["$ref"].removeprefix("#/$defs/"))
            if isinstance(record, dict) and "$ref" not in json.dumps(record):
                field = dict(field, items={k: v for k, v in record.items() if k != "title"})
        props[key] = field
    return {**{k: v for k, v in schema.items() if k != "$defs"}, "properties": props}


def public_schema(item) -> dict | None:
    """Return closed public parameters or None. Studio validates values again before preparing a preview."""
    if not isinstance(item, dict) or item.get("external") is not True:
        return None
    return data_schema(item.get("id"), item.get("parameters"))


def data_schema(name, schema):
    """Reject private or open-ended fields before exposing a schema to any model."""
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,46}(?:/[0-9]{1,4})?", name):
        return None
    schema = inline(schema)
    if not isinstance(schema, dict) or schema.get("type") != "object" or schema.get("additionalProperties", False) is not False:
        return None
    if not schema.keys() <= {"type", "properties", "required", "title", "description", "additionalProperties"}:
        return None
    props, required = schema.get("properties", {}), schema.get("required", [])
    if not isinstance(props, dict) or not all(_safe_field(k, v) for k, v in props.items()):
        return None
    if not isinstance(required, list) or any(not isinstance(k, str) or k not in props for k in required):
        return None
    return dict(type="object", properties=props, required=required, additionalProperties=False)
