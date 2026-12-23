"""The assistant must check proposed chapter mix arguments against the saved scope."""

import pytest

from kakapo.project.model import Track
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import add_music, project, propose
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_projects_api import wav_bytes


@pytest.mark.parametrize("message,step", [
    ("Lower the music by 2 dB in this chapter", dict(op="backing_track", layer="music", gain_change_db=-6, chapter=1)),
    ("Pan Nia 40% left in this chapter", dict(op="voice_position", speaker="Nia", pan=-.15)),
])
def test_a_value_that_differs_from_the_words_still_needs_approval(studio, desk, model, message, step):
    add_music(studio)
    before = fingerprint(project(studio))
    queue, log = model
    queue.extend([plan(step), KEEP])
    answer = book(desk, studio, message)
    assert not log[0][0].get("rejected") and answer.get("token"), answer
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("message,step", [
    ("Lower music by 2 dB in this chapter, keep ambience unchanged",
     dict(op="backing_track", layer="music", gain_change_db=-2, chapter=1)),
    ("把本章配乐调低2分贝", dict(op="backing_track", layer="music", gain_change_db=-2, chapter=1)),
    ("Set the music in this chapter to −7 dB", dict(op="backing_track", layer="music", gain_db=-7, chapter=1)),
    ("Lower this chapter's music by 2 dB", dict(op="backing_track", name="Suite", layer="music", gain_change_db=-2, chapter=1)),
    ("Pan Nia 40% left in this chapter, leave Teo unchanged", dict(op="voice_position", speaker="Nia", pan=-.4)),
    ('Pan Nia left in this chapter, leave "Suite" untouched', dict(op="voice_position", speaker="Nia", pan=-.4)),
    ("把本章Nia的声像向左移，Teo保持不变", dict(op="voice_position", speaker="Nia", pan=-.4)),
])
def test_grounded_proposal_applies_to_the_requested_subject_and_undoes(studio, desk, model, message, step):
    tid = add_music(studio)
    studio.workflow.plans.store.change_track(project(studio).id, tid, gain_db=-5)
    before = fingerprint(project(studio))
    queue, _ = model
    queue.append(plan(step))
    preview = book(desk, studio, message)
    assert preview.get("audio") and preview.get("token"), preview
    assert fingerprint(project(studio)) == before
    receipt = act(desk, preview)
    saved = project(studio)
    assert saved.track(tid).gain_db == (-5 if "pan" in step else -7)
    assert saved.extra.get("voice_pan", {}) == ({"c2": -.4} if "pan" in step else {})
    act(desk, receipt, undo=True)
    assert fingerprint(project(studio)) == before


def test_form_has_explicit_values_and_still_checks_mix_bounds(studio, desk):
    tid = add_music(studio)
    ctx = dict(studio.context, line=None, enhance="chapter")
    before = fingerprint(project(studio))

    def edit(status=200, **args):
        step = dict(op="backing_track", layer="music", name="Suite", **args)
        return post(desk, "preview", ctx, status, steps=[step])

    edit(422, gain_db=-2, gain_change_db=-2)
    edit(422, gain_change_db=13)
    result = act(desk, edit(gain_change_db=-4))
    assert project(studio).track(tid).gain_db == -4
    act(desk, result, undo=True)
    step = dict(op="voice_position", speaker="Teo", pan=.3)
    result = act(desk, post(desk, "preview", ctx, steps=[step]))
    assert project(studio).extra["voice_pan"] == {"c4": .3}
    act(desk, result, undo=True)
    assert fingerprint(project(studio)) == before


def test_listing_preserves_late_valid_take_numbers_and_all_tracks(studio):
    bid = studio.context["book"]
    for n in range(1, 15):
        script = rows(studio)
        line = script[1]
        name = f"studio/cache/sp_take_{n}.wav"
        (studio.workflow.engine.root / name).write_bytes(wav_bytes(.1, sr=24000, freq=300 + n))
        line["res"] = dict(path=name, dur=.1, ref_id="r")
        line.setdefault("takes", []).append(dict(text=line["text"], res=line["res"]))
        if n == 2:
            line["takes"][-1]["res"] = script[2]["res"]  # A path on another line never authorizes playback.
        studio.workflow.shelf.save_lines(bid, 1, script)
    p = project(studio)
    for n in range(1, 52):
        p.tracks.insert(n - 1, Track(p.next_track_id(), f"Layer {n}", kind="music"))
    studio.workflow.plans.store.save(p)
    before = fingerprint(project(studio))
    offers = propose(studio, "Compare line takes", dict(op="line_takes"))
    assert len(offers["audio"]) == 13 and offers["audio"][-1]["label"] == "Take 14 · current"
    assert offers["audio"][1]["label"] == "Take 3"
    layers = propose(studio, "List backing tracks", dict(op="chapter_tracks"))
    assert len(layers["details"]) == 51 and "Layer 51" in layers["details"][-1]
    assert fingerprint(project(studio)) == before
