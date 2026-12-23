"""Read a chat checkpoint's config.json the way the installed Transformers will, and fit whole numbers it writes where
the library's own schema asks for a decimal (Transformers 5 rejects `20` for a `float` field). Generic: the field types
come from the installed library's configuration classes, never from a list of models.

Only a lossless change is made: a JSON integer (not a boolean, at most 2**53 in size) becomes the same number as a float,
and only where the field's declared type accepts a float and not an integer, or is a list of floats. Every other value
is left as it is, for the library to judge. The downloaded files are never changed: a load whose config changed reads
from an overlay, a temporary folder holding the corrected config.json beside links to the checkpoint's other files.

Nothing here runs a repository's code (configs are built with the installed library's own classes, never through
auto_map), downloads, or reads weights. The library is imported only from the environment this runs in; without
Transformers nothing is changed."""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import re
import shutil
import tempfile
import types
import typing
from pathlib import Path

EXACT = 2 ** 53  # every integer up to this size is exactly a float
DEPTH = 6  # nested sub-configs followed at most this deep
MAX_CONFIG = 2 ** 20


class Refused(ValueError):
    """The config cannot be read safely (not an object, or oversized)."""


def read(folder) -> dict:
    path = Path(folder) / "config.json"
    if path.stat().st_size > MAX_CONFIG:
        raise Refused("Oversized model configuration.")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise Refused("Invalid model configuration.")
    return cfg


# --- declared types ---------------------------------------------------------------------------------------------------
# A field's type is reduced to what a JSON value can be: {"int", "float", "bool", "str", "none", "any", "other"} for a
# scalar, plus ("list", inner kinds) for a list or tuple. Strings (postponed annotations) are read with ast, not eval.

_NAMES = {"int": "int", "float": "float", "bool": "bool", "str": "str", "None": "none", "NoneType": "none",
          "Any": "any", "object": "any", "dict": "other", "Dict": "other"}
_LISTS = {"list", "List", "tuple", "Tuple", "Sequence"}


def kinds(tp) -> frozenset:
    try:
        return frozenset(_kinds(tp, 0))
    except (RecursionError, ValueError, TypeError, SyntaxError):
        return frozenset({"other"})


def _kinds(tp, depth):
    if depth > 8:
        return {"other"}
    if isinstance(tp, str):
        return _kinds_text(ast.parse(tp, mode="eval").body, depth)
    if tp is None or tp is type(None):
        return {"none"}
    if tp is typing.Any or tp is object:
        return {"any"}
    if tp in (int, float, bool, str):
        return {tp.__name__}
    origin = typing.get_origin(tp)
    if origin in (typing.Union, types.UnionType):
        return set().union(*(_kinds(a, depth + 1) for a in typing.get_args(tp)))
    if origin is typing.Literal:
        return {type(a).__name__ if type(a) in (int, float, bool, str) else "other" for a in typing.get_args(tp)}
    if origin in (list, tuple) or (isinstance(origin, type) and origin.__name__ == "Sequence"):
        args = [a for a in typing.get_args(tp) if a is not Ellipsis]
        inner = set().union(*(_kinds(a, depth + 1) for a in args)) if args else {"any"}
        return {("list", frozenset(inner))}
    if tp in (list, tuple):
        return {("list", frozenset({"any"}))}
    return {"other"}


def _kinds_text(node, depth):
    if depth > 8:
        return {"other"}
    if isinstance(node, ast.Constant) and node.value is None:
        return {"none"}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _kinds_text(ast.parse(node.value, mode="eval").body, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _kinds_text(node.left, depth + 1) | _kinds_text(node.right, depth + 1)
    name = _dotted(node)
    if name is not None:
        last = name.rsplit(".", 1)[-1]
        if last in _LISTS:
            return {("list", frozenset({"any"}))}
        return {_NAMES.get(last, "other")}
    if isinstance(node, ast.Subscript):
        head = (_dotted(node.value) or "").rsplit(".", 1)[-1]
        args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        args = [a for a in args if not (isinstance(a, ast.Constant) and a.value is Ellipsis)]
        if head == "Optional":
            return _kinds_text(args[0], depth + 1) | {"none"}
        if head == "Union":
            return set().union(*(_kinds_text(a, depth + 1) for a in args))
        if head in _LISTS:
            inner = set().union(*(_kinds_text(a, depth + 1) for a in args)) if args else {"any"}
            return {("list", frozenset(inner))}
    return {"other"}


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted(node.value)):
        return f"{base}.{node.attr}"
    return None


def _wants_float(scalars) -> bool:
    """A float is accepted and an integer is not, and nothing unknown could have taken the integer as it is."""
    return "float" in scalars and not scalars & {"int", "any", "other"}


def _exact(value) -> bool:
    return type(value) is int and -EXACT <= value <= EXACT


def fit(value, declared):
    """`value` with integers made floats where `declared` (kinds()) asks for a float; NotImplemented when unchanged."""
    scalars = {k for k in declared if isinstance(k, str)}
    if _exact(value) and _wants_float(scalars):
        return float(value)
    if isinstance(value, list):
        inner = [k[1] for k in declared if isinstance(k, tuple)]
        if not scalars & {"any", "other"} and len(inner) == 1 and _wants_float({k for k in inner[0] if isinstance(k, str)}) \
                and not any(isinstance(k, tuple) for k in inner[0]):
            if any(_exact(v) for v in value) and all(_exact(v) or type(v) is float or v is None for v in value):
                return [float(v) if _exact(v) else v for v in value]
    return NotImplemented


# --- the installed library's schema ------------------------------------------------------------------------------------

def library():
    """The installed Transformers' (version, CONFIG_MAPPING), or None when it is not installed here."""
    try:
        import transformers
        from transformers.models.auto.configuration_auto import CONFIG_MAPPING
    except Exception:
        return None
    return transformers.__version__, CONFIG_MAPPING


def config_class(mapping, model_type):
    if not isinstance(model_type, str) or not re.fullmatch(r"[\w-]{1,64}", model_type):
        return None
    try:
        return mapping[model_type]
    except Exception:  # unknown here: the library cannot judge this model type
        return None


def _fields(cls):
    try:
        return {f.name: f.type for f in dataclasses.fields(cls)}
    except TypeError:  # not a dataclass: an older Transformers declares no field types
        return {}


def _sub_class(mapping, cls, key, value):
    subs = getattr(cls, "sub_configs", None) or {}
    sub = subs.get(key) if isinstance(subs, dict) else None
    if sub is None:
        return None
    if getattr(sub, "__name__", "") == "AutoConfig" or not dataclasses.is_dataclass(sub):
        return config_class(mapping, value.get("model_type"))
    return sub


def normalize(cfg, mapping=None):
    """(the config with lossless int→float fits, [{"path", "from", "to"}]). Unchanged when the library is absent or
    does not know the model type. `cfg` itself is never modified."""
    if mapping is None:
        found = library()
        if found is None:
            return cfg, []
        mapping = found[1]
    cls = config_class(mapping, cfg.get("model_type"))
    if cls is None:
        return cfg, []
    changes = []
    return _normalize(mapping, cls, cfg, "", changes, 0), changes


def _normalize(mapping, cls, node, prefix, changes, depth):
    out = dict(node)
    declared = _fields(cls)
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            sub = _sub_class(mapping, cls, key, value) if depth < DEPTH else None
            if sub is not None:
                out[key] = _normalize(mapping, sub, value, f"{path}.", changes, depth + 1)
            continue
        if key not in declared:
            continue
        fitted = fit(value, kinds(declared[key]))
        if fitted is not NotImplemented:
            out[key] = fitted
            changes.append({"path": path, "from": value, "to": fitted})
    return out


def validate(cfg, mapping=None):
    """Return an empty string on success or a short reason on failure. Return None when the library cannot
    judge (no Transformers here, or a model type it does not know)."""
    if mapping is None:
        found = library()
        if found is None:
            return None
        mapping = found[1]
    cls = config_class(mapping, cfg.get("model_type"))
    if cls is None:
        return None
    try:
        cls.from_dict(json.loads(json.dumps(cfg)))
    except Exception as exc:  # the library's refusal, reported as data
        return short(exc)
    return ""


def short(exc) -> str:
    """One line, no file paths, at most 240 characters."""
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    text = re.sub(r"(?:/[^\s/'\"]+)+/([^\s/'\"]+)", r"\1", text)
    return text[:240]


# --- loading -----------------------------------------------------------------------------------------------------------

class Overlay:
    """A temporary folder that reads as the checkpoint with a corrected config.json. Keep it while the model may still
    read its files (lazily loaded weights), then cleanup(); removing links never touches what they point to."""
    def __init__(self, root, cfg):
        self._tmp = tempfile.TemporaryDirectory(prefix="vs-config-")
        self.path = Path(self._tmp.name)
        root = Path(root).resolve()
        try:
            for entry in root.iterdir():
                if entry.name != "config.json":
                    _link(entry.resolve(), self.path / entry.name)
            (self.path / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        except BaseException:
            self.cleanup()
            raise

    def cleanup(self):
        self._tmp.cleanup()


COPY_LIMIT = 64 * 2 ** 20


def _link(source, target):
    """A symbolic link; where those need privileges (Windows), a hard link, else a copy of a small file."""
    try:
        os.symlink(source, target, target_is_directory=source.is_dir())
        return
    except OSError:
        if source.is_dir():
            raise
    try:
        os.link(source, target)
    except OSError:
        if source.stat().st_size > COPY_LIMIT:
            raise
        shutil.copy2(source, target)


def prepare(root):
    """(folder to load from, Overlay or None, changes). The checkpoint itself when nothing needs to change, or when this
    environment has no Transformers to say what its fields are."""
    cfg = read(root)
    fitted, changes = normalize(cfg)
    if not changes:
        return Path(root), None, []
    overlay = Overlay(root, fitted)
    return overlay.path, overlay, changes


def describe(changes) -> str:
    shown = ", ".join(c["path"] for c in changes[:4]) + (f" and {len(changes) - 4} more" if len(changes) > 4 else "")
    return f"read {len(changes)} whole number{'s' if len(changes) != 1 else ''} as the decimals the library expects ({shown})"
