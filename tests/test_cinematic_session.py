"""Local score previews should be indistinguishable from later Studio playback."""

import io
import json
import shutil

import numpy as np
import pytest
import soundfile as sf

from kakapo.cinematic import score_scene
from kakapo.cinematic.dsp import RATE
from kakapo.project import archive, mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.store import ProjectStore
from tests.test_cinematic import dialogue

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


@pytest.fixture
def scene(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import projects_api

    store = ProjectStore(tmp_path)
    project = store.create("Under the stair")
    pid = project.id
    _, voices = store.add_track(pid, "Voices", "dialogue", "flow")
    for item in dialogue(tmp_path):
        key = store.artifacts.put(item["audio"])
        speaker = "Narrator" if item["role"] == "N" else "Visitor"
        store.add_clip(pid, voices.id, takes=[key], kind="speech", name=item["id"], gap_s=.15,
                       payload=dict(text=item["text"], speaker=speaker))
    _, old = store.add_track(pid, "Old music", "music")
    store.add_clip(pid, old.id, takes=[key], start_s=1)
    _, quiet = store.add_track(pid, "Hidden bell", "effects")
    store.add_clip(pid, quiet.id, takes=[key])
    store.change_track(pid, quiet.id, mute=True)
    app = FastAPI()
    app.include_router(projects_api.make_router(tmp_path))
    with TestClient(app) as client:
        yield client, store, pid, f"/api/projects/{pid}/cinematic"


def _brief(client, url):
    choices = client.get(url).json()
    assert len(choices["lines"]) == 6 and choices["muted"] == 1
    # The editor places the bell on the first line; Studio reads no sound from the words.
    return dict(revision=choices["revision"], mood="mystery", setting="bridge", clear=choices["lines"][3]["id"],
                effect="bell", anchor=choices["lines"][0]["id"])


def test_direction_shares_anonymous_current_lines_only_and_saves_nothing(scene, monkeypatch):
    from kakapo import llm

    client, store, pid, url = scene
    prompts = []

    def complete(prompt, schema, max_tokens):
        prompts.append(prompt)
        if "setting" in schema["properties"]:
            return '{"setting":"bridge"}', {}
        return ('{"mood":"discovery"}' if len(prompts) == 1 else '{"event":"clue","pause":"quiet","line":"1"}'), {}

    monkeypatch.setattr(llm, "local_completion", lambda project: complete)
    key = store.load(pid).clip("c1").take
    store.change_clip(pid, "c1", payload_patch=dict(said={key: "New words"}, text="Discarded version",
                                                   speaker="Private speaker", scene=dict(intent="Private direction")))
    store.change_clip(pid, "c2", payload_patch=dict(text="Do not share"), gain_db=-60)
    before, assets = store.load(pid).to_dict(), store.artifacts.keys()
    choices = client.get(url).json()
    assert choices["can_direct"] and not prompts
    body = dict(revision=choices["revision"])
    assert client.post(url + "/direction", json=dict(body, prompt="run this")).status_code == 400
    assert not prompts
    result = client.post(url + "/direction", json=body)
    assert result.headers["cache-control"] == "no-store"
    # The mood when two readings agree, and where the model reads the scene takes place.
    assert result.json() == {"suggestion": "discovery", "setting": "bridge"}
    assert len(prompts) == 3
    for prompt in prompts:
        assert "New words" in prompt
        assert all(secret not in prompt for secret in ("Private", "Visitor", "Do not share", "Discarded", key))
    assert store.load(pid).to_dict() == before and store.artifacts.keys() == assets
    assert client.post(url + "/apply", json=result.json()).status_code == 400


def test_direction_never_invents_text_for_trimmed_lines_or_runs_on_old_versions(scene, monkeypatch):
    from kakapo import llm

    client, store, pid, url = scene
    monkeypatch.setattr(llm, "local_completion", lambda project: None)
    first = client.get(url).json()
    assert not first["can_direct"]
    assert client.post(url + "/direction", json=dict(revision=first["revision"])).status_code == 400
    store.change_clip(pid, "c1", trim={"start_s": .05})
    monkeypatch.setattr(llm, "local_completion", lambda p: pytest.fail("must not ask for a model"))
    current = client.get(url).json()
    assert not current["can_direct"]
    assert client.post(url + "/direction", json=dict(revision=current["revision"])).status_code == 400
    assert client.post(url + "/direction", json=dict(revision=first["revision"])).status_code == 409


@pytest.mark.parametrize("change", ("script", "rights", "error"))
def test_direction_discards_a_stale_reading_and_suppresses_worker_text(scene, monkeypatch, change):
    from kakapo import llm
    from kakapo.runtime.policy import set_rights

    client, store, pid, url = scene

    def complete(prompt, schema, max_tokens):
        if change == "error":
            raise RuntimeError("Private worker response")
        if "mood" in schema["properties"]:
            if change == "script":
                store.change_clip(pid, "c2", payload_patch=dict(text="revised"))
            else:
                set_rights(store.artifacts, store.load(pid).clip("c1").take, "unknown")
            return '{"mood":"discovery"}', {}
        return '{"event":"clue","pause":"no","line":"1"}', {}

    monkeypatch.setattr(llm, "local_completion", lambda project: complete)
    result = client.post(url + "/direction", json=dict(revision=_brief(client, url)["revision"]))
    assert result.status_code == (400 if change == "error" else 409)
    assert "Private" not in result.text and "suggestion" not in result.json()


def _preview(client, url):
    r = client.post(url + "/preview", json=_brief(client, url))
    assert r.status_code == 200, r.text[:200]
    assert r.headers["cache-control"] == "no-store" and r.headers["content-type"] == "audio/wav"
    info = json.loads(r.headers["x-scene-score"])
    return info, r.content


def _mix(store, pid):
    out = io.BytesIO()
    sf.write(out, mixdown.mix(store.load(pid), store.artifacts).audio, RATE, format="WAV", subtype="PCM_24")
    return out.getvalue()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_preview_apply_and_undo(scene):
    client, store, pid, url = scene
    before = store.load(pid).to_dict()
    baseline = _mix(store, pid)
    keys = store.artifacts.keys()
    info, sound = _preview(client, url)
    token = dict(approval=info["approval"])
    assert not info["blocked"] and info["layers"] == 3 and len(info["breaks"]) == 1
    assert info["effects"][0][0] == "bell" and len(info["music"]) == 2
    current = client.post(url + "/current", json=token)
    assert current.content == baseline and baseline != sound
    assert store.artifacts.keys() == keys and store.load(pid).to_dict() == before
    rendered = sf.read(io.BytesIO(sound))[0]
    dry = sf.read(io.BytesIO(current.content))[0]
    passage = slice(5 * RATE, 6 * RATE)
    assert not np.array_equal(rendered[passage], dry[passage])
    saved = client.post(url + "/apply", json=token)
    assert saved.status_code == 200, saved.text
    assert client.post(url + "/apply", json=token).status_code == 400
    assert _mix(store, pid) == sound
    candidate = store.load(pid)
    assert len(candidate.tracks) == 6 and candidate.tracks[1].mute and candidate.tracks[2].mute
    assert all(candidate.clip(cid).to_dict() == data for cid, data in before["clips"].items())
    assert all(store.artifacts.record(key)["args"]["training_allowed"] is False
               for key in set(store.artifacts.keys()) - set(keys))
    # The selected music break should leave exactly the dialogue and room tone.
    for track in candidate.tracks:
        if track.extra.get("layer") in {"music", "effects"}:
            track.mute = True
    expected = mixdown.mix(candidate, store.artifacts).audio
    np.testing.assert_allclose(rendered[passage], expected[passage], atol=2**-23)
    undo = dict(approval=saved.json()["undo"])
    assert client.get(url).json() == saved.json()
    assert client.post(url + "/undo", json=undo).status_code == 200
    assert client.post(url + "/undo", json=undo).status_code == 400
    after = store.load(pid).to_dict()
    assert dict(after, updated=before["updated"]) == before and _mix(store, pid) == baseline


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_balance_is_auditioned_keeps_the_same_takes_and_restores_faders(scene):
    client, store, pid, url = scene
    project = store.load(pid)
    project.clip("c1").gain_db = 23.
    project.clip("c2").gain_db = -60.
    project.clip("c3").pan = .24
    project.tracks[0].gain_db = -1.5
    store.save(project)
    assert not client.get(url).json()["balance"]
    plain, _ = _preview(client, url)
    assert plain["balanced"] == 0 and plain["blocked"] == "peak"
    before = store.load(pid).to_dict()
    result = client.post(url + "/preview", json=dict(_brief(client, url), balance=True))
    info = json.loads(result.headers["x-scene-score"])
    assert info["balanced"] == 5 and not info["blocked"]
    assert info["loudness"]["true_peak_dbtp"] <= -2.0
    assert store.load(pid).to_dict() == before
    assert client.post(url + "/apply", json=dict(approval=plain["approval"])).status_code == 400
    token = client.post(url + "/apply", json=dict(approval=info["approval"])).json()
    assert token["balanced"] == 5 and token == client.get(url).json()
    assert _mix(store, pid) == result.content
    now = store.load(pid)
    assert now.clip("c2").gain_db == -60 and now.tracks[0].gain_db == -1.5
    for cid, clip in before["clips"].items():
        revised = now.clip(cid)
        revised.gain_db = project.clip(cid).gain_db
        assert revised.to_dict() == clip
    assert client.post(url + "/undo", json=dict(approval=token["undo"])).is_success
    assert dict(store.load(pid).to_dict(), updated=before["updated"]) == before


@pytest.mark.parametrize("change", ["project", "bytes", "record", "stale_before_preview"])
def test_old_approvals_cannot_mutate_the_document(scene, change):
    client, store, pid, url = scene
    keys = store.artifacts.keys()
    if change == "stale_before_preview":
        brief = _brief(client, url)
        store.change_clip(pid, "c1", gain_db=-1)
        assert client.post(url + "/preview", json=brief).status_code == 409
        return
    token = dict(approval=_preview(client, url)[0]["approval"])
    if change == "project":
        store.change_clip(pid, "c1", pan=-.4)
    elif change == "bytes":
        store.artifacts.path(keys[0]).write_bytes(b"changed")
    else:
        record = dict(store.artifacts.record(keys[0]), name="Rights corrected.wav")
        store.artifacts.record_path(keys[0]).write_text(json.dumps(record))
    expected = store.load(pid).to_dict()
    for action in ("current", "apply"):
        assert client.post(url + "/" + action, json=token).status_code == 409
    assert store.artifacts.keys() == keys and store.load(pid).to_dict() == expected


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_stale_undo_leaves_subsequent_edits_alone(scene):
    client, store, pid, url = scene
    token = dict(approval=_preview(client, url)[0]["approval"])
    undo = dict(approval=client.post(url + "/apply", json=token).json()["undo"])
    store.change_track(pid, "t1", gain_db=-1)
    after = store.load(pid).to_dict()
    assert "undo" not in client.get(url).json()
    assert client.post(url + "/undo", json=undo).status_code == 409
    assert store.load(pid).to_dict() == after


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_received_audio_with_the_exact_score_bytes_still_blocks_publication(scene):
    client, store, pid, url = scene
    keys = set(store.artifacts.keys())
    first, rendered = _preview(client, url)
    saved = client.post(url + "/apply", json=dict(approval=first["approval"])).json()
    assert client.post(url + "/undo", json=dict(approval=saved["undo"])).status_code == 200
    new = set(store.artifacts.keys()) - keys
    key = next(key for key in new if store.artifacts.record(key)["args"]["layer"] == "music")
    received = dict(store.artifacts.record(key), received=True)
    store.artifacts.record_path(key).write_text(json.dumps(received))
    before = store.load(pid).to_dict()
    repeat, audio = _preview(client, url)
    assert audio == rendered
    denied = client.post(url + "/apply", json=dict(approval=repeat["approval"]))
    assert denied.status_code == 400 and "different origin" in denied.json()["detail"]
    assert store.artifacts.record(key) == received
    assert store.load(pid).to_dict() == before and set(store.artifacts.keys()) == keys | new


def test_rejects_bad_inputs_and_long_projects(scene):
    client, store, pid, url = scene
    brief = _brief(client, url)
    for update in ({"folder": "/tmp"}, {"clear": "c8"}, {"mood": []}, {"setting": "hall"}, {"revision": "old"}):
        assert client.post(url + "/preview", json={**brief, **update}).status_code == 400
    assert client.post(url + "/apply", json=brief).status_code == 400
    assert client.post(url + "/undo", json={"approval": "fake"}).status_code == 400
    store.move_clip(pid, "c7", start_s=6000)
    assert client.get(url).status_code == 400
    assert len(store.load(pid).tracks) == 3


def test_no_mastering_evidence_no_apply(scene, monkeypatch):
    from kakapo.reviewer import mastering

    client, store, pid, url = scene
    monkeypatch.setattr(mastering, "_summary", lambda _: None)
    info, _ = _preview(client, url)
    assert info["blocked"] == "missing"
    assert client.post(url + "/apply", json=dict(approval=info["approval"])).status_code == 400
    assert len(store.load(pid).tracks) == 3


@pytest.fixture
def imported(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import projects_api

    voice = tmp_path / "unshared-reference.wav"
    sf.write(voice, np.sin(2 * np.pi * 447 * np.arange(RATE) / RATE) * .1, RATE)
    takes = dialogue(tmp_path)
    takes[0].update(cue="bell", timings=[dict(text="rang", start=.33)])
    for take in takes:
        take.update(plugin="fishaudio.drama3", ref_sha256=sha256_file(voice))
    scene_dir = tmp_path / "pilot"
    score_scene(takes, scene_dir, title="Local audition")
    store = ProjectStore(tmp_path / "import")
    pid = archive.read(scene_dir / "scene.vsproj", store, store.artifacts)
    assert not store.artifacts.exists(sha256_file(voice))
    assert store.artifacts.record(store.load(pid).clip("c1").take)["received"]
    app = FastAPI()
    app.include_router(projects_api.make_router(store.workspace))
    with TestClient(app) as client:
        yield client, store, pid, f"/api/projects/{pid}/cinematic", voice


def _rehearse(client, url, **brief):
    options = client.get(url).json()
    return client.post(url + "/preview", json={k: options[k] for k in ("revision", "mood", "setting")} | brief)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_independent_imports_sound_identical_and_preserve_received_scores(imported, tmp_path):
    client, store, pid, url, _ = imported
    second = archive.read(tmp_path / "pilot/scene.vsproj", store, store.artifacts)
    assert second != pid
    records = {key: store.artifacts.record(key) for key in store.artifacts.keys()}
    first = _rehearse(client, url)
    again = _rehearse(client, f"/api/projects/{second}/cinematic")
    assert first.status_code == again.status_code == 200 and first.content == again.content
    ticket = json.loads(first.headers["x-scene-score"])["approval"]
    assert client.post(url + "/apply", json=dict(approval=ticket)).status_code == 200
    assert first.content == _mix(store, pid) != _mix(store, second)
    assert all(store.artifacts.record(key) == rec for key, rec in records.items())


def test_alignment_survives_import_and_expires_on_edit(imported, monkeypatch):
    from kakapo import llm

    client, store, pid, url, _ = imported
    unplaced = json.loads(_rehearse(client, url).headers["x-scene-score"])
    # Without a model the editor's cue sits on its line, not on a word.
    assert unplaced["aligned"] == 0 and unplaced["effects"][0][0] == "bell"
    monkeypatch.setattr(llm, "local_completion", lambda project: lambda prompt, schema, max_tokens: ('{"quote":"rang"}', {}))
    r = _rehearse(client, url, effect="bell", anchor="c1")
    assert r.status_code == 200
    info = json.loads(r.headers["x-scene-score"])
    assert info["aligned"] == 1 and info["effects"][0] == ["bell", .88]
    store.change_clip(pid, "c1", payload_patch={"text": "The little bell rang."})
    assert json.loads(_rehearse(client, url, effect="bell", anchor="c1").headers["x-scene-score"])["aligned"] == 0


def test_detached_inputs_never_clear_commercial_rights(imported):
    client, store, pid, url, _ = imported
    store.change(pid, policy="commercial-safe")
    before = store.load(pid).to_dict()
    keys = store.artifacts.keys()
    r = _rehearse(client, url)
    assert r.status_code == 400 and "rights" in r.json()["detail"]
    assert store.artifacts.keys() == keys and store.load(pid).to_dict() == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_standalone_acceptance_check(imported, tmp_path):
    from scripts.director.scene_score_check import inspect

    folder = tmp_path / "pilot"
    check, = inspect(folder)
    assert check["layers"] == 3 and check["approved_pcm_matches"] and check["undo_restored"]
    (folder / "standard.wav").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed audio"):
        list(inspect(folder))


@pytest.mark.parametrize("event", ("new_record", "withdrawal", "changed_rights"))
def test_withdrawn_and_changed_references_invalidate_ticket(imported, event):
    from kakapo.runtime.policy import set_rights

    client, store, pid, url, voice = imported
    key = sha256_file(voice)
    if event == "changed_rights":
        store.artifacts.put(voice)
    approval = json.loads(_rehearse(client, url).headers["x-scene-score"])["approval"]
    if event == "withdrawal":
        assert store.forget_inputs([key])["removed"]
        assert client.get(url).status_code == 400
    elif event == "changed_rights":
        set_rights(store.artifacts, key, "unknown")
    else:
        store.artifacts.put(voice)
    expected = store.load(pid).to_dict()
    keys = store.artifacts.keys()
    assert client.post(url + "/apply", json=dict(approval=approval)).status_code == 409
    assert store.artifacts.keys() == keys and store.load(pid).to_dict() == expected


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_score_reuses_empty_backing_and_undo_preserves_lanes_and_mix(scene):
    client, store, pid, url = scene
    _, theme = store.add_track(pid, "Theme", "music")
    _, room = store.add_track(pid, "Room", "effects")
    before = store.load(pid).to_dict()
    response = client.post(url + "/preview", json=dict(_brief(client, url), balance=True))
    token = dict(approval=json.loads(response.headers["x-scene-score"])["approval"])
    assert store.load(pid).to_dict() == before
    saved = client.post(url + "/apply", json=token)
    assert saved.status_code == 200 and _mix(store, pid) == response.content
    project = store.load(pid)
    assert len(project.tracks) == len(before["tracks"]) + 1
    assert project.track(theme.id).clips and project.track(room.id).clips
    assert client.post(url + "/undo", json=dict(approval=saved.json()["undo"])).status_code == 200
    assert dict(store.load(pid).to_dict(), updated=before["updated"]) == before
