"""Isolated imports exercise both startup choices without reading any model file."""

import importlib.util

import numpy as np
import pytest
import soundfile as sf

from kakapo import artifact_reviewer, whisper_reviewer
from kakapo.reviewer import calibration


def _load(module):
    # Test import-time configuration without changing the rest of the suite.
    spec = importlib.util.spec_from_file_location(module.__name__ + "_probe", module.__file__)
    isolated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(isolated)
    return isolated


def _examples(rate):
    rng = np.random.default_rng(27181)
    t = np.arange(rate) / rate
    phase = 2 * np.pi * (163 * t + 12 * t**2)
    wave = sum(np.sin(n * phase) / n for n in range(1, 9)) * np.sin(np.pi * t) ** 2
    impulse = .24 * wave
    hit = round(.423 * rate)
    impulse[hit] -= .31
    # A lowered hard ceiling with small fluctuations at its top.
    ceiling = .21 * np.clip(wave, -.53, .53) + rng.normal(0, .00004, len(t))
    breath = rng.normal(0, .018, len(t))
    mixed = np.r_[breath, .14 * wave + breath, breath]
    return np.r_[impulse, ceiling], hit, mixed


def _write(path, x, rate):
    sf.write(path, x, rate, subtype="PCM_24")
    return path


@pytest.mark.parametrize("rate", [16000, 32000, 44100, 88200, 96000])
def test_signal_baselines_without_calibration(tmp_path, monkeypatch, rate):
    monkeypatch.setattr(calibration, "model", lambda name: None)
    artifacts, whisper = _load(artifact_reviewer), _load(whisper_reviewer)
    assert artifacts.MODEL_ID == "kakapo.artifacts-dsp-v1"
    assert whisper.MODEL_ID == "kakapo.whisper-dsp-v1"
    defects, sample, performance = _examples(rate)
    path = tmp_path / "test.wav"
    click, clipping = artifacts.inspect(_write(path, defects, rate), recording=True)
    assert click["code"] == "click" and click["at_s"] == pytest.approx(sample / rate, abs=1 / rate)
    assert clipping["code"] == "hidden_clipping" and 1 <= clipping["at_s"] < 2
    assert whisper.inspect(_write(path, performance[:rate], rate)) == []
    pitched, = whisper.inspect(_write(path, performance, rate))
    assert pitched["code"] == "voiced_whisper" and 1 <= pitched["at_s"] < 2
    assert all(row["retry"] is False for row in (click, clipping, pitched))


def test_sparse_transients_do_not_count_as_a_whisper_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(calibration, "model", lambda name: None)
    reviewer = _load(whisper_reviewer)
    x = np.zeros(48000)
    x[1600::7200] = .3
    assert reviewer.inspect(_write(tmp_path / "sparse.wav", x, 24000)) is None


def test_explicit_local_models_take_precedence(tmp_path, monkeypatch):
    # A synthetic constant-negative function proves the dispatch. No learned data.
    dimensions = dict(click=7, hidden_clipping=8, click_fallback=11, whisper=4)
    requested = set()

    def reject(name):
        requested.add(name)
        return 0., (0.,) * dimensions[name], 1.

    monkeypatch.setattr(calibration, "model", reject)
    artifacts, whisper = _load(artifact_reviewer), _load(whisper_reviewer)
    assert requested == dimensions.keys()
    assert artifacts.MODEL_ID == "kakapo.artifacts-v2"
    assert whisper.MODEL_ID == "kakapo.whisper-v1"
    defects, _, performance = _examples(24000)
    path = tmp_path / "test.wav"
    assert artifacts.inspect(_write(path, defects, 24000)) == []
    assert whisper.inspect(_write(path, performance, 24000)) == []
