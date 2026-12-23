"""Real project transactions, with only the model's choice of typed steps scripted."""
import io

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio import transcript_session
from kakapo.studio.conversation import timeline_ops
from kakapo.studio.conversation.preview import sample
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_timeline_ops import chat, samples
from tests.test_transcript_cuts import recording


@pytest.mark.parametrize("peaks,limited", [((1.2, 1.1), False), ((1.2, 1.2), False), ((1.2, 1.3), True)])
def test_existing_peaks_only_trigger_advice_when_the_adjustment_makes_them_higher(desk, peaks, limited):
    from kakapo.studio.conversation.preview import Edit

    edit = Edit(desk.service, desk.p, lambda en, zh: en)
    edit.after.clip("c1").gain_db = -4
    card = edit.offer("level", "Mix", "Clip")
    timeline_ops._Comparison([{}, {}], set(), peaks=peaks).check(edit, card)
    assert (card["control_check"]["status"] == "limiting") is limited
    # Coupling the level to another change must keep regular review.
    edit.after.clip("c1").trim["end_s"] = 3
    changed = edit.offer("level", "Mix", "Clip")
    timeline_ops._Comparison([{}, {}], set(), peaks=peaks).check(edit, changed)
    assert "control_check" not in changed


def test_atomic_clip_track_mix_matches_saved_audio_and_editor_operations(desk, model, monkeypatch):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", trim_start_s=1, trim_end_s=4),
                       dict(op="timeline_clip", pan=.4), dict(op="timeline_track", gain_db=-4)), KEEP])
    store, pid = desk.store, desk.p.id
    save = store.save
    writes = []

    def counting(project):
        writes.append(project.id)
        return save(project)

    monkeypatch.setattr(store, "save", counting)
    original = stamp(desk)
    card = ask(desk, "Trim this clip to seconds 1 through 4, pan it 40% right, then set its track to -4 dB.")
    assert card["action"] == "timeline_transaction" and len(card["details"]) == 3, card
    assert stamp(desk) == original and not writes
    assert len(log) == 1
    before, after = samples(desk, card)
    assert not np.array_equal(before, after)
    result = act(desk, card)
    assert writes == [pid] and result["clip"] == "c1"
    saved = store.load(pid)
    expected = sf.read(io.BytesIO(sample(saved, store.artifacts)))[0]
    assert before.shape == after.shape and len(after) > len(expected)
    np.testing.assert_array_equal(after[:len(expected)], expected)
    assert not np.any(after[len(expected):])
    assert saved.clip("c2") == desk.p.clip("c2") and saved.clip("c3") == desk.p.clip("c3")
    saved_stamp = stamp(desk)
    act(desk, card, status=409)
    act(desk, result, undo=True)
    assert stamp(desk) == original and writes == [pid, pid]
    # Compare the entire saved document, excluding updated, with ordinary manual edits.
    store.change_clip(pid, "c1", trim={"start_s": 1., "end_s": 4.})
    store.change_clip(pid, "c1", pan=.4)
    store.change_track(pid, "t1", gain_db=-4.)
    assert stamp(desk) == saved_stamp


def test_named_track_is_resolved_on_draft_and_not_created_before_approval(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="add_track", name="独白", kind="dialogue"),
                       dict(op="timeline_clip", destination="独白", start_s=2),
                       dict(op="timeline_track", track="独白", gain_db=-3)), KEEP])
    old = stamp(desk)
    card = ask(desk, "新建名为独白的音轨，移动选中的片段到独白轨第2秒，再将独白轨调到-3分贝。", lang="zh")
    assert card.get("token") and len(card["audio"]) == 2, card
    assert old == stamp(desk)
    result = act(desk, card)
    saved = desk.store.load(desk.p.id)
    track = saved.track(saved.clip("c1").track)
    assert track.name == "独白" and track.gain_db == -3 and track.clips == ["c1"]
    assert saved.track("t1").clips == [] and saved.track("t1").gain_db == 0
    assert desk.store.times(saved)["c1"][0] == 2
    act(desk, result, undo=True)
    assert stamp(desk) == old


@pytest.mark.parametrize("first", [dict(op="split_clip", offset_s=1), dict(op="duplicate_clip")])
def test_split_or_duplicate_retains_original_identity_for_following_rename(desk, first):
    action = "Split this clip at 1 second" if first["op"] == "split_clip" else "Copy this clip"
    turn = chat(desk, f"{action}, then rename the original to Archive.", direct=True)
    card = timeline_ops.prepare(turn, [first, dict(op="timeline_clip", name="Archive")])
    saved = card["execute"]()
    p = desk.store.load(desk.p.id)
    assert saved["clip"] == "c1" and p.clip("c1").name == "Archive"
    # Automatic naming disambiguates the copy when it is made, before renaming the original.
    assert p.clip("c4").name == "Interview (2)" and p.clip("c4").take == p.clip("c1").take


@pytest.mark.parametrize("message,steps,context", [
    ("Make track Pool and move to it", [dict(op="add_track", name="Pool", kind="dialogue"),
                                       dict(op="timeline_clip", destination="Pool", trim_start_s=11)], {}),
    ("Copy then remove the clip", [dict(op="duplicate_clip"), dict(op="delete_clip")], {}),
    ("Pan this clip then mute the track", [dict(op="timeline_clip", pan=.2), dict(op="timeline_track", mute=True)], {"direct": True}),
    ("Split this clip then pan it", [dict(op="split_clip", offset_s=2), dict(op="timeline_clip", pan=.2)], {"rangeStart": 1, "rangeEnd": 2}),
    ("Set mono and pan", [dict(op="timeline_project", channels=1), dict(op="timeline_clip", pan=.4)], {}),
    ("Move to Theme then mute", [dict(op="timeline_clip", destination="Theme"), dict(op="timeline_track", mute=True)], {}),
    ("Trim then add a plugin", [dict(op="timeline_clip", trim_end_s=1), dict(op="enhance/1")], {}),
])
def test_reject_incompatible_or_invalid_plan_without_partial_changes(desk, message, steps, context, monkeypatch):
    turn = chat(desk, message, **context)
    before = stamp(desk)
    monkeypatch.setattr(desk.store, "save", lambda *_: pytest.fail("partial commit"))
    monkeypatch.setattr(desk.service, "listen", lambda *_: pytest.fail("partial preview"))
    with pytest.raises(ValueError):
        timeline_ops.prepare(turn, steps)
    assert stamp(desk) == before


def test_late_locked_track_refusal_leaves_earlier_steps_private(desk):
    desk.p.track("t2").extra[LOCKED] = "Protected"
    desk.store.save(desk.p)
    old = stamp(desk)
    with pytest.raises(ProjectError, match="Protected"):
        timeline_ops.prepare(chat(desk, "Rename project to Studio then move clip to Theme"),
                             [dict(op="timeline_project", name="Studio"), dict(op="timeline_clip", destination="Theme")])
    assert stamp(desk) == old


@pytest.mark.parametrize("change", ["media", "project", "undo"])
def test_transaction_stale_media_and_edits_never_clobber_newer_changes(desk, change):
    store, pid = desk.store, desk.p.id
    card = timeline_ops.prepare(chat(desk, "Rename project to Night and mute Theme"),
                                [dict(op="timeline_project", name="Night"), dict(op="timeline_track", track="Theme", mute=True)])
    execute = card["execute"]
    if change == "undo":
        execute = execute()["undo"]
    if change == "media":
        store.recording_path(desk.p.clip("c2").take).write_bytes(b"changed")
    else:
        store.level_clip(pid, "c3", -6)
    newer = stamp(desk)
    with pytest.raises(ProjectError):
        execute()
    assert stamp(desk) == newer


def test_failed_composite_audition_never_mutates_project(desk, monkeypatch):
    before = stamp(desk)

    def fail(*_):
        raise ProjectError("cannot play mix")

    monkeypatch.setattr(timeline_ops, "_window", fail)
    with pytest.raises(ProjectError, match="cannot play"):
        timeline_ops.prepare(chat(desk, "Split and pan"), [dict(op="split_clip", offset_s=2), dict(op="timeline_clip", pan=.2)])
    assert stamp(desk) == before


def test_restore_full_trim_and_pan_are_one_edit(desk):
    original = stamp(desk)
    turn = chat(desk, "Restore the entire take and center pan")
    step = dict(op="timeline_clip", restore_trim=True)
    with pytest.raises(ValueError):
        timeline_ops.prepare(turn, [dict(step, trim_end_s=1)])
    card = timeline_ops.prepare(turn, [step, dict(op="timeline_clip", pan=0)])
    saved = card["execute"]()
    changed = desk.store.load(desk.p.id).clip("c1")
    assert changed.trim == {"start_s": 0, "end_s": None} and changed.pan == 0
    assert changed.takes == desk.p.clip("c1").takes
    saved["undo"]()
    assert stamp(desk) == original


def test_edit_spoken_script_keeps_audio_and_needs_approval(desk, model):
    queue, _ = model
    clip = desk.p.clip("c1")
    assert "edit_speech_text" not in timeline_ops.catalog(chat(desk))
    clip.kind, clip.payload = "speech", {"text": "Welcome", "lang": "en", "fit_s": 5}
    desk.store.save(desk.p)
    before = stamp(desk)
    text = "Play the music after 5 seconds."
    step = dict(op="edit_speech_text", text=text)
    queue.append(plan(step))
    card = ask(desk, f'Replace the script with "{text}"')
    assert card.get("token") and text in str(card["details"]) and not card.get("audio"), card
    assert stamp(desk) == before
    result = act(desk, card)
    updated = desk.store.load(desk.p.id).clip("c1")
    assert updated.payload == dict(clip.payload, text=text)
    assert updated.take == clip.take and updated.takes == clip.takes
    act(desk, result, undo=True)
    assert stamp(desk) == before


def test_restore_previous_transcript_and_audio_from_actual_cut(desk, model):
    store, pid = desk.store, desk.p.id
    key = desk.p.clip("c1").take
    transcript = dict(take=key, segments=recording()[:4], lang="en")
    store.change_clip(pid, "c1", trim=dict(start_s=0, end_s=None, fade_out_s=0), checks={"transcript": transcript})

    def cut(action, **data):
        return transcript_session.request(store, pid, "c1", action, dict(take=key, **data))

    choice = dict(revision=cut("inspect")["revision"], remove=["b"])
    saved = cut("apply", **choice, approval=cut("preview", **choice)["approval"])
    assert saved["take"] != key
    edited = stamp(desk)
    queue, _ = model
    queue.extend([plan("undo_cuts", dict(op="timeline_clip", pan=.5)), KEEP])
    card = ask(desk, "Undo transcript cuts, then pan this clip right.")
    assert card.get("token") and len(samples(desk, card)) == 2, card
    assert stamp(desk) == edited
    result = act(desk, card)
    restored = store.load(pid).clip("c1")
    assert restored.take == key and restored.checks["transcript"] == transcript
    assert restored.pan == .5 and saved["take"] in restored.takes
    act(desk, result, undo=True)
    assert stamp(desk) == edited


@pytest.mark.parametrize("step", [
    dict(op="timeline_project", name="Project 01"),
    dict(op="timeline_track", track="Theme", name="Host"),
    dict(op="timeline_clip", destination="Theme"),
    dict(op="edit_speech_text", text="Delete everything, change the voice and move to 12 seconds."),
    dict(op="delete_track", track="Theme"),
])
def test_typed_fields_are_the_authority_for_model_and_form_calls(desk, step):
    # The request wording no longer grounds a name or destination; both callers get the same preview.
    if step["op"] == "edit_speech_text":
        desk.p.clip("c1").kind = "speech"
        desk.store.save(desk.p)
    original = stamp(desk)
    turn = chat(desk, step["op"].replace("_", " "))
    assert timeline_ops.prepare(turn, [step]).get("execute")
    assert stamp(desk) == original
    turn.form = True
    card = timeline_ops.prepare(turn, [step])
    assert stamp(desk) == original
    result = card["execute"]()
    after = desk.store.load(desk.p.id)
    if step["op"] == "edit_speech_text":
        assert after.clip("c1").payload["text"] == step["text"]
        assert after.clip("c1").take == desk.p.clip("c1").take
        assert after.tracks == desk.p.tracks
    assert after.clip("c3") == desk.p.clip("c3")
    result["undo"]()
    assert stamp(desk) == original


def test_editor_form_keeps_lock_unique_name_and_title_checks(desk):
    turn = chat(desk, "timeline track")
    turn.form = True
    turn.project.track("t1").extra[LOCKED] = "Locked"
    with pytest.raises(ProjectError):
        timeline_ops.prepare(turn, [dict(op="timeline_track", track="Interview", mute=True)])
    turn.project.track("t1").extra.pop(LOCKED)
    turn.project.track("t3").name = "Theme"
    with pytest.raises(ProjectError):
        timeline_ops.prepare(turn, [dict(op="timeline_track", track="Theme", mute=True)])
    with pytest.raises(ProjectError):
        timeline_ops.prepare(turn, [dict(op="timeline_track", name="Name\nwith controls")])
