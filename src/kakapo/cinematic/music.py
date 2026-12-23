"""An original chamber score. A descending fourth from the station bell returns in changing harmony."""

from __future__ import annotations

import numpy as np

from .dsp import RATE, add, fade, frames, level, room, stereo

# bpm, lead, four bass/harmony pairs, melody offsets in beats and concert MIDI pitches.
# The bell calls D–A. In grief the answering note flattens. It rises to B at dawn.
_THEMES = {
    "mystery": (68, "harp", ((50, 57), (47, 62), (43, 59), (45, 64)),
                ((0.22, 74), (1.45, 69), (3.15, 71), (5.85, 64), (6.65, 62))),
    "urgency": (126, "plucks", ((47, 62), (43, 59), (52, 59), (45, 61)),
                ((0.1, 62), (0.8, 66), (1.5, 69), (2.5, 66), (3.25, 62), (4.6, 59), (6, 62), (6.5, 61))),
    "suspicion": (75, "keys", ((47, 57), (48, 59), (43, 62), (46, 61)),
                  ((0.43, 59), (2.6, 66), (3.5, 65), (5.9, 62), (7, 61))),
    "grief": (52, "keys", ((50, 57), (46, 53), (43, 58), (45, 57)),
              ((0.55, 62), (2.24, 57), (4.1, 58), (6.5, 53))),
    "discovery": (87, "harp", ((43, 59), (50, 57), (47, 62), (45, 64)),
                  ((0.2, 59), (0.9, 62), (1.7, 69), (2.64, 71), (4.6, 74), (6.4, 69), (7.15, 66))),
    "memory": (65, "wind", ((50, 57), (43, 62), (52, 59), (45, 62)),
               ((0.55, 62), (2.1, 57), (3.12, 59), (4.65, 62), (6.1, 66))),
    "tension": (115, "keys", ((43, 62), (46, 61), (47, 60), (45, 61)),
                ((0.19, 50), (1.7, 53), (3.16, 55), (4.43, 54), (5.6, 50), (6.5, 49), (7.3, 48))),
    "revelation": (58, "keys", ((47, 62), (43, 59), (50, 57), (45, 62)),
                   ((0.71, 62), (2.33, 57), (5.85, 59))),
    "resolve": (99, "plucks", ((47, 62), (43, 59), (50, 57), (45, 64)),
                ((0.1, 62), (1, 66), (2, 69), (2.51, 71), (3.48, 69), (4.1, 66), (5, 62), (6.35, 64))),
    "release": (73, "flute", ((43, 59), (47, 62), (45, 61), (50, 66)),
                ((0.19, 74), (1.65, 69), (2.85, 71), (4.7, 76), (5.63, 74), (6.6, 69))),
}
_SEAT = {"cello": .32, "bass": .12, "strings": -.38, "tremolo": .27, "wind": -.19, "flute": .18, "keys": .21, "harp": -.43, "plucks": -.31}
_STRUCK = {"bass", "plucks", "harp", "keys"}


def _instrument(part, pitch, n):
    """Soft modal plucks and bowed harmonics when no sampled ensemble is installed."""
    t = np.arange(n, dtype=np.float32) / RATE
    hz = 440 * 2 ** ((pitch - 69) / 12)
    if part in _STRUCK:
        decay = {"harp": 1.4, "bass": 4.9, "keys": 1.02, "plucks": 6.7}[part]
        bend = .003 if part == "keys" else .0004
        tone = np.zeros(n, np.float32)
        for i, weight in enumerate((1, .55, .31, .24, .12, .065), 1):
            tone += weight * np.sin((2 * np.pi * hz * i * (1 + (i - 1) * bend)) * t) * np.exp(-decay * (1 + .38 * (i - 1)) * t)
    else:
        airy = part in {"wind", "flute"}
        tone = np.zeros(n, np.float32)
        phase = 2 * np.pi * hz * t
        for index in (-1, 1):
            drift = np.sin(t * (31 + index) + .4 * index) * (.03 if airy else .13)
            p = phase * (1 + index * (.0006 if airy else .0014)) + drift
            voice = np.sin(p) + .17 * np.sin(2 * p) + .10 * np.sin(3 * p)
            if not airy:
                voice += .20 * np.sin(4 * p) + .10 * np.sin(6 * p)
            tone += .5 * voice
        if part == "tremolo":
            tone *= .65 + .3 * np.sin(42 * t)
    return stereo(tone)


def play(passage, chapter, instruments=None, *, performance=None):
    """Fit a few bars to speech, changing note timings rather than stretching samples."""
    duration = passage.end_s - passage.start_s
    size = frames(passage.end_s) - frames(passage.start_s)
    bpm, lead, harmony, call = _THEMES[passage.mood]
    bars = max(1, round(duration * bpm / 240))
    beat = max(.39, min(1.22, duration / (4 * bars)))
    start = (chapter - 1 + passage.phase) % len(harmony)
    stage = np.zeros((size, 2), dtype=np.float32)

    def note(part, pitch, when, beats, velocity):
        at = when * beat
        if performance is not None:
            # Slightly independent attacks and accents without moving the
            # downbeat, score boundaries, or any synchronized sound effect.
            if when > 0:
                at += performance.uniform(-.009, .009)
            velocity *= performance.uniform(.955, 1.045)
        n = min(size - frames(at), frames(beat * beats), frames(5.6))
        if n < frames(.09):
            return
        y = _instrument(part, pitch, n) if instruments is None else instruments(part, pitch)[:n].copy()
        # Preserve the envelope and stereo width of an acoustic sample.
        pluck = part in _STRUCK
        # Leave the sharpest attacks to the Foley track. A rounded onset
        # also helps a plucked lead sit behind the spoken consonants.
        if part in {"keys", "harp", "plucks"}:
            velocity *= .68
        fade(y, (.009 if part == "bass" else .035) if pluck else .21, .28 if pluck else .42)
        y = .64 * y + .36 * y.mean(axis=1, keepdims=True)
        y *= np.sqrt([1 - _SEAT[part], 1 + _SEAT[part]], dtype=np.float32) * velocity
        add(stage, at, y)

    for bar in range(bars):
        at = 4 * bar
        bass, inner = harmony[(bar + start) % 4]
        if passage.mood == "release" and bar == bars - 1:
            bass, inner = harmony[-1]
        rising = (bar + 1) / bars
        if passage.mood in {"urgency", "resolve", "tension"}:
            offsets = (0, 1.5, 3) if passage.mood != "tension" else (0, 1.8, 2.9, 3.5)
            for k, offset in enumerate(offsets):
                note("bass", bass + (7 if k % 2 else 0), at + offset, 1.2, .47 if not k else .24 + .1 * rising)
            note("tremolo" if passage.mood == "tension" else "strings", inner, at + .15, 4.2, .13 + .13 * rising)
        else:
            note("cello", bass, at, 4.7, .24 if passage.mood == "grief" else .29)
            if bar or passage.mood not in {"mystery", "revelation"}:
                note("strings", inner, at + .52, 4.1, .14 + .08 * rising)
        if passage.mood in {"release", "memory", "discovery"}:
            for k, offset in enumerate((.07, .75, 1.74)):
                note("harp" if lead != "harp" else "keys", (bass, inner, inner + 7)[k], at + offset, 3.1, (.27, .18, .14)[k])

    for phrase in range(0, bars, 2):
        # Let the second statement answer in a different timbre and a lower register.
        echo = (phrase // 2) % 2
        part = ("keys" if lead != "keys" else "harp") if echo else lead
        for i, (when, pitch) in enumerate(call):
            if echo and i % 3 == 1:
                continue
            length = 3.5 if part in _STRUCK else (call[i + 1][0] - when + .3 if i + 1 < len(call) else 2.4)
            note(part, pitch - (12 if echo and pitch >= 65 else 0), phrase * 4 + when + .25 * echo, length, (.39 if echo else .52) * (1 - .035 * i))
    if passage.mood == "release" and duration > 4:
        for delay, pitch in ((2.9, 50), (2.44, 57), (2.03, 66), (1.51, 74)):
            note("keys", pitch, (duration - delay) / beat, 4, .39)
    return level(fade(room(stage), .28, .68), -33.2 if passage.mood in {"revelation", "grief"} else -31.1, -15.8)
