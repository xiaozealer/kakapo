"""Read requests can span the selection without granting permission to edit anything."""
import json

import pytest
from pydantic import ValidationError

from kakapo.studio.conversation import agent, context_pages, reference
from kakapo.studio.conversation.director import Director
from tests.test_assistant_books import studio as studio
from tests.test_chapter_effects import story
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def observation(sent):
    return json.loads(sent["messages"][-1]["content"])


def test_native_oversized_read_gets_real_remaining_lines_and_no_ticket(desk, studio, provider):
    story(studio, [f"停在第 {i} 站。" for i in range(1, 52)])
    queue, sent = provider
    queue.extend([response(call("assistant_excerpt", {"first": 17, "count": 400})), response(text="我读到了最后一站。")])
    result = book(desk, studio, "读完整章再说说结局。", line=None, lang="zh")
    assert "token" not in result and len(sent) == 2
    facts = observation(sent[-1])
    assert facts["matches"] == list(range(17, 52))
    assert facts["count"] == 35 and "next_line" not in facts
    assert facts["excerpt"][-1]["text"] == "停在第 51 站。"
    assert result["checked"] == ["第 1 章 · 第 17–51 行"]


def test_pages_bound_evidence_without_skipping_long_records(studio):
    story(studio, ["重" * 2200 + str(i) for i in range(20)])
    ctx = dict(studio.context, enhance="auto")
    positions = []
    while True:
        read = agent.Excerpt(first=len(positions) + 1, count=20 - len(positions))
        facts = reference.chapter(studio.workflow.shelf, ctx, Director(), excerpt=read)
        assert facts["count"] and context_pages.size(facts["excerpt"]) <= context_pages.PAGE_CHARS
        positions.extend(facts["matches"])
        if not facts.get("partial"):
            break
        assert facts["remaining"] == 20 - len(positions)
        assert facts["next_line"] == positions[-1] + 1
    assert positions == list(range(1, 21))
    with pytest.raises(ValidationError):
        agent.Excerpt(first=1, count=-1)


def test_timeline_pages_show_only_visible_metadata_and_preserve_selection(desk, provider):
    desk.p.track(desk.p.clip("c3").track).extra["hidden"] = True
    desk.p.clip("c2").checks["transcript"] = dict(take=desk.p.clip("c2").take, text="unselected words")
    desk.store.save(desk.p)
    before = stamp(desk)
    queue, sent = provider
    queue.extend([response(call("assistant_lookup", {"source": "clips", "count": 1})),
                  response(call("assistant_lookup", {"source": "clips", "first": 2, "count": 300})),
                  response(text="Two clips.")])
    card = ask(desk, "What clips are visible?", clip="c2")
    assert "token" not in card and stamp(desk) == before
    first, last = map(observation, sent[1:])
    assert first["entries"][0]["selected"] is False and first["next_first"] == 2
    assert last["total"] == 2 and last["entries"][0]["selected"] and not last.get("partial")
    assert "Room tone" not in str(last) and "unselected words" not in str(last)
    assert desk.p.clip("c2").take not in str(last)


@pytest.mark.parametrize("scope", [dict(direct=True), dict(dirty=True), dict(rangeStart=0, rangeEnd=1),
                                   dict(_fixed_selection="clip")])
def test_timeline_paging_does_not_expand_constrained_selection(scope):
    tools = agent.Interface(dict(project="p", clip="c", **scope), {})
    with pytest.raises(ValueError):
        tools.read(dict(kind="tool", name="lookup", arguments={"source": "tracks"}))


def test_inventory_returns_the_requested_page(desk, provider):
    queue, sent = provider
    queue.extend([response(call("assistant_lookup", {"source": "voices", "count": 1})),
                  response(call("assistant_lookup", {"source": "voices", "first": 2})),
                  response(text="Two voices.")])
    result = ask(desk, "Which voices are available?")
    assert "token" not in result
    first, last = map(observation, sent[1:])
    assert first["local_names"] == ["Guest"] and first["next_first"] == 2
    assert last["local_names"] == ["Host"] and not last.get("partial")


def test_readable_details_continue_after_sparse_and_filtered_rows():
    entries = [(i, f"Chapter {i}") for i in range(1, 60, 2)]
    entries[1] = (3, "/Users/private/audio.wav")
    card = context_pages.detail_page(entries, 21)
    facts = reference.inspection(card)
    assert facts["next_first"] == 43 and facts["details"][-1] == "Chapter 41"
    assert len(facts["details"]) == 20 and "private" not in str(facts)


def test_attachment_cursor_uses_original_characters(desk, provider):
    from tests.test_attachment_tools import attach, send

    text = "word   " * 1000 + "last"
    handle = attach(desk, "brief.txt", text.encode())
    queue, sent = provider
    queue.extend([response(call("studio_inspect_attachments", {"mode": "read"})), response(text="Continue?")])
    send(desk, [handle])
    first = observation(sent[-1])
    assert first["partial"] and 0 < first["next_offset"] < len(text)
    assert handle not in str(first)
    queue.extend([response(call("studio_inspect_attachments", {"mode": "read", "offset": first["next_offset"]})),
                  response(text="Read next.")])
    send(desk, [handle])
    assert observation(sent[-1])["next_offset"] == first["next_offset"] * 2


def test_page_and_observation_sizes_follow_the_model_context_window(monkeypatch):
    """No fixed page for every model: a share of the selected model's declared window, the old sizes when none."""
    from kakapo.studio.conversation import harness, memory

    monkeypatch.setattr(memory, "context_tokens", lambda: None)
    assert (context_pages.page_chars(), context_pages.record_chars(), harness.observation_chars()) == (
        context_pages.PAGE_CHARS, context_pages.RECORD_CHARS, harness.MAX_OBSERVATION_CHARS)
    monkeypatch.setattr(memory, "context_tokens", lambda: 4096)
    small = context_pages.page_chars()
    assert small < context_pages.PAGE_CHARS and context_pages.record_chars() == small // 6
    assert harness.observation_chars() == int(4096 * memory.CHARS_PER_TOKEN * harness.OBSERVATION_SHARE)
    monkeypatch.setattr(memory, "context_tokens", lambda: 262144)
    assert context_pages.page_chars() > context_pages.PAGE_CHARS and context_pages.record_chars() == context_pages.RECORD_CHARS
    rows = [dict(text="x" * 100)] * 400
    assert len(context_pages.page(rows)[0]) == 400  # a large window reads the whole set in one page
