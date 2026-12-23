"""Check an intentional score break on separately mixed music tracks only."""

from __future__ import annotations

import math

import numpy as np

from kakapo.project import mixdown

from . import mix_stream
from .report import Review

WINDOW_S = 0.1
THRESHOLD_DBFS = -48


def _measure(music, start, stop):
    """Measure the loudest channel per window before master limiting.

    Anchor the windows to the selected line. Zero-pad its final partial
    window so a boundary sample cannot count as a whole window of music.
    """
    width = round(music.rate * WINDOW_S)
    threshold = 10 ** (THRESHOLD_DBFS / 10)
    first = last = None
    highest = affected = 0
    at = start
    for block in music.blocks(size=width, start=start, stop=stop):
        power = float(np.square(block, dtype=np.float64).sum(axis=0).max()) / width
        highest = max(highest, power)
        if power >= threshold:
            if first is None:
                first = at
            last = at + len(block)
            affected += len(block)
        at += len(block)
    return dict(window_s=width / music.rate, threshold_dbfs=THRESHOLD_DBFS, clear=first is None,
                max_rms_dbfs=10 * math.log10(highest) if highest else None,
                affected_s=affected / music.rate), first, last


def inspect(review: Review, project, artifacts, times, clip_id, *, replacement=None):
    """The reviewed mix has already verified and stamped the playing artifacts."""
    playing = mixdown.playing_tracks(project)
    track = next((t for t in playing if t.kind == "dialogue" and clip_id in t.clips), None)
    clip = project.clips.get(clip_id)
    if (not track or not clip or clip.track != track.id or not clip.take or clip.status != "ok"
            or clip_id not in times or times[clip_id][1] <= 0):
        return review.require("music_break", "playing_line_needed")
    tracks = {t.id for t in playing if t.kind == "music" and t.clips}
    if not tracks:
        return review.require("music_break", "playing_music_needed")
    try:
        line = mix_stream.clip_source(project, track, clip, artifacts, times)
        if line.end - line.at < round(WINDOW_S * project.sample_rate):
            return review.require("music_break", "longer_passage_needed")
        # A silent or panned-out placeholder does not establish a dialogue cue.
        if not any(np.max(np.abs(block)) >= 1e-5 for block in line.read(0, line.end - line.at)):
            return review.require("music_break", "insufficient_dialogue")
        music = mix_stream.Timeline(project, artifacts, tracks, times=times, replacement=replacement)
        measurement, first, last = _measure(music, line.at, line.end)
    except (KeyError, ValueError, OSError, RuntimeError, OverflowError):
        return review.require("music_break", "unreadable_stems")
    review.checked("music_break", dict(clip=clip.id, name=clip.name or track.name, music_tracks=len(tracks),
                                       start_s=line.at / music.rate, end_s=line.end / music.rate,
                                       scope="music_tracks_only", **measurement))
    if first is not None:
        review.flag("music_over_line", "music_break", "Listen for music under this line and adjust the score if needed.",
                    at=first / music.rate, end=last / music.rate, action="ask", clip=clip.id,
                    affected_s=measurement["affected_s"])
