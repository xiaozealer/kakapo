"""A scripted local model plans. Temporary workers, the mixer, review and approvals are real."""
import json
from collections import deque

import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation import harness
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_conversation_dialogue import local as local

# A refused call returns to the model, which may try again a bounded number of times.
TRIES = 1 + harness.MAX_FAILURES


def plan(*steps):
    return dict(kind="tool", name="plan", arguments=dict(steps=[dict(op=s) if isinstance(s, str) else s for s in steps]))


KEEP = dict(kind="reply", text="Keep for listening.")


@pytest.fixture
def model(desk, sfx, monkeypatch):
    log = []
    queue = deque()

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        log.append((frame, schema))
        # A script ending in a rejected proposal models an assistant that
        # asks the user. Still log the retry, and never invent another edit.
        if not queue and (frame.get("rejected") or [{}])[-1].get("status") == "refused":
            failure = frame["rejected"][-1]
            assert failure["nothing_ran"] and failure["reason"]
            return dict(kind="clarify", text=failure["reason"])
        assert queue, frame
        return queue.popleft()

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", turn)
    return queue, log


@pytest.mark.parametrize("key, value", [("gain_change_db", -2), ("gain_db", -5), ("pan", .2)])
def test_clean_control_comparison_keeps_the_draft_without_a_second_inference(desk, model, key, value):
    queue, log = model
    queue.append(plan({"op": "timeline_clip", key: value}))
    before = stamp(desk)
    card = ask(desk, "Move the clip slightly right." if key == "pan" else "Make this clip softer.")
    assert len(log) == 1 and len(card["audio"]) == 2
    assert stamp(desk) == before and "control_pair" not in card
    saved = act(desk, card)
    clip = desk.store.load(desk.p.id).clip("c1")
    assert (clip.pan if key == "pan" else clip.gain_db) == value
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("field", ["gain_db", "gain_change_db"])
def test_mixer_limiter_is_disclosed_on_the_draft_without_a_second_inference(desk, model, field):
    before = stamp(desk)
    queue, log = model
    step = {"op": "timeline_track", "track": "Theme", field: 24}
    queue.append(plan(step))
    card = ask(desk, "Raise the Theme track substantially.", clip=None)
    assert len(log) == 1 and card["token"] and stamp(desk) == before
    assert "limiter" in card["details"][-1] and "control_check" not in card
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).track("t2").gain_db == 24
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_equal_excerpts_disclose_the_limit_without_reinterpreting_a_muted_track(desk, model, lang):
    desk.store.change_track(desk.p.id, "t2", mute=True)
    before = stamp(desk)
    queue, log = model
    queue.append(plan(dict(op="timeline_track", track="Theme", gain_change_db=-2)))
    card = ask(desk, "Lower the Theme track by 2 dB.", clip=None, lang=lang)
    assert len(log) == 1 and stamp(desk) == before
    assert ("no difference" if lang == "en" else "差别") in card["details"][-1]
    saved = act(desk, card)
    track = desk.store.load(desk.p.id).track("t2")
    assert track.gain_db == -2 and track.mute
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_ordinary_chat_drives_composition_and_checked_args(desk, sfx, local):
    queue, log = local
    queue.extend(["plan", "plan", {"steps": ["music/1", "mix", "sfx/1"]}, {"fields": ["mix.pan"]},
                  dict(prompt="Gentle piano", dur_s=3), dict(pan=-.25),
                  dict(prompt="soft knock", dur_s=1, start_s=2), "keep"])
    _, music = desk.store.add_track(desk.p.id, "Bed", "music")
    _, sounds = desk.store.add_track(desk.p.id, "Foley", "effects")
    original = stamp(desk)
    card = ask(desk, "A small piano phrase panned left and a knock near the end.", clip=None)
    assert card.get("token"), card
    preview = act(desk, card)
    assert "review" in log[-1][1] and stamp(desk) == original
    applied = act(desk, preview)
    current = desk.store.load(desk.p.id)
    assert current.track(music.id).clips == ["c4"] and current.track(sounds.id).clips == ["c5"]
    assert current.clip("c4").pan == -.25 and current.clip("c5").kind == "effect"
    assert desk.store.times(current)["c5"][0] == 2
    act(desk, applied, undo=True)
    assert stamp(desk) == original


@pytest.mark.parametrize("step", [
    dict(op="enhance/1", clip="c2"), dict(op="mix", gain_db=True), dict(op="mix", gain_db=-50),
    dict(op="sfx/1", prompt="wind", dur_s=-3),
    dict(op="enhance/1", plugin="remote"), dict(op="mix", gain_db=float("inf")),
    dict(op="convert_voice/1", voice="/tmp/fake.wav"), dict(op="transcribe/1", audio="file:///tmp/a"),
    dict(op="enhance/1", args={"clip": {"step": 4}}), dict(op="shell"),
])
def test_cannot_broaden_authority(desk, model, step):
    queue, log = model
    queue.extend([plan(step), plan(step), dict(kind="reply", text="I cannot do that here.")])
    card = ask(desk, "Clean up this clip.")
    # Refused before anything runs; repeating the same call ends the turn with a limit the model sees.
    assert len(log) == 3 and log[-1][0]["evidence"]["code"] == "turn_limit"
    for refused in log[-1][0]["rejected"]:
        assert refused["status"] in ("invalid", "refused") and refused["nothing_ran"]
    assert "token" not in card and not desk.service.workflow.plans.jobs


def test_range_scoped_tools_are_not_whole_take_tools(desk, model):
    queue, log = model
    queue.extend([*[plan("enhance/1")] * 2, dict(kind="reply", text="Only range tools apply here.")])
    context = dict(direct=True, rangeStart=.8, rangeEnd=1.7)
    before = stamp(desk)
    assert "token" not in ask(desk, "make it quieter", **context)
    assert list(log[0][0]["tools"]["plan"]["operations"]) == ["range", "process_audio"]
    queue.append(plan(dict(op="range", effect="level", gain_db=-3)))
    preview = ask(desk, "make it quieter", **context)
    assert preview.get("audio"), preview
    changed = act(desk, preview)
    act(desk, changed, undo=True)
    assert stamp(desk) == before


def test_locked_dirty_and_unselected(desk, model):
    queue, log = model
    p = desk.store.load(desk.p.id)
    p.clip("c1").extra[LOCKED] = True
    desk.store.save(p)
    before = stamp(desk)
    for ctx in ({}, {"dirty": True}, {"clip": None}):
        queue.clear()
        queue.extend([plan("enhance/1")] * TRIES)
        assert "token" not in ask(desk, "fix this", **ctx)
        assert "enhance/1" not in str(log[-1][0]["tools"].get("plan"))
    assert stamp(desk) == before


def test_book_uses_the_same_tool_contract(desk, studio, model):
    queue, log = model
    before = rows(studio)
    queue.append(plan(dict(op="sfx/1", role="ambience", description="Distant surf over a pebble beach")))
    request = book(desk, studio, "Add distant surf to this line")
    assert request.get("token"), request
    assert "score" in log[0][0]["tools"]["plan"]["operations"]
    preview = act(desk, request)
    assert len(preview["audio"]) == 3 and len(log) == 1
    act(desk, act(desk, preview), undo=True)
    assert before == rows(studio)


def test_failed_worker_reports_the_failed_step_and_changes_nothing(desk, model, monkeypatch):
    queue, log = model
    monkeypatch.setenv("TEST_TRANSCRIBE_FAIL", "1")
    queue.append(plan("enhance/1", "transcribe/1"))
    before = stamp(desk)
    failed = act(desk, ask(desk, "clean and transcribe this"), status=409)
    assert "transcribe/1" in failed["detail"] and "TEST_TRANSCRIBE_FAIL" not in json.dumps(failed)
    assert len(log) == 1 and stamp(desk) == before


def test_background_level_only_changes_private_layer(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="sfx/1", prompt="Distant murmurs", dur_s=10, placement="background")),
                  dict(kind="tool", name="level", arguments={"delta_db": -3})])
    before = stamp(desk)
    preview = act(desk, ask(desk, "add some people talking in the background"))
    assert preview["audio"]
    quieter = ask(desk, "make it quieter", previous=preview)
    assert "level" in log[-1][0]["tools"] and "mix" not in log[-1][0]["tools"]["plan"]["operations"]
    assert quieter["audio"] and stamp(desk) == before
    act(desk, preview, status=409)
    saved = act(desk, quieter)
    current = desk.store.load(desk.p.id)
    assert len(desk.service.workflow.plans.jobs) == 1
    assert all(current.clip(cid) == clip for cid, clip in desk.p.clips.items())
    assert current.clip("c4").gain_db < 0
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_batch_lines_use_distinct_takes_and_undo(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="speak/1", text="The gate is open."), dict(op="speak/1", text="走！")), KEEP])
    before = stamp(desk)
    request = ask(desk, 'Read these two game lines "The gate is open." and "走！"', clip=None)
    assert "token" in request, request
    preview = act(desk, request)
    saved = act(desk, preview)
    current = desk.store.load(desk.p.id)
    times = desk.store.times(current)
    assert times["c5"][0] >= sum(times["c4"])
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_model_can_request_a_specific_check_after_an_edit(desk, model):
    queue, log = model
    check = dict(op="review/1", workflow="podcast")
    queue.extend([*[plan(check, "enhance/1")] * 2, dict(kind="reply", text="The check comes after the edit.")])
    before = stamp(desk)
    assert "token" not in ask(desk, "Reduce noise then check podcast quality")
    assert log[-1][0]["evidence"]["code"] == "turn_limit"
    queue.append(plan("enhance/1", check))
    audition = act(desk, ask(desk, "Reduce noise then check podcast quality"))
    assert audition.get("audio") and stamp(desk) == before
    act(desk, act(desk, audition), undo=True)
    assert stamp(desk) == before


def test_transcribe_translate_chain_stays_text_only(desk, model):
    queue, log = model
    queue.extend([plan("transcribe/1", dict(op="translate/1", to="zh")), KEEP])
    project = desk.store.load(desk.p.id)
    project.clip("c1").trim = {}
    desk.store.save(project)
    before = stamp(desk)
    request = ask(desk, "Transcribe this recording and translate its transcript into Mandarin")
    assert request.get("token"), request
    preview = act(desk, request)
    assert "Bilingual preview" in str(preview["details"]) and stamp(desk) == before
    assert len(log) == 1
    saved = act(desk, preview)
    current = desk.store.load(project.id)
    assert set(current.clips) == set(project.clips)
    assert current.clip("c1").take == project.clip("c1").take
    assert current.clip("c1").checks["transcript"]["segments"]
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_repeated_controls_do_not_double_relative_changes(desk, model):
    queue, _ = model
    gain = dict(op="mix", gain_db=-2)
    queue.extend([plan("enhance/1", "transcribe/1", gain, gain), *[plan(gain, dict(gain, gain_db=-8))] * 2,
                  dict(kind="reply", text="Those two levels conflict.")])
    card = ask(desk, "先给这段录音降噪，然后转写，最后把音量降低2分贝。")
    assert str(card["details"]).count("gain_db") == 1
    saved = act(desk, act(desk, card))
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -2
    act(desk, saved, undo=True)
    assert "token" not in ask(desk, "Lower it 2 dB") and not queue


def test_separation_treats_music_as_a_stem_and_keeps_unrelated_music(desk, model):
    queue, _ = model
    queue.append(plan("separate/1"))
    before = stamp(desk)
    request = ask(desk, "Remove music from this recording")
    assert request.get("token"), request
    preview = act(desk, request)
    assert preview.get("audio"), preview
    saved = act(desk, preview)
    current = desk.store.load(desk.p.id)
    assert current.clip("c1").take != desk.p.clip("c1").take
    assert current.clip("c2") == desk.p.clip("c2")
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_read_only_review_runs_without_offering_an_approval(desk, model):
    queue, log = model
    queue.append(plan(dict(op="review/1", workflow="podcast")))
    before = stamp(desk)
    inspected = act(desk, ask(desk, "Check my podcast"))
    assert "token" not in inspected and len(log) == 1
    assert stamp(desk) == before


def test_chat_reconsiders_incompatible_operations_and_offers_completed_steps(desk, local, sfx, monkeypatch):
    queue, log = local
    monkeypatch.setenv("TEST_TRANSCRIBE_FAIL", "1")
    queue.extend(["plan", "plan", {"steps": ["enhance/1", "transcribe/1", "export"]},
                  "chain", {"steps": ["enhance/1", "transcribe/1"]}])
    before = stamp(desk)
    proposal = ask(desk, "Clean this recording then transcribe it. Offer the cleanup alone if ASR fails.")
    assert proposal["action"] == "plan" and "export" not in str(proposal["details"])
    assert "separate approvals" in proposal["intro"]
    assert not desk.service.workflow.plans.jobs
    calls = len(log)
    failed = act(desk, proposal, status=409)
    assert "transcribe/1" in failed["detail"] and "TEST_TRANSCRIBE_FAIL" not in json.dumps(failed)
    # A failed render never asks the model for a host-chosen shorter plan.
    assert len(log) == calls and not queue and stamp(desk) == before


def test_cinematic_shortcut_and_chat_share_the_registered_preview(desk, studio, model, monkeypatch):
    queue, log = model
    ctx = dict(studio.context, enhance="auto", line=None, playheadLine=3)
    before = rows(studio)
    monkeypatch.setattr(Director, "palette", lambda *args: None)
    monkeypatch.setattr(Director, "ask", lambda *a, **kw: {})
    message = "Make this chapter cinematic with music, ambience and synchronized effects."
    shortcut = desk.client.post("/api/assistant", json=dict(message=message, context=ctx, intent="score")).json()
    assert not log and "token" in shortcut and "audio" not in shortcut
    # The layers come from the model's typed call, as the shortcut's preset supplies them.
    queue.append(plan(dict(op="score", music_mood="auto", layers=["music", "ambience", "effects"])))
    chat = book(desk, studio, message, line=None, playheadLine=3)
    assert log[-1][0]["selection"]["default_scope"] == "chapter"
    assert "music_mood" in log[-1][0]["tools"]["plan"]["operations"]["score"]["arguments"]
    for field in ("action", "detail", "details", "confirm"):
        assert shortcut[field] == chat[field]
    draft = act(desk, chat)
    assert len(draft["audio"]) == 3 and "token" in draft
    assert len(log) == 1
    queue.append(dict(kind="tool", name="level", arguments={"delta_db": -3}))
    quieter = book(desk, studio, "Make it quieter", draft, line=None, playheadLine=4)
    assert len(quieter["audio"]) == 3 and "Level change" in quieter["details"][1]
    assert len(log) == 2 and "backing_track" not in log[-1][0]["tools"]["plan"]["operations"]
    act(desk, draft, status=409)
    act(desk, act(desk, quieter), undo=True)
    assert rows(studio) == before


def test_score_tool_accepts_creative_language_without_widening_explicit_layers(desk, studio, model):
    queue, _ = model
    queue.append(plan(dict(op="score", layers=["music"], music_mood="memory")))
    request = book(desk, studio, "Let distant strings evoke the summers of childhood.")
    assert "token" in request and "memory" in request["details"][-1]
    # Repeating a refused call ends tool use; the model sees the limit and answers in words.
    queue.extend([*[plan(dict(op="score", layers=["music"], music_mood="unknown"))] * 2,
                  dict(kind="reply", text="Which mood should the theme have?")])
    assert "token" not in book(desk, studio, "Add a theme.") and not queue


@pytest.mark.parametrize("op, seconds", [("music/1", 60), ("sfx/1", 2)])
def test_standalone_take_plays_entire_applied_artifact_without_previous_tracks(desk, model, op, seconds):
    queue, _ = model
    queue.extend([plan(dict(op=op, prompt="A new sound", dur_s=seconds, start_s=0)), KEEP])
    before = stamp(desk)
    earlier = {clip.take for clip in desk.p.clips.values()}
    preview = act(desk, ask(desk, "Make a new recording", clip=None))
    assert stamp(desk) == before
    player, = preview["audio"]
    assert player["label"] == "Full take"
    assert "mix_check" not in preview and "Solo" in preview["detail"]
    applied = act(desk, preview)
    project = desk.store.load(desk.p.id)
    clip = project.clip(applied["clip"])
    assert clip.take not in earlier and earlier <= {c.take for c in project.clips.values()}
    assert player["url"] == f"/api/artifacts/{clip.take}/audio"
    assert applied["audio"] == [player]
    assert desk.store.take_dur(clip.take) == pytest.approx(seconds, abs=.01)
    act(desk, applied, undo=True)
    assert stamp(desk) == before


def test_composed_mix_keeps_comparison_for_adjusted_generation(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="music/1", prompt="Solo piano", dur_s=2), dict(op="mix", pan=.25)), KEEP])
    preview = act(desk, ask(desk, "Add a piano cue panned right", clip=None))
    assert [p["label"] for p in preview["audio"]] == ["Before", "Preview mix"]
    assert all(p["url"].startswith("/api/assistant/audio/") for p in preview["audio"])


def test_single_task_plays_the_new_take_even_when_an_older_track_is_soloed(desk, sfx):
    from threading import Event

    from kakapo.studio.conversation import tasks

    desk.store.change_track(desk.p.id, "t2", solo=True)
    project = desk.store.load(desk.p.id)
    before = stamp(desk)
    steps = [dict(op="music/1", args=dict(prompt="Guitar solo", dur_s=4, start_s=0))]
    card = tasks._audition(desk.service, project, steps, False, lambda en, zh: en, "add-music", False, Event())
    assert "Another track has Solo enabled" in card["detail"] and stamp(desk) == before
    player, = card["audio"]
    assert player["label"] == "Full take"
    result = card["execute"]()
    saved = desk.store.load(project.id)
    assert saved.track("t2").solo
    assert player["url"] == f"/api/artifacts/{saved.clip(result['clip']).take}/audio"
    result["undo"]()
    assert stamp(desk) == before
