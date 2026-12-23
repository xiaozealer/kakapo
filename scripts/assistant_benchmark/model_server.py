"""A loopback Chat Completions server that stands in for, or sits in front of, the assistant's model.

Studio reaches it the way it reaches any local model server, so the benchmark
needs nothing from inside the assistant. It answers from a script, forwards to a
real server, or does both: the first scripted moves, then the real model. Every
exchange is recorded.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEARCH = "tool_search"
NAME = "benchmark"


def _fill(schema):
    """The smallest value a JSON schema accepts, for prompts the script did not foresee."""
    if not isinstance(schema, dict):
        return "ok"
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            return _fill(schema[key][0])
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        fields = schema.get("properties", {})
        return {key: _fill(fields.get(key, {})) for key in schema.get("required", fields)}
    if kind == "array":
        return [_fill(schema.get("items", {}))] * int(schema.get("minItems", 0))
    if kind in ("integer", "number"):
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    return "ok"


def _match(names, op):
    """The function a registered operation is offered as. Names keep the operation as their ending."""
    if op in names:
        return op
    key = "".join(c if c.isalnum() else "_" for c in op).strip("_")
    for name in names:
        if name in ("studio_" + key, "assistant_" + key):
            return name
    endings = [name for name in names if name.endswith("_" + key)]
    return endings[0] if len(endings) == 1 else None


def _function(tools, op):
    return _match([tool["function"]["name"] for tool in tools or ()], op)


def _held_back(tools, op):
    """A function the menu names but has not loaded yet. Its exact name is what a search should ask for."""
    for tool in tools or ():
        if tool["function"]["name"] == SEARCH:
            listed = tool["function"].get("description", "").rsplit(":", 1)[-1]
            return _match([name.strip(" .") for name in listed.split(",")], op)
    return None


class Model:
    """One model for one case. `moves` are consumed one per model call, then `upstream` or a plain reply answers."""

    def __init__(self, moves=(), upstream=None, closing="Keep this for listening."):
        self.moves = list(moves)
        self.upstream = upstream  # a real model: (base address, model name) of a server, or a callable taking the request
        self.closing = closing
        self.exchanges = []  # what Studio sent and what came back, in order
        self.errors = []  # requests the real model could not answer
        self.searched = set()
        self.lock = threading.Lock()

    @property
    def calls(self):
        return len(self.exchanges)

    def _scripted(self, body):
        """The next scripted answer, or None when the script has nothing left for this call."""
        tools = body.get("tools")
        if not self.moves:
            return None
        move = self.moves[0]
        if "say" in move or not tools:
            self.moves.pop(0)
            if tools is None and "response_format" in body:
                schema = body["response_format"].get("json_schema", {}).get("schema")
                return dict(content=json.dumps(_fill(schema), ensure_ascii=False))
            return dict(content=move.get("say", self.closing))
        calls = []
        for step in move["call"]:
            name = _function(tools, step["op"])
            if name is None:
                # The menu can hold functions back until they are searched for. Ask for the one needed by name.
                wanted = _held_back(tools, step["op"])
                if wanted and wanted not in self.searched:
                    self.searched.add(wanted)
                    return dict(tool_calls=[self._call(SEARCH, dict(query=wanted), 0)])
                name = step["op"]  # Not offered: send it anyway and let the host answer.
            calls.append(self._call(name, step.get("args", {}), len(calls)))
        self.moves.pop(0)
        return dict(tool_calls=calls)

    @staticmethod
    def _call(name, arguments, index):
        return dict(id=f"call_{index}", index=index, type="function",
                    function=dict(name=name, arguments=json.dumps(arguments, ensure_ascii=False)))

    def _forward(self, body):
        if callable(self.upstream):
            return self.upstream(body)
        base, model = self.upstream
        data = json.dumps(dict(body, model=model), ensure_ascii=False).encode()
        request = urllib.request.Request(base + "/chat/completions", data=data, headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=600) as response:
            return json.loads(response.read())

    def answer(self, body):
        """Answer one request and write the exchange down, however long the caller waited for it."""
        started = time.monotonic()
        with self.lock:
            scripted = self._scripted(body)
        source = "script"
        if scripted is not None:
            message = dict(role="assistant", content=scripted.get("content", ""))
            if scripted.get("tool_calls"):
                message["tool_calls"] = scripted["tool_calls"]
            reply = dict(choices=[dict(index=0, finish_reason="tool_calls" if scripted.get("tool_calls") else "stop", message=message)])
        elif self.upstream:
            source = "model"
            reply = self._forward(body)
        else:
            source = "closing"
            content = self.closing
            if "response_format" in body:
                content = json.dumps(_fill(body["response_format"].get("json_schema", {}).get("schema")), ensure_ascii=False)
            reply = dict(choices=[dict(index=0, finish_reason="stop", message=dict(role="assistant", content=content))])
        with self.lock:
            self.exchanges.append(dict(source=source, seconds=round(time.monotonic() - started, 3),
                                       chars=len(json.dumps(body, ensure_ascii=False)),  # the request as Studio sent it
                                       messages=body.get("messages", []),
                                       tools=[tool["function"]["name"] for tool in body.get("tools") or ()],
                                       reply=reply["choices"][0]["message"] if reply.get("choices") else None,
                                       finish=reply["choices"][0].get("finish_reason") if reply.get("choices") else None))
        return reply


class Folder:
    """A model folder run by Studio's own runtime in this process, answering Chat Completions requests.

    It lets the server count and script calls for a folder that no separate model server can load.
    """

    def __init__(self, path):
        from types import SimpleNamespace

        from kakapo import llm_providers

        self.model = llm_providers.Folder.completion(str(path), SimpleNamespace(policy="personal", extra={}))
        if self.model is None:
            raise ValueError(f"Studio cannot run the model folder {path}")

    def __call__(self, body):
        if body.get("tools") is not None:
            reply = self.model.tool_chat(messages=body["messages"], tools=body["tools"])
            if reply is NotImplemented:
                raise ValueError("This folder has no function-calling template. Run it as folder:<path> instead.")
            if "choices" not in reply:  # Studio's runtime returns the message alone.
                reply = dict(choices=[dict(index=0, finish_reason="tool_calls" if reply.get("tool_calls") else "stop", message=reply)])
            return reply
        schema = body.get("response_format", {}).get("json_schema", {}).get("schema")
        text, _ = self.model(body["messages"][-1]["content"], schema, max_tokens=int(body.get("max_tokens", 400)))
        return dict(choices=[dict(index=0, finish_reason="stop", message=dict(role="assistant", content=text))])


class Server:
    """Serve whichever Model is current. One server lasts a whole run."""

    def __init__(self):
        owner = self
        self.model = Model()
        self.answered = 0
        self.inflight, self.idle = 0, threading.Condition()

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body):
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._send(200, dict(object="list", data=[dict(id=NAME, object="model")]))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                # Studio falls back to its rules when a model fails, so every failure is written down.
                # A model that has answered before produced a bad answer this time. One that never has is not running.
                # The model is the one in place when the request arrived: a slow answer belongs to the case that asked.
                model = owner.model
                with owner.idle:
                    owner.inflight += 1
                try:
                    try:
                        status, reply = 200, model.answer(body)
                        owner.answered += 1
                    except urllib.error.HTTPError as error:
                        model.errors.append(dict(kind=owner.failure(), text=f"model server answered {error.code}"))
                        status, reply = error.code, dict(error=error.read(2000).decode("utf-8", "replace"))
                    except (OSError, ValueError, RuntimeError) as error:
                        # A model that timed out or could not be reached failed like any other: it is written down.
                        model.errors.append(dict(kind=owner.failure(), text=(str(error) or type(error).__name__)[:300]))
                        status, reply = 502, dict(error=str(error) or type(error).__name__)
                    try:
                        self._send(status, reply)
                    except OSError:
                        pass  # The caller stopped waiting and closed the connection. What happened is already written down.
                finally:
                    with owner.idle:
                        owner.inflight -= 1
                        owner.idle.notify_all()

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        self.choice = f"endpoint:{self.base}#{NAME}"

    def settle(self, patience=900):
        """Wait until no request is still being answered, so a call Studio gave up on cannot run into the next case.

        A call that outlasts the wait would be answered during a later case, so that is an error and never a quiet return.
        """
        started = time.monotonic()
        with self.idle:
            if not self.idle.wait_for(lambda: not self.inflight, timeout=patience):
                raise RuntimeError(f"A model call was still running {patience} s after Studio answered.")
        return round(time.monotonic() - started, 2)

    def failure(self):
        return "bad_answer" if self.answered else "unavailable"

    def use(self, model):
        self.model = model
        return model

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
