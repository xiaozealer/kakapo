"""Synthetic-only checks of local review, memory, preferences, retries and project safety."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import audio_review as ar
from kakapo import book_memory, director, feedback
from kakapo.studio.listening import inspect_line, match


def audio(path, samples):
    sf.write(path, np.asarray(samples, dtype=np.float32), 16000, subtype="FLOAT")
    return ar.measure(path)


def test_scan_stereo_and_internal_silence(tmp_path):
    a = 0.2 * np.sin(np.arange(16000) * 0.1)
    raw = np.r_[np.zeros(1600), a, np.zeros(24000), a, np.zeros(3200)]
    signal = audio(tmp_path / "pair.wav", np.column_stack((raw, -raw)))
    assert signal["leading_s"] == 0.1 and signal["trailing_s"] == 0.2
    assert signal["internal_gap_s"] == 1.5
    review = ar.review(signal, "hello", heard="Hello.", previous_db=-44, target_s=2)
    assert review["status"] == "check"
    assert {r["code"] for r in review["issues"]} == {"pause", "overrun", "level_jump"}
    assert ar.review(signal, "hello", heard="Hello!", max_gap_s=2)["status"] == "pass"


@pytest.mark.parametrize("samples, code", [(np.zeros(500), "silent"), (np.ones(500), "saturation"), ([0.1, float("nan")], "nonfinite")])
def test_hard_faults_request_repair(tmp_path, samples, code):
    review = ar.review(audio(tmp_path / "fault.wav", samples), "one", heard="one")
    assert review["status"] == "retry" and review["issues"][0]["code"] == code
    json.dumps(review, allow_nan=False)


def test_uncertain_findings_cannot_trigger_rerender(tmp_path):
    signal = audio(tmp_path / "speech.wav", np.ones(1600) * 0.02)
    r = ar.review(signal, "轮到你了。", heard="轮到你啦！", similarity=0.12, mood="fearful", scores={"fearful": 0.02, "happy": 0.9}, words=[("a", 0, 0.12)] * 6, observation="Maybe cheerful.")
    assert {x["code"] for x in r["issues"]} == {"words", "voice", "delivery", "rushed"}
    assert r["differences"][0]["expected"] == ["了"] and r["differences"][0]["heard"] == ["啦"]
    assert r["status"] == "check"
    assert not ar.differences("We’re back!", "we're back.")
    assert ar.differences("a blue boat", "a blue blue boat")[0]["kind"] == "insert"
    assert ar.differences("a blue boat", "a boat")[0]["kind"] == "delete"
    assert ar.review(signal, "unheard")["status"] == "partial"
    assert ar.review(signal, "hello", heard="hello", mood="sad", scores={"happy": 0.8, "sad": 0.08}, baseline={"happy": 0.9})["status"] == "pass"


def test_audible_transcript_issues_have_evidence_and_never_replace_takes(tmp_path):
    signal = audio(tmp_path / "take.wav", np.ones(32_000) * 0.1)
    words = [("回家", 0.08, 0.56), ("回家", 1.2, 1.7)]
    repeat = ar.review(signal, "回家。", heard="回家。回家。", words=words)
    assert repeat["status"] == "check"
    assert [(f["code"], f["at_s"], f["retry"]) for f in repeat["issues"]] == [("repeated_line", 1.2, False)]
    ref = "天刚亮，船长来了。"
    for heard in [ref, ref + "请寄明信片。"]:
        result = ar.review(signal, "请寄明信片。", reference_text=ref, heard=heard, words=words)
        assert result["status"] == "check"
        assert [(f["code"], f["at_s"]) for f in result["issues"]] == [("reference_audio", None)]
    assert not ar.review(signal, ref, heard=ref, reference_text=ref)["issues"]
    spelling = ar.review(signal, "她来了", heard="他来了", language="zh")
    assert spelling["status"] == "pass" and spelling["spelling_only"] and spelling["differences"]
    assert ar.review(signal, "她来了", heard="他来了")["status"] == "check"
    negation = ar.review(signal, "她没来", heard="他来", language="zh", words=[("他", 0, 0.3), ("来", 0.37, 0.7)])
    assert negation["status"] == "check" and not negation["spelling_only"]
    assert [(f["code"], f["at_s"]) for f in negation["issues"]] == [("words", 0.37)]
    trailing = ar.review(signal, "We do not", heard="We do", words=[("We", 0.04, 0.15), ("do", 0.25, 0.51)])
    assert trailing["issues"][0]["at_s"] == 0.25


def test_spoken_counts_are_distinct_from_corrections_and_codes(tmp_path):
    signal = audio(tmp_path / "count.wav", np.ones(1600) * 0.02)
    for word, number in [("nineteen", "19"), ("forty", "40"), ("twenty-three", "23"), ("zero", "0")]:
        result = ar.review(signal, f"We have {word} minutes.", heard=f"We have {number} minutes.", language="en")
        assert result["status"] == "pass" and result["spelling_only"] and result["differences"]
    for script, heard in [
        ("fifteen", "50"),
        ("fifty", "15"),
        ("five", "05"),
        ("ten", "-10"),
        ("ten", "$ 10"),
        ("one two", "12"),
        ("two five", "2.5"),
        ("twelve fifty two", "12:52"),
        ("not five", "5"),
        ("twenty", "20%"),
        ("twenty", "20th"),
        ("nineteen hundred", "1900"),
    ]:
        assert ar.review(signal, script, heard=heard, language="en")["status"] == "check"
    assert ar.review(signal, "five", heard="5")["status"] == "check"


def test_retry_does_not_touch_good_or_uncertain_audio():
    statuses = {"first": "pass", "second": "retry", "third": "check", "new1": "retry", "new2": "pass"}

    def assess(line, path):
        return {"status": statuses[path], "checked": ["transcript"], "issues": []}

    calls = []

    def render(line, issues, n):
        calls.append(line["id"])
        return "new" + str(n)

    items = [dict(id=k, path=k) for k in ("first", "second", "third")]
    assert [r["chosen"] for r in ar.correct(items, assess, render, limit=2)] == ["first", "new2", "third"]
    assert calls == ["second", "second"]
    assert ar.correct(items, assess, render, limit=1)[1]["chosen"] == "second"
    assert ar.correct(items, assess, render, cancelled=lambda: True) == []
    with pytest.raises(ValueError):
        ar.correct(items, assess, lambda item, *_: item["path"])


def test_local_only_review_without_ready_models(tmp_path):
    audio(tmp_path / "one.wav", np.ones(1000) * 0.02)
    engine = SimpleNamespace(root=tmp_path, bank={})
    executor = SimpleNamespace(refresh=lambda: None, ready=lambda: set(), local_choice=lambda *_: None)
    line = {"res": {"path": "one.wav"}, "text": "One."}
    review = inspect_line(executor, engine, line, None)
    assert not review["models"] and review["status"] == "partial"
    assert set(review["missing"]) == {"transcribe/1", "emotion/1", "artifacts"}
    line["res"]["path"] = "../elsewhere"
    with pytest.raises(ValueError):
        inspect_line(executor, engine, line, None)
    assert match([1, 2], [1, 2]) == pytest.approx(1)
    assert match([0, 0], [1, 1]) is None


def test_review_catches_a_second_reference_only_when_used_by_this_actor(tmp_path):
    audio(tmp_path / "line.wav", np.ones(16_000) * 0.1)
    words = "I hope the lake is still frozen."
    engine = SimpleNamespace(root=tmp_path, bank={"host": [dict(id="a", text="Welcome"), dict(id="b", text=words)]}, narrator=lambda: "host")
    line = dict(voice="NARRATOR", text="You were right.", res=dict(path="line.wav", ref_id="a"))
    plugin = SimpleNamespace(id="local")
    choice = SimpleNamespace(plugin=SimpleNamespace(using=lambda _: plugin), variant="test")
    pool = SimpleNamespace(run=lambda *_: {"items": [dict(ok=True, segments=[dict(text=words)])]})
    executor = SimpleNamespace(refresh=lambda: None, ready=lambda: set(), local_choice=lambda op, *_: choice if op == "transcribe/1" else None, pool=pool)
    for key, expected in [("not-this-voice", "words"), ("b", "reference_audio")]:
        line["res"]["more_refs"] = [dict(id=key, text=words)]
        result = inspect_line(executor, engine, line, None)
        assert result["status"] == "check"
        assert [(f["code"], f["retry"]) for f in result["issues"]] == [(expected, False)]
    line["text"] = words
    assert not inspect_line(executor, engine, line, None)["issues"]


def test_review_compares_active_chapter_voices_without_switching_the_take(tmp_path):
    for name in ("line", "host", "guest", "unrelated"):
        audio(tmp_path / (name + ".wav"), np.ones(16000) * 0.02)
    bank = {k: [dict(audio=k + ".wav", id=k, text="Hi")] for k in ("host", "guest", "unrelated")}
    engine = SimpleNamespace(root=tmp_path, bank=bank)
    line = dict(voice="host", text="Welcome.", res=dict(path="line.wav", ref_id="host"))
    guest = dict(voice="guest", res=dict(ref_id="guest"))
    chapter = [guest, line, dict(voice="unrelated"), guest]
    plugin = SimpleNamespace(id="local")
    choice = SimpleNamespace(plugin=SimpleNamespace(using=lambda _: plugin), variant="test")
    calls = []

    def compare(_, op, items):
        assert op == "embed_speaker/1"
        calls.append([x["audio"] for x in items])
        return {"items": [dict(ok=True, vector=v) for v in [[1, 0], [0.6, 0.8], [1, 0]]]}

    executor = SimpleNamespace(refresh=lambda: None, ready=lambda: set(), local_choice=lambda op, *_: choice if op == "embed_speaker/1" else None, pool=SimpleNamespace(run=compare))
    review = inspect_line(executor, engine, line, None, chapter=chapter)
    assert calls == [[str((tmp_path / (k + ".wav")).resolve()) for k in ("line", "host", "guest")]]
    assert review["similarity"] == pytest.approx(0.6)
    assert review["cast_size"] == 1 and review["closer_voice"] == "guest"
    assert [(x["code"], x["retry"]) for x in review["issues"]] == [("cast", False)]
    assert line["voice"] == "host"
    assert ar.speaker_issue(0.6, 0.63) is None
    assert ar.speaker_issue(0.1, 0.12) == "voice"
    assert ar.speaker_issue(None, 0.82) is None

    def broken(_, op, items):
        return {"items": [dict(ok=len(items) == 2, vector=[0, 1]) for _ in items]}

    executor.pool.run = broken
    partial = inspect_line(executor, engine, line, None, chapter=chapter)
    assert partial["missing"]["cast"] == "incomplete"
    assert partial["similarity"] == 1 and not partial["closer_voice"]


def test_memory_follows_speaker_and_chapter_order():
    book = {"chapters": [{"n": 4}, {"n": 2}, {"n": 8}], "characters": {"June": "Actor"}}
    for ch, voice, note in [(4, "June", "softly"), (2, "June", "bold"), (4, "Jules", "cheerful")]:
        book_memory.remember(book, ch, voice, "performance", note)
    lines = [{"label": "June"}]
    st = {"summary": "story"}
    assert "softly" in director.story_text(book_memory.context(st, book, 4, lines))
    text = director.story_text(book_memory.context(st, book, 8, lines))
    assert "bold" in text and "cheerful" not in text and "softly" not in text and "Actor" in text
    assert st == {"summary": "story"}
    book_memory.remember(book, 2, "June", "performance", "")
    assert book_memory.recall(book, 8, lines)[0]["note"] == "softly"
    with pytest.raises(ValueError):
        book_memory.remember(book, 2, "June", "arc", "a" * 161)


def test_choices_never_grant_training_rights(tmp_path):
    rec = feedback.Record(tmp_path, on=True)
    assert rec.preference("book", 3, "line", "audio", "reject", reason="hurried")
    assert not feedback.Record(tmp_path, on=False).preference("book", 3, "line", "other", "accept")
    assert not rec.preference("book", 3, "line", "audio", "auto")
    (event,) = feedback.read(rec.path)
    assert event["choice"] == "reject" and event["training_allowed"] is False


def test_compare_pacing_only_on_matching_speech(tmp_path):
    signal = audio(tmp_path / "take.wav", np.ones(16000) * 0.03)
    reference = dict(signal, seconds=2)
    assert ar.review(signal, "a b", heard="a b", pace_reference=reference)["issues"][0]["code"] == "rushed"
    assert ar.review(signal, "a b", heard="a b", pace_reference=dict(reference, trailing_s=1))["status"] == "pass"
    assert [r["code"] for r in ar.review(signal, "a b", heard="a", pace_reference=reference)["issues"]] == ["words"]


def test_alias_fallback_preserves_omitted_speakers():
    from kakapo.pipeline.tag import merged_names

    result = merged_names(["李丹", "小丹", "李玉"], dict(groups=[dict(canonical="李 丹", members=["李丹", "小丹"])]))
    assert result == {"李丹": "李丹", "小丹": "李丹", "李玉": "李玉"}
