"""Editor parity using real persisted projects, mixer auditions, API approvals and revision conflicts."""
import io
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import book_project
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import timeline_ops
from kakapo.studio.conversation.planning import Planner
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes


def chat(desk, message="", **ctx):
    context = {"clip": "c1", "project": desk.p.id, **ctx}
    return SimpleNamespace(project=desk.store.load(desk.p.id), ctx=context, previous={}, message=message,
                           studio=desk.service, t=lambda en, zh: en)


def preview(desk, message, op, **kwargs):
    turn = chat(desk, message)
    planner = Planner(timeline_ops.catalog(turn))
    return planner.prepare(turn, planner.validate(dict(steps=[dict(op=op, **kwargs)])))


def snapshot(project):
    data = project.to_dict()
    result = {("track", t["id"]): (i, t) for i, t in enumerate(data.pop("tracks"))}
    result.update({("clip", key): value for key, value in data.pop("clips").items()})
    data.pop("updated", None)
    result["project", project.id] = data
    return result


def test_draft_cannot_gain_another_subject_after_the_preview(desk):
    from kakapo.studio.conversation.preview import Edit

    original = stamp(desk)
    edit = Edit(desk.service, desk.store.load(desk.p.id), lambda en, zh: en)
    edit.after.clip("c2").pan = .3
    draft = edit.offer("mix", "Place the sound", "Move to the right")
    assert [row["id"] for row in draft["subjects"]] == ["c2"]
    edit.after.clip("c3").gain_db = -8
    with pytest.raises(ProjectError, match="preview changed"):
        draft["execute"]()
    assert stamp(desk) == original


def test_record_controls_compare_actual_saved_and_proposed_values(desk):
    from copy import deepcopy

    from kakapo.studio import edit_subjects

    before = desk.store.load(desk.p.id)
    clip = before.clip("c2")
    track = before.track(clip.track)
    track.gain_db, track.solo = -6, True
    clip.gain_db, clip.pan = -3, .05
    after = deepcopy(before)
    target = after.track(track.id)
    target.solo, target.mute, target.gain_db = False, True, -9
    edited = after.clip(clip.id)
    edited.gain_db, edited.pan = .00001, -.5
    edited.extra["private_path"] = "/private/recording"
    rows = edit_subjects.timeline(before, after)
    assert len(rows) == 2
    assert rows[0]["controls"] == [{"field": "gain_db", "from": -6, "to": -9},
                                   {"field": "mute", "from": False, "to": True},
                                   {"field": "solo", "from": True, "to": False}]
    assert rows[1]["controls"] == [{"field": "gain_db", "from": -3, "to": .00001},
                                   {"field": "pan", "from": .05, "to": -.5}]
    edited.gain_db = 1
    assert rows[1]["controls"][0]["to"] == .00001
    assert "private" not in str(rows)
    del after.clips[clip.id]
    target.clips.remove(clip.id)
    removed = edit_subjects.timeline(before, after)[1]
    assert removed["change"] == "removed" and "controls" not in removed


def samples(desk, card):
    return [sf.read(io.BytesIO(desk.client.get(item["url"]).content))[0] for item in card["audio"]]


@pytest.mark.parametrize("message, step", [
    ("Rename the project to Morning, mono at 24000 Hz.", dict(op="timeline_project", name="Morning", channels=1, sample_rate=24000)),
    ("Add an empty dialogue track called Host", dict(op="add_track", name="Host", kind="dialogue")),
    ("Delete the Theme track", dict(op="delete_track", track="Theme")),
    ("删除这个片段", dict(op="delete_clip")),
    ("把这个片段移到 3 秒", dict(op="timeline_clip", start_s=3)),
    ("单独播放 Theme 轨道", dict(op="timeline_track", track="Theme", solo=True)),
    ("Split this clip at 2 seconds", dict(op="split_clip", offset_s=2)),
    ("Copy this clip", dict(op="duplicate_clip")),
])
def test_assistant_round_trip(desk, model, message, step):
    queue, _ = model
    queue.extend([plan(step), KEEP])
    before = stamp(desk)
    card = ask(desk, message)
    assert card.get("token") and card["action"] == step["op"], card
    assert stamp(desk) == before
    saved = act(desk, card)
    assert stamp(desk) != before
    # Independently compare the persisted records, including shifted track
    # positions, against what was displayed before approval.
    project = desk.store.load(desk.p.id)
    assert project.clip("c3") == desk.p.clip("c3")
    old, new = snapshot(desk.p), snapshot(project)
    expected = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    assert {(s["kind"], s["id"]) for s in card["subjects"]} == expected
    for item in card["subjects"]:
        key = (item["kind"], item["id"])
        assert (item["change"] == "removed") == (key not in new)
        assert (item["change"] == "added") == (key not in old)
        assert item["label"] and "A reference" not in str(item)
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("rate", [24000, 44100])
def test_split_preserves_mix_and_trim_across_two_clips(desk, rate):
    desk.store.change(desk.p.id, sample_rate=rate)
    before = stamp(desk)
    card = preview(desk, "Split at two seconds", "split_clip", offset_s=2)
    old, new = samples(desk, card)
    if rate == 24000:
        # Timeline takes ceil(duration * rate), which can add one all-zero frame.
        assert abs(len(old) - len(new)) <= 1
        padded = [np.pad(x, ((0, max(len(old), len(new)) - len(x)), (0, 0))) for x in (old, new)]
        np.testing.assert_array_equal(*padded)
    else:
        # Each side is resampled independently. Check duration and bound the filter transient.
        assert old.shape == new.shape and np.sqrt(np.mean((old - new) ** 2)) < .0001
    assert stamp(desk) == before
    saved = card["execute"]()
    p = desk.store.load(desk.p.id)
    assert p.clip("c1").trim == {"start_s": .6, "end_s": 2.6}
    right = p.clip("c4")
    assert right.trim == {"start_s": 2.6, "end_s": 4.7, "fade_out_s": .3}
    assert right.pan == -.2 and right.checks == desk.p.clip("c1").checks
    assert desk.store.times(p)["c4"] == pytest.approx((3.125, 2.1))
    saved["undo"]()
    assert stamp(desk) == before


def test_track_controls_do_not_change_source(desk):
    card = preview(desk, "Mute Theme, rename it to Music, -4 dB and place second", "timeline_track",
                   track="Theme", name="Music", mute=True, gain_db=-4, position=2)
    old, new = samples(desk, card)
    assert not np.array_equal(old, new)
    card["execute"]()
    p = desk.store.load(desk.p.id)
    assert p.clips == desk.p.clips
    track = p.tracks[1]
    assert track.name == "Music" and track.mute and track.gain_db == -4


def test_clip_trim_and_move_with_absolute_controls(desk):
    card = preview(desk, "Move this clip to Theme at 2 s, trim to 1–3s, pan right and fade it out",
                   "timeline_clip", destination="Theme", start_s=2, trim_start_s=1, trim_end_s=3, fade_out_s=.25, pan=.3)
    card["execute"]()
    p = desk.store.load(desk.p.id)
    c = p.clip("c1")
    assert c.track == "t2" and c.pan == .3 and c.trim == {"start_s": 1, "end_s": 3, "fade_out_s": .25}
    assert desk.store.times(p)["c1"] == (2, 2)
    assert p.clip("c2") == desk.p.clip("c2")


def test_take_switch_restores_transcript_and_checks_revision(desk):
    key = desk.p.clip("c2").take
    desk.store.add_take(desk.p.id, "c1", key)
    desk.store.save_transcript(desk.p.id, "c1", key, {"text": "Replacement"})
    card = preview(desk, "Use take 1", "choose_take", take=1)
    saved = card["execute"]()
    assert desk.store.load(desk.p.id).clip("c1").checks["transcript"]["text"] == "A reference"
    saved["undo"]()
    assert desk.store.load(desk.p.id).clip("c1").checks["transcript"]["text"] == "Replacement"
    desk.store.rename(desk.p.id, "Another edit")
    with pytest.raises(ProjectError, match="timeline changed"):
        card["execute"]()


@pytest.mark.parametrize("message, op, args", [
    ("Edit this", "timeline_clip", {"status": "ok"}),
    ("Move to 4", "timeline_clip", {"start_s": float("inf")}),
    ("Trim", "timeline_clip", {"trim_start_s": 3, "trim_end_s": 2}),
    ("Split after the end", "split_clip", {"offset_s": 4.5}),
    ("Turn it down", "timeline_project", {"policy": "personal"}),
])
def test_reject_malformed_edits(desk, message, op, args):
    old = stamp(desk)
    with pytest.raises(ValueError):
        preview(desk, message, op, **args)
    assert stamp(desk) == old


def test_catalog_boundaries(desk):
    assert not timeline_ops.catalog(chat(desk, dirty=True))
    assert not timeline_ops.catalog(chat(desk, rangeStart=1, rangeEnd=2))
    direct = timeline_ops.catalog(chat(desk, direct=True))
    assert set(direct) == {"split_clip", "duplicate_clip", "timeline_clip", "delete_clip"}
    desk.p.clip("c1").extra[LOCKED] = True
    desk.store.save(desk.p)
    assert not timeline_ops.catalog(chat(desk, direct=True))
    with pytest.raises(ProjectError):
        preview(desk, "Mute this track", "timeline_track", mute=True)
    desk.p.kind = book_project.KIND
    desk.p.extra[book_project.LINK] = {"book": "demo", "chapter": 1}
    desk.store.save(desk.p)
    assert not timeline_ops.catalog(chat(desk))
    assert not timeline_ops.catalog(chat(desk, book="wrong", chapter=1))
    available = timeline_ops.catalog(chat(desk, book="demo", chapter=1, clip="c2"))
    assert "timeline_clip" in available and not ({"timeline_project", "add_track", "delete_track"} & available.keys())


def test_partial_preview_preserves_unfinished_clips(desk):
    desk.p.clip("c2").status = "pending"
    desk.store.save(desk.p)
    old = stamp(desk)
    card = preview(desk, "Duplicate this clip", "duplicate_clip")
    assert len(samples(desk, card)) == 2 and card["warning"]
    saved = card["execute"]()
    p = desk.store.load(desk.p.id)
    assert p.clip("c2") == desk.p.clip("c2")
    assert desk.store.times(p)["c4"][0] == pytest.approx(5.225)
    saved["undo"]()
    assert old == stamp(desk)


def test_removed_or_replaced_media_refuses_apply(desk):
    card = preview(desk, "Duplicate this clip", "duplicate_clip")
    before = stamp(desk)
    desk.store.recording_path(desk.p.clip("c1").take).write_bytes(b"invalid replacement")
    with pytest.raises(ProjectError, match="changed"):
        card["execute"]()
    assert before == stamp(desk)


def test_unchanged_flow_links_do_not_allow_displacing_a_locked_neighbour(desk):
    p, _ = desk.store.add_clip(desk.p.id, "t1", [desk.p.clip("c1").take])
    p.track("t1").layout = "flow"
    p.relink_flow(p.track("t1"))
    p.clip("c4").extra[LOCKED] = True
    desk.store.save(p)
    before = stamp(desk)
    with pytest.raises(ProjectError, match="other clips"):
        preview(desk, "Trim the clip to 2 seconds", "timeline_clip", trim_end_s=2)
    assert before == stamp(desk)


def test_last_track_mute_and_unmute_have_audible_before_after(desk):
    desk.store.change_track(desk.p.id, "t2", mute=True)
    desk.store.change_track(desk.p.id, "t3", mute=True)
    card = preview(desk, "Mute this track", "timeline_track", mute=True)
    old, new = samples(desk, card)
    assert np.any(old) and not np.any(new)
    card["execute"]()
    card = preview(desk, "Unmute this track", "timeline_track", mute=False)
    old, new = samples(desk, card)
    assert not np.any(old) and np.any(new)


@pytest.fixture
def one_tone(desk):
    pid = desk.store.create("Clock check").id
    desk.store.change(pid, sample_rate=24000, channels=2)
    take = desk.store.artifacts.put_bytes(wav_bytes(8, sr=24000, ch=1, freq=263), "wav")
    desk.p, _ = desk.store.attach_media(pid, "Clock.wav", take)
    return desk


def test_eight_second_mute_is_eight_seconds_of_silence_and_does_not_change_the_take(one_tone, model):
    desk = one_tone
    queue, _ = model
    queue.extend([plan(dict(op="timeline_track", mute=True)), KEEP])
    before = stamp(desk)
    card = ask(desk, "Mute this track")
    assert "Entire track · 1 clip" in card["details"]
    old, muted = samples(desk, card)
    assert old.shape == muted.shape == (8 * 24000, 2)
    assert np.any(old) and not np.any(muted)
    assert stamp(desk) == before
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).clips == desk.p.clips
    quiet, restored = samples(desk, preview(desk, "Unmute this track", "timeline_track", mute=False))
    np.testing.assert_array_equal(quiet, muted)
    np.testing.assert_array_equal(restored, old)
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("at", [2.5, 20.375, 3600.125])
def test_move_compares_same_window_extending_beyond_original_audio(one_tone, at):
    desk = one_tone
    before = stamp(desk)
    old, new = samples(desk, preview(desk, f"Move this clip to {at} seconds", "timeline_clip", start_s=at))
    assert old.shape == new.shape == (round(9.5 * 24000), 2)
    assert not np.any(new[:36000]) and np.any(new[36000:])
    if at == 2.5:
        assert np.any(old[:7*24000]) and not np.any(old[7*24000:])
        np.testing.assert_array_equal(old[:7*24000], new[round(2.5*24000):])
    else:
        assert not np.any(old)
    assert stamp(desk) == before


def test_mixed_rate_transaction_aligns_seconds_not_sample_counts(one_tone):
    desk = one_tone
    before = stamp(desk)
    turn = chat(desk, "Make the project mono at 44100 Hz and move this clip to 20.375 seconds")
    card = timeline_ops.prepare(turn, [dict(op="timeline_project", channels=1, sample_rate=44100),
                                      dict(op="timeline_clip", start_s=20.375)])
    (old, rate_a), (new, rate_b) = [sf.read(io.BytesIO(desk.client.get(item["url"]).content)) for item in card["audio"]]
    assert (rate_a, rate_b) == (24000, 44100)
    assert old.ndim == 2 and new.ndim == 1 and len(old)/rate_a == len(new)/rate_b == 9.5
    assert not np.any(old) and not np.any(new[:round(rate_b*1.5)]) and np.any(new[round(rate_b*1.5):])
    assert stamp(desk) == before
