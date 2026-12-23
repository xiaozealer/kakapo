"""A model can suggest sound, but it cannot widen a direct edit or rewrite a gain request."""

import pytest

from kakapo.studio import chapter_strip
from kakapo.studio.conversation import tasks
from tests.test_assistant_book_crowd import _project
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_conversation_dialogue import local as local
from tests.test_projects_api import wav_bytes


def sound(role="ambience", source="generate", **timing):
    # Placement is typed (start_s, dur_s), never read from the request's words.
    return dict(kind="tool", name="sound", arguments=dict(
        source=source, role=role, description="A short metal rattle" if role == "effects" else "Air rustling through reeds",
        **timing))


def test_reusable_source_must_fit_even_after_looping(desk, sfx, local):
    source = desk.store.artifacts.put_bytes(wav_bytes(34, sr=16000, freq=500), "wav")
    _, clip = desk.store.attach_media(desk.p.id, "Long clip.wav", source)
    # The refusal goes back to the model, which answers in words.
    local[0].extend([sound(dur_s=40), dict(kind="reply", text="That is longer than the clip.")])
    initial = stamp(desk)
    too_long = ask(desk, "Add background rustling for 40 seconds", clip=clip.id, direct=True)
    assert "token" not in too_long
    local[0].append(sound(dur_s=33))
    fits = ask(desk, "Add background rustling for 33 seconds", clip=clip.id, direct=True)
    assert "token" in fits and "33 s" in fits["detail"]
    assert stamp(desk) == initial and not sfx.workflow.plans.jobs


@pytest.mark.parametrize(("role", "message", "timing", "expected"), [
    ("ambience", "Add some rustling to the background", {}, (1.125, 4.1)),
    ("effects", "Add a distant clang behind this clip at 3 seconds", {"start_s": 3.}, (3., 2.)),
])
def test_direct_render_and_undo_keep_trim_placement_and_role(desk, sfx, local, role, message, timing, expected):
    initial = stamp(desk)
    local[0].append(sound(role, **timing))
    card = ask(desk, message, direct=True)
    draft = act(desk, card)
    assert stamp(desk) == initial and "token" in draft
    saved = act(desk, draft)
    result = desk.store.load(desk.p.id)
    extra, = set(result.clips) - set(desk.p.clips)
    # The test worker rounds down to its source sample clock.
    assert desk.store.times(result)[extra] == pytest.approx(expected, abs=.0001)
    assert sum(desk.store.times(result)[extra]) <= sum(desk.store.times(result)["c1"]) + 1e-6
    assert result.track(result.clip(extra).track).extra["layer"] == role
    assert all(result.clip(cid) == clip for cid, clip in desk.p.clips.items())
    act(desk, saved, undo=True)
    assert stamp(desk) == initial


def test_render_that_misses_a_confirmed_clip_window_is_never_applicable(desk, sfx, local, monkeypatch):
    initial = stamp(desk)
    local[0].append(sound())
    card = ask(desk, "Add a rustling sound to the background", direct=True)
    render = tasks._render

    def shifted(*args, **kwargs):
        draft, changed, files = render(*args, **kwargs)
        draft.clip(changed[0]).placement["start_s"] += .5
        return draft, changed, files

    monkeypatch.setattr(tasks, "_render", shifted)
    act(desk, card, status=409)
    assert stamp(desk) == initial


@pytest.mark.parametrize(("message", "delta"), [
    ("Softer by two decibels.", -2), ("Three dB louder", 3), ("Reduce it by two decibels", -2),
    ("Raise the breeze by 2.5 dB", 2.5), ("-1.5 dB", -1.5), ("把微风声调低两分贝", -2), ("再轻一点", -1),
])
def test_relative_level_keeps_the_audition_and_supports_undo(desk, studio, local, message, delta):
    local[0].extend([sound(source="wind"), dict(kind="tool", name="level", arguments={"delta_db": delta})])
    draft = book(desk, studio, "Bring some air into the room")
    revised = book(desk, studio, message, draft)
    level = float(draft["detail"].split()[-2])
    saved = act(desk, revised)
    project = _project(studio)
    track, = chapter_strip.shown(project)
    assert project.clip(track.clips[0]).gain_db == pytest.approx(level + delta)
    act(desk, saved, undo=True)
    assert not chapter_strip.shown(_project(studio))


def test_project_sound_reuses_only_an_available_lane_and_undo_keeps_it(desk, sfx, local):
    from kakapo.studio.conversation.context import kind

    pid, store = desk.p.id, desk.store
    _, off = store.add_track(pid, "Silent", "effects")
    store.change_track(pid, off.id, mute=True)
    _, attenuated = store.add_track(pid, "Soft", "effects")
    store.change_track(pid, attenuated.id, gain_db=-8.)
    p, room = store.add_track(pid, "Room", "effects")
    room.extra["layer"] = "ambience"
    store.save(p)
    baseline, free = store.add_track(pid, "Cues", "effects")
    initial = stamp(desk)
    local[0].append(sound("effects"))
    draft = act(desk, ask(desk, "Add a distant clang behind this clip at 3 seconds", direct=True))
    assert stamp(desk) == initial
    saved = act(desk, draft)
    result = store.load(pid)
    assert len(result.tracks) == len(baseline.tracks)
    for track in baseline.tracks:
        if track.id != free.id:
            assert result.track(track.id) == track
    cid, = result.track(free.id).clips
    assert result.clip(cid).track == free.id and kind(result, result.clip(cid)) == "effects"
    act(desk, saved, undo=True)
    assert stamp(desk) == initial
