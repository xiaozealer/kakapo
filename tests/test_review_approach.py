"""Acoustic controls use independent pulses, with no access to the demo score."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import audio_review
from kakapo.reviewer import Review, approach, timeline


def stems(tmp_path, *, rate=16000, side="left", condition="good", gap=.2):
    length = 5 * rate
    effects = np.zeros((length, 2), np.float32)
    speech = np.zeros(length, np.float32)
    # Eight dry claps. Each placement is audible for 80 ms and the
    # gap is relative to the last sound rather than the start of a clip.
    for i in range(8):
        start = .4 + .44 * i
        pan = (.84 - i * .11) * (-1 if side == "left" else 1)
        gain = .04 + .029 * i
        if condition == "fixed":
            pan = -.5
        elif condition == "flat":
            gain = .15
        elif condition == "wrong":
            pan *= -1
        elif condition == "crossing" and i == 4:
            pan = .8
        elif condition == "few" and i < 6:
            continue
        a, b = round(start * rate), round((start + .08) * rate)
        wave = gain * np.sin(2 * np.pi * 340 * np.arange(b - a) / rate)
        effects[a:b] = wave[:, None] * np.sqrt([1 - pan, 1 + pan])
    onset = round((3.56 + gap) * rate)
    speech[onset:] = .12 * np.sin(2 * np.pi * 200 * np.arange(length - onset) / rate)
    speech[round(rate * .101)] = .12  # A solitary click should not become the reply.
    first, second = tmp_path / "fx.wav", tmp_path / "speech.wav"
    sf.write(first, effects, rate)
    sf.write(second, speech, rate)
    return first, second


def check(paths, side="left"):
    r = Review("sfx", dict(stem="footsteps"))
    approach.inspect(r, *paths, side=side)
    doc = r.result()
    assert doc["contract"] == "review/1"
    json.dumps(doc, allow_nan=False)
    return doc


def test_room_bleed_above_the_activity_floor_cannot_locate_a_spoken_onset(tmp_path):
    paths = stems(tmp_path)
    speech, rate = sf.read(paths[1])
    sf.write(paths[1], speech + np.random.default_rng(252).normal(0, .005, len(speech)), rate)
    doc = check(paths)
    assert doc["missing"] == {"approach": "unclear_reply_onset"} and not doc["findings"]


@pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000, 96000])
@pytest.mark.parametrize("isolated", [True, False])
def test_a_short_onset_must_be_supported_by_the_following_speech(tmp_path, rate, isolated):
    paths = stems(tmp_path, rate=rate)
    speech, _ = sf.read(paths[1])
    onset = .24 if isolated else 3.67
    a, b = round(rate * onset), round(rate * (onset + .035))
    speech[a:b] = np.random.default_rng(17).uniform(-.10, .10, b - a)
    sf.write(paths[1], speech, rate)
    doc = check(paths)
    assert not doc["findings"]
    if isolated:
        assert doc["missing"] == {"approach": "unclear_reply_onset"}
        assert "approach" not in doc["evidence"]
    else:
        assert doc["evidence"]["approach"]["speech_s"] == pytest.approx(onset, abs=.011)


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("rate", [8000, 22050, 44100, 48000, 96000])
def test_reconstruct_spatial_and_timing_intent_from_samples(tmp_path, side, rate):
    doc = check(stems(tmp_path, side=side, rate=rate), side)
    assert not doc["missing"] and not doc["findings"]
    proof = doc["evidence"]["approach"]
    assert len(proof["contacts"]) == 8
    assert proof["initial_pan"] == pytest.approx(-.785 if side == "left" else .785, abs=.001)
    assert abs(proof["final_pan"]) < .14 and proof["rise_db"] > 10
    assert proof["speech_s"] == pytest.approx(3.76, abs=.011)
    assert proof["gap_s"] == pytest.approx(.20, abs=.021)


@pytest.mark.parametrize(("condition", "gap", "code"), [
    ("wrong", .2, "approach_side"),
    ("fixed", .2, "approach_pan"),
    ("crossing", .2, "approach_pan"),
    ("flat", .2, "approach_level"),
    ("good", -.05, "approach_late"),
    ("good", .02, "approach_late"),
    ("good", .9, "approach_early"),
])
def test_whole_take_stereo_and_first_onset_have_blind_spots(tmp_path, condition, gap, code):
    paths = stems(tmp_path, condition=condition, gap=gap)
    basic = Review("sfx", {})
    timing = SimpleNamespace(seconds=5., start=0.)
    intent = SimpleNamespace(duration_s=5., cue_s=.4)
    timeline.timing(basic, timing, audio_review.measure(paths[0]), intent, sync=True)
    timeline.stereo(basic, paths[0], "left")
    assert [row["code"] for row in basic.findings] == (["position"] if condition in {"wrong", "crossing"} else [])
    row, = check(paths)["findings"]
    assert row["code"] == code and row["check"] == "approach"
    assert 0 <= row["at_s"] < row["end_s"] <= 5


@pytest.mark.parametrize(("change", "reason"), [
    ("side", "approach_side_needed"), ("short", "short_stems_needed"),
    ("mono", "stereo_effect_needed"), ("clock", "matching_clocks_needed"),
    ("length", "matching_clocks_needed"), ("few", "separate_steps_needed"),
    ("silent", "audible_reply_needed"), ("continuous", "separate_steps_needed"),
    ("nan", "invalid_signal"), ("missing", "wav_stems_needed"),
])
def test_unreliable_evidence_never_approves(tmp_path, change, reason):
    a, b = stems(tmp_path, condition=change)
    if change == "mono":
        sf.write(a, np.ones(80000), 16000)
    elif change == "short":
        sf.write(a, np.ones((9600, 2)), 16000)
        sf.write(b, np.ones(9600), 16000)
    elif change == "clock":
        sf.write(b, np.ones(80000), 8000)
    elif change == "length":
        sf.write(b, np.ones(79999), 16000)
    elif change == "silent":
        sf.write(b, np.zeros(80000), 16000)
    elif change == "continuous":
        sf.write(a, np.ones((80000, 2)), 16000)
    elif change == "nan":
        sf.write(a, np.full((80000, 2), np.nan), 16000, subtype="FLOAT")
    elif change == "missing":
        b.unlink()
    report = check((a, b), "center" if change == "side" else "left")
    assert report["missing"] == {"approach": reason}
    assert report["recommendation"] == "ask" and not report["findings"]
