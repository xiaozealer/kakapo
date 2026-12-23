"""Genuine model output reaches the live activity as it is generated, and nothing else changes.

Every runtime here is a scripted fake: no model is loaded and nothing is generated for real. Each test compares what a
runtime returns inside a run with what it returns outside one, so streaming cannot change a decoded, validated or
returned value.
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import numpy as np
import pytest

from kakapo import activity, cancellation, llm_builtin, llm_functions, llm_providers, model_stream


def messages(run):
    """The run's streamed messages after a flush: {id: (text, status)}."""
    run.since(0)
    return {ident: (m["text"], m["status"]) for ident, m in run.state["messages"].items()}


def text_events(run):
    return [e for e in run.since(0)[0] if e["type"].startswith("text.")]


# ---------------- MLX native tool calling (llm_functions.chat)

MARKERS = {"normal": [("<think>", "reasoning"), ("<tool_call>", "tool")],
           "reasoning": [("</think>", "normal"), ("<tool_call>", "tool")], "tool": [("</tool_call>", "normal")]}


class Machine:
    """MLX-LM's text state machine contract (make_state/split/flush): markers stripped, partial markers held back."""

    @staticmethod
    def make_state(initial):
        return initial, ""

    @staticmethod
    def split(state, text):
        name, buf = state
        buf += text
        segments = []
        while True:
            hits = [(buf.find(m), m, dst) for m, dst in MARKERS[name] if m in buf]
            if not hits:
                break
            at, marker, dst = min(hits)
            segments.append((name, buf[:at]))
            buf, name = buf[at + len(marker):], dst
        keep = max([k for m, _ in MARKERS[name] for k in range(1, len(m)) if buf.endswith(m[:k])], default=0)
        segments.append((name, buf[:len(buf) - keep]))
        return (name, buf[len(buf) - keep:]), segments

    @staticmethod
    def flush(state):
        return (state[0], ""), state[1], state[0]


class Delta(SimpleNamespace):
    def __add__(self, other):
        return Delta(content=self.content + other.content, reasoning=self.reasoning + other.reasoning,
                     tool_calls=[*self.tool_calls, *other.tool_calls])


class ReaderMachine:
    """The newer incremental reader contract (machine.reader(state=...).feed/finish), built on the same markers."""

    class Reader:
        def __init__(self, state):
            self.state, self.tool = (state, ""), ""

        @property
        def _state(self):
            return self.state[0]

        def feed(self, text):
            self.state, segments = Machine.split(self.state, text)
            delta = Delta(content="", reasoning="", tool_calls=[])
            for kind, segment in segments:
                if kind == "normal":
                    delta.content += segment
                elif kind == "reasoning":
                    delta.reasoning += segment
                else:
                    self.tool += segment
            if self.state[0] != "tool" and self.tool:
                delta.tool_calls, self.tool = [self.tool], ""
            return delta

        def finish(self):
            name, held = self.state
            self.state = (name, "")
            return Delta(content=held if name == "normal" else "", reasoning="", tool_calls=[])

    def reader(self, state):
        return self.Reader(state)


def native(monkeypatch, chunks, machine=Machine, during=None):
    """Install a scripted mlx_lm.generate. `during(i)` runs after chunk i was consumed, before the next one."""
    def stream(model, tokenizer, prompt, **options):
        for i, text in enumerate(chunks):
            yield SimpleNamespace(text=text, token=None, finish_reason="stop" if i == len(chunks) - 1 else None)
            if during:
                during(i)

    module = SimpleNamespace(stream_generate=stream, TextStateMachine=SimpleNamespace(from_tokenizer=lambda t: machine))
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", module)

    def parse(segment, tools):
        return json.loads(segment)

    return SimpleNamespace(tool_parser=parse, has_thinking=True, tool_call_end="</tool_call>", response_initial_state=None,
                           rfind_think_start=lambda p: -1, rfind_think_end=lambda p: -1,
                           apply_chat_template=lambda *a, **kw: "prompt")


def chat(tokenizer):
    return llm_functions.chat(None, tokenizer, [dict(role="user", content="hi")], [], 256, float("inf"))


@pytest.mark.parametrize("machine", [Machine, ReaderMachine()], ids=["split", "reader"])
def test_native_reply_streams_only_visible_text_while_it_is_generated(monkeypatch, machine):
    chunks = ["<th", "ink>private plan", " never shown</thi", "nk>", "\n\nHel", "lo, ", "wor", "ld <to"]
    seen = []
    run = activity.Run("native")
    tokenizer = native(monkeypatch, chunks, machine, during=lambda i: seen.append(dict(messages(run))))
    outside = chat(tokenizer)
    seen.clear()
    with activity.running(run):
        inside = chat(tokenizer)
    assert inside == outside == dict(role="assistant", content="Hello, world <to", tool_calls=[])
    (text, status), = messages(run).values()
    assert text == "Hello, world <to" and status == "done"
    # Streamed while generating: after "lo, " was generated, the message already held it (no replay at the end).
    assert [m and next(iter(m.values()))[0] for m in seen[:7]] == [{}, {}, {}, {}, "Hel", "Hello,", "Hello, wor"]
    assert not any("private" in str(e) or "never shown" in str(e) or "think" in str(e) for e in text_events(run))


@pytest.mark.parametrize("machine", [Machine, ReaderMachine()], ids=["split", "reader"])
def test_text_beside_a_function_call_is_discarded_and_the_call_never_streams(monkeypatch, machine):
    call = '{"name": "studio_pace", "arguments": {"percent": 10}}'
    chunks = ["Let me ", "check.", "<tool_", "call>", call[:20], call[20:], "</tool_call>"]
    tokenizer = native(monkeypatch, chunks, machine)
    outside = chat(tokenizer)
    run = activity.Run("calls")
    with activity.running(run):
        inside = chat(tokenizer)
    assert inside == outside and inside["tool_calls"][0]["function"]["name"] == "studio_pace"
    assert messages(run) == {"m1": ("Let me check.", "discarded")}
    assert not any("studio_pace" in str(e) or "percent" in str(e) or "tool" in str(e) for e in text_events(run))


def test_an_invalid_call_or_an_unfinished_answer_discards_what_streamed(monkeypatch):
    tokenizer = native(monkeypatch, ["Sure", ", here", "<tool_call>", "{not json", "</tool_call>"])
    run = activity.Run("invalid")
    with activity.running(run), pytest.raises(llm_functions.InvalidCall):
        chat(tokenizer)
    assert messages(run) == {"m1": ("Sure, here", "discarded")}

    def unfinished(model, tokenizer, prompt, **options):
        yield SimpleNamespace(text="Partial answer", token=None, finish_reason=None)

    sys.modules["mlx_lm.generate"].stream_generate = unfinished
    run = activity.Run("unfinished")
    with activity.running(run), pytest.raises(llm_functions.Unfinished):
        chat(tokenizer)
    assert messages(run) == {"m1": ("Partial answer", "discarded")}


def test_a_stop_during_generation_discards_the_text(monkeypatch):
    stop = threading.Event()
    tokenizer = native(monkeypatch, ["One ", "two ", "three"], during=lambda i: stop.set() if i == 1 else None)
    run = activity.Run("stopped")
    with activity.running(run), cancellation.using(threading.Event()), pytest.raises(cancellation.Stopped):
        with cancellation.using(stop):
            chat(tokenizer)
    assert messages(run) == {"m1": ("One two", "discarded")}


def test_outside_a_run_the_native_runtime_does_no_streaming_work(monkeypatch):
    fed = []

    class Watching(Machine):
        @staticmethod
        def split(state, text):
            fed.append(text)
            return Machine.split(state, text)

    tokenizer = native(monkeypatch, ["Hello", " there"], Watching)
    assert chat(tokenizer)["content"] == "Hello there"
    assert fed == ["Hello there"]  # only the final parse; no second reader


def test_a_reader_that_fails_stops_the_stream_without_changing_the_answer(monkeypatch):
    calls = []

    class Fragile(Machine):
        @staticmethod
        def split(state, text):
            calls.append(text)
            if len(calls) == 2:
                raise RuntimeError("reader bug")
            return Machine.split(state, text)

    tokenizer = native(monkeypatch, ["Alpha ", "beta ", "gamma"], Fragile)
    run = activity.Run("fragile")
    with activity.running(run):
        result = chat(tokenizer)
    assert result["content"] == "Alpha beta gamma"
    assert messages(run) == {"m1": ("Alpha", "discarded")}


# ---------------- schema answers on the model's own thread (llm_builtin)

ANSWER = {"answer": "第一句。Then \"quoted\" and a tab\t🎧 done."}


def tokens_of(text, size=3):
    return [text[i:i + size] for i in range(0, len(text), size)]


class Vocabulary:
    """A tokenizer over string pieces. Token ids are indexes; EOS is 0."""

    def __init__(self, pieces, detokenizer=True):
        self.pieces = ["<eos>", *dict.fromkeys(pieces)]
        if detokenizer:
            self.detokenizer = self.Streaming(self)

    def ids(self, pieces):
        return [self.pieces.index(p) for p in pieces]

    def decode(self, ids):
        return "".join(self.pieces[i] for i in ids)

    def apply_chat_template(self, messages, **options):
        prompt = [101, 102, 103]
        if options.get("return_tensors"):
            return Batch(input_ids=np.array([prompt]))
        return prompt

    class Streaming:
        """MLX-LM's streaming detokenizer contract."""

        def __init__(self, vocabulary):
            self.vocabulary, self.tokens, self.offset = vocabulary, [], 0

        def reset(self):
            self.tokens, self.offset = [], 0

        def add_token(self, token):
            self.tokens.append(token)

        @property
        def last_segment(self):
            text = self.vocabulary.decode(self.tokens)
            segment, self.offset = text[self.offset:], len(text)
            return segment


class Batch(dict):
    def to(self, device):
        return self


def mlx_schema(monkeypatch, vocabulary, answer_ids):
    """Install scripted mlx and mlx_lm.generate.generate_step for _answer_mlx."""
    mx = SimpleNamespace(array=lambda x: x, argmax=lambda *a, **k: None, get_cache_memory=lambda: 0, clear_cache=lambda: None)

    def generate_step(prompt, model, **options):
        for token in [*answer_ids, 0]:
            yield token, None

    monkeypatch.setitem(sys.modules, "mlx", SimpleNamespace(core=mx))
    monkeypatch.setitem(sys.modules, "mlx.core", mx)
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", SimpleNamespace(generate_step=generate_step))
    monkeypatch.setattr(llm_builtin, "_STATE", dict(llm_builtin._STATE, engine="mlx", model=object(), tokenizer=vocabulary,
                                                    eos=(0,)))
    monkeypatch.setattr(llm_builtin, "_grammar", lambda schema: None)
    monkeypatch.setattr(llm_builtin, "_sampler", lambda: None)


def torch_schema(monkeypatch, vocabulary, answer_ids):
    """Install scripted torch, transformers and xgrammar for _answer_torch. generate() consults the stopping criteria
    after every token, as transformers does."""
    class StoppingCriteria:
        pass

    class Model:
        device = "cpu"

        def generate(self, input_ids, stopping_criteria, **options):
            ids = input_ids
            for token in [*answer_ids, 0]:
                ids = np.concatenate([ids, [[token]]], axis=1)
                if any(bool(c(ids, None)) for c in stopping_criteria):
                    break
            return ids

    class InferenceMode:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=InferenceMode))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(StoppingCriteria=StoppingCriteria))
    monkeypatch.setitem(sys.modules, "xgrammar", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "xgrammar.contrib", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "xgrammar.contrib.hf", SimpleNamespace(LogitsProcessor=lambda grammar: None))
    monkeypatch.setattr(llm_builtin, "_STATE", dict(llm_builtin._STATE, engine="torch", model=Model(), tokenizer=vocabulary,
                                                    eos=(0,)))
    monkeypatch.setattr(llm_builtin, "_grammar", lambda schema: None)


SCHEMA = dict(type="object", properties=dict(answer=dict(type="string")), required=["answer"], additionalProperties=False)


@pytest.mark.parametrize("engine, detokenizer", [("mlx", True), ("mlx", False), ("torch", False)])
def test_a_declared_prose_field_streams_alone_and_the_answer_is_unchanged(monkeypatch, engine, detokenizer):
    document = json.dumps({"kind": "reply", "notes": {"answer": "nested"}, **ANSWER}, ensure_ascii=False)
    pieces = tokens_of(document)
    vocabulary = Vocabulary(pieces, detokenizer)
    (mlx_schema if engine == "mlx" else torch_schema)(monkeypatch, vocabulary, vocabulary.ids(pieces))

    def answer():
        return llm_builtin._answer("prompt", SCHEMA, 512, float("inf"))

    outside = answer()
    assert outside == (document, {"prompt_tokens": 3, "completion_tokens": len(pieces)})
    run = activity.Run("schema")
    with activity.running(run):
        assert answer() == outside  # not declared: nothing streams
        assert messages(run) == {}
        with model_stream.prose("answer"):
            assert answer() == outside
            (text, status), = messages(run).values()
            assert text == ANSWER["answer"] and status == "streaming"  # kept open until the caller used it
    assert list(messages(run).values()) == [(ANSWER["answer"], "done")]
    assert not any("kind" in str(e) or "nested" in str(e) or '{"' in str(e) for e in text_events(run))
    with model_stream.prose("answer"):  # declared but no run: nothing to report to
        assert answer() == outside


def test_re_decoding_never_shows_half_a_character_and_keeps_word_boundaries():
    text = "Rain 🎧 on 第一章 — a long enough line to move the decoding window more than once. " * 2
    data = text.encode()

    class Bytes:  # a byte-level tokenizer without a streaming detokenizer, as Hugging Face tokenizers are
        @staticmethod
        def decode(ids):
            return bytes(ids).decode("utf-8", "replace")

    pieces = model_stream.Pieces(Bytes())
    shown = [pieces(b) for b in data]
    assert "".join(shown) == text and not any("\ufffd" in piece for piece in shown)


def test_a_retry_discards_the_previous_attempt_and_a_failure_discards_the_last(monkeypatch):
    first, second = '{"answer": "first try"}', '{"answer": "second"}'
    vocabulary = Vocabulary(tokens_of(first) + tokens_of(second))
    answers = iter([first, second])

    def install():
        mlx_schema(monkeypatch, vocabulary, vocabulary.ids(tokens_of(next(answers))))

    run = activity.Run("retry")
    with activity.running(run):
        with model_stream.prose("answer"):
            install()
            llm_builtin._answer("p", SCHEMA, 64, float("inf"))
            install()
            llm_builtin._answer("p", SCHEMA, 64, float("inf"))
        assert list(messages(run).values()) == [("first try", "discarded"), ("second", "done")]
        mlx_schema(monkeypatch, vocabulary, vocabulary.ids(tokens_of(first)))
        with pytest.raises(ValueError), model_stream.prose("answer"):
            llm_builtin._answer("p", SCHEMA, 64, float("inf"))
            raise ValueError("the caller could not use the answer")
    assert list(messages(run).values())[-1] == ("first try", "discarded")


def test_a_stream_that_does_not_match_the_parsed_answer_is_discarded(monkeypatch):
    # A duplicated field: the stream shows the first value, the parsed answer keeps the last. Never claim it was used.
    document = '{"answer": "one", "answer": "two"}'
    vocabulary = Vocabulary(tokens_of(document))
    mlx_schema(monkeypatch, vocabulary, vocabulary.ids(tokens_of(document)))
    run = activity.Run("mismatch")
    with activity.running(run), model_stream.prose("answer"):
        llm_builtin._answer("p", SCHEMA, 64, float("inf"))
    assert list(messages(run).values()) == [("one", "discarded")]


def test_the_writer_declares_its_answer_and_other_asks_stream_nothing(monkeypatch):
    from kakapo.studio.conversation import agent

    reply = "Try a slower pace in chapter two."

    class Director:
        def converse(self, prompt, schema, *, max_tokens, decode):
            stream = model_stream.answer()
            text = json.dumps({"answer": reply}) if "answer" in schema["properties"] else '{"route": "plan"}'
            if stream is not None:
                for piece in tokens_of(text, 4):
                    stream.feed(piece)
                stream.settle(text)
            return decode(text)

    run = activity.Run("writer")
    with activity.running(run):
        assert agent._ask(Director(), "route?", agent._field("route"), 64) == {"route": "plan"}
        assert messages(run) == {}
        response = agent.write(Director(), {"user": "How do I pace it?"})
    assert response.text == reply
    assert list(messages(run).values()) == [(reply, "done")]


# ---------------- an OpenAI-compatible server on this computer (llm_providers.Served)

def sse(*chunks, done=True):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    return body + ("data: [DONE]\n\n" if done else "")


def delta(**fields):
    finish = fields.pop("finish_reason", None)
    return dict(id="x", object="chat.completion.chunk", choices=[dict(index=0, delta=fields, finish_reason=finish)])


@pytest.fixture
def server():
    """A loopback Chat Completions server. Each reply is (status, JSON body) or ("sse", [pieces], options)."""
    seen, replies, closed = [], [], threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = replies.pop(0)
            if reply[0] == "silent":
                self.wait_for_close()
                return
            if reply[0] == "sse":
                _, pieces, options = reply
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for piece in pieces:
                    self.wfile.write(piece.encode())
                    self.wfile.flush()
                    time.sleep(options.get("pause", 0))
                if options.get("hang"):
                    self.wait_for_close()
                self.close_connection = True
                return
            status, body = reply
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def wait_for_close(self):
            """Hold the exchange open, as a server still generating does, until the client goes away."""
            self.connection.settimeout(10)
            try:
                while self.connection.recv(1):
                    pass
            except OSError:
                pass
            closed.set()
            self.close_connection = True

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}/v1"
    llm_providers._WHOLE.discard(base)
    yield SimpleNamespace(base=base, seen=seen, replies=replies, closed=closed)
    httpd.shutdown()
    httpd.server_close()


TOOLS = [dict(type="function", function=dict(name="studio_pace", description="Pace", parameters=dict(type="object", properties={})))]


def whole(message, finish="stop", usage=None):
    body = dict(choices=[dict(index=0, finish_reason=finish, message=dict(role="assistant", **message))])
    return (200, dict(body, usage=usage) if usage else body)


def test_a_served_reply_streams_its_visible_text_and_returns_what_a_whole_answer_returns(server):
    model = llm_providers.Served(server.base, "general-9b")
    content = "<think>private</think>\n\nHello, world"
    server.replies.append(whole(dict(content=content)))
    outside = model.tool_chat(messages=[], tools=TOOLS)
    assert server.seen[-1]["stream"] is False
    pieces = [delta(role="assistant", content=""), delta(content="<thi"), delta(content="nk>private</th"),
              delta(content="ink>\n\nHel"), delta(content="lo, wor"), delta(content="ld"), delta(finish_reason="stop"),
              dict(choices=[], usage=dict(prompt_tokens=5, completion_tokens=9))]
    server.replies.append(("sse", [sse(*pieces)], {}))
    run = activity.Run("served")
    with activity.running(run):
        inside = model.tool_chat(messages=[], tools=TOOLS)
    assert inside == outside
    sent = server.seen[-1]
    assert sent["stream"] is True and sent["stream_options"] == dict(include_usage=True) and sent["temperature"] == 0
    assert list(messages(run).values()) == [("Hello, world", "done")]
    assert not any("private" in str(e) or "think" in str(e) for e in text_events(run))


def test_served_function_calls_are_assembled_by_index_and_never_streamed(server):
    model = llm_providers.Served(server.base, "general-9b")
    calls = [dict(id="c1", type="function", function=dict(name="studio_pace", arguments='{"percent": 10}')),
             dict(id="c2", type="function", function=dict(name="studio_pace", arguments='{"percent": 20}'))]
    server.replies.append(whole(dict(content="Checking.", tool_calls=calls), finish="tool_calls"))
    outside = model.tool_chat(messages=[], tools=TOOLS)
    pieces = [delta(role="assistant", content="Checking."),
              delta(tool_calls=[dict(index=0, id="c1", type="function", function=dict(name="studio_pace", arguments=""))]),
              delta(tool_calls=[dict(index=1, id="c2", type="function", function=dict(name="studio_pace", arguments='{"perc'))]),
              delta(tool_calls=[dict(index=0, function=dict(arguments='{"percent": 10}'))]),
              delta(tool_calls=[dict(index=1, function=dict(arguments='ent": 20}'))]),
              delta(finish_reason="tool_calls")]
    server.replies.append(("sse", [sse(*pieces)], {}))
    run = activity.Run("served-calls")
    with activity.running(run):
        inside = model.tool_chat(messages=[], tools=TOOLS)
    assert inside == outside and len(inside["choices"][0]["message"]["tool_calls"]) == 2
    assert list(messages(run).values()) == [("Checking.", "discarded")]
    assert not any("percent" in str(e) or "studio_pace" in str(e) for e in text_events(run))


def test_a_served_json_answer_streams_only_its_declared_field(server):
    model = llm_providers.Served(server.base, "general-9b")
    document = json.dumps({"answer": "Slower, with a pause before the reveal ✓"}, ensure_ascii=False)
    usage = dict(prompt_tokens=3, completion_tokens=12)
    server.replies.append(whole(dict(content=document), usage=usage))
    outside = model("Say it", SCHEMA, max_tokens=64)
    pieces = [delta(content=document[i:i + 5]) for i in range(0, len(document), 5)]
    server.replies.append(("sse", [sse(*pieces, delta(finish_reason="stop"), dict(choices=[], usage=usage))], {}))
    server.replies.append(whole(dict(content=document), usage=usage))
    run = activity.Run("served-json")
    with activity.running(run):
        with model_stream.prose("answer"):
            assert model("Say it", SCHEMA, max_tokens=64) == outside
        assert model("Say it", SCHEMA, max_tokens=64) == outside  # an undeclared ask
    assert server.seen[-1]["stream"] is False and server.seen[-2]["stream"] is True
    assert server.seen[-2]["response_format"] == server.seen[0]["response_format"]
    assert list(messages(run).values()) == [("Slower, with a pause before the reveal ✓", "done")]


def test_stop_ends_a_served_stream_promptly_and_closes_the_connection(server):
    model = llm_providers.Served(server.base, "general-9b")
    server.replies.append(("sse", [sse(delta(role="assistant", content="Working on"), done=False)], dict(hang=True)))
    run, stop = activity.Run("served-stop"), threading.Event()

    def press_stop():
        while not messages(run):
            time.sleep(0.01)
        stop.set()

    threading.Thread(target=press_stop, daemon=True).start()
    began = time.monotonic()
    with activity.running(run), cancellation.using(threading.Event()), pytest.raises(cancellation.Stopped):
        with cancellation.using(stop):
            model.tool_chat(messages=[], tools=TOOLS)
    assert time.monotonic() - began < 3
    assert server.closed.wait(3)
    assert list(messages(run).values()) == [("Working on", "discarded")]


def test_stop_also_ends_a_whole_answer_the_server_has_not_started(server):
    """A server that answers whole sends nothing until it is done; Stop closes the connection anyway."""
    model = llm_providers.Served(server.base, "general-9b")
    server.replies.append(("silent",))  # no headers, no bytes: still "generating"
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    began = time.monotonic()
    with pytest.raises(cancellation.Stopped), cancellation.using(threading.Event()):
        with cancellation.using(stop):
            model.tool_chat(messages=[], tools=TOOLS)
    assert time.monotonic() - began < 3 and server.closed.wait(3)


def test_a_server_that_answers_whole_or_refuses_to_stream_is_asked_whole_from_then_on(server):
    model = llm_providers.Served(server.base, "general-9b")
    server.replies.append(whole(dict(content="Whole answer")))
    run = activity.Run("whole")
    with activity.running(run):
        assert model.tool_chat(messages=[], tools=TOOLS)["choices"][0]["message"]["content"] == "Whole answer"
        server.replies.append(whole(dict(content="Again")))
        model.tool_chat(messages=[], tools=TOOLS)
    assert [sent["stream"] for sent in server.seen] == [True, False]
    assert messages(run) == {}  # nothing streamed, nothing written: the card carries the text

    other = llm_providers.Served(server.base.replace("/v1", "/v2"), "general-9b")
    llm_providers._WHOLE.discard(other.base)
    server.replies.extend([(400, dict(error="stream is not supported")), whole(dict(content="Fine"))])
    with activity.running(activity.Run("refused")):
        assert other.tool_chat(messages=[], tools=TOOLS)["choices"][0]["message"]["content"] == "Fine"
    assert [sent["stream"] for sent in server.seen[-2:]] == [True, False] and other.base in llm_providers._WHOLE
    llm_providers._WHOLE.discard(other.base)


def test_a_broken_stream_fails_as_an_incomplete_whole_answer_would(server):
    model = llm_providers.Served(server.base, "general-9b")
    server.replies.append(("sse", [sse(delta(role="assistant", content="Half"), done=False)], {}))
    run = activity.Run("broken")
    with activity.running(run), pytest.raises(ValueError, match="Incomplete"):
        model.tool_chat(messages=[], tools=TOOLS)
    assert list(messages(run).values()) == [("Half", "discarded")]


def test_a_stream_with_more_than_one_choice_is_refused_as_a_whole_one_is(server):
    model = llm_providers.Served(server.base, "general-9b")
    second = dict(choices=[dict(index=1, delta=dict(content="other"), finish_reason="stop")])
    server.replies.append(("sse", [sse(delta(role="assistant", content="One"), second, delta(finish_reason="stop"))], {}))
    run = activity.Run("choices")
    with activity.running(run), pytest.raises(ValueError, match="Incomplete"):
        model.tool_chat(messages=[], tools=TOOLS)
    assert list(messages(run).values()) == [("One", "discarded")]
    assert not any("other" in str(e) for e in text_events(run))


# ---------------- model loading is a real step

def test_loading_is_a_step_only_when_the_model_actually_loads(monkeypatch, tmp_path):
    folder = tmp_path / "Director-2B"
    folder.mkdir()
    loads = []
    monkeypatch.setattr(llm_builtin, "_STATE", dict(llm_builtin._STATE, path=None, identity=None, model=None))
    monkeypatch.setattr(llm_builtin.director_profile, "identity", lambda path: (str(folder), "v1"))
    monkeypatch.setattr(llm_builtin, "_read_model", lambda root: (loads.append(root), (dict(engine="none", model=object()), "test"))[1])
    run = activity.Run("load")
    with activity.running(run):
        llm_builtin._load(folder)
        llm_builtin._load(folder)  # already loaded: no step
    steps = [e for e in run.since(0)[0] if e["type"].startswith("step.")]
    assert len(loads) == 1 and [e["type"] for e in steps] == ["step.started", "step.ended"]
    assert steps[0]["kind"] == "load" and steps[0]["name"] == "chat_model" and steps[0]["label"] == "Director-2B"
    assert steps[0]["cancelable"] is False and steps[1]["status"] == "ok"
    llm_builtin._STATE.update(model=None, identity=None)
    llm_builtin._load(folder)  # outside a run: loads, reports nothing
    assert len(loads) == 2
