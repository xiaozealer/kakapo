"""A review is a read-only snapshot, separate from planning, permission and take selection."""

import io
import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer import timeline
from kakapo.reviewer.profiles import PROFILES
from kakapo.reviewer.report import Review
from kakapo.studio import projects_api
from kakapo.studio.recording_session import RecordingReview
from kakapo.studio.review_session import Reviewer
from tests.test_projects_api import wav_bytes
from tests.test_review_approach import stems


class Scene:
    def __init__(self, folder):
        self.store = ProjectStore(folder)
        self.pid = self.store.create("Platform five", sample_rate=24000, policy="commercial-safe").id
        self.track = self.store.add_track(self.pid, "Interviews")[1].id
        self.other = self.store.add_track(self.pid, "Ambience", kind="music")[1].id
        self.target = self.clip(200, start=1)
        self.source = self.clip(320, start=0, seconds=3)
        self.anchor = self.clip(400, start=6)
        self.store.save_transcript(self.pid, self.target["clip"], self.target["take"], dict(segments=[
            dict(start=0.02, end=2.0, speaker="A", text="Meet me on platform five."),
            dict(start=2.1, end=3.98, speaker="B", text="The last train leaves at eight."),
        ]))
        self.calls = []
        self.heard = "Meet me on platform five."
        self.service = Reviewer(self.store, SimpleNamespace(
            local_choice=self.choose, refresh=lambda: None, ready=lambda: {"stub"}, pool=SimpleNamespace(run=self.run)))

    def choose(self, op, needs, ready, project):
        assert project.id == self.pid and project.policy == "commercial-safe"
        assert ready == {"stub"}
        self.calls.append(op)
        return SimpleNamespace(plugin=SimpleNamespace(using=lambda _: SimpleNamespace(id=op + "/stub")), variant=None)

    def run(self, plugin, op, items):
        assert plugin.id == op + "/stub"
        values = []
        for n, obj in enumerate(items):
            assert "audio" in obj
            fields = {
                "transcribe/1": dict(segments=[dict(start=0, end=2, text=self.heard if n == 0 else "Meet me tomorrow.")]),
                "emotion/1": dict(scores=dict(happy=0.911 if n == 0 else 0.1, sad=0.02)),
                "embed_speaker/1": dict(vector=[1.0, 0.0] if n == 0 else [0.0, 1.0]),
                "score_quality/1": dict(score=3.8, flags=[]),
            }[op]
            values.append(dict(key=obj["key"], ok=True, **fields))
        return {"items": values}

    def clip(self, freq, *, start, seconds=4, track=None, gain=0.1):
        x = np.sin(2 * np.pi * freq * np.arange(int(24000 * seconds)) / 24000) * gain
        if freq == 200:
            x[24000 * 2:] *= 0.19
        b = io.BytesIO()
        sf.write(b, x, 24000, format="WAV", subtype="PCM_24")
        key = self.store.artifacts.put_bytes(b.getvalue(), "wav")
        c = self.store.add_clip(self.pid, track or self.track, [key], start_s=start, name=f"Tone {freq}")[1]
        return dict(clip=c.id, take=key)

    def request(self, workflow, *, intent=None, target=None, **kw):
        return dict(contract="review/1", revision=self.service.choices(self.pid)["revision"], workflow=workflow,
                    target=target or self.target, intent=intent or {}, **kw)

    def check(self, workflow, **kw):
        request = self.request(workflow, **kw)
        before = self.store.load(self.pid).to_dict()
        keys = set(self.store.artifacts.keys())
        report = self.service.request(self.pid, request)
        assert before == self.store.load(self.pid).to_dict()
        assert keys == set(self.store.artifacts.keys())
        assert report["contract"] == "review/1" and report["workflow"] == workflow
        assert "audio" not in report["target"]
        assert set(report["checked"]) == report["evidence"].keys()
        assert set(report["checked"]).isdisjoint(report["missing"])
        assert report["recommendation"] in {"accept", "repair", "regenerate", "ask"}
        assert "file://" not in json.dumps(report, allow_nan=False)
        for f in report["findings"]:
            assert f["check"] and f["message"] and f["action"]
            assert f["at_s"] is None or 0 <= f["at_s"] <= report["target"]["seconds"]
        return report


@pytest.fixture
def scene(tmp_path):
    return Scene(tmp_path)


def codes(report):
    return {row["code"] for row in report["findings"]}


@pytest.mark.parametrize("before, after, expected", [
    (.45, .71, None), (.72, .48, "farther_from_voice"), (.77, .21, "voice"), (.50, .52, "uncertain"),
])
def test_conversion_compares_same_anchor_on_both_sides_in_one_pass(scene, before, after, expected):
    def run(plugin, op, items):
        if op != "embed_speaker/1":
            return scene.run(plugin, op, items)
        assert len(items) == 3
        return dict(items=[dict(key=item["key"], ok=True, vector=[s, (1 - s ** 2) ** .5])
                           for s, item in zip((after, 1., before), items, strict=True)])

    scene.service.executor.pool.run = run
    result = scene.check("voice_conversion", source=scene.source, reference=scene.anchor)
    assert scene.calls.count("embed_speaker/1") == 1
    assert result["evidence"]["quality"]["score"] == result["evidence"]["quality"]["source"] == 3.8
    assert result["evidence"]["voice_change"] == pytest.approx(dict(before=before, after=after, delta=after - before))
    assert result["evidence"]["speaker"]["similarity"] == pytest.approx(after)
    assert bool("voice_change" in result["uncertain"]) == (expected == "uncertain")
    checks = [f for f in result["findings"] if f["check"] in ("speaker", "voice_change")]
    assert [f["code"] for f in checks] == ([] if expected in (None, "uncertain") else [expected])
    assert all(f["action"] == "ask" for f in checks)


def test_conversion_does_not_compare_against_its_own_source_or_overlong_input(scene):
    for source, reason in [(scene.anchor, "independent_reference"),
                           (scene.clip(700, start=0, seconds=30.1), "shorter_clip_needed")]:
        result = scene.check("voice_conversion", source=source, reference=scene.anchor)
        assert result["missing"]["voice_change"] == reason
        assert "voice_change" not in result["evidence"] and "speaker" in result["evidence"]
        assert "farther_from_voice" not in codes(result)


@pytest.mark.parametrize(("workflow", "issue"), [
    ("audiobook", "voice"), ("game_dialogue", "delivery"), ("voice_clone", "voice"),
    ("voiceover", "missing_terms"), ("commercial", "overrun"), ("voice_conversion", "content_changed"),
])
def test_intended_voice_script_performance_and_duration(scene, workflow, issue):
    intent = dict(script="Meet me on platform five.", duration_s=3.9, mood="sad", min_rate=115)
    if workflow in {"voiceover", "commercial"}:
        intent["terms"] = ["Orchard Transit"]
    kw = dict(source=scene.source) if workflow in {"voice_conversion","audiobook","game_dialogue"} else {}
    report = scene.check(workflow, intent=intent, reference=scene.anchor, **kw)
    assert {issue, "slow", "voice", "delivery"} <= codes(report)
    assert report["models"]["transcribe/1"].endswith("/stub")
    assert report["uncertain"]
    assert report["evidence"]["transcript"]["differences"] == []
    assert ("continuity" in report["checked"]) == (workflow in {"audiobook", "game_dialogue"})


def test_design_brief_keeps_creative_judgment_open(scene):
    report = scene.check("voice_design", intent={"brief": "Hint of an older broadcaster", "script": scene.heard})
    assert report["evidence"]["quality"]["score"] == 3.8
    assert "brief" in report["uncertain"] and report["recommendation"] == "ask"
    assert scene.calls == ["transcribe/1", "score_quality/1"]


@pytest.mark.parametrize("workflow", ["recording", "podcast", "diarization", "transcription", "transcript_edit"])
def test_seconds_labels_and_balance_or_saved_words(scene, workflow):
    report = scene.check(workflow, intent=dict(speakers=3) if workflow == "diarization" else {})
    if workflow in {"transcript_edit", "transcription"}:
        assert "words" in codes(report)
    else:
        assert "balance" in report["checked"] and "quiet" in codes(report)
        assert scene.calls == []
    if workflow == "diarization":
        assert "speaker_count" in codes(report)
        assert "attribution" in report["uncertain"]
    if workflow == "transcript_edit":
        assert report["missing"]["joins"] == "edit_map_needed"
    if workflow == "podcast":
        assert report["missing"]["masking"] == "mix_needed"


def test_cleanup_compares_content_without_changing_signal(scene):
    report = scene.check("cleanup", source=scene.source)
    assert report["evidence"]["preservation"]["differences"]
    assert "words" in codes(report)
    assert "hum" in report["checked"] and "artifacts" in report["checked"]
    assert "quality" in report["checked"]
    assert "embed_speaker/1" not in scene.calls


def test_separation_stem_must_align_with_original(scene):
    report = scene.check("separation", source=scene.source)
    assert codes(report) == {"stem_alignment"}
    assert report["evidence"]["alignment"] == {"start_delta_s": 1.0, "length_delta_s": 1.0}
    assert "isolation" in report["uncertain"]
    assert scene.calls == []


def test_dub_and_intermediate_translation(scene):
    intent = dict(source_text="Train 812 at 19:00", translation="列车 821 于 19:00 到达", terms=["杭州"])
    report = scene.check("translation", intent=intent)
    assert codes(report) == {"numbers", "missing_terms"} and scene.calls == []
    assert report["checked"] == ["translation", "terms"]
    assert "meaning" in report["uncertain"]
    scene.heard = intent["translation"]
    dub = scene.check("dubbing", source=scene.source, reference=scene.anchor, intent=intent)
    assert {"off_cue", "numbers", "missing_terms", "overrun", "voice"} <= codes(dub)
    assert "words" not in codes(dub)
    assert "acting" in dub["uncertain"]


def test_dub_cannot_check_different_words_for_numbers_and_recognition(scene):
    scene.heard = "Gate 99"
    intent = dict(source_text="出口 42", translation="Gate 42", script=scene.heard)
    with pytest.raises(ProjectError, match="one target script"):
        scene.check("dubbing", intent=intent)
    assert not scene.calls
    same = dict(intent, script="Gate 42")
    assert "words" in codes(scene.check("dubbing", intent=same))
    assert "words" in codes(scene.check("dubbing", intent=dict(same, translation=None)))


@pytest.mark.parametrize("nested", [True, False])
def test_validation_errors_never_echo_unknown_field_names(scene, nested):
    private_key = "/Users/example/Private Script/episode.wav"
    fields = {private_key: "private memo"}
    request = scene.request("recording")
    (request["intent"] if nested else request).update(fields)
    with pytest.raises(ProjectError) as err:
        scene.service.request(scene.pid, request)
    assert private_key not in str(err.value) and "private memo" not in str(err.value)
    assert not scene.calls


def test_level_scanner_cannot_clear_an_unchecked_click(scene):
    # Two speakers at matching levels with one digital discontinuity between turns.
    rate = 24000
    x = 0.1 * np.sin(2 * np.pi * 250 * np.arange(6 * rate) / rate)
    x[3 * rate] += 0.42
    buf = io.BytesIO()
    sf.write(buf, x, rate, format="WAV", subtype="PCM_24")
    key = scene.store.artifacts.put_bytes(buf.getvalue(), "wav")
    clip = scene.store.add_clip(scene.pid, scene.track, [key], start_s=12)[1]
    rows = [dict(start=0.1, end=2.9, speaker="A"), dict(start=3.1, end=5.9, speaker="B")]
    scene.store.save_transcript(scene.pid, clip.id, key, dict(segments=rows))
    result = RecordingReview(scene.store).request(scene.pid, clip.id, "inspect", dict(take=key))
    compact = result["review"]
    assert not result["issues"]
    assert compact["recommendation"] == "ask"
    assert compact["missing"] == {"artifacts": "output_review_needed"}
    assert set(PROFILES["recording"].checks) == set(compact["checked"]) | compact["missing"].keys()
    full = scene.check("recording", target=dict(clip=clip.id, take=key))
    assert "artifacts" in full["checked"] and codes(full) == {"click"}
    assert full["findings"][0]["at_s"] == pytest.approx(3.0)
    assert not scene.calls


def test_do_not_offer_gain_changes_or_count_speakers_from_damaged_timing(scene):
    rows = [
        dict(start=0.02, end=2.0, speaker="A"),
        dict(start=2.1, end=3.98, speaker="B"),
        dict(start=4.1, end=30, speaker="C"),
    ]
    scene.store.save_transcript(scene.pid, scene.target["clip"], scene.target["take"], dict(segments=rows))
    for workflow in ("recording", "diarization"):
        report = scene.check(workflow)
        assert "invalid_times" in codes(report) and "quiet" not in codes(report)
        assert report["evidence"]["segments"]["invalid"] == 1
        assert report["missing"]["balance"] == "invalid"
        if workflow == "diarization":
            assert report["missing"]["speakers"] == "invalid"
    assert not scene.calls


def test_trim_excludes_valid_later_turns_without_hiding_a_missing_speaker_count(scene):
    scene.store.trim_clip(scene.pid, scene.target["clip"], 0, 2)
    report = scene.check("diarization", intent={"speakers": 1})
    assert report["evidence"]["segments"] == dict(rows=1, invalid=0, partial=0)
    assert report["evidence"]["speakers"]["count"] == 1
    assert "invalid_times" not in codes(report)
    empty = scene.check("diarization", target=scene.anchor, intent={"speakers": 1})
    assert empty["missing"]["speakers"] == "transcript_needed"
    assert not scene.calls


@pytest.mark.parametrize(("second", "unassigned"), [("Guest ", 0), ("　Guest", 0), (" OTHER ", 1)])
def test_label_whitespace_cannot_create_a_second_speaker_or_a_gain_proposal(scene, second, unassigned):
    rows = [dict(start=0.02, end=2, speaker="Guest"), dict(start=2.1, end=3.98, speaker=second)]
    cid, key = scene.target["clip"], scene.target["take"]
    scene.store.save_transcript(scene.pid, cid, key, dict(segments=rows))
    report = scene.check("diarization", intent={"speakers": 2})
    assert report["evidence"]["speakers"] == dict(count=1, expected=2, unassigned=unassigned)
    assert "speaker_count" in codes(report) and "quiet" not in codes(report)
    assert ("unassigned" in codes(report)) == bool(unassigned)
    compact = RecordingReview(scene.store).request(scene.pid, cid, "inspect", dict(take=key))
    assert compact["speakers"] == "insufficient" and compact["ticket"] is None
    assert scene.store.load(scene.pid).clip(cid).checks["transcript"]["segments"] == rows


@pytest.mark.parametrize("workflow", ["music", "sfx", "drama"])
def test_cue_and_position_never_score_speech_or_rank_aesthetics(scene, workflow):
    report = scene.check(workflow, intent={"cue_s": 1.4, "side": "left", "duration_s": 2.5})
    assert {"off_cue", "position", "overrun"} <= codes(report)
    assert report["uncertain"] and not scene.calls
    assert "approach" not in report["checked"] and "approach" not in report["missing"]
    assert not {"timing", "transcript", "artifacts", "speaker", "emotion"}.intersection(report["checked"])


def walking(scene, path, *, gap=.2):
    handles = []
    for stem, track in zip(stems(path, gap=gap), (scene.other, scene.track), strict=True):
        key = scene.store.artifacts.put_bytes(stem.read_bytes(), "wav")
        clip = scene.store.add_clip(scene.pid, track, [key], start_s=14, name=stem.name)[1]
        handles.append(dict(clip=clip.id, take=key))
    return dict(target=handles[0], source=handles[1], intent=dict(cue_s=14.4, approach_from="left"))


@pytest.mark.parametrize("gap, fault", [(.2, None), (.02, "approach_late"), (.88, "approach_early")])
def test_footsteps_timed_to_speech_replay_the_actual_timeline(scene, tmp_path, gap, fault):
    pair = walking(scene, tmp_path, gap=gap)
    result = scene.check("sfx", **pair)
    proof = result["evidence"]["approach"]
    assert proof["gap_s"] == pytest.approx(gap, abs=.015)
    assert len(proof["contacts"]) == 8 and not result["missing"]
    assert codes(result) == ({fault} if fault else set())
    assert result["uncertain"] == {"relevance": "listen_in_context"} and not scene.calls
    reply = proof["speech_s"]
    req = dict(scene.request("sfx", **pair), role="context", at_s=reply)
    excerpt = scene.service.request(scene.pid, req, audition=True)
    audio, rate = sf.read(io.BytesIO(excerpt))
    full = mixdown.mix(scene.store.load(scene.pid), scene.store.artifacts)
    np.testing.assert_allclose(audio, full.audio[round(rate * (14 + reply - 2)):], atol=.00004)
    with pytest.raises(ProjectError, match="time in this recording"):
        scene.service.request(scene.pid, dict(req, at_s=14 + reply), audition=True)
    scene.store.change_track(scene.pid, scene.other, mute=True)
    with pytest.raises(ProjectError, match="changed"):
        scene.service.request(scene.pid, req, audition=True)


@pytest.mark.parametrize("edit, reason", [
    ("mute", "playing_stems_needed"), ("trim", "unaltered_stems_needed"), ("pan", "unaltered_stems_needed"),
    ("mono", "unaltered_stems_needed"), ("offset", "matching_clocks_needed"), ("absent", "reply_needed"),
    ("history", "playing_stems_needed"),
])
def test_moving_sounds_need_current_aligned_stems(scene, tmp_path, edit, reason):
    pair = walking(scene, tmp_path)
    speech, fx = pair["source"]["clip"], pair["target"]["clip"]
    if edit == "mute":
        scene.store.change_track(scene.pid, scene.track, mute=True)
    if edit == "trim":
        scene.store.trim_clip(scene.pid, speech, start_s=.1, end_s=4)
    if edit == "pan":
        scene.store.change_clip(scene.pid, fx, pan=-.4)
    if edit == "mono":
        project = scene.store.load(scene.pid)
        project.channels = 1
        scene.store.save(project)
    if edit == "offset":
        scene.store.move_clip(scene.pid, speech, start_s=14.2)
    if edit == "absent":
        pair.pop("source")
    if edit == "history":
        project = scene.store.load(scene.pid)
        project.clip(speech).takes.insert(0, scene.anchor["take"])
        scene.store.save(project)
    report = scene.check("sfx", **pair)
    assert report["missing"]["approach"] == reason
    assert "approach" not in report["evidence"]
    with pytest.raises(ProjectError, match="aligned footsteps"):
        scene.service.request(scene.pid, dict(scene.request("sfx", **pair), role="context"), audition=True)


def test_footsteps_requires_one_explicit_motion_request(scene):
    with pytest.raises(ProjectError, match="cannot check"):
        scene.check("music", source=scene.source, intent=dict(approach_from="right"))
    with pytest.raises(ProjectError, match="fixed position"):
        scene.check("sfx", source=scene.source, intent=dict(side="left", approach_from="right"))
    with pytest.raises(ProjectError, match="compare a source"):
        scene.check("sfx", source=scene.source)
    with pytest.raises(ProjectError, match="Choose the output"):
        scene.service.request(scene.pid, dict(scene.request("sfx"), role="context"), audition=True)


def test_mastering_runs_the_export_mixer_and_sees_muting(scene):
    music = scene.clip(425, start=0, seconds=10, track=scene.other, gain=0.58)
    report = scene.check("mastering", target={"mix": True}, intent=dict(target_lufs=-30.0))
    assert "masked_dialogue" in codes(report)
    assert {"mix", "masking", "stereo", "signal", "duration"} <= set(report["checked"])
    assert report["target"]["seconds"] == 10 and not scene.calls
    scene.store.change_track(scene.pid, scene.other, mute=True)
    assert music["take"] in set(scene.store.artifacts.keys())
    new = scene.check("mastering", target={"mix": True})
    assert "masked_dialogue" not in codes(new)
    assert "masking" in new["missing"]


def test_streamed_mix_and_excerpt_keep_the_original_clock(scene, monkeypatch):
    from kakapo.studio import review_media

    expected = scene.check("mastering", target={"mix":True})
    monkeypatch.setattr(review_media, "MAX_FRAMES", 12000)
    got = scene.check("mastering", target={"mix":True})
    assert expected == got
    payload = scene.request("mastering", target={"mix":True})
    monkeypatch.setattr(review_media.mix_stream, "render", lambda *_: pytest.fail("rendered full episode"))
    result = scene.service.request(scene.pid, dict(payload, at_s=5.25), audition=True)
    assert sf.info(io.BytesIO(result)).duration == pytest.approx(6.75)


def test_limiting_is_auditionable_on_the_same_frame_in_short_and_streamed_mixes(scene, monkeypatch):
    from kakapo.studio import review_media

    # The loudest peak occurs beyond the first stream block and below the
    # maximum of a clipped PCM waveform after the export limiter.
    scene.store.change_clip(scene.pid, scene.anchor["clip"], gain_db=24, pan=1)
    project = scene.store.load(scene.pid)
    raw = mixdown.mix(project, scene.store.artifacts, apply_limit=False)
    limited = mixdown.mix(project, scene.store.artifacts)
    assert np.max(np.abs(limited.audio)) <= mixdown.CEILING + 1e-6
    peak_at = np.argmax(np.max(np.abs(raw.audio), axis=1)) / project.sample_rate
    expected = scene.check("mastering", target={"mix": True})
    assert expected["uncertain"]["mix"] == "listen_in_context"
    assert expected["evidence"]["mix"]["peak_before_limit"] == raw.peak_before_limit
    finding, = [f for f in expected["findings"] if f["code"] == "heavy_limiting"]
    assert finding["at_s"] == peak_at and peak_at >= 6 and finding["action"] == "ask"
    assert finding["evidence"]["minimum_reduction_db"] == pytest.approx(
        20 * np.log10(raw.peak_before_limit / mixdown.CEILING))
    monkeypatch.setattr(review_media, "MAX_FRAMES", 12000)
    assert scene.check("mastering", target={"mix": True}) == expected
    scene.store.change_clip(scene.pid, scene.anchor["clip"], gain_db=18)
    mild = scene.check("mastering", target={"mix": True})
    assert 0 < mild["evidence"]["mix"]["minimum_reduction_db"] < 6
    assert "heavy_limiting" not in codes(mild)


def test_panning_a_single_sided_source_to_silence_cannot_pass_a_center_check(scene):
    samples = np.sin(2 * np.pi * 400 * np.arange(48000) / 24000) * 0.2
    buf = io.BytesIO()
    sf.write(buf, np.column_stack((samples, np.zeros_like(samples))), 24000, format="WAV")
    key = scene.store.artifacts.put_bytes(buf.getvalue(), "wav")
    _, clip = scene.store.add_clip(scene.pid, scene.other, [key], start_s=1.5)
    scene.store.change_clip(scene.pid, clip.id, pan=1)
    report = scene.check("sfx", target=dict(clip=clip.id, take=key), intent=dict(side="center"))
    assert "silent_after_pan" in codes(report) and report["recommendation"] == "repair"
    assert report["missing"]["stereo"] == "audible_signal_needed"
    assert "stereo" not in report["evidence"]
    mix = scene.check("mastering", target=dict(mix=True))
    finding, = [f for f in mix["findings"] if f["code"] == "silent_after_pan"]
    assert finding["at_s"] == 1.5 and finding["evidence"]["clip"] == clip.id
    assert mix["uncertain"]["mix"] == "listen_in_context"
    scene.store.change_track(scene.pid, scene.other, mute=True)
    assert "silent_after_pan" not in codes(scene.check("mastering", target=dict(mix=True)))


@pytest.mark.parametrize(("channels", "warning"), [(1, "mono_cancellation"), (2, "phase")])
def test_local_phase_loss_can_hide_in_a_positive_episode_average(scene, channels, warning):
    time = np.arange(6 * 24000) / 24000
    samples = 0.2 * np.sin(2 * np.pi * 400 * time)
    right = np.where((time >= 2.4) & (time < 4), -samples, samples)
    buf = io.BytesIO()
    sf.write(buf, np.column_stack((samples, right)), 24000, format="WAV", subtype="PCM_24")
    key = scene.store.artifacts.put_bytes(buf.getvalue(), "wav")
    _, clip = scene.store.add_clip(scene.pid, scene.other, [key], start_s=0.4)
    scene.store.change_track(scene.pid, scene.track, mute=True)
    scene.store.change(scene.pid, channels=channels)
    scene.store.trim_clip(scene.pid, clip.id, 0.8, 5.6)
    result = scene.check("mastering", target=dict(mix=True))
    finding, = [f for f in result["findings"] if f["code"] == warning]
    assert finding["at_s"] == pytest.approx(2) and finding["action"] == "ask"
    if channels == 2:
        assert result["evidence"]["stereo"]["correlation"] > 0
    # Leaving a single inverted window should not trigger sustained loss.
    scene.store.trim_clip(scene.pid, clip.id, 0.8, 2.8)
    assert warning not in codes(scene.check("mastering", target=dict(mix=True)))


@pytest.mark.parametrize("polarity", [-1, 1])
def test_mono_fold_checks_for_severe_channel_cancellation(tmp_path, polarity):
    path = tmp_path / "pair.wav"
    samples = np.sin(2 * np.pi * 400 * np.arange(48000) / 24000) * 0.2
    sf.write(path, np.column_stack((samples, polarity * samples)), 24000)
    review = Review("sfx", {})
    timeline.stereo(review, path, "center", channels=1)
    assert review.missing["stereo"] == "stereo_output_needed"
    assert ("mono_cancellation" in codes(review.result())) == (polarity < 0)


def test_unavailable_checks_do_not_create_a_clean_pass(scene):
    service = Reviewer(scene.store)
    report = service.request(scene.pid, scene.request("audiobook", intent={"script": "One two three four."}))
    assert report["recommendation"] == "ask" and "transcribe/1" in report["missing"]
    assert "artifacts" in report["checked"] and "speaker" in report["missing"]


def test_truncated_worker_outputs_cannot_adjudicate_an_entire_line(scene):
    run = scene.service.executor.pool.run

    def partial(plugin, op, items):
        result = run(plugin, op, items)
        # In either a take or its reference, truncation invalidates a comparison.
        result["items"][-1]["flags"] = ["truncated"]
        return result

    scene.service.executor.pool.run = partial
    intent = dict(script="Meet me on platform five. The last train leaves at eight.", mood="sad")
    report = scene.check("voice_clone", reference=scene.anchor, intent=intent)
    for op in ("transcribe/1", "embed_speaker/1", "emotion/1"):
        assert report["missing"][op] == "shorter_clip_needed"
    assert not {"words", "voice", "delivery"}.intersection(codes(report))
    assert not {"transcript", "speaker", "emotion"}.intersection(report["checked"])
    assert report["uncertain"]["quality"] == "partial_score"
    assert {"artifacts", "quality"}.issubset(report["checked"])


@pytest.mark.parametrize("patch", [
    {"workflow": "other"}, {"contract": "review/0"}, {"remote": True}, {"target": {"path": "/tmp/audio.wav"}},
    {"intent": {"script": " "}}, {"intent": {"cue_s": 0}}, {"target": {"mix": True}}, {"intent": {"duration_s": True}},
    {"intent": {"duration_s": -2}}, {"intent": {"duration_s": float("nan")}}, {"intent": {"script": "a" * 8192}},
    {"intent": {"whisper": "yes"}}, {"source": {"clip": "fake", "take": "bad"}}, {"intent": {"unknown": 1}},
])
def test_no_unknown_or_unbounded_options(scene, patch):
    with pytest.raises(ProjectError):
        scene.service.request(scene.pid, dict(scene.request("audiobook"), **patch))
    assert scene.calls == []


def test_stale_and_foreign_handles_rejected_before_and_after_analysis(scene):
    old = scene.request("recording")
    scene.store.change_clip(scene.pid, scene.target["clip"], gain_db=1)
    with pytest.raises(ProjectError, match="changed"):
        scene.service.request(scene.pid, old)
    with pytest.raises(ProjectError, match="changed"):
        scene.check("audiobook", target=dict(scene.target, take=scene.anchor["take"]))
    with pytest.raises(ProjectError, match="independent"):
        scene.check("audiobook", reference=scene.target)
    run = scene.run

    def switch(*args):
        scene.store.change_clip(scene.pid, scene.target["clip"], gain_db=3)
        return run(*args)

    scene.service.executor.pool.run = switch
    with pytest.raises(ProjectError, match="changed"):
        scene.check("audiobook", intent=dict(script="One two."))


def test_listening_to_source_requires_the_current_target_even_with_a_fresh_revision(tmp_path):
    scene = Scene(tmp_path)
    app = FastAPI()
    app.include_router(projects_api.make_router(tmp_path))
    url = f"/api/projects/{scene.pid}/review/listen"
    original = scene.target
    key = scene.store.artifacts.put_bytes(wav_bytes(4, freq=690), "wav", op="enhance/1", inputs=[original["take"]])
    target = dict(original, take=key)
    scene.store.add_take(scene.pid, original["clip"], key)
    scene.store.trim_clip(scene.pid, original["clip"], 1, 2)
    request = dict(scene.request("cleanup", target=target, source=original), role="source")
    with TestClient(app) as client:
        response = client.post(url, json=request)
        assert response.status_code == 200
        assert sf.info(io.BytesIO(response.content)).duration == 1
        stale = dict(request, target=dict(target, take="f" * 64))
        assert client.post(url, json=stale).status_code == 409


def test_api_read_only_trimmed_excerpt_and_stale_prevention(tmp_path):
    scene = Scene(tmp_path)
    app = FastAPI()
    app.include_router(projects_api.make_router(tmp_path))
    api = f"/api/projects/{scene.pid}/review"
    with TestClient(app) as client:
        scene.store.trim_clip(scene.pid, scene.target["clip"], 0.5, 3.5)
        data = client.get(api).json()
        assert data["profiles"].keys() == PROFILES.keys()
        assert len(data["clips"]) == 3
        body = scene.request("recording")
        result = client.post(api, json=body)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert result.json()["target"]["trim_s"] == 0.5
        assert result.json()["target"]["seconds"] == 3
        assert "partial_segment" in codes(result.json())
        audio = client.post(api + "/listen", json=dict(body, at_s=2.5))
        assert audio.headers["content-type"] == "audio/wav" and audio.headers["cache-control"] == "no-store"
        assert sf.info(io.BytesIO(audio.content)).duration == 2.5
        assert client.post(api + "/listen", json=dict(body, role="reference")).status_code == 400
        assert client.post(api + "/listen", json=dict(body, at_s=-1)).status_code == 400
        scene.store.change_clip(scene.pid, scene.target["clip"], gain_db=2)
        assert client.post(api + "/listen", json=body).status_code == 409
        assert client.post(api, json=body).status_code == 409


@pytest.mark.parametrize("workflow", ["transcription", "transcript_edit"])
def test_saved_captions_are_checked_even_if_the_original_script_matches_speech(scene, workflow):
    scene.store.change_clip(scene.pid, scene.target["clip"], payload=dict(text=scene.heard))
    report = scene.check(workflow)
    assert "words" in codes(report)
    assert report["evidence"]["transcript"]["differences"]
    # The user can still provide a separate script to verify the audio.
    explicit = scene.check(workflow, intent=dict(script=scene.heard))
    assert explicit["evidence"]["transcript"]["differences"] == []
    assert explicit["evidence"]["segments"]["matches_script"] is False
    assert "caption_mismatch" in codes(explicit)


def test_transcription_terms_use_the_saved_caption_even_when_recognition_says_the_term(scene):
    scene.store.save_transcript(scene.pid, scene.target["clip"], scene.target["take"], dict(
        segments=[dict(start=0.02, end=2.0, text="Meet me on platform nine.")]))
    report = scene.check("transcription", intent=dict(terms=["five"]))
    assert {"missing_terms", "words"} <= codes(report)
    assert report["evidence"]["terms"]["basis"] == "transcript"
    assert report["evidence"]["terms"]["missing"] == ["five"]


@pytest.mark.parametrize(("start", "end", "words"), [
    (0.0, 2.05, "Meet me on platform five."),
    (2.05, 4.0, "The last train leaves at eight."),
])
def test_trim_uses_only_whole_visible_captions_as_a_default_script(scene, start, end, words):
    scene.store.change_clip(scene.pid, scene.target["clip"], payload=dict(text="The entire untrimmed script."))
    scene.store.trim_clip(scene.pid, scene.target["clip"], start, end)
    scene.heard = words
    report = scene.check("audiobook")
    assert report["evidence"]["transcript"]["differences"] == []
    explicit = scene.check("audiobook", intent=dict(script="Something else entirely."))
    assert "words" in codes(explicit)


def test_partial_caption_cannot_be_replaced_with_an_untrimmed_payload(scene):
    scene.store.change_clip(scene.pid, scene.target["clip"], payload=dict(text=scene.heard))
    scene.store.trim_clip(scene.pid, scene.target["clip"], 0.5, 3.5)
    report = scene.check("transcription")
    assert "partial_segment" in codes(report)
    assert report["missing"]["transcript"] == "script_needed" and scene.calls == []
    assert scene.check("audiobook")["missing"]["transcript"] == "script_needed"
    partial = scene.check("transcription", intent=dict(terms=["train"]))
    assert partial["missing"]["terms"] == "output_text_needed"
    assert scene.calls == []


def test_dub_does_not_use_the_targets_own_captions_as_a_translation_source(scene):
    intent = dict(translation=scene.heard)
    dub = scene.check("dubbing", intent=intent)
    assert dub["missing"]["translation"] == "source_and_translation_needed"
    assert dub["evidence"]["transcript"]["differences"] == []
    # With a text translation workflow the selected clip can be the source.
    assert "translation" in scene.check("translation", intent=intent)["checked"]


@pytest.mark.parametrize("workflow", ["diarization", "recording", "podcast"])
def test_silent_take_does_not_pass_just_because_it_has_labels(scene, workflow):
    quiet = scene.clip(250, gain=0, start=1)
    rows = [dict(start=0, end=1.5, speaker="One"), dict(start=2, end=4, speaker="Two")]
    scene.store.save_transcript(scene.pid, quiet["clip"], quiet["take"], dict(segments=rows))
    report = scene.check(workflow, target=quiet)
    assert "silent" in codes(report) and report["recommendation"] == "repair"
    assert report["evidence"]["signal"]["fault"] == "silent"
    assert report["missing"]["balance"] == "insufficient_signal"
    assert scene.calls == []


def test_silent_reference_is_not_identity_evidence(scene):
    quiet = scene.clip(250, gain=0, start=1)
    report = scene.check("audiobook", reference=quiet)
    assert "embed_speaker/1" not in scene.calls
    assert report["missing"]["speaker"] == "insufficient_signal"


def test_long_optional_reference_does_not_disable_the_targets_delivery_check(scene):
    reference = scene.clip(450, start=0, seconds=31)
    report = scene.check("audiobook", reference=reference, intent=dict(mood="sad"))
    assert report["missing"]["speaker"] == "shorter_reference_needed"
    assert "embed_speaker/1" not in scene.calls and scene.calls.count("emotion/1") == 1
    assert "emotion" in report["checked"] and "delivery" in codes(report)


@pytest.mark.parametrize(("workflow", "role"), [("commercial", "reference"), ("podcast", "source")])
def test_mix_comparison_must_be_independent_even_on_a_duplicate_or_muted_clip(scene, workflow, role):
    _, duplicate = scene.store.add_clip(scene.pid, scene.other, [scene.target["take"]])
    scene.store.change_track(scene.pid, scene.other, mute=True)
    comparison = dict(clip=duplicate.id, take=scene.target["take"])
    body = scene.request(workflow, target={"mix": True}, **{role: comparison})
    for audition in (False, True):
        with pytest.raises(ProjectError, match="independent"):
            scene.service.request(scene.pid, body, audition=audition)
    assert scene.calls == []
    # A historical take is independent when no audible track plays it.
    scene.store.add_take(scene.pid, duplicate.id, scene.clip(600, start=1, track=scene.other)["take"])
    scene.store.add_take(scene.pid, scene.target["clip"], scene.anchor["take"])
    result = scene.check(workflow, target={"mix": True}, **{role: comparison})
    assert result["target"][role] == comparison


@pytest.mark.parametrize("as_mix", [True, False])
def test_reject_linked_artifact_even_if_the_bytes_match_before_hashing(scene, monkeypatch, as_mix):
    from kakapo.studio import review_media

    path = scene.store.artifacts.path(scene.target["take"])
    other = scene.store.workspace / "outside.wav"
    path.rename(other)
    path.symlink_to(other)
    monkeypatch.setattr(review_media, "sha256_file", lambda _: pytest.fail("followed a linked artifact"))
    body = scene.request("mastering", target={"mix": True}) if as_mix else scene.request("recording")
    for audition in (False, True):
        with pytest.raises(ProjectError, match="unavailable"):
            scene.service.request(scene.pid, body, audition=audition)


def _option(scene):
    return next(c for c in scene.service.choices(scene.pid)["clips"] if c["clip"] == scene.target["clip"])


def _quiet_issue(scene):
    return next(f for f in scene.check("recording")["findings"] if f["code"] == "quiet")


@pytest.mark.parametrize("state", ["locked", "muted", "solo_elsewhere", "generated", "music"])
def test_offer_leveling_only_for_playing_editable_recordings(scene, state):
    assert _option(scene)["level_editable"] is True
    assert _quiet_issue(scene)["action"] == "repair"
    project = scene.store.load(scene.pid)
    track = project.track(scene.track)
    if state == "locked":
        track.extra["locked"] = "Protected"
    elif state == "muted":
        track.mute = True
    elif state == "solo_elsewhere":
        project.track(scene.other).solo = True
    elif state == "generated":
        project.clip(scene.target["clip"]).kind = "speech"
    else:
        track.kind = "music"
    scene.store.save(project)
    option = _option(scene)
    assert option["playing"] is (state not in {"muted", "solo_elsewhere"})
    assert option["level_editable"] is False
    issue = _quiet_issue(scene)
    assert issue["evidence"]["gain_db"] == 0 and issue["action"] == "ask"


def test_leveling_respects_track_and_clip_gain_and_pan(scene):
    scene.store.change_track(scene.pid, scene.track, gain_db=15)
    scene.store.change_clip(scene.pid, scene.target["clip"], gain_db=15)
    centered = _quiet_issue(scene)
    assert 2 < centered["evidence"]["gain_db"] < 3
    scene.store.change_clip(scene.pid, scene.target["clip"], pan=1)
    panned = _quiet_issue(scene)
    assert panned["evidence"]["gain_db"] == 0 and panned["action"] == "ask"


@pytest.mark.parametrize("role", ["source", "reference"])
def test_replaced_comparison_artifact_invalidates_in_flight_review(scene, role):
    from kakapo.studio.review_media import StaleReview

    path = scene.store.artifacts.path(scene.anchor["take"])
    replacement = path.with_suffix(".replacement")
    replacement.write_bytes(path.read_bytes())

    def swap(plugin, op, items):
        result = scene.run(plugin, op, items)
        if op == "transcribe/1":
            # Same content and key, different underlying file.
            replacement.replace(path)
        return result

    scene.service.executor.pool.run = swap
    body = scene.request("audiobook", intent=dict(script=scene.heard), **{role: scene.anchor})
    with pytest.raises(StaleReview):
        scene.service.request(scene.pid, body)
    assert not replacement.exists()


def test_invalid_listen_time_rejected_before_scanning_stems(scene, monkeypatch):
    from kakapo.studio import review_media

    monkeypatch.setattr(review_media, "sha256_file", lambda _: pytest.fail("read an unnecessary artifact"))
    body = scene.request("mastering", target={"mix": True})
    for at in (True, None, float("inf"), -1):
        with pytest.raises(ProjectError, match="time"):
            scene.service.request(scene.pid, dict(body, at_s=at), audition=True)
