"""Derive the local tool caller's controls from data. Never execute a model's template at discovery."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

MAX_RESPONSE = 32768
_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh")


def _source(folder):
    for filename in ("chat_template.jinja", "tokenizer_config.json"):
        path = Path(folder) / filename
        try:
            if path.stat().st_size > 2**21:
                return "", ""
            text = path.read_text(encoding="utf-8")
            if filename.endswith(".json"):
                data = json.loads(text)
                text = data.get("chat_template") if isinstance(data, dict) else None
            return (text, filename) if isinstance(text, str) and len(text) <= 131072 else ("", "")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            return "", ""
    return "", ""


@lru_cache(maxsize=32)
def _inspect(template):
    """Resolve literal membership tests and defaults from syntax only. Never render repository text."""
    if not template:
        return (), None
    from jinja2 import Environment, TemplateError, nodes

    try:
        template = re.sub(r"{%[-+]?\s*(?:end)?generation\s*[-+]?%}", "", template)
        tree = Environment(extensions=["jinja2.ext.loopcontrols"]).parse(template)
        inputs = {n.name for n in tree.find_all(nodes.Name) if n.ctx == "load"}
        switch = "enable_thinking" in inputs
        # Only a single unconditional binding is unambiguous. A mapping's public
        # choices are its keys, never the private numbers they map to.
        assignments = {}
        defaults = {}
        for statement in tree.body:
            if not isinstance(statement, nodes.Assign) or not isinstance(statement.target, nodes.Name):
                continue
            name, expr = statement.target.name, statement.node
            assignments[name] = expr if name not in assignments else None
            if (isinstance(expr, nodes.Filter) and expr.name in ("default", "d")
                    and isinstance(expr.node, nodes.Name) and expr.node.name == name
                    and expr.args and isinstance(expr.args[0], nodes.Const)):
                defaults[name] = expr.args[0].value
        choices = set()
        for node in tree.find_all(nodes.Compare):
            if not isinstance(node.expr, nodes.Name) or node.expr.name != "reasoning_effort":
                continue
            for op in node.ops:
                if op.op not in ("in", "notin"):
                    continue
                seq = assignments.get(op.expr.name) if isinstance(op.expr, nodes.Name) else op.expr
                if not isinstance(seq, (nodes.List, nodes.Tuple, nodes.Dict)):
                    continue
                items = [pair.key for pair in seq.items] if isinstance(seq, nodes.Dict) else seq.items
                if not 1 <= len(items) <= 32 or not all(isinstance(v, nodes.Const) and isinstance(v.value, str)
                        and re.fullmatch("[a-z][a-z0-9_-]{0,31}", v.value) for v in items):
                    continue
                choices.add(tuple(dict.fromkeys(v.value for v in items)))
        if len(choices) == 1:
            values = choices.pop()
            ordered = [k for k in _LEVELS if k in values or (k == "off" and switch)]
            levels = tuple(dict.fromkeys([*ordered, *values]))
            preferred = defaults.get("reasoning_effort")
            return levels, preferred if preferred in levels else None
        if switch:
            value = defaults.get("enable_thinking")
            return ("off", "on"), ("on" if value else "off") if type(value) is bool else None
    except (TemplateError, RecursionError, OverflowError, ValueError):
        pass
    return (), None


def recommendation(folder):
    template, filename = _source(folder)
    _, preferred = _inspect(template)
    return (preferred, filename) if preferred else None


def fields(folder):
    template, _ = _source(folder)
    levels, preferred = _inspect(template)
    if not levels and "tools" not in template:
        return {}
    options = {"response_tokens": dict(type="integer", minimum=512, maximum=MAX_RESPONSE, advanced=True,
        label={"en": "Assistant response limit (tokens, including reasoning)", "zh": "助手回复上限（含推理，单位为词元）"})}
    if len(levels) > 1:
        options["reasoning_effort"] = dict(type="string", source="template", enum=list(levels),
            label={"en": "Assistant reasoning", "zh": "助手推理强度"})
        # Keep Studio's existing default for known templates. A newly recognised
        # interface without an off switch inherits the template's native default.
        if "off" in levels:
            options["reasoning_effort"]["default"] = "low" if "low" in levels else "off"
        elif preferred:
            options["reasoning_effort"]["default"] = preferred
    return options


def template_options(effort, template=None):
    """A boolean switch and a named effort are distinct template conventions."""
    if effort is None:
        return {}
    levels = _inspect(template)[0] if isinstance(template, str) else ()
    if levels and effort in levels and "enable_thinking" not in template:
        return dict(reasoning_effort=effort)
    if effort in (False, True, "off", "on"):
        return dict(enable_thinking=effort in (True, "on"))
    if effort not in _LEVELS and effort not in levels:
        raise ValueError("Unsupported reasoning effort")
    return dict(enable_thinking=True, reasoning_effort=effort)
