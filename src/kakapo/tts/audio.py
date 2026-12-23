"""Gain processing for generated speech and chapter exports."""
import soundfile as sf

from kakapo.storage import atomic_output


def limit(y, sr, ceiling=10 ** (-1 / 20), attack=0.005, release=0.08):
    """A look-ahead peak limiter: the signal's gain is lowered just before and around each peak that would pass `ceiling`
    (attack seconds ahead, recovering over `release` seconds), so a louder line keeps its loudness without clipping."""
    import numpy as np

    a = np.abs(y) if y.ndim == 1 else np.abs(y).max(axis=1)
    if not len(a) or a.max() <= ceiling:
        return y
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-9))  # the gain each sample needs
    look = max(1, int(attack * sr))
    k = np.lib.stride_tricks.sliding_window_view(np.concatenate([need, np.ones(look - 1)]), look).min(axis=1)  # look ahead
    g, out, r = 1.0, np.empty_like(k), 1 - np.exp(-1 / (release * sr))
    for i, v in enumerate(k):  # instant attack (the look-ahead already starts early), smooth release
        g = v if v < g else g + (v - g) * r
        out[i] = g
    y = y * (out if y.ndim == 1 else out[:, None])
    return np.clip(y, -ceiling, ceiling)


def write_gain(source, destination, gain_db, *, subtype=None):
    """Preserve the source precision unless the caller requests an export format."""
    y, sr = sf.read(source, dtype="float32")
    y = limit(y * 10 ** (gain_db / 20), sr)
    with atomic_output(destination) as tmp:
        sf.write(tmp, y, sr, subtype=subtype or sf.info(source).subtype)
