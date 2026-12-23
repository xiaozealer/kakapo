"""No voice models, real recordings or evaluation fixtures are needed."""

import json

import numpy as np
import pytest
import soundfile as sf

from kakapo import artifact_reviewer, audio_review


def write(tmp_path, samples, rate=44100, subtype="PCM_16"):
    path = tmp_path / "speech.wav"
    sf.write(path, samples, rate, subtype=subtype)
    return path


@pytest.mark.parametrize("rate", [16000, 22050, 24000, 44100, 48000, 96000])
def test_no_false_alert_on_digital_tones_or_a_smooth_attack(tmp_path, rate):
    time = np.arange(rate) / rate
    slow = np.sin(2 * np.pi * time * 120)
    fast = np.sin(2 * np.pi * time * 1000)
    attack = np.maximum(time - 0.12, 0)
    pluck = 0.3 * np.cos(2 * np.pi * time * 440) * (1 - np.exp(-2000 * attack)) * np.exp(-12 * attack)
    x = np.r_[0.2 * slow, 0.2 * fast, pluck, np.zeros(rate)]
    assert artifact_reviewer.inspect(write(tmp_path, x, rate)) == []


def test_under_rail_clipping_missed_by_a_peak_counter(tmp_path):
    t = np.arange(44100) / 44100
    signal = np.sin(t * 2 * np.pi * 172) + 0.2 * np.cos(t * 2 * np.pi * 970)
    x = signal.copy()
    # Start and stop the clipping below threshold to avoid creating a click.
    start, end = (i + np.argmin(np.abs(signal[i : i + 200])) for i in [18880, 27300])
    x[start:end] = x[start:end].clip(-0.51, 0.51)
    path = write(tmp_path, x / 2)
    assert audio_review.measure(path)["clipped_frames"] == 0
    [finding] = artifact_reviewer.inspect(path)
    assert finding["code"] == "hidden_clipping" and not finding["retry"]
    assert start <= finding["at_s"] * 44100 < end
    json.dumps(finding, allow_nan=False)


@pytest.mark.parametrize("offset", [-1, 0, 1, 44100])
def test_finds_a_click_across_block_boundaries_without_cancelling_stereo(tmp_path, offset):
    at = round(44100 * 0.008) * 250 + offset
    x = np.zeros(4 * 44100)
    x[at] = 0.25
    path = write(tmp_path, np.column_stack([x, -x]))
    data = path.read_bytes()
    [finding] = artifact_reviewer.inspect(path)
    assert finding["code"] == "click" and not finding["retry"]
    assert finding["at_s"] == pytest.approx(at / 44100, abs=1 / 44100)
    assert path.read_bytes() == data


def test_hidden_faults_reported_in_temporal_order(tmp_path):
    t = np.arange(44100) / 44100
    clipped = np.sin(2 * np.pi * t * 173).clip(-0.4, 0.4)
    gap = np.zeros_like(t)
    gap[1020] = -0.3
    assert [e["code"] for e in artifact_reviewer.inspect(write(tmp_path, np.r_[clipped, gap]))] == ["hidden_clipping", "click"]


def test_abstain_if_a_later_block_is_invalid(tmp_path):
    x = np.zeros(3 * 44100)
    x[441] = 0.8
    x[-1] = np.nan
    assert artifact_reviewer.inspect(write(tmp_path, x, subtype="FLOAT")) is None


@pytest.mark.parametrize("samples,rate", [(np.ones(460), 16000), (np.ones(2000), 8000), (np.ones((4096, 3)), 16000)])
def test_unsupported_takes_are_not_scored_as_clean(tmp_path, samples, rate):
    assert artifact_reviewer.inspect(write(tmp_path, samples, rate)) is None


def test_recording_requires_separate_flattened_peaks_on_one_channel(tmp_path):
    rate = 24000
    offset = np.arange(rate) - round(0.41 * rate)
    peak = np.minimum(np.exp(-((offset / 12) ** 2)), 0.52)
    second = np.roll(peak, 300)
    # Isolated flat tops are still useful for reviewing a short take. A
    # single event or two different peak levels should not flag an episode.
    for x in (peak, peak + 0.8 * second, np.column_stack([peak, second])):
        path = write(tmp_path, x, rate)
        [event] = artifact_reviewer.inspect(path)
        assert event["code"] == "hidden_clipping"
        assert artifact_reviewer.inspect(path, recording=False) == [event]
        assert artifact_reviewer.inspect(path, recording=True) == []
    path = write(tmp_path, peak - second, rate)
    [event] = artifact_reviewer.inspect(path, recording=True)
    assert event["code"] == "hidden_clipping" and not event["retry"]
    assert 0.40 < event["at_s"] < 0.43


def test_recording_preserves_click_and_detects_later_repeated_peaks(tmp_path):
    rate = 24000
    t = np.arange(8 * rate) / rate
    x = np.zeros_like(t)
    x[2 * rate] = 0.29
    x[3 * rate : 4 * rate] = np.sin(2 * np.pi * t[3 * rate : 4 * rate] * 135).clip(-0.6, 0.6) / 2
    path = write(tmp_path, x, rate)
    click, clipping = artifact_reviewer.inspect(path, recording=True)
    assert click == artifact_reviewer.inspect(path)[0]
    assert click["code"] == "click" and click["at_s"] == pytest.approx(2)
    assert clipping["code"] == "hidden_clipping" and 3 <= clipping["at_s"] <= 4


def _steep_carrier(length, at):
    # A legitimate transition is steeper than the small discontinuity we add.
    phase = 2 * np.pi * (np.arange(length) - at)
    return 0.53 * np.sin(0.075 * phase) + 0.14 * np.sin(0.026875 * phase)


@pytest.mark.parametrize("rate", [16000, 22050, 24000, 44100, 48000, 96000])
def test_click_fallback_localizes_a_small_impulse_on_a_steep_crossing(tmp_path, rate):
    at = round(rate * 0.008) * 250
    x = _steep_carrier(3 * rate, at)
    assert artifact_reviewer.inspect(write(tmp_path, x, rate)) == []
    x[at] += 0.09
    path = write(tmp_path, np.column_stack([x, -x]), rate)
    assert artifact_reviewer._inspect(path, recording=False, click_fallback=False) == []
    [event] = artifact_reviewer.inspect(path)
    assert event["code"] == "click" and event["retry"] is False
    assert event["at_s"] == pytest.approx(at / rate, abs=1 / rate)
    assert artifact_reviewer.inspect(path, recording=True) == [event]


@pytest.mark.parametrize("primary_first", [False, True])
def test_click_fallback_never_displaces_the_primary_on_another_channel_or_block(tmp_path, primary_first):
    rate = 24000
    primary, secondary = (rate, 3 * rate) if primary_first else (3 * rate, rate)
    x = _steep_carrier(4 * rate, secondary)
    x[secondary] += 0.09
    [event] = artifact_reviewer.inspect(write(tmp_path, x, rate))
    assert event["at_s"] == pytest.approx(secondary / rate, abs=1 / rate)
    y = np.zeros_like(x)
    y[primary] = 0.25
    path = write(tmp_path, np.column_stack([x, y]), rate)
    [original] = artifact_reviewer._inspect(path, recording=False, click_fallback=False)
    assert original["at_s"] == pytest.approx(primary / rate, abs=1 / rate)
    assert artifact_reviewer.inspect(path) == [original]
    assert artifact_reviewer.inspect(path, recording=True) == [original]


@pytest.mark.parametrize("rate,phase", [(24000, 0.22), (44100, 0.63), (48000, 0.63)])
def test_change_in_pitch_without_amplitude_jump_is_not_a_click(tmp_path, rate, phase):
    t = np.arange(rate) / rate - 0.5
    # At t=0 both waveforms reach the same value, though their slopes differ.
    x = 0.35 * np.sin(2 * np.pi * np.where(t < 0, 310, 2050) * t + phase)
    path = write(tmp_path, x, rate)
    assert artifact_reviewer.inspect(path) == []
    assert artifact_reviewer.inspect(path, recording=True) == []
