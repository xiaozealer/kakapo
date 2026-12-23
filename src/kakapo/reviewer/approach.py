"""Check an isolated approaching footstep cue against the dialogue it precedes.

Inputs are rendered post-pan WAV stems on the same clock. The caller must
verify their origin. Equal file lengths alone cannot prove synchronization.
This meters acoustic evidence, not source identity or perceived realism.
"""

from __future__ import annotations

import os

import numpy as np
import soundfile as sf

from .report import Review

MIN_GAP = .06
MAX_GAP = .35


def _power(audio, hop):
    """L/R energy in 10 ms bins. Keep only the envelopes of long selections."""
    windows = []
    for block in audio.blocks(blocksize=hop * 100, dtype="float32", always_2d=True):
        if not np.isfinite(block).all():
            return None
        if len(block) % hop:
            block = np.pad(block, ((0, -len(block) % hop), (0, 0)))
        window = block.reshape(-1, hop, audio.channels)
        windows.append(np.mean(np.square(window, dtype=np.float64), axis=1))
    if not windows:
        return None
    return np.concatenate(windows)


def _active(energy):
    # Ignore a quiet noise floor and clicks confined to one 10 ms bin.
    mask = energy > max(1e-6, energy.max() * 10 ** (-32 / 10))
    pairs = mask[1:] & mask[:-1]
    return np.flatnonzero(np.r_[pairs, False] | np.r_[False, pairs])


def _contacts(power, tick, seconds):
    active = _active(power.mean(axis=1))
    if not len(active):
        return []
    # A heel and toe can be separated by a short quiet interval.
    groups = np.split(active, np.flatnonzero(np.diff(active) * tick > .13) + 1)
    if not 4 <= len(groups) <= 96:
        return []
    hits = []
    for group in groups:
        a, b = group[0], group[-1] + 1
        if (b - a) * tick > .55:
            return []
        left, right = power[a:b].sum(axis=0)
        # Energy balance recovers the project's equal-power pan for a mono
        # source. An independent stereo recording can only approximate it.
        balance = float((right - left) / (right + left))
        hits.append(dict(start_s=round(float(a * tick), 6), end_s=round(min(seconds, float(b * tick)), 6),
                         pan=balance, peak_rms_db=float(10 * np.log10(power[a:b].mean(axis=1).max()))))
    return hits


def inspect(review: Review, effect_stem, speech_stem, *, side: str):
    """Require co-timed 1–60 s WAVs at 8–96 kHz. Times are relative to the shared start.

    The effect must be an isolated stereo series of at least four footfalls.
    The mono or stereo speech stem starts with the intended reply, including
    its leading silence. Audible breaths count towards the speech boundary.
    """
    if side not in ("left", "right"):
        return review.require("approach", "approach_side_needed")
    try:
        with sf.SoundFile(os.fspath(effect_stem)) as effect, sf.SoundFile(os.fspath(speech_stem)) as speech:
            rate = effect.samplerate
            if any(a.format not in {"WAV", "WAVEX", "RF64"} for a in (effect, speech)):
                return review.require("approach", "wav_stems_needed")
            if effect.channels != 2 or speech.channels not in (1, 2):
                return review.require("approach", "stereo_effect_needed")
            if rate != speech.samplerate or effect.frames != speech.frames:
                return review.require("approach", "matching_clocks_needed")
            seconds = effect.frames / rate
            if not 8000 <= rate <= 96000 or not 1 <= seconds <= 60:
                return review.require("approach", "short_stems_needed")
            hop = round(rate / 100)
            steps, voice = _power(effect, hop), _power(speech, hop)
            if steps is None or voice is None or len(steps) != len(voice):
                return review.require("approach", "invalid_signal")
    except (OSError, ValueError, TypeError, sf.SoundFileError):
        return review.require("approach", "wav_stems_needed")

    tick = hop / rate
    hits = _contacts(steps, tick, seconds)
    if not hits:
        return review.require("approach", "separate_steps_needed")
    active = _active(voice.mean(axis=1))
    if not len(active):
        return review.require("approach", "audible_reply_needed")
    # A brief isolated noise can be far earlier than the dialogue. Retain
    # an initial consonant when more speech follows it promptly. Otherwise
    # there is no safe way to tell a click from a deliberate sound or breath.
    support = np.searchsorted(active, active[0] + round(.18 / tick))
    # Sustained bleed above the same activity threshold can erase the quiet
    # lead-in. In that case even a long run gives no reliable start point.
    if support * tick < .065 or len(active) >= .9 * len(voice):
        return review.require("approach", "unclear_reply_onset")

    n = max(1, len(hits) // 4)
    start, end = hits[0]["start_s"], hits[-1]["end_s"]
    onset = round(float(active[0] * tick), 6)
    gap = round(onset - end, 6)

    def edges(key):
        return tuple(float(np.median([hit[key] for hit in part])) for part in (hits[:n], hits[-n:]))

    initial, final = edges("pan")
    far, near = edges("peak_rms_db")
    rise = near - far
    review.checked("approach", dict(side=side, contacts=hits, initial_pan=initial, final_pan=final,
                                    rise_db=rise, last_sound_s=end, speech_s=onset, gap_s=gap,
                                    gap_range_s=[MIN_GAP, MAX_GAP], resolution_s=tick))
    direction = -1 if side == "left" else 1
    if direction * initial < .30:
        review.flag("approach_side", "approach", "Move the first steps to the requested side.",
                    at=start, end=hits[n - 1]["end_s"], action="repair", expected=side, initial_pan=initial)
    elif (abs(final) > .35 or direction * (initial - final) < .25
          or any(direction * hit["pan"] < -.35 for hit in hits)):
        review.flag("approach_pan", "approach", "Bring the footsteps toward the centre as they approach.",
                    at=start, end=end, initial_pan=initial, final_pan=final)
    if rise < 4:
        review.flag("approach_level", "approach", "Check the distance cue. The last steps should sound closer.",
                    at=start, end=end, rise_db=rise)
    if gap < MIN_GAP:
        review.flag("approach_late", "approach", "Move the final step earlier to leave a short gap before speech.",
                    at=hits[-1]["start_s"], end=end, action="repair", gap_s=gap)
    elif gap > MAX_GAP:
        review.flag("approach_early", "approach", "Bring the final step closer to the start of speech.",
                    at=end, end=onset, action="repair", gap_s=gap)
