"""Use the same level, overlap and hum evidence in recording repair and the general reviewer."""

from __future__ import annotations

import math

import numpy as np
import soundfile as sf

from kakapo import recording_review as levels

from . import content
from .report import Review


def _regions(args, source):
    gain = args.get("gain_db")
    ranges = args.get("frames")
    if (args.get("sample_rate") != source.samplerate or args.get("ramp_s") != levels.RAMP_S
            or type(gain) not in (int, float) or not 0 < abs(gain) <= levels.MAX_LIFT_DB
            or not isinstance(ranges, list) or not ranges):
        return None
    previous = 0
    for span in ranges:
        if (not isinstance(span, list) or len(span) != 2 or not all(type(t) is int for t in span)
                or not previous <= span[0] < span[1] <= source.frames):
            return None
        previous = span[1]
    return ranges


def level_difference(original, corrected, args):
    """Replay the stored gain on bounded blocks, including the ramps.

    Return the first unexpected output time, infinity for a match, or None
    when the operation cannot be verified. No range is exempt from comparison.
    """
    with sf.SoundFile(original) as before, sf.SoundFile(corrected) as after:
        ranges = _regions(args, before)
        if (not ranges or before.frames != after.frames or before.samplerate != after.samplerate
                or before.channels != after.channels):
            return None
        # Quantizing a gain change can round by up to one least significant bit.
        tolerance = {"PCM_16": 2**-15, "PCM_24": 2**-23, "PCM_32": 2**-31, "FLOAT": 2**-23, "DOUBLE": 1e-14}.get(after.subtype)
        if tolerance is None:
            return None
        window = levels.Window(0, before.frames)
        decision = levels.Finding("quiet", ranges[0][0], tuple(ranges), gain_db=args["gain_db"])
        for offset, expected in levels.corrected_blocks(before, window, decision):
            actual = after.read(len(expected), always_2d=True)
            bad = np.any(~np.isfinite(actual) | (np.abs(expected - actual) > tolerance), axis=1)
            if bad.any():
                return (offset + int(bad.argmax())) / before.samplerate
    return math.inf


def add_recording(review: Review, data, offset=0.0, *, speakers=True, hum=True):
    if data.get("model"):
        review.models["diarize/1"] = data["model"]
    if "signal" not in review.evidence:
        signal = {k: v for k, v in data["signal"].items() if k != "first"}
        review.checked("signal", signal)
    if hum:
        if data["signal"]["peak_db"] < -100 or data["signal"]["seconds"] < 3:
            review.require("hum", "longer_recording_needed")
        else:
            review.checked("hum", dict(frequencies=[i["hz"] for i in data["issues"] if i["code"] == "hum"]))
    if speakers:
        if data["speakers"] == "checked":
            review.checked("balance", dict(levels={s: {k: v for k, v in level.items() if k != "first"}
                                                   for s, level in data["levels"].items()}, overlap_s=data["overlap_s"]))
        else:
            review.require("balance", data["speakers"])
    for issue in data["issues"]:
        code = issue["code"]
        if any(found["code"] == code for found in review.findings) and code in {"saturation", "silent"}:
            continue
        at = max(0.0, issue["at_s"] - offset)
        if code == "quiet" and speakers:
            review.flag(code, "balance", "Compare the quieter speaker with the adjacent turns before matching levels.",
                        at=at, end=issue["ends"][0] - offset if issue["ends"] else None, speaker=issue["speaker"],
                        gain_db=issue["gain_db"], difference_db=issue["difference_db"],
                        action="repair" if issue["gain_db"] else "ask")
        elif code == "hum" and hum:
            review.flag(code, "hum", "Listen for steady electrical hum before filtering.", at=at, hz=issue["hz"])
        elif code in {"saturation", "silent"}:
            review.flag(code, "signal", "Check the recording and try an undamaged source.", at=at)


def recording_result(pid, clip, take, data, start, trim, rows=None, file_seconds=None):
    """The level editor checks the speaker times but skips the full acoustic scan."""
    seconds = data["signal"]["seconds"]
    review = Review("recording", dict(project=pid, clip=clip, take=take, start_s=start, trim_s=trim, seconds=seconds))
    visible, invalid = content.visible_segments(rows, trim, seconds, file_seconds)
    content.segments(review, visible, invalid)
    add_recording(review, data, trim)
    review.require("artifacts", "output_review_needed")
    return review.result()
