"""One top-level string field of a JSON answer, decoded while the answer is still being written."""
import json
import random

import pytest

from kakapo.json_stream import FieldReader


def pieces(text, rng):
    """Split text at random places, including inside escapes and between surrogate halves."""
    out, i = [], 0
    while i < len(text):
        n = rng.choice([1, 1, 2, 3, 5, 8, 13])
        out.append(text[i:i + n])
        i += n
    return out


def streamed(text, field="answer", seed=0):
    reader = FieldReader(field)
    got = "".join(reader.feed(chunk) for chunk in pieces(text, random.Random(seed)))
    return got, reader


VALUES = [
    "",
    "Plain words.",
    'She said "stop" \\ then left.\nNew line\tand tab.',
    "第一章：雨夜。她轻声说：“别走。”",
    "Emoji 🎙️🎧 and a family 👩‍👩‍👧 and a flag 🇯🇵.",
    "Controls \b\f\r and a slash / and unicode \u00e9\u2028.",
    "A lone surrogate \ud83d stays lone.",
    "{not: an object} [nor, an array] , : }",
]


@pytest.mark.parametrize("value", VALUES)
@pytest.mark.parametrize("ascii_only", [True, False])
def test_every_split_decodes_exactly_as_json_loads(value, ascii_only):
    doc = json.dumps({"answer": value}, ensure_ascii=ascii_only)
    for seed in range(40):
        got, reader = streamed(doc, seed=seed)
        assert got == json.loads(doc)["answer"] == value
        assert reader.complete and reader.done


def test_the_field_need_not_be_first_and_nested_namesakes_are_ignored():
    doc = json.dumps({
        "kind": "reply",
        "meta": {"answer": "nested, never shown", "list": [{"answer": "deeper"}, "x\"}", 3]},
        "items": [[1, 2], {"answer": ["no"]}],
        "count": -1.5e3, "ok": True, "none": None,
        "esc\"aped\\key": "value with } and ] and \"answer\"",
        "answer": "the reply ✓",
        "after": "never read",
    }, ensure_ascii=False)
    for seed in range(60):
        got, reader = streamed(doc, seed=seed)
        assert got == "the reply ✓" and reader.complete


def test_whitespace_and_a_preamble_or_fence_around_the_object():
    doc = '```json\n{\n  "answer"  :\t "spaced out" ,\n "x": 1\n}\n```'
    for seed in range(20):
        assert streamed(doc, seed=seed)[0] == "spaced out"


def test_an_escaped_key_that_decodes_to_the_field_name_counts():
    doc = '{"\\u0061nswer": "escaped key"}'
    assert json.loads(doc) == {"answer": "escaped key"}
    for seed in range(20):
        assert streamed(doc, seed=seed)[0] == "escaped key"


def test_nothing_before_the_closing_quote_is_held_longer_than_an_escape():
    reader = FieldReader("answer")
    assert reader.feed('{"answer": "Hel') == "Hel"
    assert reader.feed("lo \\") == "lo "  # half an escape waits
    assert reader.feed("u00") == ""
    assert reader.feed("e9 \\ud83c") == "é "  # a high surrogate waits for its low half
    assert reader.feed("\\udf99") == "🎙"
    assert reader.feed('!" , "other": "ignored"}') == "!"
    assert reader.complete and reader.feed("more") == ""


def test_a_high_surrogate_without_its_low_half_is_released_as_json_loads_does():
    for doc in ('{"answer": "a\\ud83dz"}', '{"answer": "a\\ud83d\\n"}', '{"answer": "a\\ud83d\\u0041"}'):
        for seed in range(20):
            assert streamed(doc, seed=seed)[0] == json.loads(doc)["answer"]


@pytest.mark.parametrize("doc", [
    '{"answer": 42}',                      # not a string: nothing to show
    '{"answer": ["a list"]}',
    '{"other": "only"}',                   # the field never comes
    '[{"answer": "inside an array"}]',     # the top level is not an object... its first object is read
])
def test_a_field_that_is_not_a_top_level_string_shows_nothing(doc):
    got, reader = streamed(doc)
    if doc.startswith("["):
        assert got == "inside an array"  # like llm.parse_json, the first object is the answer
    else:
        assert got == "" and not reader.complete


def test_invalid_text_inside_the_value_stops_the_stream():
    reader = FieldReader("answer")
    assert reader.feed('{"answer": "fine ') == "fine "
    assert reader.feed("raw\nnewline") == ""  # json.loads refuses a raw control character
    assert reader.done and not reader.complete
    reader = FieldReader("answer")
    assert reader.feed('{"answer": "bad \\x escape"}') == "" and reader.done


def test_an_unfinished_answer_yields_a_prefix_and_is_not_complete():
    doc = json.dumps({"answer": "cut off here"})
    got, reader = streamed(doc[:-6])
    assert "cut off here".startswith(got) and got and not reader.complete


def test_random_documents_against_json_loads():
    rng = random.Random(7)
    alphabet = ['a', ' ', '"', '\\', '\n', '\t', '/', 'é', '中', '🎧', '\u2028', '\x01', '}', '{', ']', ',', ':']
    for _ in range(300):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        before = {f"k{i}": rng.choice([1, "s\"}", [1, {"answer": "no"}], {"answer": "nested"}, None]) for i in range(rng.randint(0, 3))}
        doc = json.dumps({**before, "answer": value, "z": "after"}, ensure_ascii=rng.random() < .5)
        got, reader = streamed(doc, seed=rng.randint(0, 10 ** 6))
        assert got == json.loads(doc)["answer"] and reader.complete
