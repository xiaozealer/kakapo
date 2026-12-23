"""Mix-backed, read-only masking checks for timeline dialogue and backgrounds."""

import io
import json
from copy import deepcopy

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.store import LOCKED, ProjectStore
from kakapo.reviewer import masking
from kakapo.reviewer.report import Review


def tone(artifacts, freq=600, level=0.1, seconds=4, rate=16000):
    buf = io.BytesIO()
    audio = np.sin(np.arange(round(rate * seconds)) * (2 * np.pi * freq / rate)) * level
    sf.write(buf, audio, rate, format="WAV", subtype="FLOAT")
    return artifacts.put_bytes(buf.getvalue(), "wav")


@pytest.fixture
def stems(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Masked dialogue", sample_rate=24000)
    _, dialogue = store.add_track(project.id, "Voices", "dialogue", layout="flow")
    _, background = store.add_track(project.id, "Ambience", "effects")
    _, line = store.add_clip(project.id, dialogue.id, [tone(store.artifacts)], gap_s=0.4)
    project, bed = store.add_clip(project.id, background.id, [tone(store.artifacts, freq=750)])
    bed.placement = dict(anchor=line.id, offset_s=0.4)
    bed.trim = dict(start_s=1, end_s=3.4)
    project.track(dialogue.id).extra[LOCKED] = "Narration"
    return project, store.artifacts


def inspect(project, artifacts):
    before = deepcopy(project)
    review = Review("mastering", {})
    masking.inspect(review, project, artifacts)
    result = review.result()
    json.dumps(result, allow_nan=False)
    assert before == project
    return result


def test_separate_submixes_respect_locked_dialogue_anchor_trim_and_gains(stems):
    project, artifacts = stems
    project.clip("c2").gain_db = -2
    project.track(project.clip("c2").track).gain_db = -3
    result = inspect(*stems)
    assert result["recommendation"] == "ask"
    assert result["uncertain"] == {"masking": "listen_in_context"}
    finding, = result["findings"]
    assert finding["code"] == "masked_dialogue" and finding["action"] == "ask"
    assert (finding["at_s"], finding["end_s"]) == (0.8, 3.2)
    assert finding["evidence"]["margin_db"] == pytest.approx(5, abs=0.06)
    assert finding["evidence"]["affected_s"] == 2.4
    project.clip("c1").gain_db = 3
    assert inspect(*stems)["recommendation"] == "accept"


def test_short_audition_is_bounded_and_keeps_original_timestamps(stems):
    project, artifacts = stems
    before = deepcopy(project)
    preview = Review("mastering", {})
    masking.inspect(preview, project, artifacts, window=(1.07, 2.67))
    flag, = preview.findings
    assert (flag["at_s"], flag["end_s"]) == (1.07, 2.67)
    assert preview.evidence["masking"]["overlap_windows"] == 4
    assert preview.evidence["masking"]["median_margin_db"] == pytest.approx(0, abs=.06)
    short = Review("mastering", {})
    masking.inspect(short, project, artifacts, window=(1., 1.6))
    assert not short.findings and short.missing["masking"] == "insufficient_dialogue"
    later = Review("mastering", {})
    masking.inspect(later, project, artifacts, window=(3.2, 4.4))
    assert not later.findings and later.evidence["masking"]["overlap_windows"] == 0
    assert before == project


def test_a_short_impact_and_bass_only_bed_do_not_trigger(stems):
    project, artifacts = stems
    project.clip("c2").trim = dict(start_s=1, end_s=1.8)
    assert not inspect(*stems)["findings"]
    project.clip("c2").trim = {}
    project.clip("c2").takes = [tone(artifacts, 50, 0.9)]
    assert not inspect(*stems)["findings"]


def test_playing_stems_must_be_eligible_present_and_active(stems):
    project, artifacts = stems
    voices, background = project.tracks
    for key in ("mute", "solo"):
        setattr(background, key, True)
        assert inspect(*stems)["missing"]["masking"] == "separate_dialogue_and_bed_needed"
        setattr(background, key, False)
    voices.solo = background.solo = True
    assert inspect(*stems)["findings"]
    project.clip("c1").takes = [tone(artifacts, level=0.0001)]
    assert inspect(*stems)["missing"]["masking"] == "insufficient_dialogue"
    project.clip("c1").takes = []
    assert inspect(*stems)["missing"]["masking"] == "incomplete_stems"


def test_stereo_position_and_chosen_take_can_remove_competition(stems):
    project, artifacts = stems
    background = project.clip("c2")
    project.tracks[1].kind = "music"
    project.clip("c1").pan = -1
    background.pan = 1
    assert inspect(*stems)["recommendation"] == "accept"
    background.pan = -1
    assert inspect(*stems)["findings"]
    background.takes.append(tone(artifacts, 750, 0.005))
    background.chosen = 1
    assert inspect(*stems)["recommendation"] == "accept"
    background.chosen = 0
    project.channels = 1
    background.pan = 1
    assert inspect(*stems)["findings"]


def test_separate_events_are_timed_and_one_breath_is_bridged(stems):
    project, artifacts = stems
    project.clip("c1").takes = [tone(artifacts, seconds=8)]
    bed = project.clip("c2")
    bed.trim = dict(start_s=0, end_s=1.6)
    for i, start in enumerate((2.8, 6.0)):
        copy = deepcopy(bed)
        copy.id = f"extra{i}"
        copy.placement = {"start_s": start}
        project.clips[copy.id] = copy
        project.tracks[1].clips.append(copy.id)
    findings = inspect(*stems)["findings"]
    assert [(f["at_s"], f["end_s"]) for f in findings] == [(0.8, 4.4), (6, 7.6)]
    assert findings[0]["evidence"]["affected_s"] == 3.2


def _layers(tmp_path, *layers):
    store = ProjectStore(tmp_path)
    project = store.create("Studio mix", sample_rate=24000)
    for i, (kind, freq, level, pan) in enumerate(layers):
        _, track = store.add_track(project.id, f"Track {i}", kind)
        key = tone(store.artifacts, freq, level, rate=24000)
        _, clip = store.add_clip(project.id, track.id, [key])
        project, _ = store.change_clip(project.id, clip.id, pan=pan)
    return project, store.artifacts


@pytest.mark.parametrize("host_pan", [-1, 0, 1])
def test_a_loud_host_does_not_hide_the_other_speakers_low_margin(tmp_path, host_pan):
    project, artifacts = _layers(tmp_path, ("dialogue", 400, 0.3, host_pan), ("dialogue", 600, 0.025, 1),
                                 ("music", 610, 0.2, 1))
    result = inspect(project, artifacts)
    assert result["recommendation"] == "ask"
    finding, = result["findings"]
    assert finding["code"] == "masked_dialogue"
    assert finding["evidence"]["channel"] == "right"
    assert finding["evidence"]["margin_db"] == pytest.approx(-18.06, abs=0.01)
    project.tracks[0].mute = True
    assert inspect(project, artifacts)["findings"] == [finding]


def test_an_audible_reference_competes_only_when_playing(tmp_path):
    project, artifacts = _layers(tmp_path, ("dialogue", 400, 0.03, 0), ("music", 610, 0.002, 0),
                                 ("reference", 420, 0.5, 0))
    finding, = inspect(project, artifacts)["findings"]
    assert finding["code"] == "masked_dialogue"
    project.tracks[-1].mute = True
    assert inspect(project, artifacts)["recommendation"] == "accept"


def test_multiple_bursts_can_hide_speech_even_when_each_is_short(tmp_path):
    bursts = np.tile(np.repeat([0.2, 0.2, 0], 9600), 4)[:96000]
    project, artifacts = _layers(tmp_path, ("dialogue", 400, 0.03, 0), ("effects", 410, bursts, 0))
    finding, = inspect(project, artifacts)["findings"]
    assert finding["code"] == "masked_dialogue" and finding["at_s"] == 0
    assert finding["end_s"] == 4 and finding["evidence"]["affected_s"] == 2.8


def test_opposite_dialogue_tracks_are_not_mistaken_for_a_natural_pause(tmp_path):
    inverse = -0.15 * (np.arange(96000) >= 38400)
    project, artifacts = _layers(tmp_path, ("dialogue", 400, 0.15, 0), ("dialogue", 400, inverse, 0),
                                 ("music", 610, 0.02, 0))
    result = inspect(project, artifacts)
    assert result["uncertain"] == {"masking": "listen_in_context"}
    finding, = result["findings"]
    assert finding["code"] == "dialogue_cancellation" and finding["action"] == "ask"
    assert (finding["at_s"], finding["end_s"]) == (1.6, 4)
    project.tracks[1].mute = True
    assert inspect(project, artifacts)["recommendation"] == "accept"
