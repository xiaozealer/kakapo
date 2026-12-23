"""Spot a short scene against performances on their actual playback clock.

All times are in seconds. A marker states how it was obtained so an editor
can distinguish an aligned word from an estimate within a spoken line.

Studio never reads meaning from the script here. A sound comes from a manual cue or from a model's
reading grounded in an exact phrase of the line (``Line.inferred_sound``); a mood from a typed emotion
or the model's colors; a rest from typed fields (silence, no_music, muted, hushed) or the model's
"alone". Without a model, a scene gets only what the editor chose.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from kakapo.project.model import ProjectError

from . import pauses

# A scene has an opening color, a change of direction and a landing.
# A strong delivery instruction can change the middle or the final phrase.
ARCS = {
    "mystery": ("mystery", "suspicion", "discovery"),
    "urgency": ("urgency", "tension", "suspicion"),
    "suspicion": ("suspicion", "mystery", "tension"),
    "grief": ("grief", "memory", "grief"),
    "discovery": ("mystery", "discovery", "resolve"),
    "memory": ("memory", "discovery", "memory"),
    "tension": ("suspicion", "urgency", "tension"),
    "revelation": ("tension", "revelation", "grief"),
    "resolve": ("resolve", "urgency", "discovery"),
    "release": ("memory", "resolve", "release"),
}
SETTINGS = ("room", "station", "platform", "bridge", "train", "office", "outdoors", "archive")
# The synthesizers Studio can play. A sound is chosen by an editor or a model, never by a phrase table.
ACTIONS = ("bell", "radio", "keys", "thunder", "door", "footsteps", "paper", "switch", "whistle", "train",
           "rain", "water", "clock", "knock", "impact", "clatter")
LAYERS = ("music", "effects", "ambience")
# Where a sound is heard and how its source moves: typed choices the model reads from the line.
SIDES = ("center", "left", "right")
MOTIONS = ("still", "approaching", "receding")
# The manners each synthesizer can render (foley.py), with what each means. The model picks one; "default" otherwise.
VARIANTS = {
    "whistle": {"signal": "a signal, referee or train whistle", "mouth": "a person whistling briefly",
                "long mouth": "a person whistling a long note"},
    "keys": {"slide": "keys moved or set down on a surface", "pocket": "keys jingling in a pocket or hand"},
}
_SIGNAL = {"whistle", "bell", "radio"}


@dataclass(frozen=True)
class Sound:
    """A sound a model read in one line: which synthesizer, the exact phrase that makes it, whether the other
    layers rest under it ("voice" when the narration says silence falls), how many strikes it has, the side it is
    heard from, how its source moves and the synthesizer's manner (VARIANTS), all typed choices."""
    action: str
    span: tuple[int, int]
    isolated: bool
    count: int = 1
    side: str = "center"
    motion: str = "still"
    variant: str = ""


@dataclass(frozen=True)
class Line:
    id: str
    role: str
    text: str
    start_s: float
    end_s: float
    emotion: str = ""
    intent: str = ""
    cue: str | list | None = None
    timings: tuple = ()
    silence: bool = False
    no_music: bool = False
    music_mood: str | None = None
    inferred_sound: Sound | None = None
    # A whispered or intimate delivery: typed by the editor or read by a model from the delivery note.
    hushed: bool = False
    # Backing layers the editor rests under this line (a subset of LAYERS).
    muted: tuple = ()

    @property
    def duration(self):
        return self.end_s - self.start_s

    def quiet(self):
        return self.silence or self.hushed


@dataclass(frozen=True)
class Passage:
    mood: str
    start_s: float
    end_s: float
    line: str
    phase: int


@dataclass(frozen=True)
class Spot:
    effect: str
    at_s: float
    line: str
    source: str


@dataclass(frozen=True)
class Plan:
    music: list[Passage]
    effects: list[Spot]
    breaks: list[dict]
    setting: str
    background_rain: bool

    @property
    def rain(self):
        return self.background_rain or any(b.get("ambience") == "rain" for b in self.breaks)


def moods(line):
    """The typed mood of a line: its emotion, when that names an arc. Studio does not read moods from text."""
    return {line.emotion} & set(ARCS)


def _windows(lines, seconds, breaks, effects):
    """A layer edit need not stop the music. Do not insert gaps based on line count."""
    cursor = 0
    onsets = {row.id: row.start_s for row in lines}
    after = {a.id: b for a, b in zip(lines, lines[1:])}
    for br in breaks:
        if "music" not in br["muted"]:
            continue
        # On a hard cut, finish the music fade just ahead of the line.
        # Effects and room tone still use only the available gap.
        end = min(br["start_s"], onsets[br["line"]] - .04)
        if cursor < end:
            yield cursor, end
        cursor = max(cursor, br["end_s"])
        # When a distant signal answers a silence, let listeners hear the reply first. The music comes
        # back on the reaction, unless the editor or the model gave the signal line its own music color.
        following = after.get(br["line"])
        if (len(br["muted"]) > 1 and following and not following.muted and following.music_mood not in ARCS
                and any(c.line == following.id and c.effect in _SIGNAL for c in effects)):
            cursor = max(cursor, min(seconds, following.end_s + .07))
    if cursor < seconds:
        yield cursor, seconds


def _turns(section, start, stop, default, landing):
    """Follow the performed line clock. Allow time for each new phrase to settle."""
    turns = [(start, section[0], default)]
    directed = False
    for i, row in enumerate(section):
        choices = {row.music_mood} if row.music_mood in ARCS else moods(row)
        if len(choices) != 1:
            continue
        directed = True
        color = next(iter(choices))
        if not i:
            # Keep the editor's chosen opening. An audible return after
            # silence can take its color directly from the next performance.
            if start > 0 or row.music_mood:
                turns[0] = (start, row, color)
        elif color != turns[-1][2] and section[i - 1].end_s <= row.start_s:
            # Rapid exchanges shouldn't toggle the music on each line.
            lead = row.start_s - turns[-1][0]
            remaining = stop - row.start_s
            if min(lead, remaining) >= 2.4:
                turns.append((row.start_s, row, color))
            elif (start > 0 and len(turns) == 1 and lead < 2.4 and remaining >= 1.45
                  and moods(row) == {color} and not any(moods(r) for r in section[:i])):
                # A short pickup after a rest may have no acting direction.
                # Leave that pickup exposed and return on the performed turn.
                turns[0] = (row.start_s, row, color)
    if not directed and stop - start >= 14 and default != landing:
        # Use the selected arc when there is no clear acting direction.
        # Prefer a longer breath near the middle to interrupting a reply.
        options = [(row, row.start_s - prev.end_s) for prev, row in zip(section, section[1:])
                   if prev.end_s <= row.start_s and min(row.start_s - start, stop - row.start_s) >= 5]
        if options:
            pivot, _ = min(options, key=lambda x: abs(x[0].start_s - (start + stop) / 2) - 2 * min(x[1], 1))
            turns.append((pivot.start_s, pivot, landing))
    return turns


def _score(lines, seconds, mood, breaks, effects):
    music = []
    for start, stop in _windows(lines, seconds, breaks, effects):
        section = [line for line in lines if start <= line.start_s < stop]
        if stop - start < 1.45 or not section:
            continue
        phase = 0 if start == 0 else (2 if stop == seconds else 1)
        default = ARCS[mood][phase]
        landing = ARCS[mood][2 if stop == seconds else 1]
        turns = _turns(section, start, stop, default, landing)
        for i, (a, row, color) in enumerate(turns):
            b = turns[i + 1][0] if i + 1 < len(turns) else stop
            phase = 0 if a == 0 else (2 if b == seconds else 1)
            music.append(Passage(color, a, b, row.id, phase))
    return music


def script_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _letters(text):
    return "".join(c for c in text.casefold() if c.isalnum())


def clean_timings(text, duration, timings):
    """Keep only bounded word starts from this line, in source order."""
    if not isinstance(timings, (list, tuple)) or len(timings) > 1600:
        return ()
    script = _letters(text)
    words = []
    for row in timings:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or len(row["text"]) > 64:
            continue
        at = row.get("start")
        token = _letters(row["text"])
        if not token or token not in script or type(at) not in (float, int) or not 0 <= at < duration:
            continue
        if words and words[-1]["start"] > at:
            return ()
        words.append(dict(text=token, start=at))
    return tuple(words)


def _aligned(line, start):
    """Use repeated words only if the complete token sequence matches the script."""
    words = clean_timings(line.text, line.duration, line.timings)
    script = _letters(line.text)
    tokens = [w["text"] for w in words]
    target = len(_letters(line.text[:start]))
    cursor = 0
    exact = "".join(tokens) == script
    for w in words:
        token = w["text"]
        if exact:
            if cursor == target:
                return w["start"]
            cursor += len(token)
        elif script.startswith(token, target) and script.count(token) == tokens.count(token) == 1:
            return w["start"]
    return None


def cue_position(line, action):
    """Time a sound at the phrase the model quoted for it. A manual cue without one sits on the line."""
    sound = line.inferred_sound
    if not sound or sound.action != action:
        return line.start_s + 0.34 * line.duration, "line"
    start, end = sound.span
    if (at := _aligned(line, start)) is not None:
        return line.start_s + at, "aligned"
    weight = (start + .5 * (end - start)) / len(line.text)
    return line.start_s + line.duration * (.08 + .84 * weight), "estimated"


def _events(lines, breaks, resolved):
    confirmed = {(s.line, s.effect): s.at_s for s in resolved}
    explicit, inferred = [], []
    solos = {br["line"]: br["effect"] for br in breaks if br.get("effect")}
    for line in lines:
        actions = [line.cue] if isinstance(line.cue, str) else line.cue
        if actions is not None and (not isinstance(actions, list) or len(actions) > 4 or any(not isinstance(x, str) or x not in ACTIONS for x in actions)):
            raise ProjectError("Choose up to four known effects per line.")
        if line.id in solos:
            actions = [solos[line.id]]
        if actions is None:
            sound = line.inferred_sound
            actions = [sound.action] if line.role == "N" and sound and sound.action in ACTIONS else []
        for action in dict.fromkeys(actions):
            at, source = cue_position(line, action)
            word = confirmed.get((line.id, action))
            if source == "estimated" and word is not None and line.start_s <= word < line.end_s:
                at, source = word, "aligned"
            if not any("effects" in br["muted"] and br["start_s"] <= at < br["end_s"] for br in breaks):
                (explicit if line.cue is not None or line.id in solos else inferred).append(Spot(action, at, line.id, source))
    # Keep repeated mentions of one prop sparse. Distinct gestures may follow
    # each other within a beat, as long as their attacks don't mask each other.
    for spot in inferred:
        if all(abs(spot.at_s - x.at_s) > (10 if x.effect == spot.effect else .45) for x in explicit):
            explicit.append(spot)
    return sorted(explicit, key=lambda e: e.at_s)


def plan(lines: list[Line], seconds: float, mood: str, setting: str, *, resolved=()) -> Plan:
    if mood not in ARCS or setting not in SETTINGS:
        raise ProjectError("Choose a known dramatic arc and setting.")
    if not lines or not math.isfinite(seconds) or any(not 0 <= r.start_s < r.end_s <= seconds + 0.001 for r in lines):
        raise ProjectError("Choose a timed scene with audible dialogue.")
    breaks = pauses.schedule(lines, seconds)
    effects = _events(lines, breaks, resolved)
    rain = any(spot.effect == "rain" for spot in effects)
    return Plan(_score(lines, seconds, mood, breaks, effects), effects, breaks, setting, rain)
