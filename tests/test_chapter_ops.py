"""Assistant planner through the real chapter store and mixer on disposable audio."""
import io
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import book_project, books
from kakapo.project.model import Clip, Track
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import chapter_ops
from kakapo.studio.conversation.planning import Planner
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import pace
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def propose(studio, message, step, **context):
    studio.listen = lambda label, data: dict(label=label, data=data)
    chat = SimpleNamespace(studio=studio, message=message, previous={}, ctx=dict(studio.context, enhance="auto", **context))
    planner = Planner(chapter_ops.catalog(chat))
    return planner.prepare(chat, planner.validate({"steps": [step]}))


def project(studio):
    return studio.workflow.shelf.chapters.find(studio.context["book"], 1)


@pytest.mark.parametrize("message,edit,key,value", [
    ('Replace this line with "Keep going!"', {"text": "Keep going!"}, "text", "Keep going!"),
    ("改用Guest的声音", {"voice": "Guest"}, "voice", "Guest"),
    ("Set direction to hushed", {"direction": "hushed"}, "words", "hushed"),
])
def test_change_request_retires_recording_without_losing_it(studio, message, edit, key, value):
    studio.workflow.engine.speech.facts = lambda: {"words": True}
    old = rows(studio)
    take = book_project.narration_clips(project(studio))[1].take
    offer = propose(studio, message, dict(op="edit_script", **edit))
    assert old == rows(studio)
    result = offer["execute"]()
    changed = rows(studio)
    assert changed[:1] + changed[2:] == old[:1] + old[2:]
    assert changed[1]["res"] is None and changed[1][key] == changed[1]["req"][key] == value
    assert changed[1]["key"] == books.line_key(changed[1]["req"])
    assert take in book_project.narration_clips(project(studio))[1].takes
    assert result["undo"]()["refresh"] == "book"
    assert old == rows(studio)


def test_stale_approval_and_script_protections(studio):
    step = dict(op="edit_script", voice="Guest")
    offer = propose(studio, "assign Guest", step)
    before = rows(studio)
    before[1]["approved"] = True
    studio.workflow.shelf.save_lines(studio.context["book"], 1, before)
    with pytest.raises(ValueError, match="protected"):
        propose(studio, "assign Guest", step)
    with pytest.raises(ValueError, match="changed"):
        offer["execute"]()
    assert rows(studio) == before


@pytest.mark.parametrize("step", [
    dict(op="edit_script", voice="Another"),
    dict(op="choose_take", number=2, path="file.wav"),
    dict(op="voice_position", pan=-2),
    dict(op="backing_track", gain_db=30, layer="music"),
])
def test_never_accepts_unavailable_or_ungrounded_edits(studio, step):
    with pytest.raises(ValueError):
        propose(studio, "Update this line", step)


def test_choose_take_and_undo_with_real_history(studio):
    original = rows(studio)[1]
    pace(studio, dict(first_line=2), direction="slower")["execute"]()
    slow = rows(studio)
    offer = propose(studio, "Use the first take", dict(op="choose_take", number=1))
    assert len(offer["audio"]) == 2 and rows(studio) == slow
    result = offer["execute"]()
    assert rows(studio)[1]["res"] == original["res"]
    assert rows(studio)[1]["takes"] == slow[1]["takes"]
    result["undo"]()
    assert rows(studio) == slow


def test_pan_auditions_stereo_and_preserves_other_lines(studio):
    old = rows(studio)
    cid = book_project.narration_clips(project(studio))[1].id
    offer = propose(studio, "Move Nia to the left", dict(op="voice_position", speaker="Nia", pan=-.8))
    before, preview = [sf.read(io.BytesIO(a["data"]), always_2d=True)[0] for a in offer["audio"]]
    assert np.abs(preview[:, 0]).sum() > np.abs(preview[:, 1]).sum()
    assert before.shape[1] == 1 or np.allclose(before[:, 0], before[:, 1])
    assert not book_project.voice_positions(project(studio))
    result = offer["execute"]()
    assert book_project.voice_positions(project(studio)) == {cid: -.8}
    assert rows(studio) == old
    result["undo"]()
    assert not book_project.voice_positions(project(studio))


def add_music(studio):
    p = project(studio)
    track = Track(p.next_track_id(), "Suite", kind="music")
    clip = Clip(p.next_clip_id(), track.id, takes=[book_project.narration_clips(p)[1].take])
    track.clips.append(clip.id)
    p.tracks.insert(0, track)
    p.clips[clip.id] = clip
    studio.workflow.plans.store.save(p)
    return track.id


@pytest.mark.parametrize("patch", [{"gain_db": -7}, {"mute": True}, {"solo": True}])
def test_adjust_backing_with_preview_and_undo(studio, patch):
    tid = add_music(studio)
    old = rows(studio)
    step = dict(op="backing_track", layer="music", **patch)
    original = project(studio).track(tid)
    with pytest.raises(ValueError, match="whole chapter"):
        propose(studio, "Edit music", step)
    offer = propose(studio, "Edit music in this chapter", dict(step, chapter=1))
    assert project(studio).track(tid) == original
    assert offer["audio"][0]["data"].startswith(b"RIFF")
    if "solo" not in patch:
        assert offer["audio"][0]["data"] != offer["audio"][1]["data"]
    applied = offer["execute"]()
    assert project(studio).track(tid).to_dict() == dict(original.to_dict(), **patch)
    assert old == rows(studio)
    applied["undo"]()
    assert project(studio).track(tid) == original


def test_protected_backing(studio):
    tid = add_music(studio)
    p = project(studio)
    p.clip(p.track(tid).clips[0]).extra[LOCKED] = True
    studio.workflow.plans.store.save(p)
    with pytest.raises(ValueError, match="protected"):
        propose(studio, "Mute music in this chapter", dict(op="backing_track", layer="music", mute=True, chapter=1))


@pytest.mark.parametrize("message,step", [
    ('Change this line to "We need to leave."', dict(op="edit_script", text="We need to leave.")),
    ("把Nia的声音放到右侧", dict(op="voice_position", speaker="Nia", pan=.65)),
    ("Mute the music in this chapter", dict(op="backing_track", layer="music", mute=True, chapter=1)),
    ("Switch to the first take", dict(op="choose_take", number=1)),
])
def test_model_to_approval_api(studio, desk, model, message, step):
    queue, log = model
    if step["op"] == "choose_take":
        pace(studio, dict(first_line=2), direction="slower")["execute"]()
    tid = add_music(studio)

    def snapshot():
        p = project(studio)
        return rows(studio), book_project.voice_positions(p), p.track(tid)

    before = snapshot()
    queue.extend([plan(step), KEEP])
    proposal = book(desk, studio, message)
    assert step["op"] in log[0][0]["tools"]["plan"]["operations"]
    assert snapshot() == before and proposal.get("token"), proposal
    applied = act(desk, proposal)
    assert applied["refresh"] == "book" and snapshot() != before
    act(desk, proposal, status=409)
    act(desk, applied, undo=True)
    assert snapshot() == before


def test_chapter_inspection_and_unavailable_direction_never_mutate(studio):
    add_music(studio)
    old = rows(studio)
    reply = propose(studio, "List backing tracks", dict(op="chapter_tracks"))
    assert "Suite" in reply["details"][0] and "execute" not in reply
    unavailable = propose(studio, "Use a sad direction", dict(op="edit_script", direction="sad"))
    assert unavailable["action"] == "setup" and unavailable["links"][0]["target"] == "models"
    assert "execute" not in unavailable and old == rows(studio)


def test_audition_history_and_reject_stale_choice(studio):
    pace(studio, dict(first_line=2), direction="slower")["execute"]()
    old = rows(studio)
    reply = propose(studio, "Compare line takes", dict(op="line_takes"))
    assert len(reply["audio"]) == 2 and "execute" not in reply
    offer = propose(studio, "Select take 1", dict(op="choose_take", number=1))
    path = studio.workflow.engine.root / old[1]["takes"][0]["res"]["path"]
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="changed"):
        offer["execute"]()
    assert rows(studio)[1]["res"] == old[1]["res"]


def test_reject_changed_voice_library_at_apply(studio):
    old = rows(studio)
    offer = propose(studio, "Assign Guest", dict(op="edit_script", voice="Guest"))
    del studio.workflow.engine.bank["Guest"]
    with pytest.raises(ValueError, match="changed"):
        offer["execute"]()
    assert old == rows(studio)


def test_narrator_assignment_across_book_with_shared_actor(studio):
    old = [rows(studio, n) for n in (1, 2)]
    offer = propose(studio, "全书旁白改用 Guest 的声音", dict(op="edit_script", speaker="narrator", voice="Guest", whole_book=True), lang="zh")
    result = offer["execute"]()
    for n in (1, 2):
        changed = rows(studio, n)
        assert changed[1::2] == old[n-1][1::2]
        assert all(line["voice"] == "Guest" and not line["res"] for line in changed[::2])
    result["undo"]()
    assert old == [rows(studio, n) for n in (1, 2)]


def test_scope_guards_cannot_widen_selection(studio):
    with pytest.raises(ValueError, match="selected line"):
        propose(studio, "Set line 4 to Guest", dict(op="edit_script", voice="Guest", first_line=4), direct=True)
    with pytest.raises(ValueError, match="one speaker"):
        propose(studio, "Set Guest", dict(op="edit_script", voice="Guest"), line=None, playheadLine=2)
    with pytest.raises(ValueError, match="not offered"):
        propose(studio, "Mute music", dict(op="backing_track", layer="music", mute=True), direct=True)


def test_strip_edit_uses_the_saved_companion_without_a_book_id(studio, desk, model):
    queue, _ = model
    tid = add_music(studio)
    p = project(studio)
    cid = p.track(tid).clips[0]
    original = rows(studio)
    queue.extend([plan(dict(op="timeline_clip", pan=-.35)), KEEP])
    result = desk.client.post("/api/assistant", json=dict(
        message="Pan this clip to the left", context=dict(workspace="timeline", project=p.id, clip=cid)))
    assert result.is_success, result.text
    card = result.json()
    assert card["action"] == "timeline_clip" and "token" in card, card
    receipt = act(desk, card)
    assert project(studio).clip(cid).pan == -.35 and rows(studio) == original
    act(desk, receipt, undo=True)
    assert project(studio).clip(cid).pan == 0 and rows(studio) == original
