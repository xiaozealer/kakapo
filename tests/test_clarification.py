"""A clarification can only fill a field in the user's bound request."""

import pytest

from tests.chapter_fixture import rows
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book

REQUEST = "Make the narrator 15% faster throughout this chapter, but leave character dialogue alone."
ASK = dict(kind="clarify", text="Narration or dialogue? Change all chapters by 20% and include Teo.")


def pace(direction="faster", percent=15, **scope):
    """The model's typed pace call, after it has read the request and any answer."""
    return plan(dict(op="pace", direction=direction, percent=percent, **scope))


@pytest.mark.parametrize("message,answer,step,targets,factor", [
    (REQUEST, "Narration only.", pace(speakers=["narrator"]), [(1, 1), (1, 3)], 1.15),
    ("全书旁白语速加快百分之十五，角色对白保持不变。", "只改旁白。", pace(whole_book=True, speakers=["narrator"]),
     [(1, 1), (1, 3), (2, 1), (2, 3)], 1.15),
    ("Speed up this chapter by 8%", "Just Nia.", pace(percent=8, speakers=["Nia"]), [(1, 2)], 1.08),
    ("Slow down dialogue in chapter 2 by 9%", "Teo", pace("slower", 9, chapter=2, speakers=["Teo"]), [(2, 4)], .91),
    ("Make the narration in this chapter slower.", "12%", pace("slower", 12, speakers=["narrator"]), [(1, 1), (1, 3)], .88),
    (REQUEST, "Make Nia 5% slower in chapter 2.", pace("slower", 5, chapter=2, speakers=["Nia"]), [(2, 2)], .95),
])
def test_after_an_answer_the_model_fills_the_typed_scope_and_amount(studio, desk, model, message, answer, step, targets, factor):
    queue, log = model
    queue.extend([ASK, step])
    original = [rows(studio, n) for n in (1, 2)]
    first = book(desk, studio, message, line=None)
    assert first["action"] == "clarify" and not {"token", "state", "open_request"} & first.keys()
    draft = book(desk, studio, answer, previous=first, line=None)
    assert draft["action"] == "book-pace" and draft.get("token"), draft
    assert log[-1][0]["user"] == answer and "open_request" not in log[-1][0]
    assert [rows(studio, n) for n in (1, 2)] == original
    if len(targets) > 1:
        assert [(i["chapter"], i["line"]) for i in draft["auditions"]["items"]] == targets
    receipt = act(desk, draft)
    for n in (1, 2):
        for i, line in enumerate(rows(studio, n), 1):
            if (n, i) in targets:
                assert line["res"]["edit"]["ops"][0]["factor"] == factor
            else:
                assert line == original[n-1][i-1]
    act(desk, receipt, undo=True)
    assert [rows(studio, n) for n in (1, 2)] == original


@pytest.mark.parametrize("step", [
    plan("pace"), pace(direction=None), pace(percent=None), pace(speakers=["Emily"]), pace(chapter=7),
    pace(whole_book=True, chapter=2), pace(first_line=2, last_line=1),
])
def test_an_answer_never_turns_missing_or_unbindable_fields_into_an_edit(studio, desk, model, step):
    queue, _ = model
    queue.extend([ASK, step, step, step])
    first = book(desk, studio, REQUEST, line=None)
    response = book(desk, studio, "Narration only.", previous=first, line=None)
    assert "token" not in response, response
    assert not any(line["res"].get("edit") for n in (1, 2) for line in rows(studio, n))


@pytest.mark.parametrize("scope,changed", [(dict(), 1), (dict(enhance="book"), 2)])
def test_clarification_is_bound_to_the_saved_selection(studio, desk, model, scope, changed):
    queue, _ = model
    queue.extend([ASK, pace(speakers=["narrator"], **dict(whole_book=True) if changed == 2 else {})])
    first = book(desk, studio, REQUEST, line=None, **scope)
    saved = rows(studio, changed)
    saved[0]["label"] = "Someone else"
    studio.workflow.shelf.save_lines(studio.context["book"], changed, saved)
    reply = book(desk, studio, "Narration only.", previous=first, line=None, **scope)
    assert "token" not in reply and "changed" in reply["detail"], reply


def test_clarification_expires_on_an_intervening_reply_and_cannot_be_replayed(studio, desk, model):
    queue, _ = model
    queue.extend([ASK, dict(kind="reply", text="Only narration."), plan("pace")])
    first = book(desk, studio, REQUEST, line=None)
    different = book(desk, studio, "Explain the process.", previous=first, line=None)
    book(desk, studio, "Narration only.", previous=first, line=None, status=409)
    assert "token" not in book(desk, studio, "Narration only.", previous=different, line=None)


def test_background_transcription_can_finish_between_turns_without_weakening_approval(studio, desk, model):
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    queue, _ = model
    queue.extend([ASK, pace(speakers=["narrator"])])
    first = book(desk, studio, REQUEST, line=None)
    context = dict(studio.context, line=None, enhance="auto", playheadLine=1)
    version = post(desk, "list", context)["revision"]
    saved = shelf.state(bid, 1)
    line = saved["lines"][1]
    saved["checks"][line["key"]] = dict(cer=0., heard=line["text"], flag=False)
    shelf.put_state(bid, 1, saved)
    assert post(desk, "list", context)["revision"] != version
    before = rows(studio)
    draft = book(desk, studio, "Narration only.", previous=first, line=None)
    assert draft["action"] == "book-pace" and draft.get("token"), draft
    assert [item["line"] for item in draft["auditions"]["items"]] == [1, 3]
    receipt = act(desk, draft)
    assert rows(studio)[1] == before[1] and rows(studio)[1]["check"]["heard"] == line["text"]
    act(desk, receipt, undo=True)
    assert rows(studio) == before


def test_approval_on_a_different_line_still_expires_a_question(studio, desk, model):
    queue, _ = model
    queue.extend([ASK, pace(speakers=["narrator"])])
    first = book(desk, studio, REQUEST, line=None)
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    saved = shelf.state(bid, 1)
    saved["lines"][2]["approved"] = True
    shelf.put_state(bid, 1, saved)
    reply = book(desk, studio, "Narration only.", previous=first, line=None)
    assert not reply.get("token") and "changed" in reply["detail"], reply


def test_a_refused_call_returns_to_the_model_which_can_ask_and_then_complete_it(studio, desk, model):
    queue, calls = model
    queue.extend([plan("pace"), ASK, pace(percent=9, speakers=["narrator"])])
    first = book(desk, studio, "Make the narration in this chapter faster", line=None)
    refusal, = calls[1][0]["rejected"]
    assert refusal["status"] == "refused" and refusal["reason"], refusal
    assert first["action"] == "clarify" and not {"token", "open_request", "needs_answer"} & first.keys()
    draft = book(desk, studio, "9%", previous=first, line=None)
    assert draft.get("token") and "1.09×" in draft["detail"], draft
    assert [item["line"] for item in draft["auditions"]["items"]] == [1, 3]


@pytest.mark.parametrize("text,speaker,delta,lines", [
    ("Speed up the narration in this chapter.", "Narrator", 7.5, [1, 3]),
    ("Slow down Nia in chapter 1.", "Nia", -6, [2]),
    ("请把这章的角色对白放慢。", "dialogue", -8, [2, 4]),
    (REQUEST, "narrator", 15, [1, 3]),
])
def test_registered_pace_fields_offer_a_validated_preview(studio, desk, model, text, speaker, delta, lines):
    queue, calls = model
    queue.append(pace("faster" if delta > 0 else "slower", abs(delta), speakers=[speaker]))
    before = rows(studio)
    draft = book(desk, studio, text, line=None)
    offered = calls[0][0]["tools"]["plan"]["operations"]["pace"]["arguments"]
    assert {"direction", "percent", "speakers", "exclude_speakers", "chapter", "whole_book", "first_line",
            "last_line", "line_ids"} == set(offered) and offered["percent"]["minimum"] == 1
    assert offered["direction"]["enum"] == ["faster", "slower"]
    assert draft.get("token") and f"{1+delta/100:g}×" in draft["detail"], draft
    assert rows(studio) == before
    receipt = act(desk, draft)
    for i, row in enumerate(rows(studio), 1):
        if i in lines:
            assert row["res"]["edit"]["ops"][0]["factor"] == pytest.approx(1+delta/100)
        else:
            assert row == before[i-1]
    act(desk, receipt, undo=True)
    assert rows(studio) == before


def test_an_unknown_speaker_is_refused_on_its_field_and_the_model_can_correct_it(studio, desk, model):
    queue, calls = model
    queue.extend([pace(speakers=["Unknown"]), pace(speakers=["narrator"])])
    draft = book(desk, studio, REQUEST, line=None)
    refusal, = calls[1][0]["rejected"]
    assert refusal["status"] == "refused" and refusal["field"] == "speakers", refusal
    assert draft.get("token") and [item["line"] for item in draft["auditions"]["items"]] == [1, 3], draft
    assert not any(line["res"].get("edit") for line in rows(studio))


def test_pace_form_uses_the_same_typed_fields_without_a_message_or_model(studio, desk):
    context = dict(studio.context, line=None, enhance="auto")
    draft = post(desk, "preview", context, steps=[dict(op="pace", direction="slower", percent=12, speakers=["NARRATOR"])])
    assert draft.get("token") and "0.88×" in draft["detail"], draft
    assert [item["line"] for item in draft["auditions"]["items"]] == [1, 3]
    assert not any(line["res"].get("edit") for line in rows(studio))


@pytest.mark.parametrize("amount", [-9, 0, .3, 100])
def test_invalid_magnitude_goes_through_the_shared_argument_correction(studio, desk, model, amount):
    queue, calls = model
    step = dict(op="pace", direction="slower", percent=amount, speakers=["Nia"])
    queue.extend([plan(step), plan(dict(step, percent=9))])
    draft = book(desk, studio, "Slow Nia down by 9% in this chapter", line=None)
    refusal, = calls[1][0]["rejected"]
    assert len(calls) == 2 and refusal["status"] == "invalid" and refusal["issues"][0]["field"] == "percent"
    assert refusal["calls"] == [step]
    assert draft.get("token") and "0.91×" in draft["detail"], draft
    assert "first proposal was blocked" in draft["warning"]
    assert not any(line["res"].get("edit") for line in rows(studio))
