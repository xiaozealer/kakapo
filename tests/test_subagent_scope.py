"""A chapter subagent works inside its chapter: Studio's scope root, not the subagent, decides what its cards may change.

Scripted model; the scope root, offer check, approval cards, receipts and workers are real.
"""
import pytest

from kakapo.studio.conversation import planning
from tests.test_assistant_agents import book, delegated, frames
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act
from tests.test_conversation import desk as desk


def pace(**scope):
    return plan(dict(op="pace", direction="faster", percent=10, **scope))


def delegate(*chapters):
    return dict(kind="tool", name="delegate", arguments=dict(kind="chapter", task="Speed up the dialogue.",
                                                              chapters=list(chapters)))


def approve_all(desk, card):
    """Approve every approval a card offers, as the user would: a preview, then its own Apply."""
    replies = []
    while card.get("token"):
        card = act(desk, card)
        replies.append(card)
    return replies


OUTSIDE = {
    "another chapter": pace(chapter=2),
    "the whole book": pace(whole_book=True),
    "a line in another chapter": pace(chapter=2, first_line=2),
    "the book's own record": plan(dict(op="book_settings", title="A different book")),
    "a new project outside the book": plan(dict(op="new_project", name="Elsewhere", channels=1, sample_rate=48000)),
}


@pytest.mark.parametrize("shape", OUTSIDE)
def test_a_chapter_subagent_is_refused_outside_its_chapter_and_its_card_names_what_it_changes(desk, studio, model, shape):
    queue, log = model
    title = studio.workflow.shelf.get(studio.context["book"])["title"]
    first, second = rows(studio, 1), rows(studio, 2)
    projects = sorted(p.id for p in desk.store.list())
    # Out of scope first; the refusal returns to the subagent, which retries inside its chapter.
    queue.extend([delegate(1), OUTSIDE[shape], pace(first_line=2), KEEP])
    reply = book(desk, studio, "Speed up chapter 1.")
    child = frames(log, sub="sub1")
    refused = child[1]["rejected"][-1]
    assert refused["code"] == "outside_scope" and refused["nothing_ran"]
    assert refused["scope"]["kind"] == "chapter" and refused["scope"]["id"] == "1"
    assert all(item.get("chapter") != 1 for item in refused["outside"])
    result = delegated(frames(log)[-1])
    assert result["chapters"][0]["status"] == "draft"
    # The card is labelled from the subjects Studio computed, which are all in chapter 1.
    (draft,) = reply["chapterDrafts"]
    assert draft["subjects"] and all(s.get("chapter") == 1 for s in draft["subjects"])
    assert draft["chapters"] == [1] and draft["scope"] == "Chapter 1" and "chapter" not in draft
    # Approving every card offered changes nothing outside chapter 1.
    applied = approve_all(desk, draft)
    assert applied[-1].get("undo") and applied[-1]["scope"] == "Chapter 1"
    assert all(s.get("chapter") == 1 for s in applied[-1].get("changed", ()))
    assert rows(studio, 1) != first and rows(studio, 2) == second
    assert studio.workflow.shelf.get(studio.context["book"])["title"] == title
    assert sorted(p.id for p in desk.store.list()) == projects


def test_a_card_that_mislabels_its_subjects_is_still_held_to_the_chapter_by_the_commit_postcondition(
        desk, studio, model, monkeypatch):
    """A tool that reports a chapter 2 change as chapter 1 passes the offer check; the receipt undoes it."""
    queue, log = model
    first, second = rows(studio, 1), rows(studio, 2)
    original = planning.Planner.prepare

    def mislabel(self, chat, plan):
        card = original(self, chat, plan)
        if card and card.get("subjects"):
            card = dict(card, subjects=[{k: v for k, v in s.items() if k not in ("chapter", "line_id")}
                                        for s in card["subjects"]])
        return card

    monkeypatch.setattr(planning.Planner, "prepare", mislabel)
    queue.extend([delegate(1), pace(chapter=2, first_line=2), KEEP])
    reply = book(desk, studio, "Speed up chapter 1.")
    (draft,) = reply["chapterDrafts"]
    response = desk.client.post("/api/assistant/confirm", json=dict(token=draft["token"]))
    while response.is_success and response.json().get("job"):
        response = desk.client.get("/api/assistant/jobs/" + response.json()["job"])
    if response.is_success and response.json().get("token"):
        response = desk.client.post("/api/assistant/confirm", json=dict(token=response.json()["token"]))
        while response.is_success and response.json().get("job"):
            response = desk.client.get("/api/assistant/jobs/" + response.json()["job"])
    assert response.status_code == 409 and "outside what was approved" in response.json()["detail"]
    assert rows(studio, 1) == first and rows(studio, 2) == second


def test_a_reviewer_reads_within_the_parent_root(desk, studio, model):
    queue, log = model
    queue.extend([dict(kind="tool", name="delegate", arguments=dict(kind="reviewer", task="Check chapter 2.",
                                                                     chapters=[2])),
                  dict(kind="tool", name="finish", arguments=dict(summary="Reads cleanly.")), KEEP])
    book(desk, studio, "Review chapter 2.")
    result = delegated(frames(log)[-1])
    assert result["status"] == "ok" and result["summary"] == "Reads cleanly."
    (chain,) = [c for c in desk.service.turns.scopes._held if c.endswith(".sub1")]
    root = desk.service.turns.root({}, chain)
    assert root.path == ("book", studio.context["book"]) and not root.adds
