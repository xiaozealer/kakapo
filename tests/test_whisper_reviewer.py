"""Dry mathematical signals only. The reviewer must never authorize an unattended retake."""

import json

import numpy as np
import pytest
import soundfile as sf

from kakapo import whisper_reviewer as reviewer


def read(tmp_path, samples, rate):
    path = tmp_path / "dry.wav"
    sf.write(path, samples, rate, subtype="FLOAT")
    return reviewer.inspect(path)


@pytest.mark.parametrize("rate", [16000, 22050, 24000, 44100, 48000, 96000])
def test_pitch_is_localized_in_the_same_quiet_phrase_at_two_gains(tmp_path, rate):
    t = np.arange(rate * 2) / rate
    phase = 2 * np.pi * (173 * t + 3 * t**2)
    voice = sum(np.sin(i * phase) / i for i in range(1, 13))
    rng = np.random.default_rng(817)
    breath = rng.normal(size=len(t)) * 0.03
    envelope = np.clip(np.minimum(t - 0.69, 1.18 - t) / 0.03, 0, 1)
    x = breath + 0.22 * envelope * voice
    for gain in [1.0, 0.04]:
        [finding] = read(tmp_path, x * gain, rate)
        assert finding["code"] == "voiced_whisper" and finding["retry"] is False
        assert 0.69 <= finding["at_s"] <= 1.18
        json.dumps(finding, allow_nan=False)


def test_unpitched_noise_and_breaths_do_not_trigger(tmp_path):
    rate = 44100
    t = np.arange(rate) / rate
    x = np.random.default_rng(91).normal(size=len(t)) * (0.07 + 0.05 * np.sin(18 * t))
    assert read(tmp_path, x + 0.02 * np.sin(t * 2 * np.pi * 120), rate) == []
    x[rate // 2] += 0.4
    assert read(tmp_path, x, rate) == []


def test_not_enough_evidence_is_distinct_from_no_alert(tmp_path):
    assert read(tmp_path, np.zeros(24000), 24000) is None
    assert read(tmp_path, 0.2 * np.sin(2 * np.pi * np.arange(24000) * 120 / 24000), 24000) is None
    assert read(tmp_path, np.ones((24000, 2)), 24000) is None
    assert read(tmp_path, np.full(24000, np.inf), 24000) is None
    assert read(tmp_path, np.zeros(8000), 8000) is None
    assert read(tmp_path, np.ones(200), 24000) is None
