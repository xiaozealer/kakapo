"""An assistant can repeat saved settings. A real change must survive all the editor checks."""
import pytest

from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


@pytest.mark.parametrize("language, message, words", [
    ("en", "Could you make this sentence shorter?", "Anyone home?"),
    ("zh", "这句帮我写得正式点。", "请问有人在吗？"),
    ("en", "Rewrite this sentence. Keep the existing voice.", "Is anyone left?"),
    ("zh", "这句写得更简洁，其他设置保持原样。", "有人吗？"),
])
def test_same_setting_never_authorizes_a_recast(desk, studio, model, language, message, words):
    moves, calls = model
    before = rows(studio)
    voice = before[1]["voice"]
    moves.append(plan(dict(op="edit_script", voice=voice, text=words)))
    offer = book(desk, studio, message, lang=language)
    assert rows(studio) == before
    assert offer.get("token") and len(calls) == 1, offer.get("detail")
    assert not any(voice + " →" in detail for detail in offer["details"])
    applied = act(desk, offer)
    after = rows(studio)
    assert after[1]["voice"] == voice and after[1]["text"] == words
    assert after[:1] + after[2:] == before[:1] + before[2:]
    act(desk, applied, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("collision", [True, False])
def test_repeated_voice_requires_unambiguous_full_label(desk, studio, model, collision):
    moves, calls = model
    before = rows(studio)
    if collision:
        studio.workflow.engine.bank["HOST"] = []
    moves.extend([plan(dict(op="edit_script", voice="host", text="Who's there?")),
                  plan(dict(op="edit_script", text="Who's there?"))])
    card = book(desk, studio, "Make this shorter.")
    assert card.get("token") and len(calls) == 1 + int(collision)
    result = act(desk, card)
    assert rows(studio)[1]["voice"] == before[1]["voice"]
    act(desk, result, undo=True)
    assert rows(studio) == before


def test_a_named_missing_voice_still_needs_a_decision(desk, studio, model):
    moves, calls = model
    before = rows(studio)
    moves.append(plan(dict(op="edit_script", voice="Reed", text="Say hello.")))
    card = book(desk, studio, "Have Reed say hello.")
    assert calls[-1][0]["rejected"] and not card.get("token") and rows(studio) == before


def test_names_that_differ_only_by_case_do_not_resolve_a_new_assignment(desk, studio, model):
    moves, calls = model
    studio.workflow.engine.bank["GUEST"] = []
    before = rows(studio)
    moves.append(plan(dict(op="edit_script", voice="Guest")))
    card = book(desk, studio, "Switch this to guest.")
    assert calls[-1][0]["rejected"] and not card.get("token") and rows(studio) == before


def test_only_a_repeated_value_is_a_no_op(desk, studio, model):
    moves, _ = model
    before = rows(studio)
    moves.append(plan(dict(op="edit_script", voice=before[1]["voice"])))
    reply = book(desk, studio, "Check this assignment.")
    assert "already" in reply["detail"] and not reply.get("token") and rows(studio) == before


@pytest.mark.parametrize("operation, patch", [
    ("pace", dict(direction="faster", percent=6)),
    ("set_performance", dict(speed=1.06)),
    ("voice_position", dict(pan=.2)),
    ("edit_script", dict(text="Something rustled.")),
])
def test_a_missing_inferred_speaker_returns_to_the_model_and_the_alternative_needs_approval(
        desk, studio, model, operation, patch):
    moves, calls = model
    before = rows(studio)
    # Pace takes a typed speaker list. The other tools take one speaker.
    key, wrap = ("speakers", lambda name: [name]) if operation == "pace" else ("speaker", lambda name: name)
    step = dict(op=operation, **{key: wrap("Host")}, **patch)
    moves.extend([plan(step), plan(dict(step, **{key: wrap("Nia")})), KEEP])
    card = book(desk, studio, "Adjust Nia here.", line=2)
    assert card.get("token") and rows(studio) == before, card
    assert "first proposal was blocked" in card["warning"]
    problem, = calls[1][0]["rejected"]
    assert problem["status"] == "refused" and problem["field"] == key and problem["code"] == "target"
    assert problem["calls"] == [step]
    result = act(desk, card)
    assert rows(studio)[:1] + rows(studio)[2:] == before[:1] + before[2:]
    act(desk, result, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("name, next_step, allowed", [
    ("Ruth", dict(speaker="Nia", speed=1.04), True),
    ("Host", dict(speaker="Nia", speed=1.06), True),
    ("Host", dict(speaker="Teo", speed=1.04), False),
    ("Host", dict(speaker="Bad guess", speed=1.04), False),
])
def test_an_alternative_target_is_checked_again_and_disclosed(desk, studio, model, name, next_step, allowed):
    before = rows(studio)
    moves, calls = model
    moves.extend([plan(dict(op="set_performance", speaker=name, speed=1.04)),
                  plan(dict(op="set_performance", **next_step))])
    card = book(desk, studio, "Speed up Ruth." if name == "Ruth" else "Speed up this line.", line=2)
    assert calls[1][0]["rejected"][0]["status"] == "refused"
    assert rows(studio) == before
    if allowed:
        assert "first proposal was blocked" in card["warning"] and "Nia" in str(card) and card.get("token")
    else:
        assert not card.get("token")
