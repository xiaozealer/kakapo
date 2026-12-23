"""Spoken quantities remain advisory evidence through recognition, cleanup and translation."""

from types import SimpleNamespace

import pytest

from kakapo import audio_review
from kakapo.reviewer import Review, cleanup, content, wording

SIGNAL = dict(seconds=4, clipped_frames=0, internal_gap_s=0)


@pytest.mark.parametrize("script,heard,language", [
    ("Move by -5%.", "Move by +5%.", "en"),
    ("Move by 5%.", "Move by 5.", "en"),
    ("Raise it by .5", "Raise it by 5", "en"),
    ("Keep 3.5 units", "Keep 3 5 units", "en"),
    ("Lower by -3dB", "Lower by 3dB", "en"),
    ("twenty", "20 ％", "en"),
    ("ten", "－ 10", "en"),
    ("同比−５．２％", "同比＋５．２％", "zh"),
    ("水温-3度", "水温3度", "zh"),
    ("利率为5%", "利率为5‰", "zh"),
    ("到场率80％", "到场率80", "zh"),
    ("她的读数−5度", "他的读数5度", "zh"),
])
def test_quantities_cannot_be_cleared_by_spelling_or_wording_triage(script, heard, language):
    report = audio_review.review(SIGNAL, script, heard=heard, language=language)
    wording.triage(report, script, heard, language, lambda: pytest.fail("no second opinion needed"))
    assert report["status"] == "check" and not report["spelling_only"]
    assert report["differences"]
    issue, = report["issues"]
    assert issue["code"] == "words" and not issue["retry"]


@pytest.mark.parametrize("script,heard", [
    ("-1,250.5%", "− 1250.5 ％"),
    ("+.5%", "+0.5 %"),
    ("温差−３．５度", "温差-3.5度。"),
    ("An RX-3, pages 4-8.", "An RX 3 pages 4 - 8"),
    ("Twenty-five well-known names.", "Twenty five well known names!"),
    ("Episode No.2", "Episode No 2"),
    ("2026-05-10", "2026 05 10"),
])
def test_typographic_variations_do_not_create_findings(script, heard):
    report = audio_review.review(SIGNAL, script, heard=heard)
    assert report["status"] == "pass" and report["differences"] == []


def test_review_seeks_only_an_aligned_mismatch_and_preserves_quantity_evidence():
    script, heard = "Change by +5%.", "Change by -5%."
    words = [("Change", 0, .4), ("by", .45, .7), ("−5%", 1, 1.7)]
    report = audio_review.review(SIGNAL, script, heard=heard, words=words)
    assert report["issues"][0]["at_s"] == 1
    assert report["differences"] == [dict(kind="replace", index=2, expected=["+5%"], heard=["-5%"])]
    words[-1] = ("5", 1, 1.7)
    assert audio_review.review(SIGNAL, script, heard=heard, words=words)["issues"][0]["at_s"] is None


@pytest.mark.parametrize("before", ["Rate 5%.", "Rate 5."])
def test_cleanup_catches_lost_percent_even_when_both_recognitions_agree(before):
    review = Review("cleanup", {"seconds": 4})
    saved = ("Rate 5%.", [dict(text="Rate 5%.", start=1)])
    cleanup.compare(review, SimpleNamespace(aligned=True, seconds=4), [("Rate 5.", []), (before, [])], saved, saved[0])
    finding, = review.findings
    assert finding["action"] == "ask" and finding["at_s"] == 1
    assert finding["evidence"]["removed"] == ["5%"] and finding["evidence"]["added"] == ["5"]


def test_translation_shares_digit_normalization_without_losing_codes_or_repeated_values():
    review = Review("translation", {})
    content.translation(review, "Route A3: −1,000.5 % and -2%.", "A3号路线：-1000.5%，−2％。")
    assert not review.findings
    content.translation(review, "Rate −5%, −5%.", "费率-5%，+5%。")
    finding, = review.findings
    assert finding["code"] == "numbers" and finding["action"] == "ask"
    assert finding["evidence"] == dict(removed=["-5%"], added=["+5%"])
