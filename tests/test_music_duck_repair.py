"""Read-only masking and matched A/B, followed by a single reversible music-take edit."""

import io

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.runtime import policy
from kakapo.studio import projects_api
from kakapo.studio.review_media import StaleReview
from kakapo.studio.review_session import Reviewer

RATE = 24000


def _wav(freq, seconds, gain):
    t = np.arange(round(seconds * RATE)) / RATE
    wave = gain * np.sin(2 * np.pi * freq * t)
    buf = io.BytesIO()
    sf.write(buf, wave, RATE, format="WAV", subtype="PCM_24")
    return buf.getvalue()


def music_duck_fixture(store):
    """A short interview, also used by the isolated browser test workspace."""
    project = store.create("Music ducking", sample_rate=RATE)
    _, host = store.add_track(project.id, "Host", "dialogue")
    _, music = store.add_track(project.id, "Score", "music")
    spoken = store.artifacts.put_bytes(_wav(450, 2.4, 0.10), "wav")
    bed = store.artifacts.put_bytes(_wav(650, 8, 0.12), "wav")
    store.add_clip(project.id, host.id, [spoken], name="Host", start_s=2)
    project, _ = store.add_clip(project.id, music.id, [bed], name="Interview score", start_s=0)
    return project


class Interview:
    def __init__(self, root):
        self.store = ProjectStore(root)
        self.assets = self.store.artifacts
        self.project = music_duck_fixture(self.store)
        self.pid = self.project.id
        self.api = Reviewer(self.store)

    @property
    def music(self):
        return self.store.load(self.pid).clip("c2")

    def body(self, workflow="mastering"):
        return dict(contract="review/1", workflow=workflow, target=dict(mix=True),
                    revision=self.api.choices(self.pid)["revision"])

    def call(self, action=None, **data):
        return self.api.request(self.pid, dict(self.body(), **data), duck=action)


@pytest.fixture
def scene(tmp_path):
    return Interview(tmp_path)


@pytest.mark.parametrize("workflow", ["mastering", "drama", "podcast"])
def test_only_matching_mix_profiles_offer_a_duck(scene, workflow):
    report = scene.call(workflow=workflow)
    assert "masked_dialogue" in {issue["code"] for issue in report["findings"]}
    repair = report["evidence"]["masking"]["repair"]
    assert repair["state"] == "preview" and repair["clip"] == "c2"
    assert repair["name"] == "Interview score" and repair["reduction_db"] > 0
    assert repair["start_s"] == 2 and repair["end_s"] == 4.4 and repair["fade_s"] > 0
    assert report["uncertain"]["masking"] == "listen_in_context"


def test_preview_saved_mix_and_reopened_undo_match_exactly(scene):
    keys = scene.assets.keys()
    original = scene.music.take
    offer = scene.call()["evidence"]["masking"]["repair"]
    current = scene.call("current")
    proposed, approval = scene.call("preview")
    assert current != proposed and sf.info(io.BytesIO(current)).frames == sf.info(io.BytesIO(proposed)).frames
    assert scene.store.load(scene.pid) == scene.project and scene.assets.keys() == keys
    saved = scene.call("apply", approval=approval)
    assert saved["revision"] == scene.body()["revision"]
    assert scene.music.takes == [original, saved["take"]] and scene.music.take == saved["take"]
    project = scene.store.load(scene.pid)
    assert scene.store.times(project) == scene.store.times(scene.project)
    assert project.clip("c1") == scene.project.clip("c1") and project.tracks == scene.project.tracks
    before, after = (sf.read(scene.assets.path(key))[0] for key in scene.music.takes)
    start, end, fade = [round(offer[k] * RATE) for k in ("start_s", "end_s", "fade_s")]
    assert np.array_equal(before[:start - fade], after[:start - fade])
    assert np.array_equal(before[end + fade:], after[end + fade:])
    assert np.allclose(after[start:end], before[start:end] * 10 ** (-offer["reduction_db"] / 20), atol=2 ** -23)
    assert abs(after[start:end]).max() > 0.001
    record = scene.assets.record(scene.music.take)
    assert record["op"] == "music_duck" and record["inputs"] == [original]
    assert record["args"]["reduction_db"] == offer["reduction_db"] and record["args"]["training_allowed"] is False
    assert record["licence"] == scene.assets.record(original)["licence"]
    with pytest.raises(ProjectError, match="Preview"):
        scene.call("apply", approval=approval)
    scene.api = Reviewer(scene.store)
    repair = scene.call()["evidence"]["masking"]["repair"]
    assert repair == dict(offer, state="undo")
    assert scene.call("current") == proposed
    with pytest.raises(ProjectError):
        scene.call("preview")
    assert scene.call("undo")["take"] == original
    assert scene.call("current") == current and scene.music.takes == [original, saved["take"]]
    _, repeat = scene.call("preview")
    assert scene.call("apply", approval=repeat)["take"] == saved["take"]
    assert scene.store.forget_inputs([original])["removed"] == [saved["take"]]
    assert scene.music.take == original


def test_longer_than_a_standard_audition_includes_both_fades_and_clean_handles(scene):
    for cid, audio in (("c1", _wav(450, 12, 0.10)), ("c2", _wav(650, 20, 0.12))):
        scene.store.add_take(scene.pid, cid, scene.assets.put_bytes(audio, "wav"))
    a = scene.call("current")
    b, _ = scene.call("preview")
    left, right = [sf.read(io.BytesIO(data), dtype="int16")[0] for data in (a, b)]
    assert len(left) == len(right) == round(14.8 * RATE)
    assert np.array_equal(left[:RATE], right[:RATE]) and np.array_equal(left[-RATE:], right[-RATE:])
    assert not np.array_equal(left[2 * RATE:3 * RATE], right[2 * RATE:3 * RATE])
    assert not np.array_equal(left[-3 * RATE:-2 * RATE], right[-3 * RATE:-2 * RATE])


def test_residual_masking_cannot_stack_a_second_duck(scene):
    original = scene.music.take
    _, approval = scene.call("preview")
    scene.call("apply", approval=approval)
    scene.store.change_clip(scene.pid, "c2", gain_db=10)
    result = scene.call()
    assert any(issue["code"] == "masked_dialogue" for issue in result["findings"])
    assert result["evidence"]["masking"]["repair"]["state"] == "undo"
    with pytest.raises(ProjectError):
        scene.call("preview")
    assert scene.call("undo")["take"] == original and scene.music.gain_db == 10


def test_no_clip_or_music_break_can_reuse_a_duck_approval(scene):
    _, token = scene.call("preview")
    target = dict(clip="c1", take=scene.project.clip("c1").take)
    for patch in (dict(target=target), dict(workflow="music"), dict(intent=dict(music_break_clip="c1"))):
        with pytest.raises(ProjectError):
            scene.call("apply", approval=token, **patch)
    # Both edits route to the same service but must have independent proofs.
    with pytest.raises(StaleReview):
        scene.api.request(scene.pid, dict(scene.body(), approval=token, intent=dict(music_break_clip="c1")), score="apply")
    assert scene.music.takes == scene.project.clip("c2").takes


@pytest.mark.parametrize("locked", [False, True])
def test_unsafe_score_keeps_the_finding_without_an_edit(scene, locked):
    if locked:
        project = scene.store.load(scene.pid)
        project.track(scene.music.track).extra[LOCKED] = "Owned by another view"
        scene.store.save(project)
    else:
        scene.store.change_clip(scene.pid, "c2", payload_patch={"voice": "Host"})
    result = scene.call()
    assert any(f["code"] == "masked_dialogue" for f in result["findings"])
    assert result["evidence"]["masking"]["repair"] == dict(state="blocked", reason="editable_score_needed")
    with pytest.raises(ProjectError):
        scene.call("preview")


def test_all_playing_voice_permissions_are_bound_to_the_audition(scene, monkeypatch):
    _, guest = scene.store.add_track(scene.pid, "Guest", "dialogue")
    extra = scene.assets.put_bytes(_wav(550, 2.4, 0.14), "wav")
    scene.store.add_clip(scene.pid, guest.id, [extra], start_s=2, payload={"voice": "Guest"})
    scene.store.change_clip(scene.pid, "c1", payload_patch={"voice": {"name": "Host"}})
    rights = {"Host": {"basis": "owned"}, "Guest": {"basis": "consent"}}
    monkeypatch.setattr(policy, "bank_voices", lambda _: rights)
    _, token = scene.call("preview")
    rights["Guest"]["basis"] = "unknown"
    with pytest.raises(StaleReview):
        scene.call("apply", approval=token)
    assert len(scene.music.takes) == 1


def test_changed_music_source_rights_and_stale_mix_cannot_be_saved(scene):
    source = scene.music.take
    score = scene.assets.put_bytes(_wav(695, 8, 0.12), "wav", origin="made", op="enhance/1", inputs=[source])
    scene.store.add_take(scene.pid, "c2", score)
    _, token = scene.call("preview")
    policy.set_rights(scene.assets, source, "unknown")
    with pytest.raises(StaleReview):
        scene.call("apply", approval=token)
    _, token = scene.call("preview")
    scene.store.change_clip(scene.pid, "c1", gain_db=0.1)
    with pytest.raises(StaleReview):
        scene.call("apply", approval=token)
    assert scene.music.takes == [source, score]


def test_failure_of_a_repeat_measurement_or_limiter_guard_disables_save(scene, monkeypatch):
    from kakapo.reviewer import ducking

    keys = scene.assets.keys()
    _, token = scene.call("preview")
    with monkeypatch.context() as patch:
        patch.setattr(ducking, "verified", lambda *a, **kw: False)
        with pytest.raises(ProjectError, match="verified"):
            scene.call("apply", approval=token)
    for cid in ("c1", "c2"):
        scene.store.change_clip(scene.pid, cid, gain_db=18)
    with pytest.raises(ProjectError, match="headroom"):
        scene.call("preview")
    assert scene.assets.keys() == keys and len(scene.music.takes) == 1


def test_duck_endpoints_return_only_matched_audio_or_a_verified_edit(scene, tmp_path):
    app = FastAPI()
    app.include_router(projects_api.make_router(tmp_path))
    url = f"/api/projects/{scene.pid}/review/music-duck/"
    body = scene.body()
    with TestClient(app) as client:
        assert client.post(url + "apply", json=body).status_code == 400
        a = client.post(url + "current", json=body)
        b = client.post(url + "preview", json=body)
        for side in (a, b):
            assert side.headers["cache-control"] == "no-store" and side.content.startswith(b"RIFF")
        assert a.content != b.content and "X-Preview-Approval" not in a.headers
        token = b.headers["X-Preview-Approval"]
        saved = client.post(url + "apply", json=dict(body, approval=token)).json()
        assert saved["take"] == scene.music.take and saved["clip"] == "c2"
        assert client.post(url + "undo", json=body).status_code == 409
        assert client.post(url + "undo", json=scene.body()).json()["take"] == scene.project.clip("c2").take
