"""Verify evidence and abstentions with invented comparison values only."""

import json

import pytest

from kakapo.reviewer import identity


def test_only_bound_to_the_evaluated_speaker_space():
    assert identity.EMBEDDER == "funasr.paraformer-zh"
    assert identity.DIMENSION == 192
    assert identity.MODEL_ID == ("kakapo.cast-evidence-v1" if identity._FIT else "kakapo.cast-margin-v1")


@pytest.mark.parametrize("bad", [None, True, "0.5", [], float("nan"), float("inf"), -2.0, 1.01])
def test_any_invalid_similarity_abstains(bad):
    assert identity.describe(bad, [0.31, 0.28]) is None
    assert identity.describe(0.88, [0.31, bad]) is None


@pytest.mark.parametrize("others", [[], None, 3, "A", [0.1] * 9])
def test_no_single_anchor_or_out_of_training_cast_size(others):
    assert identity.describe(0.92, others) is None


def test_comparison_is_order_independent_and_does_not_identify_an_actor():
    expected = dict(state="supported", primary=0.85, alternative=0.32, margin=0.85 - 0.32, voices=3, whisper=False)
    assert identity.describe(0.85, [0.32, 0.15]) == expected
    assert identity.describe(0.85, {"Nora": 0.15, "Ed": 0.32}.values()) == expected
    assert "Nora" not in json.dumps(expected, allow_nan=False)
    assert identity.describe(0.15, [0.85, 0.32]) == dict(expected, state="rival", primary=0.15, alternative=0.85, margin=0.15 - 0.85)


def test_close_rivals_and_weak_whisper_evidence_never_support_a_choice():
    assert identity.describe(0.85, [0.82, 0.31])["state"] == "uncertain"
    assert identity.describe(0.31, [0.85, 0.82])["state"] == "uncertain"
    assert identity.describe(0.34, [0.17, 0.15], whisper=True)["state"] == "uncertain"
    assert identity.describe(0.60, [0.13, 0.22], whisper=True)["state"] == "supported"
    assert identity.describe(0.60, [0.13, 0.22], whisper=False)["state"] == "uncertain"
    assert identity.describe(0.8, [0.1], whisper="yes") is None
