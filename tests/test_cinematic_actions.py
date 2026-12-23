"""Sound and rest placement from manual cues, typed directions and grounded model readings."""

import pytest

from kakapo.cinematic.plan import Line, Sound, plan


def sound(text, action, phrase, alone=False):
    at = text.index(phrase)
    return Sound(action, (at, at + len(phrase)), alone)


def heard(text, role="N", **kwargs):
    actual = plan([Line("x", role, text, .3, 4.8, **kwargs)], 5, "mystery", "office")
    events = [e.effect for e in actual.effects]
    events.extend("river" if b["river"] else "silence" for b in actual.breaks)
    return events


@pytest.mark.parametrize(("text", "intent"), [
    ("At midnight the mantel clock started ticking again.", ""),
    ("大雨打在百叶窗上，盖过收音机的声音。", ""),
    ("Only the river could be heard.", ""),
    ("大厅里突然一片寂静。", ""),
    ("Over here.", "no music"),
    ("Over here.", "Keep only the clock."),
])
def test_words_alone_direct_nothing(text, intent):
    assert heard(text, intent=intent) == []


@pytest.mark.parametrize(("text", "action", "phrase", "alone"), [
    ("A bell rang downstairs.", "bell", "bell rang", False),
    ("Only the river could be heard.", "water", "river", True),
    ("Silence fell.", "voice", "Silence fell", True),
])
def test_dialogue_is_never_its_own_stage_direction(text, action, phrase, alone):
    assert heard(text, "M", inferred_sound=sound(text, action, phrase, alone)) == []


@pytest.mark.parametrize(("pause", "solo", "quiet", "signal", "action", "word"), [
    ("Only the river could be heard.", "water", "river", "A whistle sounded from the boat.", "whistle", "whistle"),
    ("耳边只听见溪水声。", "water", "溪水声", "汽笛响了。", "whistle", "汽笛"),
    ("Silence fell.", "voice", "Silence fell", "A bell rang.", "bell", "rang"),
    ("大厅里一片寂静。", "voice", "一片寂静", "对讲机里传来杂音。", "radio", "对讲机"),
])
@pytest.mark.parametrize("gap", (0, .12, .31, .81))
def test_the_score_waits_for_the_next_reply_even_on_a_tight_edit(pause, solo, quiet, signal, action, word, gap):
    reply = 5 + gap
    lines = [
        Line("a", "M", "Ready?", 0, 2.5),
        Line("b", "N", pause, 3, 5, inferred_sound=sound(pause, solo, quiet, True)),
        Line("c", "N", signal, reply, 9, timings=({"text": word, "start": .04},),
             inferred_sound=sound(signal, action, word)),
        Line("d", "M", "Yes.", 9.4, 13),
    ]
    score = plan(lines, 14, "mystery", "bridge")
    rest, = score.breaks
    assert 5 <= rest["end_s"] <= reply
    effect, = score.effects
    assert effect.source == "aligned" and effect.at_s == pytest.approx(reply + .04)
    intro, answer = score.music
    assert intro.end_s <= 3 and answer.start_s >= lines[2].end_s


def test_a_repeated_word_takes_the_quoted_occurrence():
    text = "No bell rang. Then a bell rang."
    at = text.rindex("bell")
    row = Line("a", "N", text, 0, 5, inferred_sound=Sound("bell", (at, at + 9), False), timings=tuple(
        {"text": w, "start": i / 2} for i, w in enumerate("No bell rang Then a bell rang".split())))
    event, = plan([row], 5, "mystery", "station").effects
    assert event.at_s == 2.5 and event.source == "aligned"


def test_explicit_placement_and_exclusion_win_over_a_reading():
    text = "A clock ticked."
    ticking = sound(text, "clock", "clock ticked")
    assert not heard(text, cue=[], inferred_sound=ticking)
    assert not heard("Silence fell.", cue=[], inferred_sound=sound("Silence fell.", "voice", "Silence fell", True))
    assert heard(text, cue="radio", inferred_sound=ticking) == ["radio"]
    assert heard("A bell rang.", "M", no_music=True) == ["silence"]
    assert heard("A bell rang.", "M", cue="bell") == ["bell"]


def test_a_manual_cue_without_a_quote_sits_on_the_line():
    event, = plan([Line("a", "N", "At last he dropped the keys.", 1, 3, cue="keys")], 5, "mystery", "room").effects
    assert event.source == "line" and event.at_s == pytest.approx(1 + .34 * 2)


def test_a_rain_only_passage_keeps_the_score_out_until_the_reply():
    text = "For a minute, all we could hear was the rain."
    lines = [
        Line("open", "N", "It was late.", 0, 4),
        Line("reveal", "M", "I know.", 4.1, 5, silence=True),
        Line("weather", "N", text, 5.2, 8, inferred_sound=sound(text, "rain", "the rain", True)),
        Line("answer", "B", "How long?", 8.1, 11),
    ]
    scene = plan(lines, 12, "revelation", "office")
    reveal, weather = scene.breaks
    assert not reveal.get("ambience")
    assert weather["ambience"] == "rain" and scene.rain
    assert weather["end_s"] == 8.1
    assert len(scene.music) >= 2
    assert all(m.end_s <= reveal["start_s"] or m.start_s >= weather["end_s"] for m in scene.music)


def test_explicit_direction_precedes_inferred_weather():
    text = "All they could hear was the rain."

    def breaks(role="N", **kwargs):
        line = Line("a", role, text, 0, 4, inferred_sound=sound(text, "rain", "the rain", True), **kwargs)
        return plan([line], 5, "grief", "office").breaks

    assert not breaks(role="M")
    assert not breaks(cue="bell")
    rest, = breaks(silence=True)
    assert not rest.get("ambience") and rest["muted"] == ["music", "effects", "ambience"]
    bare, = breaks(no_music=True)
    assert not bare.get("ambience") and bare["muted"] == ["music"]
    layered, = breaks(muted=("ambience", "music"))
    assert not layered.get("ambience") and layered["muted"] == ["music", "ambience"]


@pytest.mark.parametrize("rest", [dict(no_music=True), dict(muted=("music",))])
def test_a_music_break_keeps_an_explicit_cue(rest):
    score = plan([Line("a", "B", "Over here.", 0, 4, cue="keys", **rest)], 5, "mystery", "room")
    assert score.breaks[0]["muted"] == ["music"]
    assert [s.effect for s in score.effects] == ["keys"]
