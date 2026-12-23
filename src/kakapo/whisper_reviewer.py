"""Check dry speech for sustained voicing in an explicitly requested whole-line whisper.

This does not estimate emotion or rank performances. Low volume alone cannot
distinguish a close whisper from soft, pitched speech. A warning is advisory.
"""

from __future__ import annotations

import numpy as np
import soundfile as sf

from .reviewer import calibration

_MODEL = calibration.model("whisper")
MODEL_ID = "kakapo.whisper-v1" if _MODEL is not None else "kakapo.whisper-dsp-v1"
_RATE = 10000
_FRAME = 560
_HOP = 150
_SPAN = 12
# The peak must exceed the spread of the lag correlations by at least
# one quarter of the zero-lag reference. This is independent of gain.
_MIN_PROMINENCE = .25


def _resample(x, rate):
    """Low-pass before interpolation. The inference path uses only NumPy and SoundFile."""
    half = round(4 * rate / _RATE)
    lowpass = np.sinc(np.arange(-half, half + 1) * (0.88 * _RATE / rate)) * np.hanning(2 * half + 1)
    y = np.convolve(x, (lowpass / lowpass.sum()).astype("float32"), mode="same")
    pos = np.arange(len(y) * _RATE // rate) * (rate / _RATE)
    return np.interp(pos, np.arange(len(y)), y).astype("float32")


def _features(x, rate):
    x = _resample(x, rate)
    window = np.lib.stride_tricks.sliding_window_view(x, _FRAME)[::_HOP]
    centered = window - window.mean(axis=1, keepdims=True)
    energy = np.mean(centered**2, axis=1)
    active = energy > max(1e-9, np.percentile(energy, 95) * 0.001)
    t = (np.arange(len(window)) * _HOP + _FRAME // 2) / _RATE
    spectrum = np.abs(np.fft.rfft(centered * np.hanning(_FRAME).astype("float32"), n=1024))
    freq = np.fft.rfftfreq(1024, 1 / _RATE)
    spectrum[:, (freq < 90) | (freq > 4300)] = 0
    power = spectrum**2

    def periodicity(weight):
        corr = np.fft.irfft(weight, n=1024)
        return corr[:, 24:144] / np.maximum(1e-16, corr[:, :1])

    peak = np.argmax(power, axis=1)
    core = peak[:, None] + np.arange(-5, 6)
    concentration = np.take_along_axis(power, core, axis=1).sum(axis=1) / (power.sum(axis=1) + 1e-16)
    active &= concentration < 0.94

    # Suppress steady background tones before looking for a harmonic series.
    floor = np.partition(power, len(power) // 4, axis=0)[len(power) // 4]
    residual = np.maximum(power - 0.80 * floor, 0.03 * power)
    broad = periodicity(np.sqrt(residual))
    total = residual.sum(axis=1, keepdims=True)
    integral = np.cumsum(np.pad(residual, ((0, 0), (16, 15))), axis=1)
    neighborhood = integral[:, 31:] - integral[:, :-31]
    whitened = residual / np.maximum(1e-16, neighborhood + 0.004 * total)
    white = periodicity(whitened)
    # A voice has harmonics left even after removing the strongest peak.
    np.put_along_axis(whitened, core, 0.0, axis=1)
    partial = periodicity(whitened * (freq > 200))
    shared = np.minimum(partial, broad)

    def prominence(ac):
        return ac.max(axis=1) - ac.std(axis=1)

    features = np.column_stack([prominence(broad), prominence(white), prominence(shared), concentration])
    return t, features, active


def _localize(t, features, active, model):
    if np.count_nonzero(active) < _SPAN:
        return None
    if model is None:
        # Each correlation is normalized to its zero-lag energy. Require
        # a prominent periodic peak after spectral whitening AND support
        # from harmonics outside the strongest frequency band.
        scores = np.minimum(features[:, 1], features[:, 2])
    else:
        bias, weights, _ = model
        scores = features @ weights + bias
    # A lone pulse or voiced stop does not establish a projected phrase.
    strong = np.where(active, scores, -np.inf)
    groups = np.lib.stride_tricks.sliding_window_view(strong, _SPAN)
    # Seven voiced frames in a 12-frame interval. Point at a supporting
    # frame, which may differ from the midpoint when the actor takes a breath.
    support = np.partition(groups, 5, axis=1)[:, 5]
    index = int(np.argmax(support))
    if model is None and not np.isfinite(support[index]):
        return None  # Too few usable frames in any one interval.
    votes = np.flatnonzero(groups[index] >= support[index])
    return float(support[index]), float(t[index + votes[len(votes) // 2]])


def inspect(path):
    """One strongest voiced section, an empty list for no alert, or None for insufficient evidence."""
    with sf.SoundFile(path) as audio:
        rate = audio.samplerate
        if audio.channels != 1 or not 16000 <= rate <= 96000 or not 0.25 <= len(audio) / rate <= 30:
            return None
        x = audio.read(dtype="float32")
    if not np.isfinite(x).all() or np.max(np.abs(x), initial=0) > 2:
        return None
    answer = _localize(*_features(x, rate), _MODEL)
    if answer is None:
        return None
    score, at = answer
    threshold = _MIN_PROMINENCE if _MODEL is None else _MODEL[2]
    if score < threshold:
        return []
    return [dict(code="voiced_whisper", at_s=at, retry=False, action="Listen for a pitched section in the requested whisper. Decide whether the contrast fits this line.")]
