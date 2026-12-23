"""A refused transaction member returns its position to the model. The replacement is checked as a whole and needs approval."""
import json

import pytest

from kakapo.project.store import LOCKED, hidden
from kakapo.studio.conversation.director import Director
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

WARNING = "The first proposal was blocked. Check the scope and changes in this alternative."


@pytest.mark.parametrize("pos", [0, 1])
@pytest.mark.parametrize("workspace", ["project", "book"])
def test_a_refused_member_returns_its_position_and_the_whole_replacement_needs_approval(
        desk, studio, model, backing, pos, workspace):
    queue, log = model
    project_tracks = [
        dict(op="timeline_track", track="Theme", gain_change_db=-3),
        dict(op="timeline_track", track="Room tone", gain_change_db=-2),
    ]
    chapter_tracks = [
        dict(op="backing_track", layer="music", name="Suite", gain_change_db=-3),
        dict(op="backing_track", layer="ambience", name="Arcade", gain_change_db=-2),
    ]
    chapter = workspace == "book"
    fields = chapter_tracks if chapter else project_tracks
    steps = list(fields)
    field = "name" if chapter else "track"
    steps[pos] = {**fields[pos], field: "Mirage"}
    queue.extend([plan(*steps), plan(*fields), KEEP, KEEP])
    view = (lambda: project(studio)) if chapter else (lambda: desk.store.load(desk.p.id))
    before = fingerprint(view())
    if chapter:
        result = book(desk, studio, "把本章的 Suite 配乐调低3分贝，Arcade 环境声调低2分贝。", line=None, lang="zh")
        targets = backing[:2]
    else:
        result = ask(desk, "Lower Theme by 3 dB and Room tone by 2 dB.", clip=None)
        targets = ["t2", "t3"]
    refusal, = log[1][0]["rejected"]
    assert refusal["code"] == "target" and refusal["field"] == field and refusal["nothing_ran"]
    assert (refusal["batch_size"], refusal["batch_index"]) == (2, pos)
    # The model sees its whole call, including the sibling it got right.
    assert refusal["calls"] == steps
    assert result.get("token") and result.get("warning") and len(result["audio"]) >= 2
    assert sorted(row["id"] for row in result["subjects"]) == sorted(targets)
    assert fingerprint(view()) == before
    saved = act(desk, result)
    assert [view().track(t).gain_db for t in targets] == [-3, -2]
    act(desk, saved, undo=True)
    assert fingerprint(view()) == before


def track(label, **args):
    return dict(op="timeline_track", track=label, **args)


def test_native_retry_replays_the_whole_call_and_keeps_the_full_menu(desk, provider):
    queue, sent = provider
    op = "studio_timeline_track"

    def change(label, gain):
        return call(op, dict(track=label, gain_change_db=gain))

    queue.extend([response(change("Theme", -1), change("Mirage", -2), change("Interview", 1)),
                  response(change("Theme", -1), change("Room tone", -2), change("Interview", 1)),
                  response(text="OK")])
    before = stamp(desk)
    card = ask(desk, "Balance these tracks.", clip=None)
    assert card.get("token") and card["warning"] == WARNING and stamp(desk) == before
    retry = sent[1]
    assert op in [tool["function"]["name"] for tool in retry["tools"]] and len(retry["tools"]) > 1
    attempted = [m for m in retry["messages"] if m.get("tool_calls")][-1]["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in attempted] == [
        dict(track="Theme", gain_change_db=-1), dict(track="Mirage", gain_change_db=-2),
        dict(track="Interview", gain_change_db=1),
    ]
    results = retry["messages"][-len(attempted):]
    assert [m["tool_call_id"] for m in results] == [c["id"] for c in attempted]
    facts = json.loads(results[1]["content"])
    assert facts["status"] == "refused" and (facts["batch_index"], facts["batch_size"]) == (1, 3)
    saved = act(desk, card)
    p = desk.store.load(desk.p.id)
    assert [p.track(t).gain_db for t in ("t1", "t2", "t3")] == [1, -1, -2]
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("text,a,b", [
    ("Adjust ＧＨＯＳＴ and Theme.", track("Theme", mute=True), track("Ghost", mute=True)),
    ("整理这些音轨", track("Theme", name="Reeds"), track("REEDS", mute=True)),
    ("Adjust these layers.", track("Another", mute=True), track("Ghost", mute=True)),
])
def test_unresolved_batches_return_feedback_without_staging_a_partial_edit(desk, model, text, a, b):
    queue, log = model
    before = stamp(desk)
    queue.append(plan(a, b))
    card = ask(desk, text, clip=None)
    assert log[1][0]["rejected"] and "token" not in card and stamp(desk) == before


@pytest.mark.parametrize("locked", ["t2", "t3"])
def test_a_replacement_transaction_is_refused_if_either_target_is_locked(desk, model, locked):
    desk.p.track(locked).extra[LOCKED] = "protected"
    desk.store.save(desk.p)
    before = stamp(desk)
    queue, log = model
    queue.extend([plan(track("Theme", gain_change_db=-2), track("Typo", mute=True)),
                  plan(track("Theme", gain_change_db=-2), track("Room tone", mute=True))])
    card = ask(desk, "Adjust the backing.", clip=None)
    assert "token" not in card and stamp(desk) == before
    refusals = log[-1][0]["rejected"]
    assert refusals[-1]["code"] == "precondition" and refusals[-1]["nothing_ran"]


def test_changed_state_while_the_model_replans_does_not_create_a_draft(desk, model, monkeypatch):
    queue, log = model
    inner = Director.assistant_turn

    def concurrent(self, frame, schema):
        reply = inner(self, frame, schema)
        if frame.get("rejected"):
            desk.store.change_track(desk.p.id, "t2", gain_db=-12)
        return reply

    monkeypatch.setattr(Director, "assistant_turn", concurrent)
    queue.extend([plan(track("Theme", gain_change_db=-2), track("Typo", mute=True)),
                  plan(track("Theme", gain_change_db=-2), track("Room tone", mute=True)), KEEP])
    card = ask(desk, "Adjust the backing.", clip=None)
    assert len(log) == 2 and "token" not in card and not card.get("audio")
    saved = desk.store.load(desk.p.id)
    assert saved.track("t2").gain_db == -12 and not saved.track("t3").mute


def test_refusal_names_only_tracks_the_editor_shows(desk, model, monkeypatch):
    from kakapo.studio.conversation import reference

    original = reference.timeline

    def limited(*args, **kwargs):
        facts = original(*args, **kwargs)
        facts["tracks"] = []
        return facts

    monkeypatch.setattr(reference, "timeline", limited)
    queue, log = model
    queue.extend([plan(track("Theme", gain_change_db=-2), track("Typo", mute=True)), KEEP])
    ask(desk, "Adjust the backing.", clip=None)
    refusal, = log[1][0]["rejected"]
    shown = {t.name for t in desk.store.load(desk.p.id).tracks if not hidden(t)}
    assert set(refusal["choices"]) <= shown and "Typo" not in refusal["choices"]
