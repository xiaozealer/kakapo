"""Planner mechanisms on typed directions and grounded model readings. No language model runs here."""

from dataclasses import replace

import pytest

from kakapo.cinematic.plan import Line, Sound, plan


def sound(text, action, phrase, alone=False):
    at = text.index(phrase)
    return Sound(action, (at, at + len(phrase)), alone)


def draft(text, *, cue=None, role="N", **kw):
    return plan([Line("take", role, text, .35, 4.8, cue=cue, **kw)], 5, "memory", "room")


# Rain and running water already have local ambience renderers. A discrete
# gesture needs a real effect and an independent gate for the other sounds.
READINGS = [
    ("clock", "Only the ticking clock could be heard.", "ticking clock"),
    ("footsteps", "此刻听到的唯有脚步声。", "脚步声"),
    ("bell", "Nothing was audible except the ringing bell.", "ringing bell"),
    ("keys", "耳边只听见一串钥匙的叮当声。", "钥匙的叮当声"),
    ("knock", "All anyone heard was a knock at the window.", "a knock"),
    ("rain", "除了雨声，什么也听不见。", "雨声"),
    ("water", "The rush of the brook was all I could hear.", "rush of the brook"),
]


@pytest.mark.parametrize("effect,text,phrase", READINGS)
def test_occurrence_is_independent_of_solo(effect, text, phrase):
    score = draft(text, inferred_sound=sound(text, effect, phrase))
    assert not score.breaks
    assert [s.effect for s in score.effects] == [effect]


@pytest.mark.parametrize("effect,text,phrase", READINGS)
def test_only_the_named_sound_can_survive_a_solo(effect, text, phrase):
    score = draft(text, inferred_sound=sound(text, effect, phrase, True))
    rest, = score.breaks
    if effect in {"rain", "water"}:
        assert rest["ambience"] == ("rain" if effect == "rain" else "river")
        assert set(rest["muted"]) == {"music", "effects"} and not score.effects
    else:
        assert rest["effect"] == effect and set(rest["muted"]) == {"music", "ambience"}
        assert [s.effect for s in score.effects] == [effect]


@pytest.mark.parametrize("muted", [
    {"music"}, {"music", "effects"}, {"effects"}, {"music", "ambience"}, {"music", "ambience", "effects"}, set(),
])
def test_local_layer_direction(muted):
    scene = draft("Good morning.", role="A", cue="paper", muted=tuple(muted))
    assert [set(b["muted"]) for b in scene.breaks] == ([muted] if muted else [])
    assert bool(scene.music) == ("music" not in muted)
    assert bool(scene.effects) == ("effects" not in muted)


@pytest.mark.parametrize("clock", [(0, 2, 6, 9, 11, 14), (0, 5, 8, 10, 16, 22)])
def test_music_turns_follow_acting_and_playback_time(clock):
    lines = [Line(str(i), "A", "…", a, b - .05, emotion=direction)
             for i, (a, b, direction) in enumerate(zip(clock, clock[1:], ["grief", "", "urgency", "", "release"]))]
    score = plan(lines, clock[-1], "grief", "room")
    assert [(m.mood, m.start_s, m.end_s) for m in score.music] == [
        ("grief", 0, clock[2]), ("urgency", clock[2], clock[4]), ("release", clock[4], clock[-1])]
    assert not score.breaks


@pytest.mark.parametrize("count", [4, 6, 9])
def test_no_undeclared_pause_at_a_fixed_line_number(count):
    lines = [Line(str(i), "A", "This is ordinary conversation.", 3*i, 3*i + 2.8) for i in range(count)]
    score = plan(lines, 3 * count, "memory", "room")
    assert not score.breaks
    assert sum(m.end_s - m.start_s for m in score.music) == 3 * count


def test_a_scoped_music_break_does_not_expand_into_the_following_signal():
    text = "The whistle blew at about eight."
    score = plan([
        Line("a", "A", "…", 0, 2, no_music=True),
        Line("b", "N", text, 2, 5, inferred_sound=sound(text, "whistle", "whistle blew")),
    ], 5, "tension", "office")
    assert score.effects[0].effect == "whistle"
    assert score.music[0].start_s == 2 and score.music[0].end_s == 5


@pytest.mark.parametrize("cue", [[], "bell", ["bell", "paper"]])
def test_an_inferred_solo_must_not_replace_manual_effects(cue):
    text = "Only the ticking could be heard."
    score = draft(text, cue=cue, inferred_sound=sound(text, "clock", "ticking", True))
    assert not score.breaks
    assert {e.effect for e in score.effects} == (set(cue) if isinstance(cue, list) else {cue})


@pytest.mark.parametrize("text,word", [
    ("The only sound was the note of a bell.", "bell"),
    ("只听见铃声。", "铃声"),
])
def test_a_named_sound_has_its_own_clock(text, word):
    score = draft(text, inferred_sound=sound(text, "bell", word), timings=({"text": word, "start": 2.45},))
    spot, = score.effects
    assert not score.breaks and score.music
    assert spot.effect == "bell" and spot.source == "aligned" and spot.at_s == pytest.approx(.35 + 2.45)


def test_music_choice_is_audible_with_a_fully_annotated_performance():
    lines = [Line("a", "A", "…", 0, 3, emotion="tension"), Line("b", "A", "…", 3, 6, emotion="release")]
    for selected in ("memory", "resolve"):
        assert [p.mood for p in plan(lines, 6, selected, "room").music] == [selected, "release"]


def test_short_undirected_pickup_after_a_rest_waits_for_the_performance():
    def score(lead="", direction="release", duration=1.85):
        rows = [
            Line("1", "A", "…", 0, 4.4, emotion="tension"),
            Line("2", "A", "…", 4.5, 7, no_music=True),
            Line("3", "B", "…", 7.1, 8.2, emotion=lead),
            Line("4", "A", "…", 8.4, 8.4 + duration, emotion=direction, music_mood="release"),
        ]
        return plan(rows, rows[-1].end_s, "tension", "room").music

    assert [(m.mood, m.line) for m in score()] == [("suspicion", "1"), ("release", "4")]
    assert score()[-1].start_s == 8.4
    assert score(lead="urgency")[-1].line == "3"
    assert score(direction="")[-1].line == "3"  # No timing exception for a model guess.
    assert score(duration=1.1)[-1].line == "3"


def test_a_signal_line_with_its_own_music_color_brings_the_score_back_after_silence():
    rows = [Line("a", "N", "Silence fell.", 0, 2, silence=True), Line("b", "N", "A whistle blew.", 2, 5, cue="whistle")]
    assert not plan(rows, 5, "mystery", "room").music
    back = plan([rows[0], replace(rows[1], music_mood="mystery")], 5, "mystery", "room")
    assert (back.music[0].start_s, back.music[0].end_s) == (2, 5)
