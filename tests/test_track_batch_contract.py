"""The same model decisions should bind a complete set of tracks in one editor transaction."""
import numpy as np
import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.preview import fingerprint
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_timeline_ops import samples


def track(target, **changes):
    return dict(op="timeline_track", track=target, **changes)


@pytest.mark.parametrize("lang,music,bed,message", [
    ("en", "Theme", "Room tone", "Set the music track Theme to -4.5 dB, lower the ambience track Room tone by 2 dB, leave dialogue untouched."),
    ("en", "Reed", "Reed Out", "“Reed Out” down 2 dB and “Reed” at -4.5 dB."),
    ("en", "Violet", "Music, -11 dB", "Ambience “Music, -11 dB” down 2 dB and music “Violet” to -4.5 dB."),
    ("zh", "竹笛", "竹笛尾声", "音乐轨《竹笛》设为−4.5分贝，环境声轨《竹笛尾声》调低2分贝，保留对白。"),
])
def test_two_named_tracks_share_one_audition_and_one_undo(desk, model, lang, music, bed, message):
    project = desk.store.load(desk.p.id)
    project.track("t1").extra[LOCKED] = "protected"
    project.track("t2").name = music
    project.track("t3").name = bed
    project.track("t3").gain_db = -6.
    desk.store.save(project)
    original = stamp(desk)
    queue, log = model
    queue.append(plan(track(bed, gain_change_db=-2), track(music, gain_db=-4.5)))
    card = ask(desk, message, lang=lang, clip=None)
    assert card["action"] == "timeline_transaction" and card.get("token"), card
    assert len(card["details"]) == 2 and bed in card["details"][0] and music in card["details"][1]
    assert len(log) == 1 and "canReplan" not in card
    old, new = samples(desk, card)
    assert not np.array_equal(old, new) and stamp(desk) == original
    receipt = act(desk, card)
    project.track("t2").gain_db = -4.5
    project.track("t3").gain_db = -8.
    assert stamp(desk) == fingerprint(project)
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


def batch(desk, message, *steps, status=409):
    context = dict(workspace="timeline", project=desk.p.id, clip="c1")
    return post(desk, "preview", context, status, message=message, steps=list(steps))


def test_joint_controls_are_revision_bound(desk):
    original = stamp(desk)
    ticket = batch(desk, "Mute Theme and Room tone, leave the selected clip untouched.",
                   track("Theme", mute=True), track("Room tone", mute=True), status=200)
    assert ticket.get("token") and stamp(desk) == original
    desk.store.change_track(desk.p.id, "t3", gain_db=-7)
    edited = stamp(desk)
    act(desk, ticket, status=409)
    assert stamp(desk) == edited


def test_reordering_and_renaming_cannot_retarget_later_controls(desk):
    original = stamp(desk)
    ticket = batch(desk, "Rename Theme to Prelude and move it first, mute Room tone.",
                   track("Theme", name="Prelude", position=1), track("Room tone", mute=True), status=200)
    assert ticket.get("token") and stamp(desk) == original
    applied = act(desk, ticket)
    saved = desk.store.load(desk.p.id)
    assert (saved.tracks[0].id, saved.tracks[0].name) == ("t2", "Prelude")
    assert not saved.track("t2").mute and saved.track("t3").mute
    assert saved.track("t1") == desk.p.track("t1") and saved.clips == desk.p.clips
    act(desk, applied, undo=True)
    assert stamp(desk) == original


def test_fixed_external_selection_is_not_an_open_project(desk):
    original = stamp(desk)
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    pending = post(desk, "preview", ctx, external=True, message="Mute Interview and Theme.",
                   steps=[track("Interview", mute=True), track("Theme", mute=True)])
    assert "token" not in pending and pending["status"] == "pending"
    post(desk, "pending/" + pending["id"], ctx, 409)
    assert stamp(desk) == original


@pytest.mark.parametrize("blocked", ["track", "clip", "duplicate"])
def test_late_track_conflict_rejects_every_change(desk, blocked):
    if blocked == "duplicate":
        desk.store.add_track(desk.p.id, "Room tone", "effects")
    else:
        target = desk.p.track("t3") if blocked == "track" else desk.p.clip("c3")
        target.extra[LOCKED] = "protected"
        desk.store.save(desk.p)
    original = stamp(desk)
    batch(desk, "Mute Theme and Room tone", track("Theme", mute=True), track("Room tone", mute=True))
    assert stamp(desk) == original
