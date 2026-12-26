"""The director follows what a speech model's manifest says it takes: words, a clip, a mood by name, or nothing."""

import shutil
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import director
from kakapo.runtime import registry
from kakapo.services import speak
from kakapo.studio.book_workflow import BookWorkflow
from tests.helpers import clip

LINES = [
    {"voice": "NARRATOR", "label": "NARRATOR", "text": "The door blew open."},
    {"voice": "Ann", "label": "Ann", "text": "Who is there?"},
    {"voice": "Bo", "label": "Bo", "text": "Only me."},
]
MOOD = dict(mood=True, strength=True, mix=True, direct="mood")
quiet = dict(log=lambda m: None)


@pytest.fixture
def ask(monkeypatch):
    """Answers for llm.ask, given by the test as {line: fields} or a function of the prompt. Records every request."""
    calls = []

    def give(answer):
        def fake(prompt, schema, max_tokens=0):
            calls.append((prompt, schema["properties"]))
            got = answer(prompt, schema) if callable(answer) else answer
            if isinstance(got, Exception):
                raise got
            return {"situation": "a storm", **{str(k): v for k, v in got.items()}}
        monkeypatch.setattr(director.llm, "ask", fake)
        return calls
    return give


def feel(mood="neutral", strength="light", **more):
    return dict(mood=mood, strength=strength, **more)


def request(answer):
    return {k: answer[k] for k in ("mood", "mood2", "mood_mix", "mood_strength")}


# ---- the mode comes from the manifest

def test_every_bundled_model_is_directed_by_what_it_declares():
    seen = set()
    for plugin in (p for p in registry.load().plugins() if p.manifest.serves("speak/1")):  # on any computer
        d, fx = plugin.manifest.op("speak/1").direction, speak.facts(plugin)
        has = lambda k: d.get(k, "none") != "none"
        assert fx["direct"] == ("words" if has("style_text") else "clips" if has("exemplar") else "mood" if has("mood") else ""), plugin.id
        assert (fx["mood"], fx["strength"]) == (has("mood"), has("strength")), plugin.id
        assert fx["delivery"] == (fx["direct"] == "clips"), plugin.id
        seen.add(fx["direct"])
    assert {"words", ""} <= seen <= {*director.MODES, ""}
    assert speak.no_facts("gone")["direct"] == ""


@pytest.mark.parametrize("controls, mode", [
    (dict(style_text="emulated", mood="native", exemplar="native"), "words"),
    (dict(mood="native", exemplar="native"), "clips"),
    (dict(mood="emulated"), "mood"),
    ({}, ""),
])
def test_a_new_model_needs_only_its_manifest(controls, mode):
    from kakapo.runtime.manifest_rules import CONTROLS

    voice = SimpleNamespace(modes=("clone",), refs_min=1, refs_max=1, presets=())
    op = SimpleNamespace(direction=dict(dict.fromkeys(CONTROLS, "none"), **controls), voice=voice, options={}, x={}, events=(), event_labels={},
                         vocabulary={}, notes={})
    plugin = SimpleNamespace(manifest=SimpleNamespace(id="new.model", name="New", op=lambda _: op), variant=None)
    assert speak.facts(plugin)["direct"] == mode


# ---- a mood by name

def test_moods_become_request_fields(ask):
    calls = ask({1: feel("fearful"), 2: feel("surprised", "strong", mood2="fearful", mix="some"), 3: feel()})
    out = director.direct(LINES, [[1, 2, 3]], {}, mode="mood", facts=MOOD, sounds=[], **quiet)
    assert len(calls) == 1
    assert request(out["1"]) == dict(mood="fearful", mood2=None, mood_mix=0.0, mood_strength=0.4)
    assert request(out["2"]) == dict(mood="surprised", mood2="fearful", mood_mix=0.3, mood_strength=0.9)
    assert request(out["3"]) == dict(mood="auto", mood2=None, mood_mix=0.0, mood_strength=None)
    for answer in out.values():  # never taken for words or a clip by a caller that knows only those
        assert "words" not in answer and "delivery_id" not in answer and answer["reason"] == "mood"


def test_the_fields_are_a_valid_speech_request(ask):
    from kakapo.studio.narration import TTSReq, _prepare

    ask({2: feel("angry", "strong", mood2="sad", mix="half")})
    out = director.direct(LINES, [[2]], {}, mode="mood", facts=MOOD, **quiet)
    how, _ = _prepare(TTSReq(text="Who is there?", voice="Ann", **request(out["2"])), speak.no_facts("x"), 0.8)
    assert (how["emotion"], how["emotion2"], how["mood_mix"], how["mood_strength"]) == ("angry", "sad", 0.5, 0.9)


def test_only_controls_the_model_has_are_asked_for_and_sent(ask):
    calls = ask({1: feel("sad"), 2: feel("angry", "strong", mood2="sad", mix="half", sound="sigh")})
    out = director.direct(LINES, [[1, 2]], {}, mode="mood", facts=dict(mood=True, strength=False, mix=False), sounds=[], **quiet)
    prompt, fields = calls[0]
    assert set(fields["2"]["properties"]) == {"mood", "strength"}
    assert "mood2" not in prompt and "sound" not in prompt
    assert request(out["2"]) == dict(mood="angry", mood2=None, mood_mix=0.0, mood_strength=None)
    assert out["2"]["sound"] == "none"
    assert out["1"]["mood"] == "auto"  # a light mood that cannot be turned down would be overacted


def test_a_line_without_an_answer_keeps_the_mood_it_has(ask):
    ask({1: feel(), 2: "angry", 3: feel("furious")})
    assert set(director.direct(LINES, [[1, 2, 3]], {}, mode="mood", facts=MOOD, **quiet)) == {"1"}
    ask(RuntimeError("gone"))
    assert director.direct(LINES, [[1, 2, 3]], {}, mode="mood", facts=MOOD, **quiet) == {}


def test_the_mood_names_are_those_of_the_speech_contract():
    names = {director.mood_fields(dict(mood=m, strength="medium"), MOOD)["mood"] for m in director.MOODS}
    assert names == {"auto", "happy", "angry", "sad", "surprised", "fearful", "disgusted"}
    both = director.mood_fields(dict(mood="melancholic", mood2="sad", mix="half", strength="medium"), MOOD)
    assert (both["mood"], both["mood2"], both["mood_mix"]) == ("sad", None, 0.0)


def test_narration_makes_no_sounds_and_characters_only_offered_ones(ask):
    ask({1: feel(sound="sigh"), 2: feel(sound="sigh"), 3: feel(sound="laughing")})
    out = director.direct(LINES, [[1, 2, 3]], {}, mode="mood", facts=MOOD, sounds=["sigh"], **quiet)
    assert [out[n]["sound"] for n in "123"] == ["none", "sigh", "none"]


def test_moods_are_decided_a_passage_at_a_time_and_stop(ask):
    lines = [dict(LINES[1], voice=f"V{i}", label=f"V{i}") for i in range(20)]
    calls = ask(lambda prompt, schema: {n: feel() for n in schema["properties"] if n.isdigit()})
    assert len(director.direct(lines, [list(range(1, 21))], {}, mode="mood", facts=MOOD, parallel=1, **quiet)) == 20
    assert [len(fields) - 1 for _, fields in calls] == [8, 8, 4]
    out = director.direct(lines, [list(range(1, 21))], {}, mode="mood", facts=MOOD, parallel=1, should_stop=lambda: len(calls) >= 4, **quiet)
    assert len(out) == 8


def test_a_book_line_is_spoken_with_the_mood_decided(ask):
    from kakapo import books
    from kakapo.studio.narration import TTSReq, _prepare, line_request

    ask({2: feel("fearful", "medium", mood2="angry", mix="some"), 3: feel()})
    out = director.direct(LINES, [[2, 3]], {}, mode="mood", facts=MOOD, **quiet)
    said = []
    for n in (2, 3):
        line = dict(LINES[n - 1], mood="happy")  # as the split read it
        assert books.direct_line(line, out[str(n)])
        said.append(_prepare(TTSReq(**line_request(line)), {**speak.no_facts("x"), **MOOD}, 0.8)[0])
    assert [said[0][k] for k in ("emotion", "emotion2", "mood_mix", "mood_strength")] == ["fearful", "angry", 0.3, 0.7]
    assert [said[1][k] for k in ("emotion", "emotion2", "mood_strength")] == [None, None, None]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_command_line_renders_the_mood_decided(ask, tmp_path, monkeypatch):
    from kakapo.tools import render_lines

    ask({1: feel(), 2: feel("angry", "strong")})
    sheets = director.direct(LINES, [[1, 2]], {}, mode="mood", facts=MOOD, **quiet)
    monkeypatch.chdir(tmp_path)
    sf.write("line.wav", np.full(2400, .1), 24000)
    asked = []

    def synth(**item):
        asked.append(item)
        return dict(path="line.wav", dur=.1, secs=.1, ref=dict(id="r"), delivery=None)

    engine = SimpleNamespace(synth=synth, close=lambda: None, cache=str(tmp_path), pace=dict(gap_same=.1, gap_change=.1), bank={})
    lines = [dict(x, mood="sad") for x in LINES]
    render_lines.render(lines, [1, 2, 3], sheets, "t", eng=engine)
    assert [(x["emotion"], x.get("mood_strength")) for x in asked] == [(None, None), ("angry", 0.9), ("sad", None)]  # 3 was not directed


# ---- clips, with a mood where a voice has none

def test_a_voice_without_a_clip_takes_the_mood_when_the_model_has_one(ask):
    bank = {"Ann": [clip("a1", rate_level="normal", f0_level="normal", loud_level="normal")]}
    sheets = {2: feel("fearful", "medium"), 3: feel("happy", "medium")}
    ask(sheets)
    out = director.direct(LINES, [[2, 3]], bank, mode="clips", facts=dict(MOOD, direct="clips"), **quiet)
    assert out["2"]["delivery_id"] == "a1" and "mood" not in out["2"]
    assert out["3"]["mood"] == "happy" and "delivery_id" not in out["3"]
    for facts in (None, dict(MOOD, mood=False)):  # as before
        assert set(director.direct(LINES, [[2, 3]], bank, mode="clips", facts=facts, **quiet)["3"]) == {"sheet"}
    ask(RuntimeError("gone"))  # no answer is not a decision for the usual delivery
    assert "mood" not in director.direct(LINES, [[3]], bank, mode="clips", facts=MOOD, **quiet)["3"]


# ---- sounds and languages

def test_no_sounds_means_no_question_about_sounds(ask):
    calls = ask({2: {"words": "tense", "sound": "sigh"}})
    out = director.direct(LINES, [[2]], {}, mode="words", sounds=[], **quiet)
    assert (out["2"]["words"], out["2"]["sound"]) == ("tense", "none")
    assert "sound" not in calls[0][1]["2"]["properties"]
    assert not any(marker in calls[0][0] for marker in director.SOUND_TAGS)
    assert director.sound_menu([]) == "" and director.known_sounds(["unknown"]) == []
    director.direct(LINES, [[2]], {}, mode="words", **quiet)  # not said: all of them, as before
    assert calls[1][1]["2"]["properties"]["sound"]["enum"] == ["none", *director.SOUND_TAGS]


@pytest.mark.parametrize("text, lang, fits, other", [
    ("Кто там?", "Cyrillic script", "тихо, испуганно", "quietly"),
    ("누구세요?", "Korean", "조용히", "quietly"),
    ("誰かいるの？", "Japanese", "怯えて、小声で", "quietly"),
    ("من هناك؟", "Arabic script", "بهدوء", "安静"),
    ("谁在那里？", "Chinese", "害怕，小声", "quietly"),
    ("Who's there?", "English", "afraid, quiet", "小声"),
    ("Où es-tu ?", "English", "inquiet, doucement", "小声"),
])
def test_words_are_checked_by_the_lines_own_script(ask, text, lang, fits, other):
    assert director.lang_of(text) == lang
    line = [{"voice": "V", "label": "V", "text": text}]
    ask({1: {"words": fits}})
    assert director.direct(line, [[1]], {}, mode="words", sounds=[], **quiet)["1"]["words"] == fits
    calls = ask({1: {"words": other}})
    before = len(calls)
    assert director.direct(line, [[1]], {}, mode="words", sounds=[], **quiet)["1"]["words"] == ""
    assert len(calls) == before + 2  # asked once more, then left plain


# ---- the brief

@pytest.mark.parametrize("mode", director.MODES)
def test_the_brief_reaches_every_mode_and_its_absence_changes_nothing(ask, mode):
    calls = ask({2: {**feel(), "words": "none"}})
    run = lambda **kw: director.direct(LINES, [[2]], {}, mode=mode, facts=MOOD, **quiet, **kw)
    run(), run(brief="  "), run(brief=None), run(brief="Bleak {noir}, close to the microphone")
    plain, blank, none, wished = (prompt for prompt, _ in calls)
    assert plain == blank == none and "brief" not in plain
    assert "Bleak {noir}, close to the microphone" in wished


def test_a_long_brief_is_cut_and_said_so(ask):
    calls, said = ask({2: {"words": "none"}}), []
    director.direct(LINES, [[2]], {}, mode="words", brief="x" * 5000, log=said.append)
    assert "x" * director.BRIEF_MAX in calls[0][0] and "x" * (director.BRIEF_MAX + 1) not in calls[0][0]
    assert any("brief" in line for line in said)


# ---- a book job

def workflow(facts, chat=True):
    asked = []
    engine = SimpleNamespace(bank={}, speech=SimpleNamespace(facts=lambda: facts))
    return SimpleNamespace(engine=engine, ensure_llm=lambda: asked.append(1) or chat, story_of=lambda _: None), asked


def test_a_model_without_controls_is_not_directed_and_needs_no_chat_model(ask):
    calls, (flow, asked) = ask({}), workflow(speak.no_facts("plain"), chat=False)
    assert BookWorkflow.direct(flow, LINES, [1, 2, 3], lambda: False) == {}  # done, not "no chat model" (None)
    assert not asked and not calls


@pytest.mark.parametrize("facts, field", [(dict(direct="mood", mood=True), "mood"), (dict(direct="words", words=True), "words")])
def test_a_book_job_uses_the_models_mode_and_the_brief(ask, facts, field):
    calls, (flow, _) = ask({2: {**feel("angry", "strong"), "words": "angry"}}), workflow({**speak.no_facts("x"), **facts})
    out = BookWorkflow.direct(flow, LINES, [2], lambda: False, brief="Bleak")
    assert out["2"][field] == "angry" and "Bleak" in calls[0][0]
    flow, _ = workflow({**speak.no_facts("x"), **facts}, chat=False)
    assert BookWorkflow.direct(flow, LINES, [2], lambda: False) is None
