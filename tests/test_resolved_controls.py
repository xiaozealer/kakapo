"""A refused target returns to the model, which may choose a new target and a new value.

Studio no longer narrows that retry. The replacement is checked again from scratch,
needs its own approval and says that it replaces a blocked proposal.
"""
import json

import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import project
from tests.test_chapter_track_batch import backing as backing
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider
from tests.test_track_batch_correction import track

BLOCKED = "first proposal was blocked"


def quieter(label, **changes):
    return track(label, **dict({"gain_db": -6}, **changes))


@pytest.mark.parametrize("other", [[], [track("Room tone", mute=True)]])
def test_refused_target_returns_to_the_model_which_can_pick_a_new_level(desk, provider, other):
    desk.store.change_track(desk.p.id, "t2", gain_db=-12)
    desk.p = desk.store.load(desk.p.id)
    desk.p.track("t1").extra[LOCKED] = "reserved"
    desk.store.save(desk.p)
    before = stamp(desk)
    queue, requests = provider
    name = "studio_timeline_track"
    guess = [*other, quieter("Nonexistent")]
    queue.extend([response(*(call(name, {k: v for k, v in step.items() if k != "op"}) for step in guess)),
                  response(*(call(name, {k: v for k, v in step.items() if k != "op"})
                             for step in [*other, track("ＴＨＥＭＥ", gain_db=-15)])),
                  response(text="OK")])
    card = ask(desk, "Turn the music down a bit." + (" Also mute the ambience." if other else ""), clip=None)
    assert card.get("token") and BLOCKED in card["warning"] and stamp(desk) == before
    retry = requests[1]["messages"]
    # The model sees its own refused calls with their arguments, then the result.
    sent = [m for m in retry if m.get("tool_calls")][-1]["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in sent] == [
        {k: v for k, v in step.items() if k != "op"} for step in guess]
    result = json.loads(retry[-1]["content"])
    assert result["status"] == "refused" and result["code"] == "target" and result["nothing_ran"]
    assert result["field"] == "track" and "Theme" in result["choices"]
    if other:
        assert result["batch_index"] == 1 and result["batch_size"] == 2
    saved = act(desk, card)
    p = desk.store.load(desk.p.id)
    assert p.track("t2").gain_db == -15 and p.track("t3").mute is bool(other)
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_chapter_alternative_with_a_new_level_needs_its_own_approval(desk, studio, model, backing):
    p = project(studio)
    p.track(backing[0]).gain_db = -15
    desk.store.save(p)
    before = fingerprint(project(studio))
    queue, sent = model
    music = dict(op="backing_track", layer="music", name="guess", gain_db=-4)
    room = dict(op="backing_track", layer="ambience", name="Arcade", mute=True)
    queue.extend([plan(music, room), plan(dict(music, name="Suite", gain_db=-16), room), KEEP])
    card = book(desk, studio, "把 Suite 配乐调小一点，同时静音 Arcade 环境声。", line=None, lang="zh")
    assert card.get("token") and card.get("warning") and fingerprint(project(studio)) == before
    refused, = sent[1][0]["rejected"]
    assert refused["status"] == "refused" and refused["calls"] == [music, room]
    saved = act(desk, card)
    assert project(studio).track(backing[0]).gain_db == -16
    assert project(studio).track(backing[1]).mute
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("text", ["Set both backing tracks to −6 dB.", "把两条背景音轨都调成 -6 分贝。"])
def test_an_alternative_after_a_refusal_is_shown_with_its_own_values(desk, model, text):
    desk.store.change_track(desk.p.id, "t2", gain_db=-12)
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(quieter("Guess"), quieter("Room tone")), plan(quieter("Theme", gain_db=-14)), KEEP])
    card = ask(desk, text, clip=None)
    # The alternative is the model's reading; it needs approval and carries the warning.
    assert card.get("token") and "first proposal was blocked" in card["warning"] and stamp(desk) == before
    refused, = log[1][0]["rejected"]
    assert refused["status"] == "refused"


def test_an_alternative_on_a_locked_track_is_still_refused(desk, model):
    desk.p.track("t1").extra[LOCKED] = "reserved"
    desk.store.save(desk.p)
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(quieter("Absent")), plan(quieter("Interview"))])
    card = ask(desk, "Set the voice level to -6 dB.", clip=None)
    assert "token" not in card and stamp(desk) == before
    assert len(log) == 3 and [r["status"] for r in log[2][0]["rejected"]] == ["refused", "refused"]


def test_explicit_absolute_level_still_wins_over_saved_state(desk, model):
    desk.store.change_track(desk.p.id, "t2", gain_db=-12)
    queue, log = model
    queue.extend([plan(quieter("Absent")), plan(quieter("Theme")), KEEP])
    card = ask(desk, "Set the music level to -6 dB.", clip=None)
    assert log[1][0]["rejected"][0]["calls"] == [quieter("Absent")]
    assert card.get("token") and BLOCKED in card["warning"]
    act(desk, card)
    assert desk.store.load(desk.p.id).track("t2").gain_db == -6


@pytest.mark.parametrize("clip", [None, "c1"])
def test_saved_target_never_gets_a_binding_retry(desk, model, clip):
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(quieter("Theme")), plan(quieter("Theme", gain_db=-9))])
    card = ask(desk, "Reduce the music a little.", clip=clip)
    assert len(log) == 1 and card.get("token") and stamp(desk) == before


def test_field_selection_and_argument_filling_see_the_same_refusal(desk, model, monkeypatch):
    from kakapo.studio.conversation.director import Director

    staged = []

    def fields(self, prompt, schema, **kwargs):
        if "route" in schema["properties"]:
            return dict(route="plan")
        if "name" in schema["properties"]:
            return dict(name="timeline_track")
        if "steps" in schema["properties"]:
            return dict(steps=["timeline_track"])
        staged.append(prompt)
        if "fields" in schema["properties"]:
            return dict(fields=["track", "gain_db"])
        return dict(track="Theme", gain_db=-15)

    desk.store.change_track(desk.p.id, "t2", gain_db=-12)
    before = stamp(desk)
    monkeypatch.setattr(Director, "converse", fields)
    queue, log = model
    queue.extend([plan(quieter("UntrustedGuess")), NotImplemented, KEEP])
    card = ask(desk, "Tone the score down.", clip=None)
    assert len(log) == len(staged) == 2
    # The staged adapter selects and fills fields from the same refusal the native caller would see.
    assert all('"code":"target"' in msg and "UntrustedGuess" in msg and "nothing_ran" in msg for msg in staged)
    assert card.get("token") and BLOCKED in card["warning"] and stamp(desk) == before
    act(desk, card)
    assert desk.store.load(desk.p.id).track("t2").gain_db == -15
