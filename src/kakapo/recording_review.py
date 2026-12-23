"""Review one recording in its own sample clock, before timeline gain, panning and other tracks.

Speaker levels are comparable only inside the same recording. A suggestion
changes exactly one speaker's exclusive regions. Mixed speech, unknown labels
and samples outside the trim are left alone, including during the gain ramps.
Neither the scanner nor the renderer needs to hold a whole episode in memory.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np
import soundfile as sf

from kakapo.reviewer.content import speaker_label

BLOCK = 65536
HEADROOM_DB = 1.5
MAX_LIFT_DB = 12
GAP_DB = 5
MIN_SPEECH_S = 1
RAMP_S = 0.045
# Model timestamps around interruptions are estimates. Exclude both sides of
# a fast handoff, even if the model thinks the voices missed each other.
HANDOFF_S = 0.125
GUARD_S = 0.35


def db(amplitude):
    return 20 * math.log10(max(amplitude, 1e-9))


@dataclass(frozen=True)
class Finding:
    """The editor identifies these by index. It never supplies region boundaries."""

    code: str
    first: int
    regions: tuple = ()
    speaker: str = ""
    reference: str = ""
    difference_db: float = 0
    gain_db: float = 0
    hz: int = 0

    def examples(self):
        return [a for a, _ in self.regions] or [self.first]

    def describe(self, rate):
        return dict(
            code=self.code,
            at_s=self.first / rate,
            examples=[i / rate for i in self.examples()],
            ends=[b / rate for _, b in self.regions],
            seconds=sum(b - a for a, b in self.regions) / rate,
            speaker=self.speaker,
            reference=self.reference,
            difference_db=self.difference_db,
            gain_db=self.gain_db,
            hz=self.hz,
        )


@dataclass(frozen=True)
class Window:
    start: int
    end: int

    @classmethod
    def trimmed(cls, source, trim):
        rate = source.samplerate
        start = max(0, round(rate * float(trim.get("start_s") or 0)))
        end = min(source.frames, round(rate * float(trim["end_s"]))) if trim.get("end_s") is not None else source.frames
        if end <= start:
            raise ValueError("The trim leaves no playable audio.")
        return cls(start, end)

    def excerpt(self, rate, at):
        return Window(max(self.start, at - 2 * rate), min(at + 6 * rate, self.end))


def _turns(rows, rate, window, duration, estimated):
    """Sweep the union of the labelled turns. Do not assume turn order or exclusive timestamps."""
    events = defaultdict(Counter)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Check the recording's speaker times.")
        start, end = row.get("start"), row.get("end")
        if type(start) not in (int, float) or type(end) not in (int, float) or not 0 <= start < end <= duration + 0.15:
            raise ValueError("Check the recording's speaker times.")
        a, b = max(window.start, round(start * rate)), min(window.end, round(end * rate))
        if b <= a:
            continue
        name = speaker_label(row.get("speaker"))
        events[a][name] += 1
        events[b][name] -= 1

    active = Counter()
    spans = defaultdict(list)
    overlap = 0
    last = window.start
    previous = None
    uncertain = set()
    for frame, event in sorted(events.items()):
        if estimated and active:
            if previous and last - previous[0] < rate * HANDOFF_S and active.keys() != previous[1]:
                uncertain.update((previous[0], last))
            previous = frame, set(active)
        if len(active) == 1 and None not in active:
            speaker = next(iter(active))
            turns = spans[speaker]
            a = turns.pop()[0] if turns and turns[-1][1] == last else last
            turns.append((a, frame))
        elif len(active) > 1:
            overlap += frame - last
        active += event
        last = frame
    guard = round(rate * GUARD_S)
    for name, turns in spans.items():
        safe = ((a + guard if a in uncertain else a, b - guard if b in uncertain else b) for a, b in turns)
        spans[name] = tuple((a, b) for a, b in safe if b - a >= rate / 4)
    return dict(spans), overlap / rate


def _blocks(source, start, end):
    source.seek(start)
    for offset in range(start, end, BLOCK):
        count = min(BLOCK, end - offset)
        samples = source.read(count, dtype="float64", always_2d=True)
        if len(samples) != count or not np.isfinite(samples).all():
            raise ValueError("Unable to read the full recording.")
        yield offset, samples


def _measure(source, spans):
    peak = power = 0.0
    count = rails = 0
    first = None
    for a, b in spans:
        for offset, samples in _blocks(source, a, b):
            power += float(np.sum(samples * samples))
            count += len(samples)
            amplitude = np.abs(samples)
            peak = max(peak, float(amplitude.max()))
            clipped = np.any(amplitude >= 32767 / 32768, axis=1)
            rails += int(clipped.sum())
            if first is None and clipped.any():
                first = offset + int(clipped.argmax())
    rms = math.sqrt(power / max(1, count * source.channels))
    return dict(rms_db=db(rms), peak_db=db(peak), seconds=count / source.samplerate, rails=rails, first=first)


def _hum(source, window):
    """Flag a persistent narrow peak at mains frequency. A single low note is insufficient."""
    rate = source.samplerate
    windows = (window.end - window.start) // rate
    if windows < 3:
        return
    offsets = np.linspace(0, windows - 1, min(48, windows), dtype=int)
    taper = np.hanning(rate)[:, None]
    hits = {50: [], 60: []}
    for i in offsets:
        at = window.start + int(i) * rate
        source.seek(at)
        samples = source.read(rate, dtype="float64", always_2d=True)
        amplitude = np.abs(np.fft.rfft(samples * taper, axis=0)[:70]) * (4 / rate)
        for hz in hits:
            floor = np.median(amplitude[hz - 8 : hz + 9], axis=0)
            if np.any(amplitude[hz] > np.maximum(0.0025, 8 * floor)):
                hits[hz].append(at)
    for hz, times in hits.items():
        if len(times) >= 0.7 * len(offsets):
            yield Finding("hum", times[0], hz=hz)


def _quiet_speakers(levels, spans, gain_db):
    eligible = sorted((v["rms_db"], k) for k, v in levels.items() if v["seconds"] >= MIN_SPEECH_S and v["rms_db"] > -48)
    if len(eligible) < 2:
        return
    # The louder of two speakers. With more than two use an actual speaker near
    # the median, so one shout cannot become the target for a whole panel.
    reference_db, reference = eligible[len(eligible) // 2]
    for level_db, speaker in eligible:
        delta = reference_db - level_db
        if delta < GAP_DB:
            continue
        room = -HEADROOM_DB - levels[speaker]["peak_db"] - max(0.0, gain_db)
        adjustment = min(MAX_LIFT_DB, delta, room)
        turns = spans[speaker]
        yield Finding("quiet", turns[0][0], turns, speaker, reference, delta, adjustment if adjustment >= 1 else 0)


def inspect(source, window, rows, gain_db, *, estimated=False):
    """Return measured source levels and advisory flags. Only a bounded lift gets a preview."""
    signal = _measure(source, [(window.start, window.end)])
    levels = {}
    findings = []
    status = "absent"
    overlap_s = 0
    if signal["peak_db"] < -100:
        findings.append(Finding("silent", window.start))
    else:
        if signal["rails"] >= 3 or signal["peak_db"] > 0:
            findings.append(Finding("saturation", signal["first"]))
        findings.extend(_hum(source, window))
        if not isinstance(rows, (list, tuple)):
            status = "invalid"
        elif rows:
            try:
                spans, overlap_s = _turns(rows, source.samplerate, window, source.frames / source.samplerate, estimated)
            except ValueError:
                status = "invalid"
            else:
                levels = {k: _measure(source, regions) for k, regions in spans.items() if regions}
                count = sum(v["seconds"] >= MIN_SPEECH_S and v["rms_db"] > -48 for v in levels.values())
                status = "checked" if count >= 2 else "insufficient"
                findings.extend(_quiet_speakers(levels, spans, gain_db))
    report = dict(signal=signal, levels=levels, speakers=status, overlap_s=overlap_s)
    return report, findings


def _ramp(samples, offset, start, end, rate, gain_db):
    """Compute the same envelope at clip and audition boundaries, independent of block size."""
    length = end - start
    width = max(1, min(round(RAMP_S * rate), length // 2))
    frame = np.arange(len(samples)) + offset - start
    edge = np.minimum(frame, length - 1 - frame)
    envelope = np.sin(np.minimum(edge / width, 1) * (np.pi / 2)) ** 2
    samples *= 10 ** ((gain_db / 20) * envelope[:, None])


def corrected_blocks(source, window, correction: Finding | None = None):
    """Apply one level decision identically for previews, saved takes and comparisons."""
    regions = correction.regions if correction else ()
    index = 0
    for offset, samples in _blocks(source, window.start, window.end):
        limit = offset + len(samples)
        while index < len(regions) and regions[index][0] < limit:
            start, end = regions[index]
            a, b = max(start, offset), min(end, limit)
            if a < b:
                _ramp(samples[a - offset : b - offset], a, start, end, source.samplerate, correction.gain_db)
            if end > limit:
                break
            index += 1
        yield offset, samples


def write(source, target, window, correction: Finding | None = None):
    """Render an excerpt or an entire new take with identical processing."""
    rate = source.samplerate
    subtype = source.subtype if source.subtype in {"PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"} else "FLOAT"
    if (window.end - window.start) * source.channels * (8 if subtype == "DOUBLE" else 4) >= 2**32 - 4096:
        raise ValueError("This recording is too large to save as one WAV file.")
    with sf.SoundFile(target, "w", format="WAV", samplerate=rate, channels=source.channels, subtype=subtype) as out:
        for _, samples in corrected_blocks(source, window, correction):
            out.write(samples)


def verify(path, original, finding):
    """Re-open the saved samples. A failed measurement cannot displace the original."""
    with sf.SoundFile(original) as source:
        baseline = _measure(source, finding.regions)
    with sf.SoundFile(path) as take:
        measured = _measure(take, finding.regions)
    if measured["peak_db"] > -HEADROOM_DB + 0.01 or measured["rms_db"] <= baseline["rms_db"]:
        raise ValueError("The preview did not improve the level safely.")
    return measured
