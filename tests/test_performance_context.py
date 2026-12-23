"""Advisory checks use explicit cues and the current actor, with no media outside the test."""

from __future__ import annotations

import math
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from kakapo.reviewer import identity, manuscript, performance
from kakapo.studio import chapter_review, listening, take_repair
from tests.test_chapter_review import fixture


@pytest.mark.parametrize(("name", "text", "kind", "target"), [
    ("Ava", "Ava spoke slowly.", "pace", "slow"),
    ("Jules", "Jules asked quickly,", "pace", "fast"),
    ("晓宁", "晓宁一字一顿地说：", "pace", "slow"),
    ("世文", "世文語速很快。", "pace", "fast"),
    ("Éloïse", "Éloïse sounded terrified.", "emotion", "fearful"),
    ("明子", "明子的声音里透着恐惧。", "emotion", "fearful"),
    ("齐玉", "齐玉转过身，低声耳语道。", "whisper", "whisper"),
    ("Mia", "Mia sounded delighted.", "emotion", "happy"),
    ("Yu", "Yu was furious.", "emotion", "angry"),
    ("苏然", "苏然生气了。", "emotion", "angry"),
    ("南风", "南风的语气里满是悲伤。", "emotion", "sad"),
])
def test_explicit_target(name, text, kind, target):
    chapter = [dict(voice="NARRATOR", text=text), dict(label=name, voice="Cast slot two")]
    assert manuscript.cue_for(chapter, 1) == manuscript.Cue(1, text, kind, target)
    chapter[1]["label"] = "Casey"
    assert manuscript.cue_for(chapter, 1) is None


@pytest.mark.parametrize("tag", [
    "Ava was not afraid.", "Ava sounded almost happy.", "Ava sounded furious?",
    "Ava watched the actor speak slowly.", "Ava sounded afraid yesterday.",
    "Ava told me to speak quickly.", "Ava sounded happy but was sad.", "Ava cried out in surprise.",
    "Ava的声音里没有恐惧。", "Ava一点也不生气了。", "Ava让他语速加快。", "Ava怕别人听到，决定待会儿慢慢地说。",
])
def test_no_assumptions_about_an_actor_or_a_past_event(tag):
    lines = [dict(label="NARRATOR", text=tag), dict(label="Ava", text="I was angry yesterday.")]
    assert manuscript.cue_for(lines, 1) is None


def test_emotion_target_recognition_baseline_and_mismatch_are_all_visible(tmp_path):
    ex, engine, chapter, project, _, _ = fixture(tmp_path)
    chapter[0].update(label="NARRATOR", text="Rae sounded sad.")
    line = chapter[1]
    line.update(label="Rae", text="Hello.", words="warm, sincere")
    reference = dict(sad=0.75, happy=0.25)
    values = dict(sad=0.05, happy=0.95)

    def run(models, missing, op, paths, *args, **kwargs):
        models[op] = "local"
        if op == "transcribe/1":
            return [dict(segments=[dict(text=line["text"])])]
        if op == "emotion/1":
            return [dict(scores=values), dict(scores=reference)]
        return [dict(vector=v) for v in ([1, 0], [1, 0], [0, 1])]

    with patch.object(listening.ListeningPass, "run", side_effect=run):
        def review():
            return listening.inspect_line(ex, engine, line, project, chapter=chapter, include_emotion=False)
        first = review()
        assert first["checked"].count("emotion") == 1 and not first["emotion_deferred"]
        assert first["review"]["evidence"]["direction_target"] == {"kind": "emotion", "target": "sad"}
        assert [(i["code"], i["at_s"], i["retry"]) for i in first["issues"]] == [("delivery", 0.0, False)]
        assert first["review"]["recommendation"] == "ask"
        assert take_repair.proposal(line, first, {"words": True, "takes": True}) is None
        reference.update(sad=0.1, happy=0.9)
        assert not review()["issues"]
        chapter[0]["text"] = "Rae asked a question."
        last = review()
        assert last["emotion_deferred"] and "emotion/1" not in last["models"]


def signal(seconds):
    return dict(seconds=seconds, leading_s=0.1, trailing_s=0.1)


@pytest.mark.parametrize(("target", "seconds", "issue"), [
    ("slow", 1.8, "faster_than_cue"), ("fast", 4.2, "slower_than_cue"), ("slow", 4, None), ("fast", 2.3, None), ("fast", 2.6, None),
])
def test_pace_relative_to_matched_text_and_speaker(tmp_path, target, seconds, issue):
    ref = tmp_path / "ref.wav"
    count = int(2.5 * 16000)
    sf.write(ref, np.ones(count) * 0.1, 16000)
    text = "The cupboard in the hall was open."
    result = dict(status="pass", missing={}, checked=[], issues=[], signal=signal(seconds), differences=[])
    performance.relative_pace(result, target, text, ref, text)
    assert result["relative_pace"]["reference"] == 168
    assert [(i["code"], i["at_s"]) for i in result["issues"]] == ([(issue, 0.1)] if issue else [])
    assert result["status"] == ("check" if issue else "pass")
    for anchor, diff in [("English 中文", []), ("明天再去一趟公园。", []), (text, [{"heard": "No"}]), (text, None)]:
        other = dict(result, differences=diff, missing={}, checked=[], issues=[])
        performance.relative_pace(other, target, text, ref, anchor)
        assert not other["checked"] and not other["issues"] and other["missing"]["relative_pace"]


def test_only_continuous_delivery_and_do_not_read_an_untrusted_predecessor(tmp_path):
    ex, engine, lines, project, _, _ = fixture(tmp_path)
    lines[0].update(label="Rae", words="warm")
    lines[1].update(label="Rae", words="warm", voice="host", res=dict(path="two.wav", ref_id="host"))
    sf.write(tmp_path / "two.wav", 0.01 * np.ones(16000), 16000)
    link = performance.previous(lines, 1)
    state = take_repair.context(engine, lines, 1)
    review = listening.inspect_line(ex, engine, lines[1], project, chapter=lines, include_emotion=False)
    assert "level_jump" in [i["code"] for i in review["issues"]]
    assert review["review"]["evidence"]["continuity"]["delta_db"] == pytest.approx(-20, abs=0.05)
    assert all(i["retry"] is False for i in review["issues"] if i["code"] == "level_jump")
    sf.write(tmp_path / "one.wav", 0.2 * np.ones(16000), 16000)
    assert state != take_repair.context(engine, lines, 1)
    lines[0]["words"] = "excited"
    assert performance.previous(lines, 1) is None
    lines[0]["words"] = "warm"
    lines[0]["res"]["path"] = "../unsafe.wav"
    link = performance.previous(lines, 1)
    with patch.object(performance, "_measure", side_effect=AssertionError("unsafe read")):
        result = dict(signal=review["signal"], missing={}, checked=[])
        performance.continuity(result, link, tmp_path)
        assert result["missing"] == {"continuity": "previous_take_unavailable"}


def test_changed_cast_report_uses_the_previous_character_not_other_roles(tmp_path):
    ex, engine, lines, project, _, _ = fixture(tmp_path)
    lines[0].update(label="Rae", voice="guest")
    lines[1].update(label="OTHER")
    lines[2].update(label="Rae")
    reports = list(chapter_review.inspect_chapter(ex, engine, lines, project))
    last = reports[-1]["review"]
    assert last["continuity"] == dict(line=1, previous_voice="guest", changed=True)
    assert "role_voice" in {i["code"] for i in last["issues"]}
    assert last["review"]["recommendation"] == "ask"
    lines[0]["label"] = "Pat"
    assert performance.previous(lines, 2) is None


def test_ambiguous_cast_evidence_never_names_or_recognizes_the_least_bad_match(tmp_path):
    ex, engine, chapter, project, _, _ = fixture(tmp_path)
    actor = 0.35
    model = identity.EMBEDDER

    def vector(a):
        return dict(vector=[a, math.sqrt(1 - a*a)] + [0.0] * (identity.DIMENSION - 2))

    def run(models, missing, op, paths, *args, **kwargs):
        if op == "transcribe/1":
            return [dict(segments=[dict(text="Hello.")])]
        models[op] = model
        return [vector(1), vector(.2), vector(actor)]

    with patch.object(listening.ListeningPass, "run", side_effect=run):
        def review():
            return listening.inspect_line(ex, engine, chapter[0], project, chapter=chapter, include_emotion=False)
        result = review()
        assert result["cast_evidence"]["state"] == "uncertain"
        assert result["review"]["uncertain"]["identity"] == "listen_in_context"
        assert result["closer_voice"] is None and result["issues"][0]["code"] == "ambiguous_cast"
        assert result["status"] == "check"
        actor = .88
        result = review()
        assert result["cast_evidence"]["state"] == "rival" and result["closer_voice"] == "guest"
        assert result["issues"][0]["code"] == "cast"
        model = "unvalidated"
        assert "cast_evidence" not in review()


@pytest.mark.parametrize(("tag", "speaker", "text", "heard"), [
    ("老何笑出了声。", "老何", "那是第二堂课。", "呵呵那是第二堂课"),
    ("阿玲笑出聲來。", "阿玲", "明天见。", "哈哈哈，明天见。"),
    ("Anne-Marie chuckled.", "Anne-Marie", "You caught me.", "Ha ha, you caught me."),
    ("Lee laughed out loud!", "Lee", "One more?", "Haha, one more?"),
])
def test_scripted_laugh_keeps_the_difference_for_audition(tmp_path, tag, speaker, text, heard):
    ex, engine, chapter, project, _, _ = fixture(tmp_path)
    chapter[0].update(label="NARRATOR", text=tag)
    line = chapter[1]
    line.update(label=speaker, text=text)

    def run(models, missing, op, paths, *args, **kwargs):
        models[op] = "local"
        if op == "transcribe/1":
            return [dict(segments=[dict(text=heard, words=[dict(text=heard, start=0.05, end=0.95)])])]
        assert op == "embed_speaker/1"
        return [dict(vector=v) for v in ([1, 0], [1, 0], [0, 1])]

    with patch.object(listening.ListeningPass, "run", side_effect=run):
        def listen():
            return listening.inspect_line(ex, engine, line, project, chapter=chapter, include_emotion=False)

        result = listen()
        assert result["status"] == "check" and result["heard"] == heard
        assert result["differences"][0]["kind"] == "insert"
        assert [(i["code"], i["at_s"], i["retry"]) for i in result["issues"]] == [("script_laughter", 0.05, False)]
        shared = result["review"]
        assert shared["recommendation"] == "ask"
        assert shared["evidence"]["manuscript_cue"] == {"text": tag, "line": 1}
        assert shared["evidence"]["transcript"]["differences"] == result["differences"]
        assert shared["findings"][0]["check"] == "transcript"
        assert "acting" in shared["uncertain"]
        assert take_repair.proposal(line, result, {"words": True, "takes": True}) is None
        chapter[0].update(label="Other")
        assert listen()["issues"][0]["code"] == "words"
        chapter[0].update(label="NARRATOR", req=dict(text="Unrelated."))
        assert listen()["issues"][0]["code"] == "words"


@pytest.mark.parametrize(("speaker", "tag"), [
    ("Mira", "Mira almost laughed."), ("Mira", "She laughed."), ("Mira", "Mira did not laugh."),
    ("Mira", "Mira laughed?"), ("Mira", "Mira laughed at Ed."), ("Mira", "Mira smiled."),
    ("Mira", "Mira heard Ed laugh."), ("Mira", "Ed laughed."), ("Mira", "Mira laughed, then fell silent."),
    ("小林", "小林笑着说。"), ("小林", "小林没笑出声。"), ("小林", "小林听见笑声。"), ("小林", "老何笑出了声。"),
])
def test_dont_infer_laughter_from_ambiguous_cues(speaker, tag):
    lines = [dict(label="NARRATOR", text=tag), dict(label=speaker)]
    assert manuscript.cue_for(lines, 1) is None
