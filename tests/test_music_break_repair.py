"""Music is edited only after hearing the proposed mix. No models, banks or user audio."""

import io

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.reviewer import score_edit
from kakapo.studio import projects_api
from kakapo.studio.review_media import StaleReview
from kakapo.studio.review_session import Reviewer

RATE = 24000


def wav(freq, *, rate=RATE, subtype="PCM_24"):
    t = np.arange(rate * 5) / rate
    data = np.column_stack((0.15 * np.sin(2 * np.pi * freq * t), 0.09 * np.cos(2 * np.pi * freq * t)))
    buf = io.BytesIO()
    sf.write(buf, data, rate, format="WAV", subtype=subtype)
    return buf.getvalue()


class Scene:
    def __init__(self, folder):
        self.store = ProjectStore(folder)
        self.assets = self.store.artifacts
        self.pid = self.store.create("Night shift", sample_rate=RATE).id
        self.voice = self.add("dialogue", 450, at=1.25)
        self.store.trim_clip(self.pid, self.voice.id, 0.5, 2.5)
        self.room = self.add("effects", 220)
        self.score = self.add("music", 700, at=0.25)
        self.store.trim_clip(self.pid, self.score.id, 0.25, 4.5)
        self.store.change_clip(self.pid, self.score.id, pan=-0.25, gain_db=-4)
        self.api = Reviewer(self.store)

    def add(self, kind, freq, at=0, **kwargs):
        _, track = self.store.add_track(self.pid, kind, kind=kind)
        key = self.assets.put_bytes(wav(freq, **kwargs), "wav")
        return self.store.add_clip(self.pid, track.id, [key], start_s=at)[1]

    def body(self):
        return dict(contract="review/1", workflow="drama", target=dict(mix=True),
                    revision=self.api.choices(self.pid)["revision"], intent=dict(music_break_clip=self.voice.id))

    def call(self, score=None, **data):
        return self.api.request(self.pid, dict(self.body(), **data), score=score)

    def score_clip(self):
        return self.store.load(self.pid).clip(self.score.id)

    def listen(self):
        return self.api.request(self.pid, dict(self.body(), at_s=1.25), audition=True)


@pytest.fixture
def scene(tmp_path):
    return Scene(tmp_path)


def test_music_preview_save_and_reopened_undo_are_exact(scene):
    before = scene.store.load(scene.pid)
    keys = scene.assets.keys()
    original = scene.listen()
    assert scene.call()["evidence"]["music_break"]["repair"]["state"] == "preview"
    with pytest.raises(ProjectError, match="Preview"):
        scene.call("apply")
    preview, token = scene.call("preview")
    assert original != preview and scene.store.load(scene.pid) == before and scene.assets.keys() == keys
    saved = scene.call("apply", approval=token)
    assert saved["clear"] and scene.listen() == preview and saved["revision"] == scene.body()["revision"]
    previous = before.clip(scene.score.id)
    after = scene.store.load(scene.pid)
    edited = after.clip(scene.score.id)
    assert edited.takes == [previous.take, saved["take"]] and edited.take == saved["take"]
    assert before.tracks == after.tracks and scene.store.times(before) == scene.store.times(after)
    assert edited.trim == previous.trim and edited.placement == previous.placement
    assert after.clip(scene.voice.id) == before.clip(scene.voice.id)
    assert after.clip(scene.room.id) == before.clip(scene.room.id)
    a, b = [sf.read(scene.assets.path(key), dtype="int32")[0] for key in edited.takes]
    start, end, fade = 30000, 78000, 2400
    assert np.array_equal(a[:start - fade], b[:start - fade]) and np.array_equal(a[end + fade:], b[end + fade:])
    assert not b[start:end].any()
    for at in (start - fade // 2, end + fade // 2 - 1):
        assert np.allclose(a[at] * 0.5, b[at], atol=256)
    record = scene.assets.record(edited.take)
    assert record["op"] == "music_break" and record["inputs"] == [previous.take]
    assert record["args"]["training_allowed"] is False and record["args"]["line"] == scene.voice.id
    assert record["licence"] == scene.assets.record(previous.take)["licence"]
    with pytest.raises(ProjectError, match="Preview"):
        scene.call("apply", approval=token)
    scene.api = Reviewer(scene.store)
    cue = scene.call()["evidence"]["music_break"]
    assert cue["clear"] and cue["repair"]["state"] == "undo"
    assert scene.call("undo")["take"] == previous.take and scene.listen() == original
    assert scene.score_clip().takes == edited.takes
    # Saving the very same proposal can safely reuse its matching take.
    _, repeat = scene.call("preview")
    assert scene.call("apply", approval=repeat)["take"] == edited.take
    assert scene.score_clip().takes == edited.takes
    scene.store.forget_inputs([previous.take])
    assert not scene.assets.exists(edited.take) and scene.score_clip().take == previous.take


@pytest.mark.parametrize("case,reason", [
    ("locked", "editable_score_needed"), ("multiple", "one_score_needed"), ("edge", "score_edges_needed"),
    ("rate", "pcm_score_needed"), ("float", "pcm_score_needed"),
])
def test_ineligible_music_keeps_the_warning_and_cannot_be_saved(scene, case, reason):
    if case == "locked":
        project = scene.store.load(scene.pid)
        project.track(scene.score.track).extra[LOCKED] = "Owned elsewhere"
        scene.store.save(project)
    elif case == "multiple":
        scene.add("music", 760)
    elif case == "edge":
        scene.store.change_clip(scene.pid, scene.score.id, start_s=1.24)
    else:
        settings = {"rate": 16000} if case == "rate" else {"subtype": "FLOAT"}
        scene.store.add_take(scene.pid, scene.score.id, scene.assets.put_bytes(wav(340, **settings), "wav"))
    report = scene.call()
    assert "music_over_line" in {f["code"] for f in report["findings"]}
    assert report["evidence"]["music_break"]["repair"] == dict(state="blocked", reason=reason)
    with pytest.raises(ProjectError):
        scene.call("preview")


@pytest.mark.parametrize("case", ["revision", "voice", "metadata", "withdrawal"])
def test_approval_never_authorizes_a_stale_mix(scene, case):
    if case == "withdrawal":
        seed = scene.assets.put_bytes(wav(350), "wav")
        take = scene.assets.put_bytes(wav(530), "wav", origin="made", op="speak/1", inputs=[seed])
        scene.store.add_take(scene.pid, scene.voice.id, take)
    _, token = scene.call("preview")
    if case == "revision":
        scene.store.change_clip(scene.pid, scene.room.id, gain_db=1)
    elif case == "voice":
        scene.assets.path(scene.voice.take).write_bytes(wav(520))
    elif case == "metadata":
        from kakapo.runtime.policy import set_rights
        set_rights(scene.assets, scene.score.take, "unknown")
    else:
        assert take in scene.store.forget_inputs([seed])["removed"]
    keys = scene.assets.keys()
    with pytest.raises(StaleReview):
        scene.call("apply", approval=token)
    assert scene.score_clip().takes == [scene.score.take] and scene.assets.keys() == keys


def test_rendering_cannot_overwrite_a_concurrent_project_edit(scene, monkeypatch):
    _, token = scene.call("preview")
    write = score_edit.Edit.write
    original = scene.assets.keys()

    def concurrent(edit, source, path):
        write(edit, source, path)
        scene.store.change_clip(scene.pid, scene.voice.id, start_s=1.6)

    monkeypatch.setattr(score_edit.Edit, "write", concurrent)
    with pytest.raises(StaleReview):
        scene.call("apply", approval=token)
    assert scene.assets.keys() == original and scene.store.times(scene.store.load(scene.pid))[scene.voice.id][0] == 1.6


def test_identical_sample_collision_cannot_reassign_origin(scene, tmp_path):
    _, token = scene.call("preview")
    project = scene.store.load(scene.pid)
    edit, _ = score_edit.plan(project, scene.assets, scene.store.times(project), scene.call()["evidence"]["music_break"])
    path = tmp_path / "collision.wav"
    edit.write(scene.assets.path(scene.score.take), path)
    key = scene.assets.put(path, origin="imported")
    with pytest.raises(ProjectError, match="different origin"):
        scene.call("apply", approval=token)
    assert scene.assets.record(key)["origin"] == "imported" and scene.score_clip().takes == [scene.score.take]


def test_preview_cannot_change_the_limiter_on_other_tracks(scene):
    scene.store.change_clip(scene.pid, scene.voice.id, gain_db=20)
    with pytest.raises(ProjectError, match="headroom"):
        scene.call("preview")
    assert scene.score_clip().takes == [scene.score.take]


def test_review_route_requires_a_local_preview_and_exact_revision(scene, tmp_path):
    app = FastAPI()
    app.include_router(projects_api.make_router(tmp_path))
    url = f"/api/projects/{scene.pid}/review/music-break/"
    body = scene.body()
    with TestClient(app) as client:
        assert client.post(url + "apply", json=body).status_code == 400
        preview = client.post(url + "preview", json=body)
        assert preview.headers["cache-control"] == "no-store" and preview.content.startswith(b"RIFF")
        approval = preview.headers["x-preview-approval"]
        assert client.post(url + "apply", json=dict(body, approval=approval)).json()["clear"]
        assert client.post(url + "undo", json=body).status_code == 409
        assert client.post(url + "undo", json=scene.body()).json()["take"] == scene.score.take
