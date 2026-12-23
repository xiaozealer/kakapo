"""Find sustained competition with dialogue on the timeline's audible tracks.

This is a speech-band level comparison. It cannot decide whether a listener
understood the words, which is why every finding requests a listen.
"""

from __future__ import annotations

import numpy as np

from kakapo.project import mixdown

from . import mix_stream
from .report import Review

WINDOW_S = 0.4
MIN_WINDOWS = 3
BRIDGE_WINDOWS = 2
ACTIVE_DB = -43
MARGIN_DB = 6


def _powers(project, artifacts, selected, times, *, replacement=None, window=None):
    # Mix before limiting. Placement still includes anchors outside the
    # selected tracks, and a locked narrator is audible unless muted.
    mix = mix_stream.Timeline(project, artifacts, selected, times=times, replacement=replacement)
    rate = mix.rate
    # Average ten short Hann spectra per window. Batching bounds extra memory
    # independently of episode length. Keep left/right separate through scoring.
    size = round(rate * WINDOW_S / 10)
    width = 10 * size
    taper = np.hanning(size).astype(np.float32)[None, :, None]
    norm = 2 / (size * float((taper * taper).sum()))
    frequencies = np.fft.rfftfreq(size, 1 / rate)
    band = (frequencies >= 250) & (frequencies <= min(4200, rate * 0.45))
    offset, stop = (0, mix.frames) if window is None else (round(s * rate) for s in window)
    frames = max(0, min(mix.frames, stop) - offset) // width
    powers = np.zeros((frames, project.channels))
    # A guest may appear late in a long episode. Skip complete silent windows
    # before and after this subgroup without changing its project timestamps.
    i = max(0, (mix.sources[0].at - offset) // width)
    end = min(frames, max((src.end - offset + width - 1) // width for src in mix.sources))
    for block in mix.blocks(size=max(1, mix_stream.BLOCK // width) * width,
                            start=offset + i * width, stop=offset + end * width):
        n = len(block) // width
        if not n:
            break
        samples = block[:n * width].reshape(-1, size, project.channels)
        spectrum = np.fft.rfft(samples * taper, axis=1)[:, band]
        power = np.sum(np.square(np.abs(spectrum), dtype=np.float64), axis=1) * norm
        powers[i:i + n] = power.reshape(-1, 10, project.channels).mean(axis=1)
        i += n
    if not np.isfinite(powers).all():
        raise ValueError("Invalid levels")
    return powers, width / rate


def _spans(low):
    # Bridge short breaths before judging total exposure. Several short bursts
    # can hide half a sentence even if none on its own lasts 1.2 seconds.
    groups = []
    edges = np.flatnonzero(np.diff(np.r_[False, low, False]))
    for start, end in edges.reshape(-1, 2):
        if groups and start - groups[-1][1] <= BRIDGE_WINDOWS:
            start = groups.pop()[0]
        groups.append((int(start), int(end)))
    return [(a, b) for a, b in groups if low[a:b].sum() >= MIN_WINDOWS]


def _sustained_margin(values):
    """Lowest margin sustained long enough to flag, ignoring isolated dips.

    Search thresholds using the same breath and duration rules as the finding.
    A long passage can include a quieter turn that the overall percentile misses.
    """
    levels = np.unique(values[values < MARGIN_DB])
    low, high = 0, len(levels) - 1
    while low < high:
        middle = (low + high) // 2
        if _spans(values <= levels[middle]):
            high = middle
        else:
            low = middle + 1
    return float(levels[low])


def _levels(project, artifacts, dialogue, bed, *, replacement=None, window=None):
    """Worst foreground-to-bed margin by channel, independent of louder speakers."""
    times = mix_stream.placements(project, artifacts)
    voice, step = _powers(project, artifacts, dialogue, times, window=window)
    music, _ = _powers(project, artifacts, bed, times, replacement=replacement, window=window)
    # An isolated resampled take can end one frame beyond its assigned slot.
    size = min(len(voice), len(music))
    voice, music = voice[:size], music[:size]
    independent = np.zeros_like(voice)
    active = np.zeros(size, dtype=bool)
    margins = np.full_like(voice, np.inf)
    threshold = 10 ** (ACTIVE_DB / 10)
    for track in dialogue:
        stem = voice if len(dialogue) == 1 else _powers(project, artifacts, {track}, times, window=window)[0]
        n = min(size, len(stem))
        power = stem[:n]
        independent[:n] += power
        speaking = power > threshold
        active[:n] |= speaking.any(axis=1)
        # Only compare a channel where this voice is actually present. A
        # hard-panned effect cannot mask a voice entirely on the other side.
        shared = speaking & (music[:n] > 1e-6)
        difference = 10 * np.log10(np.maximum(1e-18, power) / np.maximum(1e-18, music[:n]))
        np.minimum(margins[:n], difference, out=margins[:n], where=shared)
    # A substantial loss relative to the isolated tracks points to destructive
    # summing. Silence in the summed stem alone cannot distinguish this from a pause.
    cancelled = ((independent > threshold) & (voice <= 0.01 * independent)).any(axis=1)
    return step, active, margins, cancelled


def inspect(review: Review, project, artifacts, *, replacement=None, window=None):
    """Optionally restrict measurement to [start, stop) seconds, retaining project timestamps."""
    origin = window[0] if window else 0.
    if window is not None and not 0 <= origin < window[1] < float("inf"):
        return review.require("masking", "invalid_window")
    playing = mixdown.playing_tracks(project)
    dialogue = [t.id for t in playing if t.kind == "dialogue" and t.clips]
    bed = {t.id for t in playing if t.kind in {"music", "effects", "reference"} and t.clips}
    if not dialogue or not bed:
        return review.require("masking", "separate_dialogue_and_bed_needed")
    try:
        for track in playing:
            if track.id not in dialogue and track.id not in bed:
                continue
            for cid in track.clips:
                clip = project.clips[cid]
                if not clip.take or clip.status != "ok" or not artifacts.path(clip.take).is_file():
                    return review.require("masking", "incomplete_stems")
        step, active, margins, cancelled = _levels(project, artifacts, dialogue, bed, replacement=replacement, window=window)
    except (KeyError, ValueError, OSError, RuntimeError):
        return review.require("masking", "unreadable_stems")

    if active.sum() < MIN_WINDOWS:
        return review.require("masking", "insufficient_dialogue")
    margin = margins.min(axis=1)
    shared = np.isfinite(margin)
    low = margin < MARGIN_DB
    spans = _spans(low)
    losses = _spans(cancelled)
    review.checked("masking", dict(
        window_s=step, active_windows=int(active.sum()), overlap_windows=int(shared.sum()),
        threshold_db=MARGIN_DB, minimum_s=round(step * MIN_WINDOWS, 6), regions=len(spans),
        below_target_windows=int(low.sum()),
        dialogue_tracks=len(dialogue), cancellation_regions=len(losses),
        median_margin_db=float(np.median(margin[shared])) if shared.any() else None,
    ))
    if spans or losses:
        review.uncertain["masking"] = "listen_in_context"
    for start, end in losses:
        review.flag("dialogue_cancellation", "masking", "Dialogue drops sharply when tracks play together. Check their phase.",
                    at=round(origin + start * step, 6), end=round(origin + end * step, 6),
                    affected_s=round(float(cancelled[start:end].sum()) * step, 6))
    for start, end in spans:
        affected = margin[start:end][low[start:end]]
        channels = np.flatnonzero((margins[start:end] < MARGIN_DB).any(axis=0))
        channel = ("left", "right")[channels[0]] if project.channels == 2 and len(channels) == 1 else None
        review.flag("masked_dialogue", "masking", "Listen for words covered by other tracks.",
                    at=round(origin + start * step, 6), end=round(origin + end * step, 6), action="ask",
                    channel=channel, margin_db=float(np.median(affected)), p20_margin_db=float(np.percentile(affected, 20)),
                    sustained_margin_db=_sustained_margin(margin[start:end]),
                    affected_s=round(len(affected) * step, 6))
