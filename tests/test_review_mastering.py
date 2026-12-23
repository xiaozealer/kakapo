"""Measurement-only local mastering checks on generated audio."""

import json
import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf

from kakapo.reviewer import mastering
from kakapo.reviewer.report import Review

HAS_FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires ffmpeg")
RATE = 48000


def signal(path, value=0.1, seconds=5, frequency=1000):
    samples = np.arange(round(seconds * RATE))
    audio = value * np.sin(2 * np.pi * frequency * samples / RATE + np.pi / 4)
    sf.write(path, audio, RATE, subtype="FLOAT")
    return audio


def inspect(path, target=None):
    review = Review("mastering", {})
    mastering.inspect(review, path, target)
    result = review.result()
    json.dumps(result, allow_nan=False)
    return result


@HAS_FFMPEG
def test_measures_mono_and_stereo_without_assuming_a_delivery_level(tmp_path):
    path = tmp_path / "节目.wav"
    audio = signal(path)
    before = path.read_bytes()
    result = inspect(path)
    assert result["recommendation"] == "accept"
    levels = result["evidence"]["loudness"]
    assert levels == pytest.approx(dict(integrated_lufs=-23, range_lu=0, true_peak_dbtp=-20), abs=0.2)
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]
    sf.write(path, np.column_stack((audio, audio)), RATE)
    stereo = inspect(path, -20)
    assert stereo["recommendation"] == "accept"
    assert stereo["evidence"]["loudness"]["integrated_lufs"] == pytest.approx(-20, abs=0.2)


@HAS_FFMPEG
def test_true_peak_can_clip_between_samples_even_when_the_file_does_not(tmp_path):
    path = tmp_path / "inter.wav"
    audio = signal(path, 1.2, frequency=RATE / 4)
    assert np.max(np.abs(audio)) < 0.86
    result = inspect(path)
    assert result["recommendation"] == "repair"
    flag, = result["findings"]
    assert flag["code"] == "true_peak" and flag["at_s"] is None
    assert flag["evidence"]["true_peak_dbtp"] > 0


@HAS_FFMPEG
@pytest.mark.parametrize("value,seconds", [(0.0, 2), (0.25, 0.2), (0.00001, 4.5)])
def test_too_short_or_too_quiet_is_unknown_not_pass_or_excess_gain(tmp_path, value, seconds):
    path = tmp_path / "quiet.wav"
    signal(path, value, seconds)
    result = inspect(path, -16)
    assert result["recommendation"] == "ask" and not result["findings"]
    assert result["missing"].get("loudness") == "too_short_or_quiet"


@pytest.mark.parametrize("target,expected", [(None, False), (-21, False), (-19, False), (-18.9, True), (-21.2, True)])
def test_one_lu_tolerance_and_zero_dbtp_boundary(monkeypatch, tmp_path, target, expected):
    summary = "  I: -20.0 LUFS\n  LRA: 7.2 LU\n Peak: 0.0 dBFS\n"
    monkeypatch.setattr(mastering, "_summary", lambda _: summary)
    path = tmp_path / "mix.wav"
    path.touch()
    result = inspect(path, target)
    assert result["evidence"]["loudness"]["range_lu"] == 7.2
    expected_codes = ["true_peak", "loudness_target"] if expected else ["true_peak"]
    assert [f["code"] for f in result["findings"]] == expected_codes


@pytest.mark.parametrize("error,reason", [
    (FileNotFoundError(), "ffmpeg_unavailable"), (subprocess.TimeoutExpired("ffmpeg", 180), "measurement_timeout")
])
def test_unavailable_measurement_is_visible(monkeypatch, tmp_path, error, reason):
    def fail(_):
        raise error

    path = tmp_path / "file.wav"
    assert inspect(path)["missing"]["loudness"] == "file_unavailable"
    path.touch()
    monkeypatch.setattr(mastering, "_summary", fail)
    assert inspect(path)["missing"]["loudness"] == reason
    monkeypatch.setattr(mastering, "_summary", lambda _: "I: -21.0 LUFS\nPeak: -inf dBFS")
    assert inspect(path)["missing"]["loudness"] == "measurement_failed"


@HAS_FFMPEG
def test_bad_file_or_playlist_is_not_evidence(tmp_path):
    path = tmp_path / "clip.wav"
    signal(path)
    bad = tmp_path / "playlist"
    for body in ("abc", "ffconcat version 1.0\nfile 'clip.wav'\n"):
        bad.write_text(body)
        assert inspect(bad)["missing"]["loudness"] == "measurement_failed"
