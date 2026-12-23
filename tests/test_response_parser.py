"""Tokenizer contracts exercised without MLX, model weights, a network or real user prompts."""
import sys
from types import SimpleNamespace

import pytest

from kakapo import llm_builtin, llm_functions, model_stream, response_parser


class Parser:
    def __init__(self):
        self.content = ""

    def feed(self, tokens):
        token, = tokens
        if token == 0:
            return [dict(type="region_chunk", field="reasoning_content", text="secret")]
        if token == 1:
            return [dict(type="region_chunk", field="content", text="encoded", dirty=True)]
        if token == 2:
            return [dict(type="region_open", field="tool_calls")]
        if token == 3:
            raise ValueError("secret")
        self.content += chr(token)
        return [dict(type="region_chunk", field="content", text=chr(token))]

    def finalize(self):
        return dict(content=self.content, role="assistant", reasoning_content="secret"), []


class Tokenizer:
    response_template = {"fields": {"content": {}, "reasoning_content": {}}}

    def apply_chat_template(self, messages, add_generation_prompt, tools=None, tokenize=True, **kw):
        if tokenize:
            return [99]
        return "c" if add_generation_prompt else "c" + chr(0) + messages[-1]["content"]

    def encode(self, text, add_special_tokens):
        return list(map(ord, text))

    def get_response_parser(self, *, prefix, token_ids, tools):
        assert token_ids and prefix == [99]
        return Parser()


def test_round_trip_checks_stream_and_final_text_without_generation(monkeypatch):
    assert not response_parser.validate(object())
    assert response_parser.validate(Tokenizer())
    monkeypatch.setattr(Parser, "feed", lambda self, ids: [dict(type="region_chunk", field="content", text="secret")])
    monkeypatch.setattr(Parser, "finalize", lambda self: (dict(content="VS_PUBLIC"), []))
    with pytest.raises(ValueError, match="Update the runtime") as error:
        response_parser.validate(Tokenizer())
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("tokens", [[0, 1, 65, 66], [0, 3], [0], [65, 2]])
def test_stream_and_final_share_one_parse_and_never_fall_back_to_raw(monkeypatch, tokens):
    def stream(*args, **kw):
        for i, token in enumerate(tokens):
            yield SimpleNamespace(token=token, text="raw", finish_reason="stop" if i == len(tokens) - 1 else None)

    module = SimpleNamespace(stream_generate=stream, TextStateMachine=None)
    monkeypatch.setitem(sys.modules, "mlx_lm.generate", module)
    seen = []
    with model_stream.relay(seen.append):
        if tokens[-1] == 66:
            result = llm_functions.chat(None, Tokenizer(), [], [], 128, float("inf"))
            assert result == dict(role="assistant", content="AB", tool_calls=[])
            assert "".join(seen) == "AB"
        else:
            with pytest.raises(llm_functions.InvalidCall) as error:
                llm_functions.chat(None, Tokenizer(), [], [], 128, float("inf"))
            assert "secret" not in str(error.value)
        assert all(part in ("A", "B", "", None) for part in seen)


def test_batch_rejects_unknown_calls_and_discards_nonpublic_fields():
    fn = {"name": "run", "arguments": "{}"}
    call = dict(type="function", function=fn, extra="secret")
    response = response_parser.Response(Tokenizer(), [99], [call])
    response.parser.finalize = lambda: (dict(tool_calls=[call], reasoning_content="secret"), [])
    assert response.finish() == dict(role="assistant", content="", tool_calls=[
        dict(type="function", function=dict(name="run", arguments={}))])
    response.parser.finalize = lambda: (dict(tool_calls=[call, dict(type="function", function={**fn, "name": "other"})]), [])
    with pytest.raises(ValueError):
        response.finish()


def test_text_only_generation_reads_the_public_channel():
    assert llm_builtin._public_text(Tokenizer(), [99], [0, 1, 65]) == "A"
    with pytest.raises(ValueError, match="public reply"):
        llm_builtin._public_text(Tokenizer(), [99], [0, 3])
