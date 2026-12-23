"""Find newly quiet spans in time-preserving edits, even when both transcripts agree.

The original can contain sound that was removed intentionally. Report the
audible difference for comparison without claiming a specific missing word.
"""

from __future__ import annotations

import numpy as np
import soundfile as sf

_HZ = 100  # Compare on elapsed time, including across different sample rates.
_MAX_SECONDS = 3 * 60 * 60


def _levels(path):
    """One channel-safe RMS value every 10 ms. Keep only levels across blocks."""
    with sf.SoundFile(path) as audio:
        rate = audio.samplerate
        n = audio.frames * _HZ // rate
        if n < 12 or n > _MAX_SECONDS * _HZ:
            return None
        levels = np.empty(n, dtype=np.float32)
        for i in range(0, n, _HZ):
            frames = min(n - i, _HZ)
            samples = audio.read(rate, dtype="float32", always_2d=True)
            if not np.isfinite(samples).all():
                return None
            edges = np.arange(frames + 1) * rate // _HZ
            power = np.square(samples[:edges[-1]], dtype=np.float64)
            mean = np.add.reduceat(power, edges[:-1], axis=0) / np.diff(edges)[:, None]
            levels[i:i + frames] = 10 * np.log10(np.maximum(mean.max(axis=1), 1e-12))
        return levels


def losses(source, output):
    """Conservative near-silence gate. Ignore steady gain changes and quiet background."""
    before, after = _levels(source), _levels(output)
    if before is None or after is None or abs(len(before) - len(after)) > 1:
        return None
    n = min(len(before), len(after))
    before, after = before[:n], after[:n]
    # Hum and broadband noise can be loud enough to fill every pause.
    # Require a rise above the local noise floor as well as proximity
    # to speech peaks. Limit the floor for continuously voiced passages.
    low, high = np.percentile(before, [5, 90])
    active = before >= max(-54, high - 18, min(high - 6, low + 6))
    output_level = np.percentile(after, 90)
    anchors = active & (after > max(-70, output_level - 18))
    if np.count_nonzero(anchors) < 5:
        return None
    change = after - before
    gain = float(np.median(change[anchors]))
    quiet = min(-46, output_level - 30)
    # Separate duration from loudness. A lost syllable may begin with
    # a quiet consonant, or contain short closures before a loud vowel.
    lost = (before > -78) & (change < gain - 30) & (after < quiet)
    indices = np.flatnonzero(lost)
    if not indices.size:
        return []
    gaps = np.flatnonzero(np.diff(indices) > 3) + 1
    spans = []
    for start, end in zip(np.r_[0, gaps], np.r_[gaps, indices.size]):
        if end - start < 8:
            continue
        ix = indices[start:end]
        voiced = ix[active[ix]]
        if len(voiced) < 5:
            continue
        # Preserve up to 60 ms of context at each end. Removing the noise
        # in a long surrounding pause should not move the listen point.
        first = max(ix[0], voiced[0] - 6)
        last = min(ix[-1], voiced[-1] + 6)
        spans.append((int(first) / _HZ, (int(last) + 1) / _HZ))
    return spans


def inspect(review, audio, source):
    if not source or not source.aligned:
        return
    spans = losses(source.path, audio.path)
    if spans is None:
        return review.require("dropouts", "insufficient_signal")
    review.checked("dropouts", dict(count=len(spans), seconds=sum(end - start for start, end in spans)))
    # Limit the number of issue rows on a long damaged recording.
    longest = sorted(spans, key=lambda span: span[1] - span[0], reverse=True)[:8]
    for start, end in sorted(longest):
        review.flag("dropout", "dropouts", "Sound drops out here. Compare with the original for lost speech.",
                    at=start, end=end, source_at_s=start)
