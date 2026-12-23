"""Advisory checks for the separated bed under a dubbing preview.

Two stem envelopes that rise together cannot prove that words are audible.
Use this hint only for very faint, intermittent residuals that follow a
prominent vocal. A steady background, an actual ambience bed and silence
should not result in a suggestion to remove the bed.
"""
from dataclasses import dataclass

import numpy as np
import soundfile as sf


@dataclass(frozen=True)
class Residual:
    at_s: float
    level_db: float
    envelope_match: float


def _levels(stream, start, seconds):
    rate = stream.samplerate
    step = round(rate / 25)
    count = int(seconds * rate) // step
    stream.seek(round(start * rate))
    data = stream.read(count * step, always_2d=True, dtype="float32")
    if len(data) != count * step or not np.isfinite(data).all():
        return None
    return np.sqrt(np.mean(data.reshape(count, -1).astype(np.float64)**2, axis=1))


def residual(voice, backing, start, seconds, *, dialogue=()):
    """Inspect at most the preview. Time is relative to the visible clip's start."""
    if start < 0 or seconds < 1:
        return None
    try:
        with sf.SoundFile(voice) as a, sf.SoundFile(backing) as b:
            if (a.samplerate != b.samplerate or not 8000 <= a.samplerate <= 96000
                    or max(a.channels, b.channels) > 2):
                return None
            vocal, bed = (_levels(stream, start, min(seconds, 35)) for stream in (a, b))
    except (OSError, ValueError, RuntimeError):
        return None
    if vocal is None or bed is None:
        return None
    norm = np.linalg.norm
    source, other = norm(vocal), norm(bed)
    if source < 1e-6 or other < 1e-6:
        return None
    db = 20 * np.log10(other / source)
    audible = 20 * np.log10(max(bed))
    if db > -35 or not -85 <= audible <= -45 or np.median(bed) > .5 * max(bed):
        return None
    similarity = float(np.dot(vocal, bed) / (source * other))
    if similarity >= .8:
        # Send the listener to a gap when the new voice would otherwise
        # mask a residual. Windows use seconds on the visible clip clock.
        times = np.arange(len(bed)) / 25
        exposed = bed.copy()
        for begin, end in dialogue:
            exposed[(times + .04 > begin) & (times < end)] = 0
        position = np.argmax(exposed if np.max(exposed) >= 10 ** (-85 / 20) else bed)
        return Residual(int(position) / 25, float(db), similarity)
    return None
