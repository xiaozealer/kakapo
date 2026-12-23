"""Time, channel and editing checks. Never infer the desired mood from peak level."""

from __future__ import annotations

import math

import numpy as np
import soundfile as sf

from .recordings import level_difference


def timing(review, audio, signal, intent, *, sync=False, source=None):
    target = intent.duration_s
    if review.workflow == "dubbing" and source and target is None:
        target = source.seconds
    review.checked("duration", dict(seconds=audio.seconds, target_s=target))
    if target is not None:
        delta = audio.seconds - target
        # A dub may leave breathing room inside a window. Commercials and requested cuts must fit both ends.
        if delta > 0.05:
            review.flag("overrun", "duration", "Shorten the content or extend the available time.",
                        at=target, action="repair", delta_s=delta)
        elif delta < -0.05 and review.workflow not in {"dubbing", "game_dialogue"}:
            review.flag("short", "duration", "Check the unused time against the requested duration.",
                        at=audio.seconds, delta_s=delta)
    if not sync:
        return
    cue = intent.cue_s
    if cue is None and review.workflow == "dubbing" and source:
        cue = source.start
    if cue is None or signal.get("fault"):
        review.require("sync", "cue_and_audio_needed")
        return
    first = signal["leading_s"]
    delta = audio.start + first - cue
    review.checked("sync", dict(first_sound_s=audio.start + first, cue_s=cue, delta_s=delta))
    if abs(delta) > 0.08:
        review.flag("off_cue", "sync", "Compare the first audible sound with the intended cue.",
                    at=first, delta_s=delta)


def _channel_levels(audio, pan, frames=-1):
    """Whole-file balance and the first sustained loss when summing to mono."""
    power = np.zeros(2, dtype=np.float64)
    cross = 0.0
    step = round(0.4 * audio.samplerate)
    block = max(1, 65536 // step) * step
    left, right = 1 - pan, 1 + pan
    scale = 2 * math.sqrt(left * right)
    elapsed = run = 0
    loss = None
    for chunk in audio.blocks(blocksize=block, frames=frames, dtype="float64", always_2d=True):
        if not np.isfinite(chunk).all():
            return None
        for offset in range(0, len(chunk), step):
            part = chunk[offset:offset + step]
            energy = np.einsum("ij,ij->j", part, part)
            product = float(np.einsum("i,i->", part[:, 0], part[:, -1]))
            power += energy
            cross += product
            elapsed += len(part)
            # An episode's average correlation can hide a whole inverted line.
            # Require 1.2 s of signal and a >=20 dB drop relative to in-phase audio.
            total = energy[0] * left + energy[-1] * right
            if total > 2e-6 * len(part) and total + scale * product <= 0.02 * total:
                run += len(part)
                if run >= 3 * step and loss is None:
                    loss = (elapsed - run) / audio.samplerate
            else:
                run = 0
    return power, cross, loss


def _routing_fault(power, cross, loss, mono, pan):
    if not power.max():
        return None
    if mono:
        if loss is not None or power.sum() + 2 * cross <= 0.02 * power.sum():
            return ("mono_cancellation", "The channels nearly cancel in the mono mix. Compare with the stereo source.")
    elif not (power * [1 - pan, 1 + pan]).max():
        return ("silent_after_pan", "The pan setting silences this clip. Check its position in the mix.")
    return None


def routed_input(review, path, window, start, clip, mono):
    """Check stereo sources a playing bed could conceal after a hard pan or mono fold."""
    with sf.SoundFile(path) as audio:
        audio.seek(window.start)
        levels = _channel_levels(audio, 0 if mono else clip.pan, window.end - window.start)
    if levels is None:
        review.uncertain["mix"] = "invalid_signal"
        return
    power, cross, loss = levels
    fault = _routing_fault(power, cross, loss, mono, clip.pan)
    if fault:
        code, message = fault
        review.flag(code, "mix", message, at=start + (loss or 0), clip=clip.id)
        review.uncertain["mix"] = "listen_in_context"


def stereo(review, path, side, *, pan=0.0, channels=None):
    """Meter the L/R energy of the selected clip after the project's pan, or of the rendered mix."""
    with sf.SoundFile(path) as audio:
        mono = channels == 1 or (channels is None and audio.channels == 1)
        if mono:
            if side and side != "center":
                review.flag("mono", "stereo", "Use a stereo project for left or right placement.", action="repair")
            review.require("stereo", "stereo_output_needed")
            if audio.channels == 1:
                return
        levels = _channel_levels(audio, 0 if mono else pan)
    if levels is None:
        review.require("stereo", "invalid_signal")
        return
    power, cross, loss = levels
    if not power.max():
        review.require("stereo", "audible_signal_needed")
        return
    fault = _routing_fault(power, cross, loss, mono, pan)
    if fault:
        code, message = fault
        review.flag(code, "stereo", message, at=loss, action="ask" if mono else "repair")
        if not mono:
            review.require("stereo", "audible_signal_needed")
        return
    if mono:
        return
    correlation = float(cross / math.sqrt(power[0] * power[1])) if power.min() > 0 else None
    power *= [1 - pan, 1 + pan]
    balance = float(10 * math.log10(max(power[1], 1e-15) / max(power[0], 1e-15)))
    actual = "right" if balance > 1 else "left" if balance < -1 else "center"
    review.checked("stereo", dict(right_minus_left_db=balance, correlation=correlation, dominant=actual))
    if side and side != actual:
        review.flag("position", "stereo", "Check the apparent direction against the cue.",
                    expected=side, observed=actual, difference_db=balance)
    if loss is not None or (correlation is not None and correlation < -0.7 and abs(balance) < 6):
        review.flag("phase", "stereo", "Listen in mono for cancellation between channels.", at=loss, correlation=correlation)


def joins(review, audio, source, *, levels=None):
    """Check physical boundaries from an actual edit map. Retained speech is a separate check."""
    data = audio.transcript.get("source_map") or {}
    if not isinstance(data, dict) or not isinstance(data.get("frames"), list) or len(data["frames"]) < 2:
        review.require("joins", "edit_map_needed")
        return
    spans = data["frames"]
    with sf.SoundFile(audio.path) as target:
        rate = target.samplerate
        expected = previous = 0
        points = []
        if rate != data.get("sample_rate"):
            review.require("joins", "invalid_map")
            return
        for index, span in enumerate(spans):
            if (not isinstance(span, dict) or any(type(span.get(k)) is not int for k in ("start", "end", "dest"))
                    or span["dest"] != expected or span["start"] >= span["end"]
                    or (span["start"] <= previous if index else span["start"] != 0)):
                review.require("joins", "invalid_map")
                return
            point = expected - round(audio.trim * rate)
            if 0 < point < target.frames:
                points.append(point)
            previous = span["end"]
            expected += span["end"] - span["start"]
        if expected < target.frames + round(audio.trim * rate):
            review.require("joins", "invalid_map")
            return
        if not points:
            review.require("joins", "no_join_in_range")
            return
        worst = peak = 0
        for point in points:
            target.seek(point - 1)
            pair = target.read(2, always_2d=True)
            step = float(np.max(np.abs(pair[1] - pair[0])))
            if step > peak:
                worst, peak = point, step
        review.checked("joins", dict(boundaries=len(points), max_step=peak))
        if peak > 0.03:
            review.flag("rough_join", "joins", "Listen at the edit and adjust its fade.", at=worst / rate, step=peak)
    if not source or source.take != data.get("source"):
        review.require("retained", "original_take_needed")
        return
    preserved(review, source, audio, spans, levels)


def _changed(review, at):
    review.checked("retained", dict(matches=False))
    if "retained" in review.uncertain:
        review.flag("unexplained_change", "retained", "Compare the changed audio with the source and check the edit history.", at=at)
    else:
        review.flag("outside_edit", "retained", "Audio changed outside the approved cut boundaries.", at=at, action="repair")


def preserved(review, source, output, spans, levels):
    """Check retained PCM outside the 12 ms join ramps, allowing an LSB of the source and output."""
    if source.modified or output.modified:
        review.require("retained", "untrimmed_takes_needed")
        return
    path, verified = output.path, 0
    if levels is None:
        review.uncertain["retained"] = "unverified_history"
    for prior, args in levels or []:
        at = level_difference(prior, path, args)
        if at is None:
            review.uncertain["retained"] = "unverified_history"
            break
        if math.isfinite(at):
            return _changed(review, at)
        path = prior
        verified += 1
    with sf.SoundFile(source.path) as before, sf.SoundFile(path) as after:
        rate = before.samplerate
        if (rate != after.samplerate or before.channels != after.channels or before.frames != spans[-1]["end"]
                or after.frames != spans[-1]["dest"] + spans[-1]["end"] - spans[-1]["start"]):
            review.require("retained", "matching_source_needed")
            return
        ramp = round(rate * 0.012)
        count = 0
        for index, span in enumerate(spans):
            start = ramp if index else 0
            stop = span["end"] - span["start"] - (ramp if index + 1 < len(spans) else 0)
            if start >= stop:
                review.require("retained", "invalid_map")
                return
            before.seek(span["start"] + start)
            after.seek(span["dest"] + start)
            for pos in range(start, stop, 65536):
                n = min(65536, stop - pos)
                delta = before.read(n, always_2d=True) - after.read(n, always_2d=True)
                bad = np.any(~np.isfinite(delta) | (np.abs(delta) > 1 / 32768), axis=1)
                if bad.any():
                    at = (span["dest"] + pos + int(bad.argmax())) / rate
                    return _changed(review, at)
                count += n
        review.checked("retained", dict(matches=True, seconds=count / rate, level_changes=verified))
