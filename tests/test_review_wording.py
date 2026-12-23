"""Language-specific uncertainty must be visible and never authorize a rewrite."""
from types import SimpleNamespace

import numpy as np
import pytest

from kakapo import audio_review
from kakapo.reviewer import content, wording
from kakapo.studio import listening
from kakapo.studio.chapter_review import inspect_chapter, line_event
from tests.test_director_review import audio


def test_only_exact_repetition_can_seek_an_unaligned_middle_pause(tmp_path):
    phrase = np.full(48000, 0.15)
    signal = audio(tmp_path / "one.wav", np.r_[phrase, np.zeros(4800), phrase])
    for heard, at in [("回家回家", 3.0), ("回家回", None)]:
        row = audio_review.review(signal, "回家", heard=heard)
        assert row["issues"][0]["at_s"] == at
    edge = audio(tmp_path / "two.wav", np.r_[phrase[:8000], np.zeros(4800), phrase])
    assert audio_review.review(edge, "回家", heard="回家回家")["issues"][0]["at_s"] is None


def test_recognizer_without_alignment_never_guesses_word_times():
    segments = [dict(text="two words", words=[dict(text="words", start=2, end=8)])]
    assert listening.transcription({"segments": segments}, 3) == ("two words", [])
    with pytest.raises(ValueError):
        listening.transcription({}, 3)
    with pytest.raises(OverflowError):
        listening.transcription({"segments": [dict(text="字"*3100)]}, 3)


def test_local_review_skips_live_service_even_on_a_native_backend():
    from copy import deepcopy

    from kakapo.runtime import manifest
    from kakapo.runtime.executor import Executor
    from tests.test_select import BASE

    def choice(name, network):
        data = deepcopy(BASE)
        data["plugin"]["id"] = name
        data["variant"][0]["network"] = network
        data["op"] = [dict(contract="transcribe/1", languages=["zh"])]
        model = manifest.parse(data, "/plugins/test/plugin.toml", envs={})
        return SimpleNamespace(id=name, manifest=model)

    online, offline = choice("test.live", "run"), choice("test.disk", "never")
    ex = Executor(".", SimpleNamespace(backend="mlx"), None, None, None,
                  platform="darwin-arm64", budget=lambda: 32)
    ex.candidates = lambda op: [online, offline]
    assert not ex.local_choice("transcribe/1", (), {online.id}, None)
    assert ex.local_choice("transcribe/1", (), {online.id,offline.id}, None).plugin is offline
    ex.prefer_step = lambda op, step: (online.id, online.id)
    assert not ex.local_choice("transcribe/1", (), {online.id}, None, step="asr")
    assert ex.local_choice("transcribe/1", (), {online.id, offline.id}, None, step="asr").plugin is offline


@pytest.mark.parametrize(("text", "heard", "kind"), [
    ("We're almost home.", "We are almost home.", "contraction"),
    ("I am late.", "I’m late.", "contraction"),
    ("He’s here.", "He is here.", "words"),
    ("We're not ready.", "We are ready.", "words"),
    ("We have 4 boats.", "We've 5 boats.", "words"),
    ("I have his ticket.", "I've the ticket.", "words"),
])
def test_wording_triage_never_passes_a_suspected_expansion(tmp_path, text, heard, kind):
    signal = audio(tmp_path / "one.wav", np.ones(16_000) * 0.15)
    report = audio_review.review(signal, text, heard=heard, language="en")
    wording.triage(report, text, heard, "en", lambda: pytest.fail("additional model unnecessary"))
    assert report["issues"][0]["code"] == kind
    assert not report["issues"][0]["retry"]
    assert report["status"] == "check"


def language_trial(tmp_path, text, heard, other=None, label="NARRATOR"):
    path = tmp_path / "take.wav"
    audio(path, np.r_[np.zeros(3200), np.ones(32000) * 0.15, np.zeros(1600)])
    audio(tmp_path / "reference.wav", np.ones(16_000)*0.1)
    line = dict(id="l1", key="k", text=text, voice="Host", label=label, res=dict(path=path.name, ref_id="v"))
    project = object()
    calls = []
    primary, secondary = "local", "also-local"
    engine = SimpleNamespace(root=tmp_path, bank={"Host": [dict(id="v", audio="reference.wav")]})

    def choose(op, needs, ready, current):
        assert current is project
        picked = primary if primary in ready else secondary
        if picked == secondary:
            assert ready == {secondary} and op == "transcribe/1" and needs == ["lang:zh"]
        return SimpleNamespace(plugin=SimpleNamespace(using=lambda _: SimpleNamespace(id=picked)), variant=None)

    def run(plugin, op, items):
        calls.append((plugin.id, op))
        if op == "embed_speaker/1":
            return dict(items=[dict(ok=True, vector=[1,0]) for _ in items])
        if plugin.id == primary:
            return dict(items=[dict(ok=True, segments=[dict(text=heard)])])
        assert items[0]["times"] is False
        if other is None:
            raise RuntimeError("no model")
        return dict(items=[dict(ok=True, text=other, segments=[])])

    executor = SimpleNamespace(local_choice=choose, refresh=lambda: None, ready=lambda: {primary,secondary},
                               pool=SimpleNamespace(run=run))
    event = next(inspect_chapter(executor, engine, [line], project))
    assert ("local","embed_speaker/1") in calls
    return line_event(event), event["review"], ("also-local", "transcribe/1") in calls


def test_second_opinion_uses_another_local_plugin_and_preserves_primary_result(tmp_path):
    row, report, consulted = language_trial(tmp_path, "穿过云雾", "穿过云屋", "穿过云雾。")
    assert consulted and row["heard"] == "穿过云屋"
    assert row["confirmation"] == {"model": "also-local", "heard": "穿过云雾。"}
    review = report["review"]
    assert review["models"]["transcribe/1"] == "local"
    assert review["models"]["confirmation"] == "also-local"
    assert review["evidence"]["confirmation"] == row["confirmation"]
    assert review["recommendation"] == "ask"
    assert review["findings"][0]["code"] == row["issues"][0]["code"] == "readings_differ"
    assert row["pace"] is None
    row, _, _ = language_trial(tmp_path, "穿过云雾", "穿过云屋")
    assert row["issues"][0]["code"] == "words"
    assert row["confirmation"] is None
    row, report, _ = language_trial(tmp_path, "小梅拉近话筒", "小梅拉进话筒", "小梅拉进话筒")
    assert row["issues"][0]["code"] == "homophone" and report["status"] == "check"


@pytest.mark.parametrize(("script", "heard"), [
    ("这里有三张票", "这里有四张票"), ("我不能去", "我还能去"), ("他回来了吗", "他回来了"),
    ("我有23张票", "我有24张票"), ("那里没人", "那里有人"), ("你好", "你好你好"),
])
def test_critical_differences_are_never_downgraded(tmp_path, script, heard):
    row, _, consulted = language_trial(tmp_path, script, heard, script)
    assert not consulted
    assert row["issues"][0]["code"] in ("words", "repeated_line")


def test_multiple_disjoint_phonetic_substitutions_can_request_a_second_opinion(tmp_path):
    text = "她把清单放在邮局旁边"
    row, report, consulted = language_trial(tmp_path, text, "她把青单放在油局旁边", text)
    assert consulted and len(row["differences"]) == 2
    assert row["issues"][0]["code"] == "readings_differ"
    assert report["status"] == "check"
    for heard in ("她把青单放在书局旁边", "她把青单放在邮局旁", "她把青单放在邮局三边"):
        row, _, consulted = language_trial(tmp_path, text, heard, text)
        assert not consulted and row["issues"][0]["code"] == "words"


def test_narrator_speed_applies_to_verified_monolingual_passages_only(tmp_path):
    for text, unit in [("Here is the tea.", "words"), ("灯还亮着。", "han")]:
        row, _, consulted = language_trial(tmp_path, text, text)
        assert not consulted
        assert row["pace"] == dict(rate=120, units=4, seconds=2, at_s=0.2, unit=unit)
    assert language_trial(tmp_path, "灯还亮着", "灯还亮着", label="Guest")[0]["pace"] is None
    for text in ("Yes.", "灯没有light", "好吧"):
        assert language_trial(tmp_path, text, text)[0]["pace"] is None
    assert content.rate("四句台词", dict(fault="silent")) is None
    assert content.rate("四句台词", dict(seconds=1.2, leading_s=0.2, trailing_s=0.1)) is None


@pytest.mark.parametrize(("text", "heard", "lang"), [
    ("我没有说。", "呵呵，我有说。", "zh"),
    ("五个。", "哈哈，四个。", "zh"),
    ("回家吧。", "回家呵呵吧。", "zh"),
    ("回家吧。", "回家吧，呵呵。", "zh"),
    ("回家吧。", "哎，回家吧。", "zh"),
    ("回家吧。", "呵，回家吧。", "zh"),
    ("回家吧。", "哈哈哈哈，回家吧。", "zh"),
    ("No tickets.", "Ha ha, tickets.", "en"),
    ("Please stay.", "Ha, please stay.", "en"),
    ("Please stay.", "Oh ha ha, please stay.", "en"),
    ("Please stay.", "Please ha ha stay.", "en"),
    ("Go now.", "Go now, haha.", "en"),
    ("Go now.", "Go now. Go now.", "en"),
    ("Ha ha, already?", "Ha ha ha ha, already?", "en"),
    ("Haha, already?", "Ha ha, haha, already?", "en"),
])
def test_laughter_never_excuses_other_word_changes(tmp_path, text, heard, lang):
    signal = audio(tmp_path / "line.wav", np.full(32000, 0.1))
    report = audio_review.review(signal, text, heard=heard, language=lang)
    wording.triage(report, text, heard, lang, lambda: pytest.fail("no second opinion needed"), narrated_laugh=True)
    assert report["issues"][0]["code"] in {"words", "repeated_line"}
    assert report["status"] == "check"


@pytest.mark.parametrize(("text", "heard"), [
    ("白鹭落在岸边", "白路落在岸边"),
    ("小梅拉近话筒", "小梅拉进话筒"),
    ("小薇把花递给我", "小微把花递给我"),
])
def test_isolated_similar_spelling_stays_advisory_without_loading_a_second_recognizer(tmp_path, text, heard):
    row, report, consulted = language_trial(tmp_path, text, heard, text)
    assert not consulted and row["confirmation"] is None
    assert row["heard"] == heard and row["differences"]
    assert row["issues"][0]["code"] == "homophone"
    assert report["status"] == "check" and report["review"]["recommendation"] == "ask"
