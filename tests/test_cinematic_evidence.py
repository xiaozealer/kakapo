"""Cues must follow present events. Score changes respect the actual performance."""

from dataclasses import replace

import numpy as np
import pytest

from kakapo.cinematic import foley, plan, reading
from kakapo.cinematic.dsp import RATE


def scene(*sentences):
    return [plan.Line(str(i), "N", s, i * 2, i * 2 + 1.9) for i, s in enumerate(sentences)]


def heard(text, phrase, action, isolated=False, count=1):
    """The sound a model read in a line, grounded at the exact phrase."""
    at = text.index(phrase)
    return plan.Sound(action, (at, at + len(phrase)), isolated, count)


@pytest.mark.parametrize("sentences,phrases", [
    (("The latch clicked.", "The bell rang."), ("clicked", "rang")),
    (("开关咔嗒一声。", "柜台上的铃铛响了。"), ("咔嗒", "响了")),
])
def test_close_independent_actions_keep_separate_clocks(sentences, phrases):
    rows = [replace(row, inferred_sound=heard(row.text, phrase, action))
            for row, phrase, action in zip(scene(*sentences), phrases, ("switch", "bell"))]
    events = plan.plan(rows, 4., "memory", "room").effects
    assert [e.effect for e in events] == ["switch", "bell"]
    assert events[0].at_s < events[-1].at_s


@pytest.mark.parametrize("line", ["Tess filed accounts under the month of issue.", "十七号窗口领取号码牌。"])
def test_the_model_reading_decides_whether_a_neutral_scene_is_scored_and_where_it_is(line):
    practical = reading.read(scene(line), lambda *a, **kw: dict(stakes="practical", colors={"1": "grief"}))
    assert practical.inferred and not practical.automatic_music and practical.setting == "room"
    placed = reading.read(scene(line), lambda *a, **kw: dict(stakes="emotional", colors={"1": "grief"}, location="station",
                                                             cues={"1": dict(sound="none", air="normal", quote="")}))
    # Keywords in the text never move the scene away from the place the model named.
    assert placed.automatic_music and placed.setting == "station"


def test_without_a_model_the_scene_falls_back_to_a_neutral_room():
    assert reading.read(scene("Tess filed accounts under the month of issue.")).setting == "room"


def test_a_typed_acting_choice_wins_over_a_nearby_model_color():
    lines = [plan.Line("a", "A", "One.", 0., 3.), plan.Line("b", "A", "Two.", 3., 5.),
             plan.Line("c", "B", "No more.", 5., 8., emotion="resolve")]
    brief = reading.read(lines, lambda *a, **kw: dict(colors={"1": "memory", "2": "grief", "3": "grief"}))
    assert brief.automatic_music
    assert [p.mood for p in plan.plan(brief.lines, 8., brief.mood, brief.setting).music] == ["memory", "resolve"]


def test_bell_pair_waits_only_for_a_real_nearby_pause():
    dense = np.full((2 * RATE, 2), .08, np.float32)
    dense[round(.62 * RATE):round(.68 * RATE)] = 0
    assert foley._bell_hits(2, dense) == [0., .62]
    dense[round(.88 * RATE):round(1.11 * RATE)] = 0
    assert foley._bell_hits(2, dense) == [0., .88]
    assert foley._bell_hits(1, dense) == [0.]
    assert foley._bell_hits(2, None) == [0., .62]


@pytest.mark.parametrize("count,strikes", [(3, 3), (2, 2), (8, 8), (0, 1), (9, 1), ("3", 1), (True, 1), (None, 1)])
def test_the_strike_count_is_the_models_reading_within_bounds(count, strikes):
    text = "他轻轻敲了三下邻居的窗。"
    row = plan.Line("x", "N", text, 0., 5.)
    result = reading.read([row], director_says("knock", quote="敲了三下", count=count), layers=["effects"])
    sound = result.lines[0].inferred_sound
    assert sound.action == "knock" and sound.count == strikes
    spot, = plan.plan(result.lines, 5., result.mood, result.setting).effects
    assert len(foley.effect(spot, result.lines[0], seed=3)[1]) == strikes


def test_neutral_service_question_is_not_music_direction():
    rows = [plan.Line("x", "A", "Which shelf do these folders belong on?", 0., 3.)]
    assert not reading.read(rows, lambda *a, **kw: dict(colors={"1": "ordinary"})).automatic_music


def director_says(sound, air="normal", place="room", quote=None, verify=None, count=1):
    """A model that reads the passage, and (with a quote) confirms the sound in a second reading."""
    def ask(prompt, schema, **kw):
        if "events" in schema["properties"]:
            return {"events": {"1": verify or sound}}
        if "delivery" in schema["properties"]:
            return {"delivery": {k: "normal" for k in schema["properties"]["delivery"]["properties"]}}
        cue = dict(sound=sound, air=air, count=count) if quote is None else dict(sound=sound, air=air, quote=quote, count=count)
        return dict(colors={"1": "ordinary"}, location=place, cues={"1": cue}, stakes="practical")
    return ask


@pytest.mark.parametrize("text,action,token,quote", [
    ("Her boots clacked on the uneven paving.", "footsteps", "clacked", "clacked"),
    ("Two small chimes tinkled above the counter.", "bell", "tinkled", "tinkled"),
    ("把手旁的弹簧锁啪地一声扣紧。", "switch", "啪", "啪地一声"),
    ("夜色里鞋跟叩在青石板上。", "footsteps", "叩", "叩在"),
])
def test_suggested_cues_use_the_action_word_when_available(text, action, token, quote):
    row = plan.Line("x", "N", text, 2., 6., timings=({"text": token, "start": 1.5},))
    result = reading.read([row], director_says(action, quote=quote))
    assert result.inferred and not result.fallback
    assert plan.cue_position(result.lines[0], action) == (3.5, "aligned")
    score = plan.plan(result.lines, 6., result.mood, result.setting)
    assert not score.breaks and [e.effect for e in score.effects] == [action]
    estimate = reading.read(scene(text), director_says(action, quote=quote))
    assert plan.plan(estimate.lines, 2., result.mood, result.setting).effects[0].source == "estimated"


@pytest.mark.parametrize("text,guess,quote", [
    ("There was a whistle on the table.", "whistle", "whistle"),
    ("He heard a dog bark in the lane.", "bell", "bark"),
    ("The visitor wished the chimes would tinkle again.", "bell", "tinkle"),
    ("她想起鞋跟叩在青石板上的声音。", "footsteps", "叩在"),
])
def test_inferred_effect_needs_current_evidence_for_its_class(text, guess, quote):
    for answer in (director_says(guess, "alone"), director_says(guess, "alone", quote=quote, verify="none")):
        # Without a quote, or when the second reading names no sound, there is neither a cue nor a rest.
        result = reading.read(scene(text), answer)
        score = plan.plan(result.lines, 2., result.mood, result.setting)
        assert not score.effects and not score.breaks


@pytest.mark.parametrize("cue", [[], "knock"])
def test_inference_leaves_manual_choices_untouched(cue):
    row = plan.Line("a", "N", "A bell tinkled alone above the square.", 0., 3., cue=cue)
    result = reading.read([row], director_says("bell", "alone"))
    assert result.lines[0].inferred_sound is None and result.lines[0].intent == ""
    score = plan.plan(result.lines, 3., result.mood, result.setting)
    assert [x.effect for x in score.effects] == (["knock"] if cue else []) and not score.breaks


def test_isolation_follows_the_model_reading_and_preserves_typed_rests():
    text = "The only sound left came from the boots clacking in the yard."
    for air, typed, expected in (
        ("normal", {}, []),
        ("alone", dict(no_music=True), [(["music"], None)]),
        ("alone", dict(muted=("ambience",)), [(["ambience"], None)]),
        ("alone", {}, [(["music", "ambience"], "footsteps")]),
    ):
        row = plan.Line("a", "N", text, 0., 3., intent="steady", **typed)
        result = reading.read([row], director_says("footsteps", air, quote="clacking"))
        score = plan.plan(result.lines, 3., result.mood, result.setting)
        assert [e.effect for e in score.effects] == ["footsteps"] and result.lines[0].intent == "steady"
        assert [(b["muted"], b.get("effect")) for b in score.breaks] == expected


@pytest.mark.parametrize("text,quote", [
    ("The café fell into complete silence.", "complete silence"),
    ("山谷一片寂静，连一丝声响都没有。", "一片寂静"),
])
def test_a_silence_the_model_read_rests_every_layer_without_a_second_reading(text, quote):
    schemas = []

    def ask(prompt, schema, **options):
        schemas.append(set(schema["properties"]))
        return director_says("none", "alone", quote=quote)(prompt, schema, **options)

    result = reading.read(scene(text), ask, layers=["effects", "ambience"])
    assert result.lines[0].inferred_sound == heard(text, quote, "voice", isolated=True)
    assert schemas == [{"location", "cues"}]
    score = plan.plan(result.lines, 2., result.mood, result.setting)
    rest, = score.breaks
    assert set(rest["muted"]) == {"music", "effects", "ambience"} and not score.effects
    # A silence must be quoted from the line, read as alone, and yield to the editor's own rest.
    for answer, typed in ((director_says("none", "normal", quote=quote), {}),
                          (director_says("none", "alone", quote="silence fell"), {}),
                          (director_says("none", "alone", quote=quote), dict(no_music=True))):
        row = replace(scene(text)[0], **typed)
        assert reading.read([row], answer, layers=["effects"]).lines[0].inferred_sound is None


@pytest.mark.parametrize("layers,schemas", [
    (["music"], [{"stakes"}, {"colors"}]),
    (["effects"], [{"location", "cues"}, {"events"}]),
    (["ambience"], [{"location", "cues"}]),
    (["music", "effects"], [{"stakes"}, {"colors"}, {"location", "cues"}, {"events"}]),
    ([], []),
])
def test_only_request_relevant_director_passes(layers, schemas):
    prompts = []
    model = director_says("bell", "normal", "outdoors", quote="tinkled")

    def ask(prompt, schema, **options):
        prompts.append(set(schema["properties"]))
        return model(prompt, schema, **options) | {"stakes": "emotional"}

    answer = reading.read(scene("A bell tinkled in the yard."), ask, layers=layers)
    assert prompts == schemas and not answer.fallback
    assert bool(answer.lines[0].inferred_sound) == ("effects" in layers)


@pytest.mark.parametrize("malformed", [[], {"1": {}}, {"1": {"sound": ["door"]}}, {"1": None}])
def test_missing_acoustic_choices_do_not_discard_working_music_or_create_events(malformed):
    result = reading.read(scene("The gate was blue."),
                          lambda *a, **kw: dict(colors={"1": "tension"}, location="office", cues=malformed))
    assert result.fallback and result.inferred and result.mood == "tension"
    assert not plan.plan(result.lines, 2., result.mood, result.setting).effects


def test_quiet_conversation_follows_the_models_verdict_on_automatic_music():
    rows = [plan.Line(str(i), "A", phrase, i * 5., i * 5. + 4.) for i, phrase in enumerate((
        "We spent every summer there.", "And then he was gone.", "I think I can go back now."))]
    for stakes in ("practical", "emotional"):
        answer = dict(stakes=stakes, colors={"1": "memory", "2": "grief", "3": "release"})
        assert reading.read(rows, lambda *a, **kw: answer).automatic_music == (stakes == "emotional")


def test_an_isolated_pulse_keeps_one_clock_and_sustains_it_through_the_rest():
    from kakapo.cinematic import render

    first, second = "The clock ticked by her elbow.", "The only sound was the ticking clock."
    rows = [plan.Line("a", "N", first, 0., 3., inferred_sound=heard(first, "ticked", "clock")),
            plan.Line("b", "N", second, 3.2, 9., inferred_sound=heard(second, "ticking", "clock", isolated=True))]
    score = plan.plan(rows, 9., "tension", "room")
    # The solo is the editor-facing cue; the earlier tick of the same prop is not attacked twice.
    solo, = score.effects
    rest, = score.breaks
    assert solo.line == "b" and rest["line"] == "b" and rest["effect"] == "clock"
    gate = render._gate(9 * RATE, score.breaks, "effects", solo=("b", "clock"))
    assert np.min(gate) == 1
    other = render._gate(9 * RATE, score.breaks, "effects", solo=("b", "door"))
    assert np.max(other[4 * RATE:8 * RATE]) == 0
    sound, _ = foley.effect(solo, rows[1], 44, sustain=8.)
    assert np.max(abs(sound[6 * RATE:7 * RATE])) > .01
    assert np.max(abs(sound)) <= 1


def test_decide_whether_to_score_before_choosing_music_and_respect_explicit_request():
    calls = []

    def model(prompt, schema, **options):
        calls.extend(schema["properties"])
        return dict(stakes="practical", colors={"1": "tension", "2": "release"})

    lines = [plan.Line("a", "A", "How many go on the bottom shelf?", 0., 5.),
             plan.Line("b", "B", "Three bags of rice.", 5., 9.)]
    answer = reading.read(lines, model)
    assert not answer.automatic_music and answer.inferred and calls == ["stakes"]
    calls.clear()
    explicit = reading.read(lines, model, force_music=True)
    assert calls == ["colors"] and explicit.lines[1].music_mood == "release"
    calls.clear()
    reading.read(lines, model, layers=("effects",))
    assert not calls


@pytest.mark.parametrize("text,quote,event", [
    ("The stack of pans cascaded onto the tiles.", "cascaded", "clatter"),
    ("她失去平衡，重重跌在草席上。", "重重跌在", "impact"),
    ("They jogged past the tent.", "jogged", "footsteps"),
])
def test_new_phrasings_can_be_grounded_without_a_trigger_list(text, quote, event):
    def ask(prompt, schema, **options):
        if "events" in schema["properties"]:
            return {"events": {"1": event}}
        return dict(location="room", cues={"1": dict(sound=event, air="alone", quote=quote)})

    answer = reading.read(scene(text), ask, layers=["effects"])
    row = answer.lines[0]
    # The model said the sound is heard alone, so other layers rest under it.
    assert row.inferred_sound.action == event and row.inferred_sound.isolated
    assert row.inferred_sound.span[0] == text.index(quote)
    assert plan.plan(answer.lines, 2, "release", "room").effects[0].effect == event


@pytest.mark.parametrize("text,quote", [
    ("No one fell.", "fell"), ("She wished the vase would fall.", "fall"),
    ("The lid fell twice.", "dropped"), ("The lid fell, and a towel fell.", "fell"),
    ("没有人摔倒。", "摔倒"), ("She fell.", "fell"),
])
def test_no_unverified_new_sound(text, quote):
    def ask(prompt, schema, **options):
        if "events" in schema["properties"]:
            # Negations and wishes are the second reading's to reject, not a keyword list's.
            return {"events": {"1": "none"}}
        return dict(location="room", cues={"1": dict(sound="impact", air="normal", quote=quote)})

    assert not reading.read(scene(text), ask, layers=["effects"]).lines[0].inferred_sound


def test_without_a_model_or_when_it_reads_none_a_line_gets_no_sound():
    text = "She slammed the door and ran down the stairs."
    assert not plan.plan(scene(text), 6., "memory", "room").effects
    assert not reading.read(scene(text)).lines[0].inferred_sound
    read = reading.read(scene(text), director_says("none", quote=""), layers=["effects"])
    assert read.lines[0].inferred_sound is None
    assert not plan.plan(read.lines, 6., read.mood, read.setting).effects


def test_a_quote_that_is_not_in_the_line_grounds_no_sound():
    text = "Her boots clacked on the uneven paving."
    for quote in ("thundered", "a", "clacked clacked"):
        result = reading.read(scene(text), director_says("footsteps", quote=quote), layers=["effects"])
        assert result.lines[0].inferred_sound is None, quote


def test_without_a_model_answer_the_music_follows_the_story():
    assert reading.music_direction("add some sad music", lambda *a, **kw: {}) == "auto"
    assert reading.music_direction("add some sad music", lambda *a, **kw: {"music_mood": "grief"}) == "grief"
