"""Only an explicitly chosen track can be changed by an editor or pending external request."""
import pytest

from tests.test_action_registry import actions, post
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk


@pytest.fixture
def ctx(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def pending(desk, ctx, message, *steps):
    card = post(desk, "preview", ctx, external=True, message=message, steps=list(steps))
    assert card["status"] == "pending" and not card.get("token")
    return "pending/" + card["id"]


def test_fixed_clip_discovery_omits_unrelated_timeline_operations(desk, ctx):
    before = stamp(desk)
    steps = [
        dict(op="timeline_project", channels=1),
        dict(op="add_track", name="Pilot", kind="music"),
        dict(op="delete_track", track="Theme"),
    ]
    whole_project = {step["op"] for step in steps}
    assert whole_project <= actions(desk, ctx).keys()
    assert whole_project <= actions(desk, dict(ctx, clip=None), external=True).keys()
    external = actions(desk, ctx, external=True)
    assert whole_project.isdisjoint(external)
    assert {"timeline_clip", "timeline_track"} <= external.keys()
    for step in steps:
        post(desk, "preview", ctx, 422, external=True, message="Change the project", steps=[step])
    post(desk, "list", dict(ctx, _fixed_selection=False), 422, external=True)
    assert not post(desk, "list", ctx)["pending"] and stamp(desk) == before


@pytest.mark.parametrize("message,steps", [
    ("Mute the Theme track", [dict(op="timeline_track", track="Theme", mute=True)]),
    ("Move the selected clip to Theme", [dict(op="timeline_clip", destination="Theme")]),
    ("把当前片段复制到 Theme 轨道", [dict(op="duplicate_clip", destination="Theme")]),
    ("Pan this right and mute Theme", [dict(op="timeline_clip", pan=.2),
                                       dict(op="timeline_track", track="Theme", mute=True)]),
])
def test_fixed_clip_does_not_authorize_a_different_track(desk, ctx, message, steps):
    before = stamp(desk)
    path = pending(desk, ctx, message, *steps)
    post(desk, path, ctx, 409)
    assert not post(desk, "list", ctx)["pending"] and stamp(desk) == before


def test_fixed_selection_allows_its_original_track_with_preview_and_undo(desk, ctx):
    before = stamp(desk)
    path = pending(desk, ctx, "Mute the Interview track.", dict(op="timeline_track", track="Interview", mute=True))
    card = post(desk, path, ctx)
    assert card["token"] and card["audio"] and stamp(desk) == before
    applied = act(desk, card)
    saved = desk.store.load(desk.p.id)
    assert saved.tracks[0].mute and saved.tracks[1:] == desk.p.tracks[1:] and saved.clips == desk.p.clips
    act(desk, applied, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("short,long_name,message", [
    ("Theme", "Theme Reprise", "Delete only the ‘Theme Reprise’ track."),
    ("配乐", "配乐尾声", "只删除配乐尾声音轨，保留配乐。"),
    ("风", "风铃", "删除《风铃》音轨，保留《风》。"),
])
def test_pending_deletion_removes_only_the_exactly_named_track(desk, ctx, short, long_name, message):
    # A name that is a prefix of another track's name never resolves to the longer one, and vice versa.
    ctx = dict(ctx, clip=None)
    original = desk.p
    original.track("t2").name = original.clip("c2").name = short
    desk.store.save(original)
    _, other = desk.store.add_track(original.id, long_name, "music")
    before = stamp(desk)
    right = pending(desk, ctx, message, dict(op="delete_track", track=long_name))
    card = post(desk, right, ctx)
    assert card.get("token") and card["detail"] == long_name and stamp(desk) == before
    applied = act(desk, card)
    saved = desk.store.load(original.id)
    assert other.id not in {t.id for t in saved.tracks}
    assert saved.track("t2") == original.track("t2") and saved.clips == original.clips
    act(desk, applied, undo=True)
    assert stamp(desk) == before
