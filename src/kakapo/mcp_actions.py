"""Map a local Studio action registry to MCP tools for one launcher-selected scope.

Only a pending proposal crosses this boundary. Studio keeps the actual preview,
private evidence, approval handles and undo callbacks in its own process.
"""
from __future__ import annotations

import json
import re

from kakapo.action_schema import MAX_MESSAGE_CHARS, MAX_STEPS, SEQUENCE, function_name, function_names, public_schema

DEFAULT_CONTEXT = {"workspace": "studio"}
CONTEXT_FIELDS = set("workspace lang project clip book chapter line voice rangeStart rangeEnd direct enhance playheadLine startLine endLine".split())
MESSAGE = dict(type="string", minLength=1, maxLength=MAX_MESSAGE_CHARS, description="The user's original request, including all constraints.")
SEQUENCED = ("transaction", "chain", "last")


class ToolError(Exception):
    """A tool's failure, told to the client in one plain sentence."""


def local(url):
    return bool(re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?/?", url, re.I))


def parse_context(value):
    """Selection data comes only from the local launcher. Studio validates its relationships."""
    scope = json.loads(value)
    if not isinstance(scope, dict) or not scope or not scope.keys() <= CONTEXT_FIELDS:
        raise ValueError("Invalid Studio scope")
    if any(not isinstance(v, (str, int, float, bool)) for v in scope.values()):
        raise ValueError("Invalid Studio selection")
    json.dumps(scope, allow_nan=False)
    return scope


def _with(schema, key, value):
    return dict(schema, required=[key, *schema["required"]], properties={key: value, **schema["properties"]})


class Proposals:
    def __init__(self, studio, context=None):
        self.studio = studio
        self.context = dict(DEFAULT_CONTEXT if context is None else context)

    def _post(self, endpoint, **fields):
        if not local(self.studio.url):
            raise ToolError("Studio proposals require a loopback connection.")
        try:
            result = self.studio.request("POST", "/api/actions/" + endpoint,
                                         dict(context=self.context, external=True, **fields))
        except (ToolError, ValueError, OSError):
            # Raw HTTP validation errors may echo file paths and user input.
            raise ToolError("Studio could not prepare this request. Check the selection and available actions in Studio.") from None
        if not isinstance(result, dict):
            raise ToolError("Studio did not return an action response.")
        return result

    def _catalog(self):
        items = self._post("list").get("actions")
        if not isinstance(items, list):
            return {}
        eligible = [(item, schema) for item in items if (schema := public_schema(item))]
        names = function_names(item["id"] for item, _ in eligible)
        return {item["id"]: (item, schema) for item, schema in eligible if item["id"] in names}

    def tools(self):
        try:
            actions = self._catalog()
        except ToolError:
            return []  # offline, older Studio or no external actions
        tools, variants = [], []
        for op, (item, schema) in actions.items():
            desc = item.get("description")
            purpose = desc if isinstance(desc, str) else op
            tools.append(dict(name=function_name(op), description=f"Propose for in-app approval only. {purpose}",
                              inputSchema=_with(schema, "message", MESSAGE)))
            if item.get("mode") in SEQUENCED:
                variants.append(_with(schema, "op", dict(type="string", enum=[op])))
        if variants:
            steps = dict(type="array", minItems=1, maxItems=MAX_STEPS, items=dict(anyOf=variants))
            tools.append(dict(name=SEQUENCE, description="Propose compatible steps together for in-app approval. Nothing is applied.",
                              inputSchema=dict(type="object", properties=dict(message=MESSAGE, steps=steps),
                                               required=["message", "steps"], additionalProperties=False)))
        return tools

    def call(self, name, args):
        # The companion MCP server's validator uses only the standard library.
        from kakapo.agent_tools import problems

        actions = self._catalog()  # availability and opt-in can change after tools/list
        message = args.get("message")
        if name == SEQUENCE:
            steps = args.get("steps")
            if set(args) != {"steps", "message"} or not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
                raise ToolError("Give a short sequence of Studio steps and the user's request.")
        else:
            op = next((op for op in actions if function_name(op) == name), None)
            if not op:
                raise ToolError("This Studio action is unavailable. Refresh the tool list.")
            steps = [{"op": op, **{k: v for k, v in args.items() if k != "message"}}]
            if "op" in args:
                raise ToolError("An operation cannot be overridden.")
        if not isinstance(message, str) or not message.strip() or len(message) > MESSAGE["maxLength"]:
            raise ToolError("Supply the user's original request.")
        for i, step in enumerate(steps):
            if not isinstance(step, dict) or not isinstance(step.get("op"), str) or step["op"] not in actions:
                raise ToolError("This step is unavailable for the current selection.")
            item, schema = actions[step["op"]]
            if name == SEQUENCE and (item.get("mode") not in SEQUENCED or item.get("mode") == "last" and i + 1 != len(steps)):
                raise ToolError("This action needs a separate proposal or must end the sequence.")
            if problems({k: v for k, v in step.items() if k != "op"}, schema):
                raise ToolError("The step does not match its published parameters.")
        try:
            json.dumps(steps, allow_nan=False)
        except ValueError:
            raise ToolError("Use finite parameter values.") from None

        response = self._post("preview", message=message, steps=steps)
        pending = response.get("id")
        if response.get("status") != "pending" or not isinstance(pending, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pending):
            raise ToolError("Studio did not confirm a pending proposal. Check the assistant in Studio.")
        result = dict(id=pending, status="pending", next="Open Studio Actions (Command-K or Ctrl-K) on the same selection to inspect this proposal. Nothing has been applied.")
        if type(response.get("expires_in")) is int:
            result["expires_in"] = response["expires_in"]
        return result
