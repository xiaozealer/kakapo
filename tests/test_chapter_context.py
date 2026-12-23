"""The same editor actions work with context in place of repeated names."""
import numpy as np
import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import project
from tests.test_chapter_track_batch import amplitudes
from tests.test_chapter_track_batch import backing as backing
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


@pytest.mark.parametrize("message", ["Pull the later arrangement back slightly.", "后面那版配乐再轻一点。"])
def test_named_chapter_layer_from_inspection_can_be_auditioned_in_isolation(desk, studio, backing, model, message):
    step = dict(op="backing_track", layer="music", name="Suite reprise", gain_change_db=-5)
    queue, log = model
    queue.extend([plan("chapter_tracks"), plan(step), KEEP])
    original = fingerprint(project(studio))
    card = book(desk, studio, message, line=None)
    assert len(log) >= 2 and "Suite reprise" in str(log[1][0]["observations"])
    assert card.get("token") and "Suite reprise" in str(card["details"]), card
    assert [(s["kind"], s["id"], s["chapter"]) for s in card["subjects"]] == [("track", backing[2], 1)]
    assert original == fingerprint(project(studio))
    before, after = [amplitudes(desk, item) for item in card["audio"][:2]]
    np.testing.assert_allclose(20 * np.log10(after / before), [0, 0, -5], atol=.05)
    receipt = act(desk, card)
    assert [project(studio).track(tid).gain_db for tid in backing] == [0, 0, -5]
    act(desk, receipt, undo=True)
    assert original == fingerprint(project(studio))


def test_contextual_batch_keeps_an_unrequested_backing_track(desk, studio, backing, model):
    queue, _ = model
    queue.extend([plan(dict(op="backing_track", name="Arcade", layer="ambience", gain_change_db=-2),
                       dict(op="backing_track", name="Suite reprise", layer="music", gain_change_db=-3)), KEEP])
    before = fingerprint(project(studio))
    card = book(desk, studio, "Bring both of those down a little, leave Suite alone.", line=None)
    assert card.get("token") and fingerprint(project(studio)) == before, card
    saved = act(desk, card)
    assert [project(studio).track(tid).gain_db for tid in backing] == [0, -2, -3]
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("issue", ["lock", "ambiguous"])
def test_context_does_not_authorize_locked_or_ambiguous_choices(desk, studio, backing, model, issue):
    p = project(studio)
    if issue == "lock":
        p.track(backing[2]).extra[LOCKED] = True
    if issue == "ambiguous":
        p.track(backing[0]).name = "ＳＵＩＴＥ reprise"
    desk.store.save(p)
    before = fingerprint(project(studio))
    step = dict(op="backing_track", name="Suite reprise", layer="music", gain_change_db=-5)
    queue, _ = model
    queue.extend([plan(step), KEEP])
    card = book(desk, studio, "Lower it.", line=None)
    assert "token" not in card
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("message", ["Give her a slightly brisker delivery.", "她的语气再利落一点。"])
def test_inspection_and_typed_edit_share_the_same_cast_binding(desk, studio, model, message):
    queue, calls = model
    queue.extend([plan(dict(op="inspect_performance", speaker="Nia")),
                  plan(dict(op="set_performance", speaker="Nia", speed=1.07)), KEEP])
    before = rows(studio)
    card = book(desk, studio, message, line=None)
    assert len(calls) >= 2 and "Host" in str(calls[1][0]["observations"]), card
    assert card.get("token") and rows(studio) == before, card
    assert [(s["kind"], s["id"], s["chapter"]) for s in card["subjects"]] == [("line", "2", 1)]
    saved = act(desk, card)
    after = rows(studio)
    assert [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b] == [1]
    assert after[1]["speed"] == 1.07
    act(desk, saved, undo=True)
    assert rows(studio) == before


def test_failed_inspection_returns_to_the_model_in_the_same_turn(desk, studio, model):
    queue, calls = model
    queue.extend([plan(dict(op="inspect_performance", speaker="unlisted_guess")),
                  plan(dict(op="inspect_performance", speaker="Teo")), KEEP])
    original = rows(studio)
    result = book(desk, studio, "Check his delivery settings.", line=None)
    assert not result.get("token") and rows(studio) == original
    first, = calls[1][0]["observations"]
    assert first["status"] == "refused" and first["code"] == "target" and first["nothing_ran"]
    assert first["query"] == {"step": {"op": "inspect_performance"}} and "unlisted_guess" not in str(first)
    assert "Guest" in str(calls[-1][0]["observations"][-1])
