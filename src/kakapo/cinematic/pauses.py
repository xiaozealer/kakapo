"""Decide which backing layers may play under a line. Dialogue is always protected.

Every rest comes from a typed field or from a model's reading, never from the line's words:
silence (the voice alone), no_music, muted (layers the editor rests), and a sound the model read as
"alone" (``Sound.isolated``; "voice" when the narration says silence falls).
"""

from __future__ import annotations

_LAYERS = ("music", "effects", "ambience")
_BEDS = {"rain", "river"}


def _solo(sound):
    if sound == "voice":
        return dict(muted=list(_LAYERS))
    if sound in _BEDS:
        return dict(muted=["music", "effects"], ambience=sound)
    return dict(muted=["music", "ambience"], effect=sound)


def break_under(line):
    if line.silence:
        return _solo("voice")
    if line.muted:
        return dict(muted=[k for k in _LAYERS if k in line.muted])
    if line.no_music:
        return dict(muted=["music"])
    if line.role != "N" or line.cue is not None:
        return None
    sound = line.inferred_sound
    if sound and sound.isolated:
        return _solo("river" if sound.action == "water" else sound.action)
    return None


def schedule(lines, seconds):
    """Spend only available padding. A break cannot erase the preceding line's cue."""
    rests = []
    for i, row in enumerate(lines):
        decision = break_under(row)
        # A musical rest must yield to a requested layer or a stronger scene cut.
        if decision is None and row.music_mood == "ordinary":
            decision = dict(muted=["music"])
        if not decision:
            continue
        start = max(0, row.start_s - .29)
        if i:
            start = max(start, min(row.start_s, lines[i - 1].end_s))
        end = min(seconds, row.end_s + .58)
        if i + 1 < len(lines):
            end = min(end, max(row.end_s, lines[i + 1].start_s))
        rest = dict(line=row.id, start_s=start, end_s=end, river=decision.get("ambience") == "river", **decision)
        rests.append(rest)
    return rests
