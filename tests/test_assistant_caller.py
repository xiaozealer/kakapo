"""A request cannot declare how much Studio trusts its proposal."""
from types import SimpleNamespace

import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.planning import Caller, caller, can_draft
from tests.chapter_fixture import rows
from tests.test_action_registry import context as context
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import story
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def test_same_registered_tool_receives_host_origin_on_each_path(desk, model, context):
    seen = []

    @desk.service.actions.action("origin_probe", group="test", description="Check the saved selection.")
    def probe(chat, steps):
        seen.append((caller(chat), can_draft(chat)))
        return dict(action="checked", title="Checked", detail="OK")

    original = stamp(desk)
    step = dict(op="origin_probe")
    queue, calls = model
    queue.append(plan(step))
    ask(desk, "Please check the saved selection.")
    post(desk, "preview", context, steps=[step])
    post(desk, "preview", context, message="Check it", steps=[step])
    receipt = post(desk, "preview", context, message="Check it", steps=[step], external=True)
    assert len(seen) == 3
    post(desk, "pending/" + receipt["id"], context)
    # A description is shown with the proposal and never changes what the typed fields may do.
    assert seen == [(Caller.ASSISTANT, True), (Caller.FORM, True),
                    (Caller.FORM, True), (Caller.EXTERNAL, False)]
    assert len(calls) == 1 and stamp(desk) == original


@pytest.mark.parametrize("field", ["caller", "model_plan", "form"])
def test_caller_cannot_be_supplied_by_a_request_or_step(desk, context, field):
    step = dict(op="timeline_track", mute=True)
    post(desk, "preview", context, status=422, steps=[step], **{field: True})
    post(desk, "preview", context, status=422, steps=[dict(step, **{field: True})])
    assert not can_draft(SimpleNamespace(**{field: "assistant"}))
    assert caller(SimpleNamespace()) is Caller.RULES


@pytest.mark.parametrize("message", ["Make room for my guest under the melody.", "让嘉宾的声音在伴奏上更突出些。"])
def test_a_proposed_name_from_context_is_disclosed_before_approval(desk, model, message):
    desk.p.track("t2").name = "Prélude"
    desk.p.track("t2").gain_db = -5
    desk.store.save(desk.p)
    original = stamp(desk)
    step = dict(op="timeline_track", track="Prélude", gain_change_db=-3)
    # Studio no longer checks the words against the fields for any caller; the card names the target.
    queue, _ = model
    queue.extend([plan(step), KEEP])
    card = ask(desk, message)
    assert card["detail"] == "Prélude" and "-5 dB → -8 dB" in str(card["details"])
    assert "Outside the selected" in str(card["details"]) and original == stamp(desk)
    receipt = act(desk, card)
    saved = desk.store.load(desk.p.id)
    assert saved.track("t2").gain_db == -8 and saved.track("t1") == desk.p.track("t1")
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


@pytest.mark.parametrize("block", ["locked_clip", "locked_track", "ambiguous", "none"])
def test_contextual_batch_checks_every_target_before_offering_one_approval(desk, model, block):
    queue, _ = model
    desk.p.track("t2").name = "Glass"
    desk.p.track("t3").name = "Field"
    if block == "locked_track":
        desk.p.track("t3").extra[LOCKED] = True
    if block == "locked_clip":
        desk.p.clip("c3").extra[LOCKED] = True
    if block == "ambiguous":
        desk.p.track("t1").name = "ＦＩＥＬＤ"
    desk.store.save(desk.p)
    original = stamp(desk)
    queue.extend([plan(dict(op="timeline_track", track="Glass", mute=True),
                       dict(op="timeline_track", track="Field", mute=True)), KEEP])
    card = ask(desk, "Silence both beds.", clip=None)
    assert stamp(desk) == original
    if block != "none":
        assert not card.get("token")
        return
    assert all(label in str(card["details"]) for label in ("Glass", "Field"))
    receipt = act(desk, card)
    assert [track.mute for track in desk.store.load(desk.p.id).tracks] == [False, True, True]
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


def test_contextual_delete_names_the_clips_and_undo_restores_the_audio(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="delete_track", track="Room tone")), KEEP])
    before = stamp(desk)
    path = desk.store.recording_path(desk.p.clip("c3").take)
    audio = path.read_bytes()
    card = ask(desk, "Get rid of that bed of air.", clip=None)
    assert card["detail"] == "Room tone" and "Remove clips" in str(card["details"])
    assert stamp(desk) == before
    receipt = act(desk, card)
    assert "c3" not in desk.store.load(desk.p.id).clips
    act(desk, receipt, undo=True)
    assert stamp(desk) == before and path.read_bytes() == audio


@pytest.mark.parametrize("message", ["Give her lines more drive.", "让她的台词再利落一些。"])
def test_context_can_supply_a_cast_member_without_expanding_to_other_voices(desk, studio, model, message):
    queue, _ = model
    before = rows(studio)
    step = dict(op="pace", speakers=["Nia"], direction="faster", percent=8)
    queue.append(plan(step))
    card = book(desk, studio, message, line=None)
    assert card.get("token") and len(card["audio"]) == 2 and "Nia" in str(card["details"]), card.get("detail")
    assert rows(studio) == before
    receipt = act(desk, card)
    assert [n for n, (a, b) in enumerate(zip(before, rows(studio), strict=True), 1) if a != b] == [2]
    act(desk, receipt, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("scope", [
    dict(speakers=["Missing"]), dict(speakers=["Nia"], exclude_speakers=["Nia"]), dict(exclude_speakers=["Missing"]),
])
def test_cast_members_must_exist_and_respect_exclusions(desk, studio, model, scope):
    queue, _ = model
    before = rows(studio)
    queue.extend([plan(dict(op="pace", direction="faster", percent=8, **scope)), KEEP])
    card = book(desk, studio, "Bring her lines to life.", line=None)
    assert not card.get("token") and rows(studio) == before


@pytest.mark.parametrize("message", ["Let the delivery breathe.", "现在读得太快，想听慢一点的版本。"])
def test_complete_pace_resolves_one_cast_voice_and_auditions_every_line(desk, studio, model, message):
    story(studio, ["Narrow lanes wound uphill.", "It smelled of cinnamon.", "The shutters opened."])
    before = rows(studio)
    queue, _ = model
    queue.append(plan(dict(op="pace", direction="slower", percent=7)))
    card = book(desk, studio, message, line=None)
    assert card.get("token") and [i["line"] for i in card["auditions"]["items"]] == [1, 2, 3], card.get("detail")
    assert rows(studio) == before
    receipt = act(desk, card)
    assert all(line["res"]["edit"]["ops"][0]["factor"] == pytest.approx(.93) for line in rows(studio))
    act(desk, receipt, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("replacement,label", [({"track": "Room tone"}, "Room tone"), ({}, "Interview")])
def test_redirected_preview_discloses_the_new_target_even_if_implicit(desk, model, replacement, label):
    queue, _ = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_track", track="Unmatched", solo=True)),
                  plan(dict(op="timeline_track", solo=True, **replacement)), KEEP])
    card = ask(desk, "Isolate the bed.", clip="c1")
    assert card.get("token") and card["detail"] == label
    assert card["warning"] == "The first proposal was blocked. Check the scope and changes in this alternative."
    assert "Unmatched" not in str(card)
    assert stamp(desk) == before


@pytest.mark.parametrize("original,retry,label", [({"track": "Room tone"}, {}, "Interview"),
                                                  ({}, {"track": "Theme"}, "Theme")])
def test_a_no_change_refusal_lets_the_model_offer_a_disclosed_target(desk, model, original, retry, label):
    queue, calls = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_track", solo=False, **original)),
                  plan(dict(op="timeline_track", solo=True, **retry)), KEEP])
    card = ask(desk, "Isolate the bed.")
    refusal, = calls[1][0]["rejected"]
    assert refusal["code"] == "no_change" and refusal["calls"] == [dict(op="timeline_track", solo=False, **original)]
    # Switching between an explicit and an implicit target is a new proposal: shown, then approved.
    assert card.get("token") and card["detail"] == label and card["warning"]
    assert stamp(desk) == before
