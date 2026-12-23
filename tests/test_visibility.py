"""One visibility policy for model text, streamed or finished: private reasoning never becomes visible text.

model_stream.visible() runs the same machine as the stream (ThinkFilter), so every adapter that turns model content
into a reply, a JSON answer or a streamed message agrees on what a person may read. No model runs here: the server
and the runtime are scripted.
"""
import io
import json

import pytest

from kakapo import activity, llm, llm_functions, llm_providers, model_stream
from kakapo.model_stream import ThinkFilter, visible
from kakapo.studio.conversation import function_calls
from tests.test_model_streaming import native

SECRET = "PRIVATE_SENTINEL"

# (raw model text, what a person may read)
CASES = [
    ("Hello", "Hello"),
    ("<think>plan " + SECRET + "</think>\n\nHello", "\n\nHello"),
    ("Hi <think>" + SECRET, "Hi "),  # never closed: everything after the open delimiter is private
    ("<think>" + SECRET, ""),
    ("A<think>" + SECRET + "</think>B<think>" + SECRET + "</think>C", "ABC"),
    ("A<think>" + SECRET + "</think>B<think>" + SECRET, "AB"),
    ("Ends on half a delimiter <thi", "Ends on half a delimiter <thi"),
    # Legitimate text with similar characters is untouched: only the exact delimiters count.
    ("I think > that, and 2 < 3", "I think > that, and 2 < 3"),
    ("```html\n<thinking>draft</thinking>\n<think-tank/>\n```", "```html\n<thinking>draft</thinking>\n<think-tank/>\n```"),
    ("<THINK>shout</THINK> <think >spaced", "<THINK>shout</THINK> <think >spaced"),
    # A close with no open block before it stays text, as the stream already showed it (documented policy).
    ("reasoning</think>answer", "reasoning</think>answer"),
]


def streamed(text, cuts):
    reader = ThinkFilter()
    parts = [text[a:b] for a, b in zip((0, *cuts), (*cuts, len(text)))]
    return "".join(reader.feed(p) for p in parts) + reader.finish()


@pytest.mark.parametrize("raw,shown", CASES)
def test_the_finished_text_follows_the_policy(raw, shown):
    assert visible(raw) == shown


@pytest.mark.parametrize("raw,_", CASES)
def test_the_stream_and_the_finished_text_never_disagree_wherever_the_pieces_split(raw, _):
    final = visible(raw)
    for i in range(len(raw) + 1):
        assert streamed(raw, (i,)) == final, i
        for j in range(i, min(len(raw), i + 9) + 1):  # a delimiter split three ways
            assert streamed(raw, (i, j)) == final, (i, j)
    assert streamed(raw, tuple(range(1, len(raw)))) == final  # one character at a time


def test_anything_but_text_has_no_visible_text():
    assert visible(None) == "" and visible(["<think>"]) == ""


# ---------------- a served model (llm_providers.Served)

@pytest.fixture
def scripted(monkeypatch):
    """Script _open: streamed answers feed on_text piece by piece; a whole answer is returned as is."""
    monkeypatch.setattr(llm_providers, "_WHOLE", set())
    asked = []

    def install(pieces, message, *, refuse_stream=False, finish="stop"):
        answer = dict(choices=[dict(finish_reason=finish, message=dict(role="assistant", **message))])

        def _open(url, ask, *, on_text=None, timeout=None):
            asked.append(ask)
            if on_text is None:
                return answer
            if refuse_stream:
                raise llm_providers._Refused(400, "stream is not supported")
            for piece in pieces:
                on_text(piece)
            return answer, True

        monkeypatch.setattr(llm_providers, "_open", _open)
        return asked

    return install


def model():
    return llm_providers.Served("http://127.0.0.1:9", "example")


def test_an_unfinished_private_block_never_becomes_the_reply_or_the_activity(scripted):
    pieces = ["Hi ", "<thi", "nk>", SECRET]
    scripted(pieces, dict(content="".join(pieces)))
    run = activity.Run("unfinished")
    with activity.running(run):
        answer = model().tool_chat(messages=[], tools=[])
    decision = function_calls.Menu._decision(None, answer, None)
    assert answer["choices"][0]["message"]["content"] == "Hi" and decision == dict(kind="reply", text="Hi")
    events = run.since(0)[0]
    assert SECRET not in str(events) and "think" not in str(events)


def test_a_whole_answer_outside_a_run_follows_the_same_policy(scripted):
    scripted([], dict(content="Hi <think>" + SECRET))
    assert model().tool_chat(messages=[], tools=[])["choices"][0]["message"]["content"] == "Hi"
    scripted([], dict(content="<think>" + SECRET))
    # Nothing visible is an empty answer, as an empty content is: no text is invented.
    assert model().tool_chat(messages=[], tools=[])["choices"][0]["message"]["content"] == ""


def test_the_non_streaming_fallback_goes_through_the_same_filter(scripted):
    asked = scripted(["never sent"], dict(content="<think>" + SECRET + "</think>Ready. <think>" + SECRET),
                     refuse_stream=True)
    run = activity.Run("fallback")
    with activity.running(run):
        answer = model().tool_chat(messages=[], tools=[])
    assert [a["stream"] for a in asked] == [True, False]
    assert answer["choices"][0]["message"]["content"] == "Ready."
    assert SECRET not in str(run.since(0))


def test_provider_reasoning_fields_are_never_visible(scripted):
    scripted(["Sure."], dict(content="Sure.", reasoning_content=SECRET, reasoning=SECRET))
    run = activity.Run("fields")
    with activity.running(run):
        answer = model().tool_chat(messages=[], tools=[])
    assert answer["choices"][0]["message"] == dict(role="assistant", content="Sure.", tool_calls=[])
    assert SECRET not in str(answer) and SECRET not in str(run.since(0))


class Stream(io.BytesIO):
    def readline(self, limit=-1):
        return super().readline(limit)


def test_streamed_reasoning_deltas_never_reach_the_visible_text():
    def chunk(**delta):
        finish = delta.pop("finish_reason", None)
        return dict(choices=[dict(index=0, delta=delta, finish_reason=finish)])

    pieces = [chunk(role="assistant", reasoning_content=SECRET), chunk(reasoning=SECRET), chunk(content="Hel"),
              chunk(content="lo", reasoning_content=SECRET), chunk(finish_reason="stop")]
    body = "".join(f"data: {json.dumps(p)}\n\n" for p in pieces) + "data: [DONE]\n\n"
    shown = []
    answer = llm_providers._events(Stream(body.encode()), shown.append)
    assert shown == ["Hel", "lo"]
    assert answer["choices"][0]["message"] == dict(role="assistant", content="Hello")


def test_function_call_arguments_are_never_streamed_and_are_kept_exactly(scripted):
    arguments = json.dumps({"text": "Say <think> aloud", "note": SECRET})
    calls = [dict(id="c1", type="function", function=dict(name="studio_say", arguments=arguments))]
    scripted(["<think>", SECRET, "</think>Checking."], dict(content="<think>" + SECRET + "</think>Checking.", tool_calls=calls),
             finish="tool_calls")
    run = activity.Run("calls")
    with activity.running(run):
        answer = model().tool_chat(messages=[], tools=[])
    message = answer["choices"][0]["message"]
    assert message["content"] == "Checking."
    assert message["tool_calls"] == [dict(type="function", function=dict(name="studio_say", arguments=arguments))]
    events = run.since(0)[0]
    assert SECRET not in str(events) and "studio_say" not in str(events)


def test_a_json_answer_uses_the_same_policy_for_its_reasoning(scripted):
    document = '<think>{"answer": "' + SECRET + '"}</think>{"answer": "Slower, please"}'
    scripted([document[i:i + 4] for i in range(0, len(document), 4)], dict(content=document))
    run = activity.Run("json")
    with activity.running(run), model_stream.prose("answer"):
        text, _ = model()("Say it", None, max_tokens=64)
    assert llm.parse_json(text) == {"answer": "Slower, please"}
    assert [m["text"] for m in run.state["messages"].values()] == ["Slower, please"]
    assert SECRET not in str(run.since(0))


def test_json_inside_unfinished_reasoning_is_not_an_answer():
    assert llm.parse_json('<think>who speaks here...</think>\n{"a": 1}') == {"a": 1}
    assert llm.parse_json('{"a": 1}\n<think>more ' + SECRET) == {"a": 1}
    with pytest.raises(json.JSONDecodeError):
        llm.parse_json('<think>maybe {"a": "' + SECRET + '"}')


def test_any_reply_the_menu_reads_shows_only_visible_text():
    message = dict(role="assistant", content="Done.<think>" + SECRET)
    assert function_calls.Menu._decision(None, message, None) == dict(kind="reply", text="Done.")
    assert function_calls.Menu._decision(None, dict(role="assistant", content="I think > that"), None)["text"] == "I think > that"


# ---------------- a local runtime's native tool calling (llm_functions.chat)

class PlainMachine:
    """A runtime whose own markers are not <think> (or that has none): every segment is normal text to it."""

    @staticmethod
    def make_state(initial):
        return initial

    @staticmethod
    def split(state, text):
        return state, [("normal", text)]

    @staticmethod
    def flush(state):
        return state, "", "normal"


def test_a_local_runtime_reply_follows_the_same_policy_streamed_and_finished(monkeypatch):
    tokenizer = native(monkeypatch, ["Hi ", "<thi", "nk>", SECRET], PlainMachine)

    def chat():
        return llm_functions.chat(None, tokenizer, [dict(role="user", content="hi")], [], 256, float("inf"))

    outside = chat()
    run = activity.Run("native")
    with activity.running(run):
        inside = chat()
    assert inside == outside == dict(role="assistant", content="Hi", tool_calls=[])
    assert SECRET not in str(run.since(0))
