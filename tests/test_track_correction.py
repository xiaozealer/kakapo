"""A refused target returns its public facts to the model. Any alternative is checked again and needs approval."""
import json

import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.preview import fingerprint
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import story
from tests.test_chapter_ops import add_music, project
from tests.test_chapter_track_batch import backing as backing
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def level(**kw):
    return dict(dict(layer="music", name="not-in-the-book", gain_change_db=-3), **kw)


WARNING = "The first proposal was blocked. Check the scope and changes in this alternative."


@pytest.mark.parametrize("length", [4, 23])
def test_backing_name_refusal_returns_facts_and_the_alternative_needs_approval(desk, studio, provider, length):
    if length > 4:
        story(studio, [f"Near the harbour {i}." for i in range(length)])
    tid = add_music(studio)
    queue, sent = provider
    before = fingerprint(project(studio))
    name = "studio_backing_track"
    queue.extend([response(call(name, level())), response(call(name, level(name="ＳＵＩＴＥ")))])
    result = book(desk, studio, "把本章配乐调低3分贝。", line=None, lang="zh")
    assert result.get("token") and result.get("audio") and result.get("warning")
    assert len(sent) == 2 and not queue and fingerprint(project(studio)) == before
    retry = sent[1]
    # The whole menu stays available. The model sees its own call and the host's facts.
    assert name in [f["function"]["name"] for f in retry["tools"]] and len(retry["tools"]) > 1
    call_before, feedback = retry["messages"][-2:]
    assert call_before["tool_calls"][0]["id"] == feedback["tool_call_id"]
    assert json.loads(call_before["tool_calls"][0]["function"]["arguments"]) == level()
    facts = json.loads(feedback["content"])
    assert facts["status"] == "refused" and facts["nothing_ran"]
    assert facts["code"] == "target" and facts["field"] == "name" and facts["choices"] == ["Suite"]
    assert [(s["kind"], s["id"]) for s in result["subjects"]] == [("track", tid)]
    saved = act(desk, result)
    assert project(studio).track(tid).gain_db == -3
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


def test_alternative_is_checked_again_for_locks(desk, studio, model, backing):
    p = project(studio)
    p.clip(p.track(backing[0]).clips[0]).extra[LOCKED] = True
    desk.store.save(p)
    before = fingerprint(project(studio))
    queue, log = model
    queue.extend(plan(dict(op="backing_track", **level(name=name))) for name in ("Typo", "Suite", "Suite reprise"))
    queue.append(KEEP)
    result = book(desk, studio, "Lower the music.", line=None)
    # Each refusal reaches the model with the call it made. Suite is never offered.
    assert [r["calls"][0]["name"] for r in log[2][0]["rejected"]] == ["Typo", "Suite"]
    assert result.get("token") and result["warning"] == WARNING
    assert [s["label"] for s in result["subjects"]] == ["Suite reprise"]
    assert fingerprint(project(studio)) == before
    saved = act(desk, result)
    tracks = {t.name: t for t in project(studio).tracks}
    assert tracks["Suite"].gain_db == 0 and tracks["Suite reprise"].gain_db == -3
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


def test_missing_layer_and_manual_form_cannot_start_a_model_correction(desk, studio, model):
    queue, log = model
    step = dict(op="backing_track", **level())
    queue.append(plan(step))
    result = book(desk, studio, "Lower the music.", line=None)
    assert "token" not in result and log[1][0]["rejected"]
    add_music(studio)
    # A manual form without a track name is refused at binding, and never calls the model.
    post(desk, "preview", dict(studio.context, enhance="chapter", line=None), 409, steps=[step])
    assert len(log) == 2


@pytest.mark.parametrize("bad,changed,code", [
    (dict(track="Typo", mute=True), dict(track="Theme", solo=True), "target"),
    (dict(track="Theme", position=9), dict(track="Interview", position=2), "position"),
    (dict(track="Theme", gain_change_db=5), dict(track="Interview", gain_change_db=1), "level"),
])
def test_a_different_target_or_control_is_disclosed_and_needs_approval(desk, model, bad, changed, code):
    if "gain_change_db" in bad:
        desk.store.change_track(desk.p.id, "t2", gain_db=22)
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(dict(op="timeline_track", **step)) for step in (bad, changed)] + [KEEP])
    card = ask(desk, "Adjust this mix.", clip=None)
    refusal, = log[1][0]["rejected"]
    assert refusal["code"] == code and refusal["nothing_ran"] and refusal["calls"] == [dict(op="timeline_track", **bad)]
    # Nothing applies until the user approves the disclosed alternative.
    assert card.get("token") and card["warning"] == WARNING and stamp(desk) == before
    assert changed["track"] in [s["label"] for s in card["subjects"]]


def test_name_feedback_uses_the_actual_clip_destination_field(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", destination=where, gain_db=-2)) for where in ("Bad", "Theme")] + [KEEP])
    result = ask(desk, "Move the selection onto Theme and set it to -2 dB.")
    assert log[1][0]["rejected"][-1]["field"] == "destination"
    assert result.get("token") and stamp(desk) == before
    saved = act(desk, result)
    clip = desk.store.load(desk.p.id).clip("c1")
    assert (clip.track, clip.gain_db) == ("t2", -2)
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("where", [None, "Room tone", "Theme"])
def test_duration_refusal_returns_facts_and_any_replacement_needs_approval(desk, model, where):
    queue, log = model
    before = stamp(desk)
    original = dict(op="timeline_clip", destination="Theme", trim_end_s=6)
    replacement = dict(op="timeline_clip", trim_end_s=4)
    if where:
        replacement["destination"] = where
    queue.extend([plan(original), plan(replacement), KEEP])
    result = ask(desk, "Move the clip and shorten the ending.")
    refusal, = log[1][0]["rejected"]
    assert refusal["code"] == "duration" and refusal["calls"] == [original]
    assert result.get("token") and result["warning"] == WARNING
    moved = {s["label"] for s in result["subjects"] if s["kind"] == "track"}
    assert moved == (set() if where is None else {"Interview", where})
    assert stamp(desk) == before


def test_a_unique_layer_without_its_invented_label_is_offered_as_an_alternative(desk, studio, model):
    tid = add_music(studio)
    before = fingerprint(project(studio))
    queue, log = model
    step = dict(op="backing_track", layer="music", gain_change_db=-3)
    queue.extend([plan(dict(step, name="Mirage")), plan(step), KEEP])
    result = book(desk, studio, "Lower the music by 3 dB.", line=None)
    refusal, = log[1][0]["rejected"]
    # The saved state, not the wording, decides that the layer alone identifies the track.
    assert refusal["code"] == "target" and refusal.get("may_omit") == "name"
    assert fingerprint(project(studio)) == before
    # Even where the user named a missing track, the replacement target is disclosed before approval.
    assert result.get("token") and result["warning"] == WARNING
    assert result["subjects"][0]["id"] == tid and "Suite" in str(result["subjects"])
    saved = act(desk, result)
    assert project(studio).track(tid).gain_db == -3
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


def test_a_layer_with_multiple_matches_still_requires_a_name(desk, studio, model, backing):
    before = fingerprint(project(studio))
    queue, log = model
    step = dict(op="backing_track", layer="music", gain_change_db=-3)
    queue.extend([plan(dict(step, name="Mirage")), plan(step), KEEP])
    card = book(desk, studio, "Lower the music by 3 dB.", line=None)
    assert not card.get("token") and not card.get("audio")
    refusal, = log[1][0]["rejected"]
    assert refusal["code"] == "target" and "may_omit" not in refusal
    # The unnamed replacement is still ambiguous, so it is refused again and nothing is offered.
    assert len(log) == 3 and log[2][0]["rejected"][-1]["calls"] == [step]
    assert fingerprint(project(studio)) == before


def test_an_explicit_missing_track_falls_back_only_as_a_disclosed_alternative(desk, model):
    before = stamp(desk)
    queue, log = model
    step = dict(op="timeline_track", solo=True)
    queue.extend([plan(dict(step, track="Organ")), plan(step), KEEP])
    card = ask(desk, 'Isolate the "Organ" track.')
    refusal, = log[1][0]["rejected"]
    assert refusal["code"] == "target"
    assert card.get("token") and card["warning"] == WARNING and stamp(desk) == before
    assert [s["label"] for s in card["subjects"]] == ["Interview"]
