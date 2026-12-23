"""Advice and checks should correspond to the material a person can actually edit.

A suggestion chip is a message to the assistant. It is offered only when a tool bound for the selection can do it:
availability comes from the tool registry (Conversation.tools_for), never from a list of chips.
"""
import pytest

from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_conversation import desk as desk  # noqa: F401


def chips(desk, **selection):
    response = desk.client.get("/api/assistant/suggestions", params=selection)
    assert response.status_code == 200, response.text
    return response.json()["suggestions"]


def labels(desk, clip, **extra):
    return {item["label"] for item in chips(desk, project=desk.p.id, clip=clip, **extra)}


def selections(desk, studio):
    book = studio.context
    return [dict(project=desk.p.id, clip="c1"), dict(project=desk.p.id, clip="c2"), dict(project=desk.p.id, clip="c3"),
            dict(project=desk.p.id, clip="c1", rangeStart=.5, rangeEnd=1.5),
            dict(book=book["book"], chapter=book["chapter"], line=book["line"])]


def context_of(selection):
    ctx = dict(selection, lang="en", workspace="timeline" if selection.get("project") else "script")
    return ctx


def test_every_chip_names_a_tool_bound_for_its_selection(desk, studio):
    seen = set()
    for selection in selections(desk, studio):
        offered = desk.service.tools_for(context_of(selection))
        for item in chips(desk, **selection):
            assert item["tool"] in offered, (selection, item)
            seen.add(item["label"])
    # A chip with no tool behind it (there is no ducking tool) is never offered.
    assert "Under dialogue" not in seen
    assert {"Loop to end", "Lower 3 dB", "Pace", "Repair"} <= seen


@pytest.mark.parametrize("tool, label, clip", [("loop_layer", "Loop to end", "c2"), ("timeline_clip", "Pan left", "c2"),
                                               ("review", "Review music", "c2"), ("task:transcribe", "Transcribe", "c1")])
def test_a_chip_disappears_with_its_tool(desk, monkeypatch, tool, label, clip):
    assert label in labels(desk, clip)
    bound = desk.service.tools_for
    monkeypatch.setattr(desk.service, "tools_for", lambda ctx: bound(ctx) - {tool})
    assert label not in labels(desk, clip)


def test_suggestions_use_real_timing_and_transcript_eligibility(desk):
    assert "Find fillers" not in labels(desk, "c1")
    assert {"Loop to end", "Review music"} <= labels(desk, "c2")
    p = desk.store.load(desk.p.id)
    p.clip("c1").placement["start_s"] = 0
    desk.store.save(p)
    # The theme already reaches the end of the scene: nothing to loop it to.
    assert "Loop to end" not in labels(desk, "c2")


def test_anchored_effects_keep_manual_sync(desk):
    p = desk.store.load(desk.p.id)
    c = p.clip("c3")
    p.track(c.track).extra["layer"] = "effects"
    desk.store.save(p)
    assert "Move later" in labels(desk, c.id)
    c.placement["anchor"] = "c1"
    desk.store.save(p)
    assert "Move later" not in labels(desk, c.id)
