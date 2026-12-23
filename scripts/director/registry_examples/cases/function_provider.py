"""Send a known decision through the native function adapter and its discovery loop."""
import json

from scripts.assistant_benchmark.model_server import Model


def _call(step):
    args = {k: v for k, v in step.items() if k != "op" and not k.startswith("setting_")}
    overrides = {k.removeprefix("setting_"): v for k, v in step.items() if k.startswith("setting_")}
    if overrides:
        args["settings"] = overrides
    return dict(op=step["op"], args=args)


def move(answer):
    if answer["kind"] != "tool":
        return dict(say=answer["text"])
    if answer["name"] == "plan":
        return dict(call=[_call(s) for s in answer["arguments"]["steps"]])
    return dict(call=[dict(op="assistant_" + answer["name"], args=answer["arguments"])])


class FunctionProvider:
    """Exercise the same menu and search protocol as a local tool-calling model."""

    def start(self, answer):
        self.model = Model([move(answer)])

    def tool_chat(self, *, messages, tools):
        response = self.model.answer(dict(messages=messages, tools=tools))
        assert self.model.exchanges[-1]["source"] == "script", "Unexpected model request"
        message = response["choices"][0]["message"]
        menu = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        for call in message.get("tool_calls", []):
            function = call["function"]
            name, args = function["name"], json.loads(function["arguments"])
            # The scripted benchmark may deliberately call missing functions. Here
            # an unavailable or underspecified label is itself a replay failure.
            assert name in menu, (name, "not discoverable")
            spec = menu[name]
            assert args.keys() <= spec.get("properties", {}).keys(), (name, "unadvertised argument")
            assert set(spec.get("required", ())) <= args.keys(), (name, "missing argument")
        return message
