"""Exercise the local acoustic Reviewer through the same pinned provider as Studio."""
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import director_profile, llm, llm_builtin, moss_audio
from kakapo.reviewer import Review, listener
from kakapo.studio.conversation import review
from kakapo.studio.review_session import Reviewer
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_conversation import desk as desk  # noqa: F401


@pytest.fixture
def calls(monkeypatch, tmp_path):
    seen = []

    def listen(samples, checks):
        seen.append((samples, checks))
        return dict(delivery=[1, 4, 0, 2], words=[2, 2], fit=[0, 2, 1], background=[0, 1, 4, 3])

    provider = SimpleNamespace(folder=tmp_path, listen=listen)
    monkeypatch.setattr(llm, "reviewer_completion", lambda project: provider)
    monkeypatch.setattr(llm, "can_listen", lambda path: path == tmp_path)
    return seen


def test_studio_reviews_only_selected_trim_and_reports_advisory_evidence(desk, calls):
    intent = {"script": "Private test script", "mood": "joyful"}
    result = review.inspect(Reviewer(desk.store), desk.p, "c1", "audiobook", intent)
    (pcm, prompts), = calls
    assert pcm.shape == (round(4.1 * 16000),)
    assert set(prompts) == {"delivery", "words", "fit"}
    assert result["uncertain"]["listening"]
    assert result["recommendation"] != "accept"
    assert result["evidence"]["listening"] == dict(advisory=True, delivery="sad", fit="possible_conflict", words="unclear")
    model = result["models"]["listening"]                     # the model that listened, by its folder (no MOSS tag here)
    assert any(f"{model} listening estimate" in line for line in review.report_lines(result, lambda en, zh: en))
    result["evidence"]["listening"].update(path="/private/test", background="private transcript")
    observation = review.evidence(result, "audiobook")
    assert observation["measurements"]["listening"]["delivery"] == "sad"
    assert "private" not in json.dumps(observation).lower()


def test_background_uses_actual_pcm_and_preserves_repairs(tmp_path, calls):
    audio = tmp_path / "take.wav"
    project = SimpleNamespace(policy="personal")
    for freq in (200, 500):
        sf.write(audio, .1 * np.sin(np.arange(16000) * freq * np.pi / 8000), 16000)
        result = Review("podcast", {}).result()
        result["recommendation"] = "repair"
        listener.attach(result, project, audio, background=True)
        assert result["recommendation"] == "repair"
        assert result["evidence"]["listening"] == dict(advisory=True, background="second half")
    assert not np.array_equal(calls[0][0], calls[1][0])
    assert calls[0][1] == calls[1][1] == dict(background=(moss_audio.BED, "ABCD"))


@pytest.mark.parametrize("policy", ["commercial", None, "unclassified"])
def test_private_adapter_never_runs_outside_personal_policy(policy, monkeypatch):
    monkeypatch.setattr(llm, "reviewer_completion", lambda _: pytest.fail("private model was requested"))
    result = Review("voiceover", {}).result()
    listener.attach(result, SimpleNamespace(policy=policy), "unused", script="test")
    assert "listening" not in result["checked"]


@pytest.mark.parametrize("seconds,level", [(.1, .1), (31, .1), (1, 0), (1, np.nan)])
def test_unusable_audio_never_claims_a_judgment(tmp_path, calls, seconds, level):
    path = tmp_path / "bad.wav"
    sf.write(path, level * np.sin(np.arange(round(16000 * seconds))), 16000, subtype="FLOAT")
    result = Review("recording", {}, evidence={"signal": {}}).result()
    listener.attach(result, SimpleNamespace(policy="personal"), path, background=True)
    assert not calls and result["missing"]["listening"]
    assert result["recommendation"] == "ask" and result["checked"] == ["signal"]


def test_encoder_and_language_weights_are_bound_to_the_export(tmp_path, monkeypatch):
    root = tmp_path
    (root / "audio").mkdir()
    (root / "tokenizer.json").write_text("{}")
    tag = dict(repo="OpenMOSS-Team/MOSS-Audio-4B-Instruct", revision=moss_audio.REVISION,
               version=1, merged_projections=108)
    for name, key in (("model.safetensors", "language_sha"), ("audio/model.safetensors", "encoder_sha")):
        (root / name).write_bytes(key.encode())
        tag[key] = hashlib.sha256(key.encode()).hexdigest()
    (root / "config.json").write_text(json.dumps({"kakapo_moss": tag}))
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setattr(llm_builtin, "problem", lambda folder: "")
    assert llm.can_listen(root)
    pinned = director_profile.identity(root)
    for audio in (True, False):
        moss_audio.verify(root, moss_audio.metadata(root), audio=audio)
    encoder = root / "audio/model.safetensors"
    encoder.write_bytes(b"wrong weights")
    assert pinned != director_profile.identity(root)
    with pytest.raises(ValueError, match="checkpoint"):
        moss_audio.verify(root, tag, audio=True)
    encoder.unlink()
    assert not llm.can_listen(root)
    monkeypatch.setattr(llm_builtin, "_STATE", dict(model=object(), engine=None, audio_encoder=object()))
    llm_builtin._unload()
    assert llm_builtin._STATE["audio_encoder"] is None
