"""Original physical gestures, weather and room tone. No loops or external media.

Synthesis only: the gesture to make comes from the plan (an editor's cue or a model's grounded reading).
Nothing here reads the line's text; a strike count comes from the model's reading (Sound.count).
"""

from __future__ import annotations

import numpy as np

from .dsp import RATE, add, fade, frames, level, noise, ramp, room, stereo
from .plan import Sound


def _time(seconds):
    return np.arange(frames(seconds), dtype=np.float32) / RATE


def _bell(freq, rng):
    """A clapper impact and the unevenly split resonances of a cast shell."""
    t = _time(2.65)
    # Ratio, strength, decay and separation (Hz). The two sides of each
    # mode have unequal strengths so a beat never erases the entire ring.
    modes = ((.496, .42, .92, .58), (.994, .35, 1.18, .76), (1.194, .58, 1.16, 1.24),
             (1.487, .17, 1.76, 2.13), (2.006, .91, 1.21, 1.48), (2.43, .16, 2.67, 4.72),
             (2.714, .24, 2.42, 2.61), (2.956, .62, 1.56, 3.28), (3.31, .23, 2.38, 3.87),
             (3.74, .31, 2.17, 6.84), (4.12, .63, 1.72, 4.12), (4.79, .24, 2.94, 5.38),
             (5.43, .47, 2.34, 6.31), (6.14, .26, 3.21, 7.81), (6.87, .38, 2.76, 7.32),
             (7.38, .32, 3.59, 8.62), (8.46, .39, 3.5, 6.85), (9.56, .22, 4.92, 9.31),
             (10.23, .32, 5.21, 8.63), (11.84, .22, 6.64, 10.44), (13.71, .19, 8.3, 11.14))
    y = np.zeros_like(t)
    for ratio, strength, decay, split in modes:
        phase = 2 * np.pi * freq * ratio * t + rng.uniform(-np.pi, np.pi)
        shell = np.sin(phase) + .54 * np.sin(phase + 2 * np.pi * split * t + rng.uniform(-1.7, 1.7))
        y += strength * shell * np.exp(-decay * t)
    # The short hammer thud and a spray of brighter metal precede the tail.
    contact = t[:frames(.38)]
    y[:len(contact)] += 1.61 * noise(len(contact), 310, 1210, rng) * np.exp(-56 * contact)
    y[:len(contact)] += noise(len(contact), 1260, 5800, rng) * (1.27 * np.exp(-110 * contact) + .31 * np.exp(-16 * contact))
    return fade(y, .001, .38)


def _tap(freq, rng, decay=120):
    """A short contact with a resonating surface."""
    t = _time(.103)
    y = noise(len(t), freq * .4, min(7500, freq * 4.8), rng) * np.exp(-240 * t)
    for ratio, strength in ((1, .72), (1.73, .44), (2.51, .26)):
        y += strength * np.sin(2 * np.pi * freq * ratio * t) * np.exp(-decay * ratio * t)
    return fade(y, .0004, .024)


def _keys(rng, pocket=False):
    t = _time(.82)
    # A hand in a pocket damps the metal. A slide across a counter moves the keys across the image.
    pan = .28 if pocket else -.38 + .73 * t
    fabric = noise(len(t), 240, 2350 if pocket else 1350, rng)
    fabric *= np.interp(t, [0, .03, .21, .44, .59, .82], [.08, .22, .15, .1, .018, 0])
    x = stereo(fabric, pan)
    for start, force in ((0., .92), (.078, .73), (.215, .43), (.318 if pocket else .48, .63)):
        seat = pan if pocket else pan[frames(start)]
        add(x, start, stereo(_tap(rng.uniform(530, 860), rng), seat) * force)
        for _ in range(4):
            tone = _tap(rng.uniform(1750, 4490), rng, rng.uniform(36, 82))
            add(x, start + rng.uniform(.004, .042), stereo(tone, seat) * rng.uniform(.45, 1.15) * force)
    return x


def _mouth_whistle(rng, long):
    t = _time(1.37 if long else .72)
    pitch = np.interp(t / t[-1], [0, .08, .27, .75, 1], [914, 1170, 1320, 1250, 876])
    pitch += 8 * np.sin(2 * np.pi * 5.25 * t)
    phase = np.cumsum(pitch, dtype=np.float64) * (2 * np.pi / RATE)
    tone = np.sin(phase) + .075 * np.sin(2 * phase) + .06 * noise(len(t), 850, 4400, rng)
    return stereo(fade(tone, .06, .21), .18)


def _whistle(rng):
    t = _time(2.4)
    breath = noise(len(t), 1000, 5500, rng)
    pitch = 403 + 31 * np.minimum(1, t * 6) - np.maximum(t - .85, 0) * 38 + 1.4 * np.sin(t * 18)
    p = np.cumsum(pitch, dtype=np.float64) * (2 * np.pi / RATE)
    tone = np.sin(p) + .42 * np.sin(1.016 * p) + .33 * np.sin(2 * p) + .32 * np.sin(1.498 * p)
    voice = fade(.78 * tone + .12 * breath, .13, 1.45)
    out = stereo(voice, .36 - .16 * t / t[-1])
    add(out, .278, stereo(voice, -.42) * .32)
    return out


def _steps(rng, kind, offsets, side=0, leaving=False):
    door = kind == "door"
    stereo_track = np.zeros((frames(max(1.25, offsets[-1] + .79)), 2), np.float32)
    # The side the model read places the source. Steps grow nearer unless their source recedes.
    for k, at in enumerate(offsets):
        t = _time(.35)
        low = rng.uniform(84, 145) if kind in {"footsteps", "knock"} or (door and k == 2) else 410
        hit = .48 * np.sin(2 * np.pi * (low + 15 * np.exp(-48 * t)) * t) * np.exp(-30 * t)
        hit += .65 * noise(len(t), 105, 840, rng) * np.exp(-50 * t)
        hit += noise(len(t), 1400, 6400, rng) * np.exp(-112 * t)
        step = len(offsets) - 1 - k if leaving else k
        pan = side * (.65 - step * .18) if kind == "footsteps" else .28
        strength = .47 + step * .2 if kind == "footsteps" else .47 + min(k, 2) * .2
        add(stereo_track, at, stereo(fade(hit, .001), pan) * strength)
    if door:
        t = _time(.62)
        p = 2 * np.pi * (245 + 20 * np.sin(8 * t)) * t
        creak = np.sin(p) * (.18 + .065 * np.sin(t * 260))
        add(stereo_track, .081, stereo(fade(creak, .085, .13), .33))
    return stereo_track


def _contact(kind, rng):
    """Damped surface resonance with a diffuse impact or a scattering of hard objects."""
    t = _time(.74)
    low = rng.uniform(67, 98)
    hit = np.sin(2 * np.pi * (low * t + .48 * (1 - np.exp(-92 * t)))) * np.exp(-16 * t)
    hit += noise(len(t), 83, 430, rng) * np.exp(-19 * t)
    hit += .75 * noise(len(t), 590, 4500, rng) * np.exp(-55 * t)
    if kind == "impact":
        fabric = noise(len(t), 400, 2500, rng) * np.exp(-13 * abs(t - .085))
        return stereo(hit + .23 * fabric, -.12)
    out = stereo(hit * .44, .05)
    for _ in range(6):
        delay, gap = rng.uniform(0, .23), rng.uniform(.06, .19)
        freq, pan = rng.uniform(680, 2400), rng.uniform(-.4, .4)
        for bounce in range(3):
            add(out, delay, stereo(_tap(freq, rng, decay=32), pan) * .58 ** bounce)
            delay += gap
            gap *= .6
    return out


def _burst(kind, rng):
    if kind in {"radio", "paper"}:
        radio = kind == "radio"
        t = _time(1.43 if radio else .86)
        env = np.interp(t, np.linspace(0, t[-1], 15), [.24, 1, .04, .06, .44, .16, .52, .14, .18, .12, .22, .05, .61, .03, .01])
        signal = noise(len(t), 825 if radio else 2350, 3350 if radio else 7200, rng)
        if radio:
            signal = np.tanh(signal * 1.28 + .3 * np.sin(2 * np.pi * 885 * t))
            signal += noise(len(t), 1300, 3800, rng) * (rng.random(len(t)) < .009)
        else:
            signal *= np.interp(t, np.linspace(0, t[-1], 110), rng.random(110))
        return stereo(signal * env, -.28 if radio else -.05 + .3 * t)
    if kind == "thunder":
        t = _time(4.75)
        y = noise(len(t), 45, 198, rng) + .42 * noise(len(t), 124, 545, rng)
        y += noise(len(t), 240, 1680, rng) * .57 * np.exp(-t * 3.8)
        y *= np.interp(t, [0, .09, .29, .51, .66, .85, 1.5, 2.4, 3.0, 4.75],
                       [.08, 1, .35, .78, .36, .7, .3, .45, .18, 0])
        return stereo(y, -.39 + .81 * t / t[-1])
    if kind == "train":
        t = _time(4.25)
        pulse = np.exp(-12 * np.sin(t * np.pi * 2.5) ** 2)
        y = noise(len(t), 44, 222, rng) + .65 * pulse * noise(len(t), 460, 1300, rng)
        return stereo(fade(y, .28, 1.48), -.72 + 1.51 * t / t[-1])
    wet = kind == "rain"
    t = _time(3.78 if wet else 5.3)
    y = noise(len(t), 245 if wet else 88, 6200 if wet else 1280, rng)
    y *= .72 + .18 * np.sin(t * 4.1) + .08 * np.sin(t * 13.2)
    result = stereo(y, -.3 if wet else -.06)
    for _ in range(98 if wet else 14):
        freq = rng.uniform(440, 1980) if wet else rng.uniform(290, 570)
        drop = _tap(freq, rng, rng.uniform(38, 92))
        add(result, rng.uniform(0, t[-1]), stereo(drop, rng.uniform(-.84, .84)) * rng.uniform(.6, 1.92))
    return fade(result, .14, 1.1)


def _bell_hits(count, dialogue):
    # A pair can answer across the breath after the spoken gesture. The first
    # attack always stays on the word. Don't chase dips between syllables.
    if count == 2 and dialogue is not None:
        window = frames(.16)
        for delay in range(62, 117, 2):
            at = frames(delay / 100)
            breath = dialogue[at:at + window]
            if len(breath) < window:
                break
            if np.mean(breath * breath) < 1e-5:
                return [0., delay / 100]
    return [.62 * k for k in range(count)]


_SIDE = {"left": -1, "center": 0, "right": 1}


def _read(line, kind):
    """The model's reading of this sound (count, side, motion, variant), or a manual cue's plain defaults."""
    sound = line.inferred_sound
    return sound if sound and sound.action == kind else Sound(kind, (0, 0), False)


def _count(line, kind):
    """How many strikes the model read for this sound (Sound.count); one for a manual cue."""
    return _read(line, kind).count


def _place(x, side):
    """Move a rendered sound toward the side it is heard from, keeping its own movement inside the image."""
    if not side:
        return x
    near, far = (0, 1) if side < 0 else (1, 0)
    out = x.copy()
    out[:, near] = x[:, near] + .35 * x[:, far]
    out[:, far] = .55 * x[:, far]
    return out


def effect(spot, line, seed, *, dialogue=None, sustain=0.):
    kind = spot.effect
    rng = np.random.default_rng(seed)
    hits = [0.]
    if kind == "bell":
        hits = _bell_hits(_count(line, kind), dialogue)
        x = np.zeros((frames(2.65 + hits[-1]), 2), np.float32)
        for i, at in enumerate(hits):
            add(x, at, stereo(_bell(412.2 + i * .27, rng), -.22))
    elif kind in {"impact", "clatter"}:
        x = _contact(kind, rng)
    elif kind == "keys":
        x = _keys(rng, pocket=_read(line, kind).variant == "pocket")
    elif kind == "clock":
        seconds = max(3.9, min(120., sustain))
        x = np.zeros((frames(seconds), 2), np.float32)
        for i in range(round((seconds - .4) * 2)):
            tooth = _tap(770 + i % 2 * 419, rng)
            add(x, .5 * i, stereo(tooth, .19) * max(.46, 1 - i * .09))
            add(x, .5 * i + .018, stereo(_tap(1820, rng), .19) * max(.22, .46 - i * .04))
    elif kind == "whistle":
        variant = _read(line, kind).variant
        x = _mouth_whistle(rng, variant == "long mouth") if variant in ("mouth", "long mouth") else _whistle(rng)
    elif kind in {"footsteps", "switch", "door", "knock"}:
        if kind == "knock":
            hits = [.32 * k for k in range(_count(line, kind))]
        else:
            hits = {"footsteps": [0, .53, 1.03, 1.51], "door": [0, .07, .75], "switch": [0, .079]}[kind]
        read = _read(line, kind)
        x = _steps(rng, kind, hits, _SIDE[read.side], read.motion == "receding")
    else:
        x = _burst(kind, rng)
    if kind != "footsteps":
        x = _place(x, _SIDE[_read(line, kind).side])
    peak = {"bell": -12.4, "keys": -17.5, "radio": -20, "clock": -17.5, "paper": -21,
            "whistle": -18.5, "thunder": -16.4, "rain": -17}.get(kind, -18.5)
    rms = {"bell": -23.6, "whistle": -27.6, "thunder": -25.5}.get(kind, -28)
    return level(fade(room(x, .42), .002, .19), rms, peak), hits


def wind(size, seed):
    """An airy stereo breeze. Short, brighter swells follow the slower wind."""
    rng = np.random.default_rng(seed)
    bed = np.zeros((size, 2), np.float32)
    if not size:
        return bed

    # A shared envelope makes the gusts travel through both ears. Independently
    # varying the upper bands gives the air texture without a moving pan pot.
    def swells(period):
        count = max(3, int(size / RATE / period) + 2)
        anchors = np.linspace(0, size, count)
        values = rng.uniform(.08, 1, count)
        return np.interp(np.arange(size), anchors, values).astype(np.float32)

    gust = swells(1.8)
    for pan in (-.78, .78):
        air = noise(size, 115, 540, rng) * (.23 + .76 * gust)
        air += noise(size, 500, 1480, rng) * (.06 + .38 * gust ** 2)
        air += noise(size, 1650, 6200, rng) * (.06 + .26 * swells(.32) * gust)
        bed += stereo(air, pan)
    return level(bed, -40, -26)


def _bed(size, seed, setting, source):
    rng = np.random.default_rng(seed)
    river = source == "river"
    inside = setting in {"room", "station", "office", "archive"}
    low, high = (95, 1180) if river else (58, 465) if inside else (66, 780)
    bed = np.zeros((size, 2), np.float32)
    for pan in (-.72, .72):
        y = noise(size, low, high, rng)
        if source == "rain":
            y += noise(size, 550, 2040 if inside else 5600, rng) * (.47 if inside else .84)
        elif river:
            y += noise(size, 380, 3450, rng) * .35
        elif setting == "train":
            t = np.arange(size, dtype=np.float32) / RATE
            y *= 1 + .31 * np.cos(2 * np.pi * 3.1 * t)
        # Gusts, never a perfectly periodic modulation.
        y *= np.interp(np.arange(size), np.linspace(0, size, int(size / RATE * .74) + 2), rng.uniform(.36, 1, int(size / RATE * .74) + 2))
        bed += stereo(y, pan)
    return level(bed, -40 if source else -53 if inside else -46, -26)


def ambience(plan, size, seed):
    """Expose a local sound only for its passage, with fades into the established environment."""
    source = "rain" if plan.background_rain else None
    if source is None and any(e.effect == "water" for e in plan.effects):
        source = "river"
    bed = _bed(size, seed, plan.setting, source)
    for rest in plan.breaks:
        requested = rest.get("ambience")
        if not requested or requested == source:
            continue
        start = frames(rest["start_s"])
        stop = min(size, frames(rest["end_s"]))
        before, after = min(start, frames(.28)), min(size - stop, frames(.38))
        region = bed[start - before:stop + after]
        mix = np.r_[ramp(before), np.ones(stop - start, np.float32), ramp(after)[::-1]][:, None]
        region *= 1 - mix
        region += _bed(len(region), seed + start + 1, plan.setting, requested) * mix
    return fade(bed, .43, .72)
