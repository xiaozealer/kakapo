"""Use the installed tokenizer's response contract. No model weights or remote code needed."""
from __future__ import annotations

import json


def declared(tokenizer):
    return bool(getattr(tokenizer, "response_template", None))


def supports_tools(tokenizer):
    template = getattr(tokenizer, "response_template", None)
    fields = template.get("fields") if isinstance(template, dict) else None
    return isinstance(fields, dict) and "tool_calls" in fields


class Response:
    """One incremental parse for both the visible stream and the final proposal."""

    def __init__(self, tokenizer, prompt, tools):
        self.parser = tokenizer.get_response_parser(prefix=prompt, tools=tools or None, token_ids=True)
        self.allowed = {tool["function"]["name"] for tool in tools or ()}
        self.open_call = False

    def feed(self, token):
        shown = []
        for event in self.parser.feed([int(token)]):
            kind = event["type"]
            if event["field"] == "tool_calls":
                if kind == "region_open":
                    self.open_call = True
                elif kind == "region_close":
                    self.open_call = False
            elif event["field"] == "content" and kind == "region_chunk" and not event.get("dirty"):
                shown.append(event["text"])
        return "".join(shown)

    def finish(self):
        # finalize() can synthesize a close for an unfinished proposal at EOF.
        if self.open_call:
            raise ValueError("Unfinished tool call")
        message, _ = self.parser.finalize()
        content = message.get("content") or ""
        calls = message.get("tool_calls", [])
        if (message.get("role", "assistant") != "assistant" or not isinstance(content, str)
                or not isinstance(calls, list) or not (content.strip() or calls)):
            raise ValueError("Expected an assistant reply")
        clean = []
        for call in calls:
            if call.get("type") != "function":
                raise ValueError("Expected a function call")
            fn = call["function"]
            args = fn["arguments"]
            if isinstance(args, str):
                args = json.loads(args)
            if fn["name"] not in self.allowed or not isinstance(args, dict):
                raise ValueError("Invalid function call")
            clean.append(dict(type="function", function=dict(name=fn["name"], arguments=args)))
        return dict(role="assistant", content=content.strip(), tool_calls=clean)


def validate(tokenizer):
    """Round trip synthetic assistant messages through the template and the actual streaming path."""
    if not declared(tokenizer):
        return False
    try:
        user = dict(role="user", content="Test")
        answer = dict(role="assistant", content="VS_PUBLIC", reasoning_content="VS_PRIVATE")
        fixtures = [(answer, None)]
        if supports_tools(tokenizer):
            tool = dict(type="function", function=dict(name="studio_test", description="Test",
                        parameters=dict(type="object", properties={"ok": {"type": "string"}})))
            call = dict(type="function", function=dict(name="studio_test", arguments={"ok": "yes"}))
            fixtures.append((dict(role="assistant", content="", tool_calls=[call]), [tool]))
        for assistant, tools in fixtures:
            render = tokenizer.apply_chat_template
            prefix = render([user], tools=tools, tokenize=False, add_generation_prompt=True)
            full = render([user, assistant], tools=tools, tokenize=False, add_generation_prompt=False)
            if not prefix or not full.startswith(prefix):
                raise ValueError("Inconsistent assistant prefix")
            parser = Response(tokenizer, tokenizer.encode(prefix, add_special_tokens=False), tools)
            tokens = tokenizer.encode(full[len(prefix):], add_special_tokens=False)
            shown = "".join(parser.feed(token) for token in tokens).strip()
            result = parser.finish()
            if (shown not in ("", assistant["content"]) or result["content"] != assistant["content"]
                    or result["tool_calls"] != assistant.get("tool_calls", [])):
                raise ValueError("Unexpected assistant output")
    except Exception:
        raise ValueError("The runtime cannot safely parse this model’s replies. Update the runtime or choose another model.") from None
    return True
