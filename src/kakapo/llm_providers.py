"""Who holds AI Kakapo's conversation.

The chat model answers every text step by default. Any other local model can take the
conversation alone, and the chat model keeps the rest. A choice is written `<kind>:<target>`:

  folder:/path/to/model                      a model folder run in this process (a bare path means this)
  plugin:<plugin id>                         an installed chat/1 plugin, on its own worker
  endpoint:http://127.0.0.1:1234/v1#<model>  a model server on this computer that speaks Chat Completions,
                                             only when explicitly configured through the API (a bare URL means this)

Each kind lists what it offers, checks a choice and returns a completion. The conversation
adapters ask a completion for nothing beyond this:

  completion(prompt, schema, *, max_tokens) -> (text, usage)       a JSON answer to one prompt
  completion.tool_chat(*, messages, tools) -> message or choice    optional: standard function calling
  completion.assistant_turn(frame, schema) -> decision             optional: native assistant/1
  completion.folder                                                optional: a verified profile may apply

A new kind is one entry in KINDS. Nothing else in Studio names a kind. No kind leaves this
computer: a plugin must run locally and a server must be on a loopback address.
"""
import http.client
import ipaddress
import json
import re
import socket
import threading
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from kakapo import cancellation, config, director_profile, llm_builtin, model_stream
from kakapo.llm_functions import assistant_message

CHAT = "chat/1"
SERVER_TOKENS = 8192  # one decision from a served model, with room for a model that reasons first
SERVER_TIMEOUT = 120


class Choice(NamedTuple):
    kind: str
    target: str

    def __str__(self):
        return f"{self.kind}:{self.target}"


def _personal(project):
    """A model without a verified licence is for personal projects only, as a chat folder is."""
    return getattr(project, "policy", None) == "personal"


# ---------------- a model folder, run in this process
class Folder:
    @staticmethod
    def normal(target):
        path = Path(target.strip()).expanduser()
        return str(path.parent.resolve() / path.name)  # keep a link's name so its siblings stay listed

    @staticmethod
    def label(target):
        return config.llm_label(target)

    @staticmethod
    def identity(target):
        return director_profile.identity(target)

    @staticmethod
    def problem(target):
        return llm_builtin.problem(Path(target))

    check = problem

    @staticmethod
    def completion(target, project):
        from kakapo import llm

        if not _personal(project) or llm_builtin.problem(Path(target)):
            return None
        return llm._FolderCompletion(Path(target))

    @staticmethod
    def options():
        return [(str(p), config.llm_label(p)) for p in config.llm_folders()]


# ---------------- an installed chat plugin, on its own worker
class Plugin:
    @staticmethod
    def normal(target):
        return target.strip()

    @staticmethod
    def _find(target):
        from kakapo.services import steps

        try:
            return next((p for p in steps.registry().plugins() if p.id == target and p.manifest.serves(CHAT)), None)
        except Exception:  # the plugins could not be read here
            return None

    @classmethod
    def label(cls, target):
        plugin = cls._find(target)
        return plugin.name if plugin else target

    @classmethod
    def identity(cls, target):
        plugin = cls._find(target)
        return ("plugin", target, plugin.manifest.version, repr(plugin.variant)) if plugin else None

    @classmethod
    def problem(cls, target):
        from kakapo.services import steps

        plugin = cls._find(target)
        if plugin is None:
            return f"no chat plugin {target} is added here"
        if plugin.remote or not plugin.variant or plugin.variant.backend == "remote" or plugin.variant.network == "run":
            return "only a plugin that runs on this computer can hold the conversation"
        if not steps.installed(plugin):
            return f"set up {plugin.name} under Models first"
        return ""

    check = problem

    @classmethod
    def completion(cls, target, project):
        from kakapo import llm

        if cls.problem(target):
            return None
        plugin = cls._find(target)
        return llm.worker_completion(plugin) if llm.worker_allowed(plugin, project) else None

    @classmethod
    def options(cls):
        from kakapo.services import steps

        try:
            plugins = [p for p in steps.registry().plugins() if p.manifest.serves(CHAT)]
        except Exception:
            return []
        return [(p.id, p.name) for p in plugins if not cls.problem(p.id)]


# ---------------- a model server on this computer
MAX_ANSWER = 8 * 2 ** 20
_WHOLE: set = set()  # servers (base URLs) that answered a streaming request whole or refused it: asked whole since
_RETRY_WHOLE = {400, 404, 405, 415, 422, 501}  # refusals that may mean "no streaming here"


class _Refused(RuntimeError):
    def __init__(self, code, detail):
        super().__init__(f"the model server refused the request ({code}): {detail[:300]}")
        self.code = code


class _Stoppable:
    """Close the connection as soon as the request is stopped, even while the server has not written a byte."""

    def __init__(self, connection):
        self.connection, self.response, self.sock, self.done = connection, None, None, threading.Event()

    def __enter__(self):
        stop = cancellation.current()
        self.connection.connect()
        # Kept here: a response that closes the connection takes the socket over and the connection forgets it.
        self.sock = self.connection.sock
        if stop is not None:
            threading.Thread(target=self._watch, args=(stop,), name="llm-endpoint-stop", daemon=True).start()
        return self

    def _watch(self, stop):
        while not self.done.wait(0.05):
            if stop.is_set():
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return

    def __exit__(self, *exc):
        self.done.set()
        if self.response is not None:
            self.response.close()
        self.connection.close()


def _open(url, body=None, timeout=SERVER_TIMEOUT, on_text=None):
    """One JSON exchange with a loopback server. No proxy and no redirect. With on_text, ask for a Server-Sent Events
    stream and give it the content as it arrives -> (answer, streamed); otherwise -> answer."""
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.hostname, parts.port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if on_text is not None:
        headers["Accept"] = "text/event-stream"
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        with _Stoppable(connection) as guard:
            connection.request("GET" if data is None else "POST", target, body=data, headers=headers)
            response = guard.response = connection.getresponse()
            cancellation.checkpoint()
            if not 200 <= response.status < 300:
                raise _Refused(response.status, response.read(2000).decode("utf-8", "replace").strip())
            streamed = on_text is not None and (response.getheader("Content-Type") or "").startswith("text/event-stream")
            answer = _events(response, on_text) if streamed else json.loads(response.read(MAX_ANSWER))
            cancellation.checkpoint()
            return (answer, streamed) if on_text is not None else answer
    # A stopped request closed its own connection: whatever that broke, it was stopped.
    except RuntimeError:
        cancellation.checkpoint()
        raise
    except (OSError, http.client.HTTPException) as error:
        cancellation.checkpoint()
        raise llm_builtin.Unavailable(f"no model server answers at {url.rsplit('/', 1)[0]} ({getattr(error, 'reason', error)})") from None
    except ValueError:
        cancellation.checkpoint()
        raise RuntimeError("the model server did not answer in JSON") from None


def _events(response, on_text):
    """A streamed Chat Completions answer, assembled into the answer the same request returns whole. Content goes to
    on_text as it arrives; function calls are assembled by index and never shown."""
    role, finish, content, refusal, legacy, usage = None, None, None, None, None, None
    calls, others, seen, size = {}, set(), False, 0
    lines = []
    while True:
        cancellation.checkpoint()
        line = response.readline(MAX_ANSWER)
        size += len(line)
        if size > MAX_ANSWER:
            raise ValueError("oversized answer")
        if line and line.strip():
            text = line.decode("utf-8").rstrip("\r\n")
            if text.startswith("data:"):
                lines.append(text[6:] if text.startswith("data: ") else text[5:])
            continue
        if lines:  # a blank line ends one event
            data, lines = "\n".join(lines), []
            if data.strip() == "[DONE]":
                break
            chunk = json.loads(data)
            if not isinstance(chunk, dict):
                raise ValueError("not an object")
            if "error" in chunk:
                raise RuntimeError(f"the model server refused the request: {str(chunk['error'])[:300]}")
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or ():
                if not isinstance(choice, dict):
                    raise ValueError("not an object")
                if choice.get("index", 0) != 0:
                    others.add(repr(choice.get("index")))  # more than one choice: refused below, as a whole answer is
                    continue
                seen = True
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                if not isinstance(delta, dict) or not isinstance(delta.get("tool_calls") or [], list):
                    raise ValueError("not an object")
                role = delta.get("role") or role
                if isinstance(delta.get("content"), str):
                    content = (content or "") + delta["content"]
                    on_text(delta["content"])
                if isinstance(delta.get("refusal"), str):
                    refusal = (refusal or "") + delta["refusal"]
                if delta.get("function_call"):
                    legacy = delta["function_call"]
                for call in delta.get("tool_calls") or ():
                    if (not isinstance(call, dict) or not isinstance(call.get("function") or {}, dict)
                            or not isinstance(call.get("index", 0), int)):
                        raise ValueError("not an object")
                    entry = calls.setdefault(call.get("index", 0), dict(type="function", function=dict(name="", arguments="")))
                    if call.get("id"):
                        entry["id"] = call["id"]
                    if call.get("type"):
                        entry["type"] = call["type"]
                    function = call.get("function") or {}
                    for key in ("name", "arguments"):
                        if isinstance(function.get(key), str):
                            entry["function"][key] += function[key]
        if not line:
            break
    message = dict(role=role or "assistant", content=content)
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    if refusal:
        message["refusal"] = refusal
    if legacy:
        message["function_call"] = legacy
    choices = [dict(index=0, finish_reason=finish, message=message)] if seen else []
    choices += [dict(index=i) for i in sorted(others)]
    answer = dict(choices=choices)
    if usage is not None:
        answer["usage"] = usage
    return answer


def _short(model):
    """A server may name a model by its repository or its folder. Show the last part."""
    return model.rstrip("/").rsplit("/", 1)[-1]


class Served:
    """A model behind a Chat Completions server. It manages its own memory and chat template.

    During an activity run the answer is asked for as a stream: the visible text (the reply, or a JSON answer's
    declared prose field) is shown as the server sends it, and the whole answer is assembled and checked exactly as
    the same answer sent whole. A server that answers whole, or refuses to stream, is asked whole from then on."""

    def __init__(self, base, model):
        self.base, self.model, self.name = base, model, _short(model)

    def _choice(self, body, visible=None):
        url = self.base + "/chat/completions"
        answer = streamed = None
        if visible is not None and self.base not in _WHOLE:
            ask = dict(body, model=self.model, temperature=0, stream=True, stream_options=dict(include_usage=True))
            try:
                answer, streamed = _open(url, ask, on_text=visible.feed)
            except _Refused as refused:
                if refused.code not in _RETRY_WHOLE:
                    raise
            if not streamed:
                visible.discard()  # nothing streamed: the finished answer carries the text
        if answer is None:
            answer = _open(url, dict(body, model=self.model, temperature=0, stream=False))
        if visible is not None and not streamed:
            _WHOLE.add(self.base)
        if not isinstance(answer, dict) or "choices" not in answer:
            raise ValueError("Incomplete assistant response")
        message = assistant_message(answer)
        usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
        return message, answer["choices"][0]["finish_reason"], usage

    @staticmethod
    def _text(message):
        """The visible content, by the same policy as the stream. Provider reasoning fields are never read."""
        return model_stream.visible(message.get("content")).strip()

    def __call__(self, prompt, schema, *, max_tokens):
        body = dict(messages=[dict(role="user", content=prompt)], max_tokens=int(max_tokens))
        if schema is not None:
            body["response_format"] = dict(type="json_schema", json_schema=dict(name="answer", strict=True, schema=schema))
        visible = model_stream.answer()  # only a declared prose field streams
        try:
            message, _, usage = self._choice(body, visible)
            if message.get("tool_calls"):
                raise ValueError("Expected a structured answer")
            text = self._text(message)
        except BaseException:
            if visible is not None:
                visible.discard()
            raise
        if visible is not None:
            visible.settle(text)
        return text, usage

    def tool_chat(self, *, messages, tools):
        visible = model_stream.reply()
        try:
            message, reason, _ = self._choice(dict(messages=messages, tools=tools, max_tokens=SERVER_TOKENS), visible)
            calls = message.get("tool_calls")
            if calls is None:
                calls = []
            if not isinstance(calls, list) or not all(
                isinstance(c, dict) and c.get("type") == "function" and isinstance(c.get("function"), dict)
                for c in calls
            ):
                raise ValueError("Malformed function")
        except BaseException:
            if visible is not None:
                visible.discard()
            raise
        # Keep only what the adapter validates. Provider call ids and extras never reach the editor.
        calls = [dict(type="function", function=dict(name=c["function"].get("name"), arguments=c["function"].get("arguments")))
                 for c in calls]
        reply = dict(role="assistant", content=self._text(message), tool_calls=calls)
        if visible is not None:
            # Text beside a function call is not shown by the host.
            visible.end(reply["content"], used=not calls)
        return dict(choices=[dict(finish_reason=reason, message=reply)])


class Endpoint:
    @staticmethod
    def _split(target):
        base, _, model = target.strip().partition("#")
        return base.rstrip("/"), model.strip()

    @classmethod
    def normal(cls, target):
        base, model = cls._split(target)
        return f"{base}#{model}" if model else base

    @classmethod
    def label(cls, target):
        base, model = cls._split(target)
        return _short(model) or urlsplit(base).netloc

    @classmethod
    def identity(cls, target):
        return ("endpoint", *cls._split(target))

    @classmethod
    def problem(cls, target):
        base, model = cls._split(target)
        url = urlsplit(base)
        host = url.hostname or ""
        try:
            local = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
        if url.scheme not in {"http", "https"} or not local or url.username or url.query:
            return "only a model server on this computer can hold the conversation, for example http://127.0.0.1:1234/v1"
        return "" if model else f"name the server's model, as endpoint:{base}#<model>"

    @classmethod
    def _models(cls, base):
        listed = _open(base + "/models", timeout=5)
        rows = listed.get("data") if isinstance(listed, dict) else None
        return [str(row["id"]) for row in rows or [] if isinstance(row, dict) and row.get("id")]

    @classmethod
    def check(cls, target):
        """Ask the server which models it has. Only when the user chooses it, never during discovery."""
        base, model = cls._split(target)
        why = cls.problem(f"{base}#{model or 'model'}")
        if why:
            return why
        try:
            models = cls._models(base)
        except RuntimeError as error:
            return str(error)
        if model and (not models or model in models):
            return ""
        return f"choose one of the server's models: {', '.join(models[:20]) or 'it lists none'}"

    @classmethod
    def completion(cls, target, project):
        if not _personal(project) or cls.problem(target):
            return None
        return Served(*cls._split(target))

    @staticmethod
    def options():
        return []  # a server is named by its address, so only the one chosen is listed


KINDS = dict(folder=Folder, plugin=Plugin, endpoint=Endpoint)


# ---------------- the choice
def parse(text):
    """A written choice, or None for none. Which kind a bare path or address means is the only shorthand."""
    text = str(text or "").strip()
    if not text:
        return None
    kind, colon, target = text.partition(":")
    if not colon or kind not in KINDS:
        kind, target = ("endpoint" if re.match(r"https?://", text) else "folder"), text
    return Choice(kind, KINDS[kind].normal(target))


def chosen():
    """What the user chose to hold the conversation, or None while it follows the chat model."""
    return parse(config.assistant_choice())


def accept(text):
    """Check a choice the user is making now. ValueError says why it cannot hold the conversation."""
    choice = parse(text)
    if choice is None:
        return None
    if why := KINDS[choice.kind].check(choice.target):
        raise ValueError(why)
    return choice


def folder():
    """The chosen model folder, or None when the conversation is held some other way."""
    choice = chosen()
    return Path(choice.target) if choice and choice.kind == "folder" else None


def label(choice=None):
    choice = choice or chosen()
    return KINDS[choice.kind].label(choice.target) if choice else ""


def identity():
    """Changes when the choice or the files, version or address behind it change. None follows the chat model."""
    choice = chosen()
    return (choice, KINDS[choice.kind].identity(choice.target)) if choice else None


def completion(project):
    """Pin the chosen provider for one request, if this project may run it. None leaves the chat model in charge."""
    choice = chosen()
    return KINDS[choice.kind].completion(choice.target, project) if choice else None


def options(skip=()):
    """Every choice Studio can list without loading or calling anything, the current one included."""
    rows = [dict(id=target if kind == "folder" else str(Choice(kind, target)), label=name, kind=kind)
            for kind, provider in KINDS.items() if kind not in skip for target, name in provider.options()]
    choice = chosen()
    if choice and choice.kind != "folder" and str(choice) not in {row["id"] for row in rows}:
        rows.append(dict(id=str(choice), label=label(choice), kind=choice.kind))
    return rows
