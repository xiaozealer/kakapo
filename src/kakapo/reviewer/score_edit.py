"""A reversible gain envelope on one music clip, in the source's own sample clock."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, hidden

from . import mix_stream

OP = "music_break"
DUCK_OP = "music_duck"
FADE_S = 0.1
UNVERIFIED = "The score edit could not be verified. The original mix is unchanged."


@dataclass(frozen=True)
class Edit:
    clip: str
    line: str | None
    take: str
    rate: int
    at: int
    start: int
    end: int
    fade: int
    reduction_db: int = 0

    @property
    def op(self):
        return DUCK_OP if self.reduction_db else OP

    @property
    def span(self):
        """On the timeline, including both fades."""
        return self.at - self.fade, self.at + self.end - self.start + self.fade

    @property
    def args(self):
        # The line is a timing cue. Its words and voice are never copied into the score.
        parameters = dict(reduction_db=self.reduction_db) if self.reduction_db else dict(line=self.line)
        return dict(clip=self.clip, start=self.start, end=self.end, sample_rate=self.rate,
                    fade_frames=self.fade, training_allowed=False, **parameters)

    def write(self, source, path):
        """Leave even the material outside the current trim intact for future edits."""
        with sf.SoundFile(source) as original, sf.SoundFile(
            path, "x", samplerate=self.rate, channels=original.channels, subtype=original.subtype
        ) as output:
            for block in original.blocks(blocksize=mix_stream.BLOCK, dtype="float64", always_2d=True):
                if not np.isfinite(block).all():
                    raise ProjectError(UNVERIFIED)
                at = output.tell()
                if at + len(block) > self.start - self.fade and at < self.end + self.fade:
                    frames = np.arange(at, at + len(block))
                    # Keep the gain steady across breaths to avoid audible pumping.
                    distance = np.maximum(self.start - frames, frames - self.end + 1)
                    gain = 0.5 - 0.5 * np.cos(np.clip(distance / self.fade, 0, 1) * np.pi)
                    if self.reduction_db:
                        gain = 10 ** ((gain - 1) * self.reduction_db / 20)
                    block *= gain[:, None]
                output.write(block)
        self._verify(source, path)

    def _verify(self, source, path):
        with sf.SoundFile(source) as original, sf.SoundFile(path) as edited:
            if (edited.frames, edited.channels, edited.samplerate, edited.subtype) != (
                original.frames, original.channels, original.samplerate, original.subtype
            ):
                raise ProjectError(UNVERIFIED)
            for block in original.blocks(blocksize=mix_stream.BLOCK, dtype="int32", always_2d=True):
                at = edited.tell()
                after = edited.read(len(block), dtype="int32", always_2d=True)
                frames = np.arange(at, at + len(block))
                outside = (frames < self.start - self.fade) | (frames >= self.end + self.fade)
                if not np.array_equal(block[outside], after[outside]):
                    raise ProjectError(UNVERIFIED)
                inside = (frames >= self.start) & (frames < self.end)
                if self.reduction_db:
                    # Allow one PCM quantization step, including negative samples.
                    step = 1 << (32 - int(original.subtype.removeprefix("PCM_")))
                    want = block[inside] * (10 ** (-self.reduction_db / 20))
                    if np.any(np.abs(after[inside] - want) > step):
                        raise ProjectError(UNVERIFIED)
                elif after[inside].any():
                    raise ProjectError(UNVERIFIED)


def plan(project, artifacts, times, cue):
    """Restrict A/B to short lines entirely covered by a single editable PCM score."""
    rate = project.sample_rate
    at, stop = round(cue["start_s"] * rate), round(cue["end_s"] * rate)
    # The standard eight-second audition has two seconds of pre-roll.
    if stop - at > 5.5 * rate:
        return None, "shorter_music_cue_needed"
    return region(project, artifacts, times, at, stop, FADE_S, line=cue["clip"])


def region(project, artifacts, times, at, stop, fade_s, *, line=None, reduction_db=0):
    """Require one editable score, including the full transitions on both sides."""
    rate = project.sample_rate
    fade = round(fade_s * rate)
    candidates = []
    for track in mixdown.playing_tracks(project):
        if track.kind != "music":
            continue
        for clip in mixdown.unmuted_clips(project, track):
            source = mix_stream.clip_source(project, track, clip, artifacts, times)
            if source.at < stop + fade and source.end > at - fade:
                candidates.append((track, clip, source))
    if len(candidates) != 1:
        return None, "one_score_needed"
    track, clip, source = candidates[0]
    if track.extra.get(LOCKED) or hidden(track) or clip.kind != "audio":
        return None, "editable_score_needed"
    info = sf.info(artifacts.path(clip.take))
    record = artifacts.record(clip.take)
    if (info.samplerate != rate or info.format not in ("WAV", "WAVEX")
            or info.subtype not in ("PCM_16", "PCM_24", "PCM_32")
            or record.get("dur") != info.frames / rate):
        return None, "pcm_score_needed"
    if info.frames * info.channels > 64_000_000:
        return None, "shorter_score_needed"
    if source.at > at - fade or source.end < stop + fade:
        return None, "score_edges_needed"
    start = max(0, round(float(clip.trim.get("start_s") or 0) * rate)) + at - source.at
    return Edit(clip.id, line, clip.take, rate, at, start, start + stop - at, fade, reduction_db), None
