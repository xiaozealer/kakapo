"""Anything local can hold the assistant's conversation. Nothing chosen here may leave this computer."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from kakapo import llm, llm_builtin, llm_providers
from kakapo.llm_providers import Choice
from kakapo.services import steps
from kakapo.studio.conversation import function_calls

PERSONAL, SHARED = SimpleNamespace(policy="personal"), SimpleNamespace(policy="commercial-safe")
TOOLS = [dict(type="function", function=dict(name="studio_pace", description="Pace", parameters=dict(type="object", properties={})))]


@pytest.fixture
def server():
    """A stand-in Chat Completions server on a loopback port. It records what Studio sent."""
    seen, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, dict(data=[dict(id="general-9b"), dict(id="other")]))

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self._send(*replies.pop(0))

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", seen, replies
    httpd.shutdown()
    httpd.server_close()


def choose(monkeypatch, text):
    monkeypatch.setattr(llm_providers.config, "assistant_choice", lambda: text)


def test_a_choice_names_its_kind_and_a_bare_path_or_address_is_shorthand(tmp_path):
    assert llm_providers.parse("") is None and llm_providers.parse(None) is None
    assert llm_providers.parse("plugin:acme.writer") == Choice("plugin", "acme.writer")
    assert llm_providers.parse(f"{tmp_path}/Model") == llm_providers.parse(f"folder:{tmp_path}/Model")
    assert llm_providers.parse(f"{tmp_path}/Model").kind == "folder"
    served = llm_providers.parse("http://127.0.0.1:1234/v1/#general-9b")
    assert served == Choice("endpoint", "http://127.0.0.1:1234/v1#general-9b") == llm_providers.parse(str(served))
    assert llm_providers.label(served) == "general-9b"


@pytest.mark.parametrize("address", ["https://api.example.com/v1#m", "http://192.168.1.20:1234/v1#m", "http://10.0.0.5/v1#m",
                                     "http://user:secret@127.0.0.1:1234/v1#m", "ftp://127.0.0.1/v1#m", "http://localhost.example.com/v1#m"])
def test_only_a_server_on_this_computer_can_hold_the_conversation(monkeypatch, address):
    with pytest.raises(ValueError, match="on this computer"):
        llm_providers.accept("endpoint:" + address)
    choose(monkeypatch, "endpoint:" + address)
    assert llm_providers.completion(PERSONAL) is None


def test_choosing_a_server_names_its_models_and_a_silent_address_is_refused(server):
    base, seen, _ = server
    assert llm_providers.accept(f"{base}#general-9b") == Choice("endpoint", f"{base}#general-9b")
    with pytest.raises(ValueError, match="general-9b, other"):
        llm_providers.accept(base)
    with pytest.raises(ValueError, match="general-9b, other"):
        llm_providers.accept(f"{base}#missing")
    with pytest.raises(ValueError, match="no model server answers"):
        llm_providers.accept("http://127.0.0.1:9/v1#general-9b")
    assert not seen  # Choosing asks only for the list of models.


def test_a_served_model_calls_functions_through_the_standard_adapter(monkeypatch, server):
    base, seen, replies = server
    choose(monkeypatch, f"endpoint:{base}#general-9b")
    assert llm_providers.completion(SHARED) is None  # An unverified model, as a folder is.
    model = llm_providers.completion(PERSONAL)
    assert llm_providers.label() == model.name == "general-9b" and llm.assistant_identity() == llm_providers.identity()
    call = dict(id="call_7", index=0, type="function", function=dict(name="studio_pace", arguments='{"percent": 10}'))
    replies.append((200, dict(choices=[dict(finish_reason="tool_calls", message=dict(
        role="assistant", content="<think>They want it faster.</think>", tool_calls=[call], reasoning="hidden"))])))
    messages = [dict(role="user", content="Make it 10% faster")]
    result = model.tool_chat(messages=messages, tools=TOOLS)
    path, sent = seen[-1]
    assert path == "/v1/chat/completions" and sent["model"] == "general-9b" and sent["tools"] == TOOLS
    assert sent["messages"] == messages and sent["stream"] is False and sent["temperature"] == 0
    # Only the name and arguments reach the adapter: no provider id, reasoning or extra field.
    message = function_calls._message(result)
    assert message == dict(role="assistant", content="", tool_calls=[
        dict(type="function", function=dict(name="studio_pace", arguments='{"percent": 10}'))])
    # A plain prompt asks the server to hold the answer to the schema.
    schema = dict(type="object", properties=dict(answer=dict(type="string")), required=["answer"])
    replies.append((200, dict(choices=[dict(finish_reason="stop", message=dict(role="assistant", content='{"answer": "ok"}'))],
                              usage=dict(prompt_tokens=3))))
    text, usage = model("Say ok", schema, max_tokens=20)
    assert json.loads(text) == dict(answer="ok") and usage == dict(prompt_tokens=3)
    assert seen[-1][1]["response_format"]["json_schema"]["schema"] == schema and seen[-1][1]["max_tokens"] == 20


def test_a_server_that_fails_or_stops_says_so_and_proposes_nothing(monkeypatch, server):
    base, _, replies = server
    choose(monkeypatch, f"endpoint:{base}#general-9b")
    model = llm_providers.completion(PERSONAL)
    replies.append((500, dict(error="out of memory")))
    with pytest.raises(RuntimeError, match="refused the request"):
        model.tool_chat(messages=[], tools=TOOLS)
    replies.append((200, dict(choices=[dict(finish_reason="length", message=dict(role="assistant", content="{"))])))
    with pytest.raises(ValueError, match="Incomplete"):
        function_calls._message(model.tool_chat(messages=[], tools=TOOLS))
    replies.append((200, dict(choices=[])))
    with pytest.raises(ValueError, match="Incomplete"):
        model.tool_chat(messages=[], tools=TOOLS)
    choose(monkeypatch, "endpoint:http://127.0.0.1:9/v1#general-9b")
    with pytest.raises(llm_builtin.Unavailable, match="no model server answers"):
        llm_providers.completion(PERSONAL).tool_chat(messages=[], tools=TOOLS)


def plugin(variant=SimpleNamespace(backend="mlx", network="setup"), remote=False, serves=True):
    manifest = SimpleNamespace(serves=lambda op: serves and op == "chat/1", version="1.2.0")
    return SimpleNamespace(id="acme.writer", name="Acme Writer", manifest=manifest, variant=variant, remote=remote)


def registry(monkeypatch, *plugins, installed=True):
    monkeypatch.setattr(steps, "registry", lambda: SimpleNamespace(plugins=lambda: list(plugins)))
    monkeypatch.setattr(steps, "installed", lambda p: installed)
    monkeypatch.setattr(llm, "worker_allowed", lambda p, project: project.policy == "personal")
    monkeypatch.setattr(llm, "_on_worker", lambda p, prompt, *_: (p.id, prompt))


def test_an_installed_chat_plugin_can_hold_the_conversation_on_its_own_worker(monkeypatch):
    registry(monkeypatch, plugin())
    monkeypatch.setattr(steps, "pool", lambda: SimpleNamespace(client=lambda p: SimpleNamespace(loaded=True)))
    choose(monkeypatch, "plugin:acme.writer")
    assert llm_providers.accept("plugin:acme.writer") == llm_providers.chosen() and llm_providers.label() == "Acme Writer"
    assert dict(id="plugin:acme.writer", label="Acme Writer", kind="plugin") in llm_providers.options(skip=("folder",))
    assert llm_providers.completion(SHARED) is None
    answer = llm_providers.completion(PERSONAL)
    assert answer("hello", {}, max_tokens=10) == ("acme.writer", "hello")
    before = llm_providers.identity()
    registry(monkeypatch, plugin(variant=SimpleNamespace(backend="cuda", network="setup")))
    assert llm_providers.identity() != before  # A different build is a different assistant.


@pytest.mark.parametrize("unfit, why", [(dict(variant=None), "on this computer"), (dict(remote=True), "on this computer"),
                                        (dict(variant=SimpleNamespace(backend="remote", network="none")), "on this computer"),
                                        (dict(variant=SimpleNamespace(backend="mlx", network="run")), "on this computer"),
                                        (dict(serves=False), "no chat plugin")])
def test_a_plugin_that_is_remote_or_not_a_chat_model_is_refused(monkeypatch, unfit, why):
    registry(monkeypatch, plugin(**unfit))
    choose(monkeypatch, "plugin:acme.writer")
    with pytest.raises(ValueError, match=why):
        llm_providers.accept("plugin:acme.writer")
    assert llm_providers.completion(PERSONAL) is None and not llm_providers.options(skip=("folder",))[:-1]


def test_a_plugin_must_be_set_up_before_it_is_chosen(monkeypatch):
    registry(monkeypatch, plugin(), installed=False)
    with pytest.raises(ValueError, match="set up Acme Writer"):
        llm_providers.accept("plugin:acme.writer")


@pytest.mark.parametrize("invalid", [dict(refusal="Declined"), dict(role="user"), dict(function_call={"name": "legacy"})])
def test_server_cannot_normalize_invalid_messages_into_calls(server, invalid):
    base, _, replies = server
    message = {"role": "assistant", "content": "", "tool_calls": [
        dict(type="function", function=dict(name="studio_pace", arguments="{}"))], **invalid}
    replies.append((200, dict(choices=[dict(finish_reason="tool_calls", message=message)])))
    with pytest.raises(ValueError):
        llm_providers.Served(base, "general-9b").tool_chat(messages=[], tools=TOOLS)
