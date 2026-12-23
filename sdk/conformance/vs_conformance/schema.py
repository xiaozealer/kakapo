"""A small JSON Schema (draft 2020-12) validator: the keywords the Kakapo schemas use, and no more.

Known: $ref (local, "#/..."), type, const, enum, minimum, maximum, exclusiveMinimum, exclusiveMaximum, minLength,
maxLength, pattern, items, minItems, maxItems, uniqueItems, contains, required, properties, additionalProperties,
propertyNames, minProperties, maxProperties, allOf, anyOf, oneOf, not. Other keywords (title, description, $id) are
ignored. The schemas are the copies in schemas/ next to this file, kept identical to src/kakapo/ops/ by a test.
"""
from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

HERE = Path(__file__).resolve().parent / "schemas"


@cache
def load(name: str) -> dict:
    """A schema by file name, e.g. "speak_1.json"."""
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def op_schema(op: str) -> dict | None:
    """The schema file of an operation such as "speak/1", or None when the kit has none."""
    name = op.replace("/", "_") + ".json"
    return load(name) if (HERE / name).exists() else None


def validate(instance, schema: dict, ref: str | None = None) -> list[str]:
    """Errors (empty when valid). `ref` picks a part of the schema, e.g. "#/$defs/item"."""
    errors: list[str] = []
    node = _resolve(schema, ref) if ref else schema
    _check(instance, node, schema, "$", errors)
    return errors


def _resolve(root: dict, ref: str):
    if not ref.startswith("#"):
        raise ValueError(f"only local references are supported: {ref}")
    node = root
    for part in ref[1:].split("/"):
        if part:
            node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _is(x, t: str) -> bool:
    if t == "null":
        return x is None
    if t == "boolean":
        return isinstance(x, bool)
    if t == "integer":
        return (isinstance(x, int) and not isinstance(x, bool)) or (isinstance(x, float) and x.is_integer())
    if t == "number":
        return isinstance(x, (int, float)) and not isinstance(x, bool)
    if t == "string":
        return isinstance(x, str)
    if t == "array":
        return isinstance(x, list)
    if t == "object":
        return isinstance(x, dict)
    return False


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return type(a) in (int, float) and type(b) in (int, float) and a == b or (type(a) is type(b) and a == b)


def _check(x, s, root, p, errs):
    if s is True:
        return
    if s is False:
        errs.append(f"{p}: not allowed")
        return
    if "$ref" in s:
        _check(x, _resolve(root, s["$ref"]), root, p, errs)
    t = s.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_is(x, k) for k in types):
            errs.append(f"{p}: expected {' or '.join(types)}, got {json.dumps(x)[:60]}")
            return
    if "const" in s and not _same(x, s["const"]):
        errs.append(f"{p}: must be {json.dumps(s['const'])}")
    if "enum" in s and not any(_same(x, e) for e in s["enum"]):
        errs.append(f"{p}: must be one of {json.dumps(s['enum'], ensure_ascii=False)}, got {json.dumps(x, ensure_ascii=False)[:60]}")
    if _is(x, "number"):
        if "minimum" in s and x < s["minimum"]:
            errs.append(f"{p}: below the minimum {s['minimum']}")
        if "maximum" in s and x > s["maximum"]:
            errs.append(f"{p}: above the maximum {s['maximum']}")
        if "exclusiveMinimum" in s and x <= s["exclusiveMinimum"]:
            errs.append(f"{p}: must be above {s['exclusiveMinimum']}")
        if "exclusiveMaximum" in s and x >= s["exclusiveMaximum"]:
            errs.append(f"{p}: must be below {s['exclusiveMaximum']}")
    if isinstance(x, str):
        if "minLength" in s and len(x) < s["minLength"]:
            errs.append(f"{p}: shorter than {s['minLength']}")
        if "maxLength" in s and len(x) > s["maxLength"]:
            errs.append(f"{p}: longer than {s['maxLength']}")
        if "pattern" in s and not re.search(s["pattern"], x):
            errs.append(f"{p}: {x[:60]!r} does not match {s['pattern']}")
    if isinstance(x, list):
        if "minItems" in s and len(x) < s["minItems"]:
            errs.append(f"{p}: fewer than {s['minItems']} items")
        if "maxItems" in s and len(x) > s["maxItems"]:
            errs.append(f"{p}: more than {s['maxItems']} items")
        if "items" in s:
            for i, v in enumerate(x):
                _check(v, s["items"], root, f"{p}[{i}]", errs)
        if s.get("uniqueItems") and any(_same(a, b) for i, a in enumerate(x) for b in x[i + 1 :]):
            errs.append(f"{p}: items are not unique")
        if "contains" in s and not any(not _sub(v, s["contains"], root) for v in x):
            errs.append(f"{p}: no item matches 'contains'")
    if isinstance(x, dict):
        for k in s.get("required", []):
            if k not in x:
                errs.append(f"{p}: missing {k!r}")
        props = s.get("properties", {})
        for k, v in x.items():
            if k in props:
                _check(v, props[k], root, f"{p}.{k}", errs)
            elif "additionalProperties" in s:
                _check(v, s["additionalProperties"], root, f"{p}.{k}", errs)
            if "propertyNames" in s:
                _check(k, s["propertyNames"], root, f"{p}.<{k}>", errs)
        if "minProperties" in s and len(x) < s["minProperties"]:
            errs.append(f"{p}: fewer than {s['minProperties']} properties")
        if "maxProperties" in s and len(x) > s["maxProperties"]:
            errs.append(f"{p}: more than {s['maxProperties']} properties")
    for sub in s.get("allOf", []):
        _check(x, sub, root, p, errs)
    if "anyOf" in s:
        results = [_sub(x, sub, root) for sub in s["anyOf"]]
        if all(results):
            errs.append(f"{p}: matches none of anyOf ({'; '.join(min(results, key=len)[:2])})")
    if "oneOf" in s:
        results = [_sub(x, sub, root) for sub in s["oneOf"]]
        n = sum(1 for r in results if not r)
        if n != 1:
            hint = "; ".join(min(results, key=len)[:2]) if n == 0 else f"{n} match"
            errs.append(f"{p}: must match exactly one of oneOf ({hint})")
    if "not" in s and not _sub(x, s["not"], root):
        errs.append(f"{p}: matches a schema it must not")


def _sub(x, s, root) -> list[str]:
    errs: list[str] = []
    _check(x, s, root, "", errs)
    return errs
