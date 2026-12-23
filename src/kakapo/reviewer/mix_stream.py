"""Stream a long timeline for review, in the export mixer's sample clock.

Each clip retains resampler state between blocks. Mixing order, gain, pan,
source fades and conversion to project channels match project.mixdown.mix.
The limiter sees real samples on both sides of a block, including the next
clip. Independent playback cursors share only the clip descriptions.
"""

from __future__ import annotations

import io
import math
from collections import deque
from collections.abc import Callable, Generator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import MAX_S, ProjectError, duration, resolve

BLOCK = 65536


def _samples(file, trim_start, start, stop, fade, length):
    """Same raised cosine as mixdown.fade_out, without allocating a full fade."""
    if file.tell() != trim_start + start:
        file.seek(trim_start + start)
    x = file.read(stop - start, dtype="float32", always_2d=True)
    if len(x) != stop - start or not np.isfinite(x).all():
        raise ProjectError("The mix contains missing or unreadable audio.")
    edge = length - fade
    if fade > 1 and stop > edge:
        pos = np.arange(max(start - edge, 0), stop - edge, dtype=np.float64)
        phase = (pos * (np.pi / (fade - 1))).astype(np.float32)
        x[-len(phase):] *= (0.5 * (1 + np.cos(phase)))[:, None]
    return x


def _converted(file, start, count, fade, rate, total, left, right):
    """Resample after the source fade. Linear interpolation needs one source sample ahead."""
    source_rate = file.samplerate
    if rate == source_rate:
        for i in range(left, right, BLOCK):
            yield _samples(file, start, i, min(right, i + BLOCK), fade, count)
    elif mixdown.soxr is not None:
        if not hasattr(mixdown.soxr, "ResampleStream"):
            raise ProjectError("Update the audio resampler to review long mixes with different sample rates.")
        converter = mixdown.soxr.ResampleStream(source_rate, rate, file.channels, dtype="float32", quality="HQ")
        size = min(BLOCK, max(1, BLOCK * source_rate // rate))
        # Seeking into a stateful resampler would change the waveform. For
        # mixed-rate auditions advance only intersecting clips to the cue.
        position = 0
        for i in range(0, count, size):
            stop = min(count, i + size)
            x = _samples(file, start, i, stop, fade, count)
            data = converter.resample_chunk(x, last=stop == count)
            end = position + len(data)
            # SOXR can round a fractional final frame differently from the
            # timeline. Keep the cue clock fixed: crop one surplus frame at
            # the right edge or leave a missing frame silent, as in mixdown.
            if end > total + 1 or (stop == count and end < total - 1):
                raise ProjectError("The resampled length differs from the timeline.")
            if position < right and end > left:
                yield data[max(0, left - position):right - position]
            position = end
            if position >= right and right < total:
                return
        if position < right:
            yield np.zeros((1, file.channels), dtype=np.float32)
    else:
        size = min(BLOCK, max(1, (BLOCK - 2) * rate // source_rate))
        for i in range(left, right, size):
            positions = np.arange(i, min(right, i + size), dtype=np.float64) * (source_rate / rate)
            first, end = min(count - 1, int(positions[0])), min(count, int(positions[-1]) + 2)
            x = _samples(file, start, first, end, fade, count)
            times = np.arange(first, end, dtype=np.float64)
            yield np.stack([np.interp(positions, times, ch) for ch in x.T], axis=1).astype(np.float32)


def _clip(path, project, track, clip, start, count, total, left, right):
    gain = np.float32(10 ** ((clip.gain_db + track.gain_db) / 20.0))
    with sf.SoundFile(path) as file:
        fade = min(count, round(float(clip.trim.get("fade_out_s") or 0) * file.samplerate))
        for samples in _converted(file, start, count, fade, project.sample_rate, total, left, right):
            if not len(samples):
                continue
            out = mixdown.to_channels(samples, project.channels) * gain
            if project.channels == 2 and clip.pan:
                out *= np.sqrt([1 - clip.pan, 1 + clip.pan], dtype=np.float32)
            yield out


def _stamp(path):
    # Artifacts are immutable. A seek must never splice a different recording
    # into a previous audition, even when the replacement has the same size.
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class _Source:
    order: int
    at: int
    end: int
    path: Path
    stamp: tuple
    read: Callable[[int, int], Generator[np.ndarray]]
    blocks: Generator[np.ndarray] | None = None
    pending: np.ndarray | None = None

    def current(self):
        try:
            return _stamp(self.path) == self.stamp
        except OSError:
            return False

    def begin(self, left, right):
        self.end = min(self.end, right)
        self.blocks = self.read(max(0, left - self.at), self.end - self.at)

    def add(self, block, position):
        start = max(0, self.at - position)
        end = min(len(block), self.end - position)
        while start < end:
            if self.pending is None or not len(self.pending):
                self.pending = next(self.blocks, None)
                if not self.current():
                    raise ProjectError("This recording changed. Request a new preview.")
                if self.pending is None:
                    raise ProjectError("A take ended before its expected duration.")
            n = min(len(self.pending), end - start)
            block[start:start + n] += self.pending[:n]
            self.pending = self.pending[n:]
            start += n
        if self.end <= position + len(block):
            if len(self.pending) or next(self.blocks, None) is not None:
                raise ProjectError("A resampled take exceeded its expected duration.")
            self.pending = None


def clip_source(project, track, clip, artifacts, times, order=0, *, replacement=None):
    """Use the same trimmed sample range for a single cue and for the full mix."""
    at = round(times[clip.id][0] * project.sample_rate)
    if not clip.take or clip.status != "ok":
        raise ProjectError("Finish or mute incomplete tracks before reviewing the mix.")
    path = artifacts.path(clip.take)
    if path.is_symlink() or path.resolve().parent != artifacts.root.resolve() / clip.take[:2] or path.stem != clip.take:
        raise ProjectError("This recording is unavailable.")
    # A private render may replace one occurrence, never every clip reusing a take.
    if replacement is not None and replacement[0] == clip.id:
        path = Path(replacement[1])
    stamp = _stamp(path)
    info = sf.info(path)
    rate = info.samplerate
    if not 8000 <= rate <= 192000 or info.channels not in (1, 2):
        raise ProjectError("Choose mono or stereo source files between 8 and 192 kHz.")
    first = max(0, round(float(clip.trim.get("start_s") or 0) * rate))
    end = clip.trim.get("end_s")
    stop = info.frames if end is None else min(info.frames, round(float(end) * rate))
    count = stop - first
    if count <= 0:
        raise ProjectError("Check the trim points before reviewing the mix.")
    exact = count * project.sample_rate / rate
    total = round(exact) if mixdown.soxr is None else int(exact + 0.5)
    return _Source(order, at, at + total, path, stamp, partial(_clip, path, project, track, clip, first, count, total))


def placements(project, artifacts):
    """Reuse the full timeline clock across metered subgroups."""
    return resolve(project, lambda key: mixdown._dur(artifacts, key))


class Timeline:
    """A snapshot of audible clips. A subgroup still uses every track for placement."""

    def __init__(self, project, artifacts, selected=None, *, times=None, replacement=None):
        if times is None:
            times = placements(project, artifacts)
        seconds = duration(times)
        if not 0 < seconds <= MAX_S:
            raise ProjectError("Choose a nonempty mix of up to 24 hours.")
        self.rate = project.sample_rate
        self.channels = project.channels
        self.frames = math.ceil(seconds * self.rate)
        sources = []
        for track in mixdown.playing_tracks(project):
            if selected is not None and track.id not in selected:
                continue
            for clip in mixdown.unmuted_clips(project, track):
                source = clip_source(project, track, clip, artifacts, times, len(sources),
                                     replacement=replacement)
                self.frames = max(self.frames, source.end)
                if source.end > source.at:
                    sources.append(source)
        if not sources or self.frames > self.rate * MAX_S:
            raise ProjectError("Choose a mix with playable tracks lasting up to 24 hours.")
        self.sources = sorted(sources, key=lambda source: source.at)

    def current(self):
        return all(source.current() for source in self.sources)

    def blocks(self, size=BLOCK, *, start=0, stop=None):
        stop = self.frames if stop is None else min(stop, self.frames)
        sources = deque(self.sources)
        active = []
        try:
            for at in range(start, stop, size):
                end = min(at + size, stop)
                block = np.zeros((end - at, self.channels), dtype=np.float32)
                while sources and sources[0].at < end:
                    clip = sources.popleft()
                    if clip.end > start:
                        source = replace(clip)
                        source.begin(start, stop)
                        active.append(source)
                # Simultaneous clips accumulate in export order, not start-time order.
                for source in sorted(active, key=lambda c: c.order):
                    source.add(block, at)
                active = [s for s in active if s.end > end]
                if not np.isfinite(block).all():
                    raise ProjectError("The mix contains invalid audio levels.")
                yield block
        finally:
            for source in active:
                source.blocks.close()

    def limited_blocks(self, *, start=0, stop=None, meter=None):
        """Emit [start, stop) with the same look-around as a full limited mix."""
        stop = self.frames if stop is None else min(stop, self.frames)
        if start >= stop:
            return
        guard = _guard(self.rate)
        at = max(0, start - guard)
        blocks = self.blocks(start=at, stop=stop + guard)
        current = next(blocks)
        previous = current[:0]
        while at < stop:
            following = next(blocks, current[:0])
            first, last = max(0, start - at), min(len(current), stop - at)
            if meter is not None:
                meter.observe(current[first:last], at + first)
            context = np.concatenate((previous, current, following[:guard]))
            limited = mixdown.limit(context, self.rate)
            yield limited[len(previous) + first:len(previous) + last]
            at += len(current)
            previous, current = current[-guard:], following


def _guard(rate):
    # The running minimum reaches one radius in either direction. Smoothing
    # adds at most another radius, so no block edge behaves like a file edge.
    return 2 * max(1, int(mixdown.LIMIT_WINDOW_S * rate))


@dataclass
class Peak:
    """The first highest sample entering the export limiter, on the project clock."""

    amplitude: float = 0.0
    frame: int = 0

    def observe(self, samples, start=0):
        for offset in range(0, len(samples), BLOCK):
            values = np.abs(samples[offset:offset + BLOCK])
            index = int(values.argmax())
            value = float(values.flat[index])
            if not math.isfinite(value):
                raise ProjectError("The mix contains invalid audio levels.")
            if value > self.amplitude:
                self.amplitude = value
                self.frame = start + offset + index // values.shape[1]


def render(project, artifacts, path, *, meter=None):
    """Write a new PCM24 WAV under the review's private directory and return (pre-limit peak, seconds)."""
    path = Path(path)
    created = False
    try:
        stream = Timeline(project, artifacts)
        if stream.frames * stream.channels * 3 >= 2**32 - 4096:
            raise ProjectError("This mix is too large for a single WAV. Choose a shorter section.")
        meter = meter or Peak()
        with sf.SoundFile(path, "x", samplerate=stream.rate, channels=stream.channels, format="WAV", subtype="PCM_24") as out:
            created = True
            for samples in stream.limited_blocks(meter=meter):
                out.write(samples)
        if sf.info(path).frames != stream.frames:
            raise ProjectError("The complete mix could not be saved for review.")
    except (OSError, KeyError, ValueError, RuntimeError, OverflowError) as exc:
        if created:
            path.unlink(missing_ok=True)
        if isinstance(exc, ProjectError):
            raise
        raise ProjectError("The mix could not be rendered for review.") from exc
    return meter.amplitude, stream.frames / stream.rate


def excerpt(project, artifacts, at_s, *, replacement=None, protect=None):
    """The same eight seconds as reading an exported take, without writing the entire episode."""
    stream = Timeline(project, artifacts, replacement=replacement)
    rate = stream.rate
    if type(at_s) not in (float, int) or not 0 <= at_s <= stream.frames / rate + 0.001:
        raise ProjectError("Choose a time in this recording.")
    start = max(0, round((at_s - 2) * rate))
    stop = min(start + rate * 8, stream.frames)
    return _excerpt(stream, start, stop, protect, "Leave more headroom in the mix before creating a music break.")


def duck_excerpt(project, artifacts, span, *, replacement=None):
    """Include both transitions and the entire affected passage, at most 23 seconds."""
    stream = Timeline(project, artifacts, replacement=replacement)
    a, b = span
    if not 0 <= a < b <= stream.frames or b - a > 21 * stream.rate:
        raise ProjectError("Choose a time in this recording.")
    return _excerpt(stream, max(0, a - stream.rate), min(stream.frames, b + stream.rate), span,
                    "Leave more headroom in the mix before lowering music behind dialogue.")


def _excerpt(stream, start, stop, protect, warning):
    rate = stream.rate
    guard = _guard(rate)
    left = max(0, start - guard)
    context = np.concatenate(list(stream.blocks(start=left, stop=stop + guard)))
    if protect is not None:
        # If a music edit changes the master limiter's response, even untouched
        # voices may change level. Decline the edit instead of promising isolation.
        a, b = protect
        if not start <= a < b <= stop or np.max(np.abs(context[max(0, a - left - guard):b - left + guard])) > mixdown.CEILING:
            raise ProjectError(warning)
    samples = mixdown.limit(context, rate)[start - left:stop - left]
    # Match the full mix's intermediate PCM24 quantization before delivery.
    mix = io.BytesIO()
    sf.write(mix, samples, rate, format="WAV", subtype="PCM_24")
    mix.seek(0)
    output = io.BytesIO()
    sf.write(output, sf.read(mix, dtype="float32")[0], rate, format="WAV", subtype="PCM_16")
    return output.getvalue()
