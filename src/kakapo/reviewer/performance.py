"""Compare an acted line with a named cue, the assigned actor and the preceding performance.

Only direct evidence can produce a flag. A shift in style, a change of
language or an uncertain attribution is a reason to listen in context.
None of these findings may authorize a retry.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from kakapo import audio_review

from .content import rate


@dataclass(frozen=True)
class Previous:
    index: int
    voice: str
    path: str
    changed: bool


def _style(row):
    req = row.get("req") or row
    return tuple(req.get(k) or None for k in ("words", "mood", "mood2", "delivery_id", "sound", "gain_db", "volume"))


def previous(chapter, index):
    """Check recent casting. Compare levels only within an uninterrupted reading."""
    if not 0 < index < len(chapter):
        return None
    line = chapter[index]
    role = line.get("label")
    if not isinstance(role, str) or role in ("", "OTHER") or not line.get("voice"):
        return None
    for pos in range(index - 1, max(-1, index - 13), -1):
        row = chapter[pos]
        if row.get("label") != role:
            continue
        path = (row.get("res") or {}).get("path")
        if not path or not row.get("voice"):
            return None
        changed = row["voice"] != line["voice"]
        if changed or (pos == index - 1 and _style(row) == _style(line)):
            return Previous(pos, row["voice"], path, changed)
        return None
    return None


def _measure(path):
    if path:
        try:
            signal = audio_review.measure(path)
            if not signal.get("fault"):
                return signal
        except (OSError, RuntimeError, ValueError):
            pass
    return None


def _level(signal):
    """Use the same RMS scale for both clips, removing only edge silence."""
    duration = signal["seconds"]
    speech = duration - signal["leading_s"] - signal["trailing_s"]
    if speech >= 1 and speech >= duration * 0.5 and signal["internal_gap_s"] < 1.2:
        return signal["rms_db"] + 10 * math.log10(duration / speech)
    return None


def _flag(report, code, message):
    report["issues"].append(dict(code=code, at_s=report["signal"]["leading_s"], retry=False, action=message))
    if report["status"] == "pass":
        report["status"] = "check"


def continuity(report, link, root):
    if not link or report["signal"].get("fault"):
        return
    evidence = dict(line=link.index + 1, previous_voice=link.voice, changed=link.changed)
    if link.changed:
        _flag(report, "role_voice", "This character used a different voice earlier. Check the assignment.")
    else:
        path = (root / link.path).resolve()
        current = _level(report["signal"])
        if current is None:
            return
        before = _measure(path) if path.is_relative_to(root) and path.is_file() else None
        if before is None:
            report["missing"]["continuity"] = "previous_take_unavailable"
            return
        level = _level(before)
        if level is None:
            return
        delta = current - level
        evidence.update(delta_db=round(delta, 2))
        if abs(delta) > 10:
            _flag(report, "level_jump", "Listen for a level change within the same performance.")
    report["continuity"] = evidence
    report["checked"].append("continuity")


def relative_pace(report, target, text, reference, ref_text):
    """A cue is directional. Compare the same speaker and unit, never a universal speed."""
    current = rate(text, report["signal"]) if report["differences"] == [] else None
    signal = _measure(reference) if current and ref_text else None
    anchor = rate(ref_text, signal) if signal else None
    if not anchor or anchor["unit"] == "mixed" or anchor["unit"] != current["unit"] or min(current["units"], anchor["units"]) < 6:
        report["missing"]["relative_pace"] = "comparable_reference_needed"
        return
    report["relative_pace"] = dict(target=target, unit=current["unit"], rate=current["rate"], reference=anchor["rate"])
    report["checked"].append("relative_pace")
    # Warn only on a substantial change in the opposite direction. Pauses
    # and different sentence lengths still require a creative judgment.
    if target == "fast" and current["rate"] * 1.2 < anchor["rate"]:
        _flag(report, "slower_than_cue", "The narration calls for speed. This line is slower than the voice reference.")
    elif target == "slow" and current["rate"] > anchor["rate"] * 1.2:
        _flag(report, "faster_than_cue", "The narration calls for a slow line. This reading is faster than the voice reference.")
