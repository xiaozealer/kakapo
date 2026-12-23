"""Finder edits use generated media in private temporary folders. A scripted model proposes each edit; no web server is required."""
import hashlib
import hmac
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.store import ProjectStore
from kakapo.studio.conversation import files
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.files import HEADER, PREFIX

TOKEN = "test-only-launch-secret"
CLIENT = dict(base_url="http://127.0.0.1", client=("127.0.0.1", 5757))
MEDIA = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs a local FFmpeg")


def _tone(path, amp=0.05, seconds=4, rate=24000):
    t = np.arange(seconds * rate) / rate
    sf.write(path, amp * np.sin(2 * np.pi * 733 * t) + 0.015 * np.sin(2 * np.pi * 60 * t), rate)
    return path


def _ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args], timeout=30)


def _encode(path, extension):
    dest = path.with_suffix("." + extension)
    if extension == "mp4":
        _ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=48x48:r=12:d=4", "-i", path, "-c:v", "mpeg4", "-c:a", "aac", dest)
    else:
        _ffmpeg("-i", path, dest)
    return dest


# What the model proposes for each request these tests send. Studio no longer reads the words itself.
SCRIPT = {
    "clean up": dict(clean=True),
    "Clean up all these recordings, match their loudness and export them as MP3s": dict(clean=True, target=-16., audio="mp3"),
    "统一响度，清理录音并转成 MP3": dict(clean=True, target=-16., audio="mp3"),
    "再小一点": dict(clean=True, target=-19., audio="mp3"),
    "Please remove the hum and turn it down by 2 dB": dict(clean=True, gain=-2.),
    "Clean up and lower by 3 dB": dict(clean=True, gain=-3.),
    "3 dB quieter": dict(gain=-3.),
    "quieter": dict(clean=True, gain=-3.),
}


def _scripted(self, frame, schema):
    message = frame.get("user") if isinstance(frame.get("user"), str) else ""
    if message not in SCRIPT:
        pytest.fail(f"no scripted edit for {message!r}: {sorted(frame)}")
    return dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="edit_files", **SCRIPT[message])]))


@pytest.fixture
def api(tmp_path, monkeypatch):
    from kakapo import llm

    monkeypatch.setattr(llm, "assistant_label", lambda: "local")
    monkeypatch.setattr(Director, "assistant_turn", _scripted)
    monkeypatch.setenv("KAKAPO_FILES_TOKEN", TOKEN)
    app = FastAPI()
    store = ProjectStore(tmp_path / "workspace")
    files.mount(app, store)
    with TestClient(app, **CLIENT, headers={HEADER: TOKEN}) as client:
        try:
            yield client, store, app
        finally:
            app.state.files.close()


def _start(client, paths=None, message="clean up", **extra):
    if paths:
        extra["paths"] = [str(p) for p in paths]
    response = client.post(f"{PREFIX}/preview", json={"message": message, **extra})
    assert response.status_code == 200, response.text
    return f"{PREFIX}/{response.json()['id']}"


def _wait(client, url):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        job = response.json()
        if job["state"] != "working":
            return job
        time.sleep(0.025)
    pytest.fail("File job did not complete")


def _act(client, url, name, **kwargs):
    response = client.post(f"{url}/{name}", json=kwargs)
    assert response.status_code == 200, response.text
    return _wait(client, url)


def test_native_only_gate_covers_audio_and_mutations(api):
    client, _, app = api
    assert "KAKAPO_FILES_TOKEN" not in os.environ
    assert app.state.files_proof == hashlib.sha256(b"Kakapo-files-v1:" + TOKEN.encode()).hexdigest()
    assert PREFIX not in str(app.openapi())
    for headers in ({HEADER: ""}, {HEADER: "wrong"}, {"Host": "localhost.attacker.test"},
                    {"Origin": "http://127.0.0.1"}, {"Referer": "http://127.0.0.1/"},
                    {"Forwarded": "for=127.0.0.1"}, {"X-Forwarded-Host": "localhost"}, {"Sec-Fetch-Site": "same-origin"}):
        assert client.post(f"{PREFIX}/preview", content=b"bad", headers=headers).status_code == 403
        assert client.get(f"{PREFIX}/key/audio/row/preview.wav", headers=headers).status_code == 403
        assert client.delete(f"{PREFIX}/key", headers=headers).status_code == 403
    assert client.get(f"{PREFIX}/key?anything=true").status_code == 403
    with TestClient(app, base_url="http://localhost", client=("192.0.2.1", 12345)) as remote:
        assert remote.get(f"{PREFIX}/key", headers={HEADER: TOKEN}).status_code == 403
    assert client.get(f"{PREFIX}/key", headers=[(HEADER, TOKEN), (HEADER, TOKEN)]).status_code == 403
    assert client.post(f"{PREFIX}/preview", json={"secret": TOKEN}).text.find(TOKEN) < 0
    disabled = FastAPI()
    files.mount(disabled, None)
    with TestClient(disabled, **CLIENT) as off:
        assert off.post(f"{PREFIX}/preview", headers={HEADER: TOKEN}).status_code == 404


def test_fresh_native_proof_is_separate_from_file_authorization(api):
    native, _, app = api
    endpoint = PREFIX + "/auth/proof"
    challenge = {files.CHALLENGE: "a" * 64}
    assert native.get(endpoint, headers=challenge).status_code == 403
    assert native.get(PREFIX + "/key", headers=challenge).status_code == 403
    with TestClient(app, **CLIENT) as probe:
        for nonce in ["a" * 64, "b" * 64]:
            answer = probe.get(endpoint, headers={files.CHALLENGE: nonce})
            expected = hmac.digest(TOKEN.encode(), b"Kakapo-files-v2:" + nonce.encode(), "sha256").hex()
            assert answer.json() == {"proof": expected} and "no-store" in answer.headers["cache-control"]
            assert probe.get(PREFIX + "/key", headers={HEADER: expected}).status_code == 403
        for headers in ({}, {files.CHALLENGE: "incorrect"}, {**challenge, "Origin": "http://127.0.0.1"},
                        {**challenge, "Sec-Fetch-Site": "same-origin"}, list(challenge.items()) * 2):
            assert probe.get(endpoint, headers=headers).status_code == 403
        assert probe.get(endpoint + "?key=x", headers=challenge).status_code == 403


@MEDIA
def test_mixed_batch_review_approval_and_retry_safe_originals(api, tmp_path):
    client, store, _ = api
    good = [_tone(tmp_path / "one.wav"), _encode(_tone(tmp_path / "two.wav", 0.15), "m4a"),
            _encode(_tone(tmp_path / "three.wav", 0.23), "mp3"), _encode(_tone(tmp_path / "four.wav", 0.1), "mp4")]
    originals = [p.read_bytes() for p in good]
    bad = tmp_path / "unreadable.mp3"
    bad.write_bytes(b"malformed")
    url = _start(client, good + [bad], "Clean up all these recordings, match their loudness and export them as MP3s")
    job = _wait(client, url)
    assert job["state"] == "ready"
    assert not store.list()
    assert [p.read_bytes() for p in good] == originals
    assert not list(tmp_path.glob("*Edited*"))
    assert job["items"][-1]["state"] == "failed"
    assert str(tmp_path) not in str(job)
    for row in job["items"][:-1]:
        assert row["state"] == "ready" and row["ext"] == "mp3", row
        report = row["report"]
        assert report["contract"] == "review/1" and report["recommendation"] == "ask"
        measures = report["evidence"]
        assert abs(measures["loudness"]["integrated_lufs"] + 16) <= 0.5
        assert measures["loudness"]["true_peak_dbtp"] < -1.0
        assert measures["hum"] == {"before_hz": [60], "after_hz": []}
        assert row["original"].startswith(PREFIX + "/") and row["preview"].startswith(PREFIX + "/")
        original = client.get(row["original"])
        preview = client.get(row["preview"])
        assert original.content != preview.content
        assert "no-store" in preview.headers["cache-control"]
        assert abs(sf.info(io.BytesIO(preview.content)).duration - 4.0) <= 0.1
        assert client.get(row["preview"], headers={HEADER: "wrong"}).status_code == 403
    failed = job["items"][-1]
    good_before = list(job["items"][:-1])
    bad.write_bytes(good[2].read_bytes())
    job = _act(client, url, "retry", items=[failed["id"]])
    assert job["items"][:-1] == good_before
    assert job["items"][-1]["state"] == "ready"
    row = job["items"][0]
    assert client.post(url + "/save", json={}).status_code == 400
    assert client.post(url + "/save", json={"items": [], "directory": str(tmp_path)}).status_code == 400
    collision = tmp_path / "one - Edited.mp3"
    collision.write_bytes(b"an earlier work")
    saved = _act(client, url, "save", directory=str(tmp_path))
    assert collision.read_bytes() == b"an earlier work"
    assert all(i["state"] == "saved" and Path(i["saved"]).is_file() for i in saved["items"])
    assert Path(saved["items"][0]["saved"]).name == "one - Edited (2).mp3"
    assert [p.read_bytes() for p in good] == originals
    assert not store.list()
    opened = _act(client, url, "open", items=[row["id"]])
    assert len(store.list()) == 1 and opened["items"][0]["state"] == "opened"
    project = store.load(opened["items"][0]["project"])
    clip = next(iter(project.clips.values()))
    assert len(clip.takes) == 2 and clip.chosen == 1 and not project.remote
    assert store.artifacts.record(clip.take)["inputs"] == [clip.takes[0]]
    assert store.artifacts.record(clip.take)["args"]["training_allowed"] is False
    store.choose_take(project.id, clip.id, 0)
    assert store.load(project.id).clips[clip.id].take == clip.takes[0]
    assert client.delete(url).status_code == 200 and client.get(row["preview"]).status_code == 404


@MEDIA
@pytest.mark.parametrize("rate", [16000, 22050, 44100, 48000])
def test_cleanup_chain_compensates_denoiser_latency_even_for_last_sound(tmp_path, rate):
    from kakapo.studio.conversation.files.media import cleanup_filters, hum_frequencies

    path = tmp_path / "markers.wav"
    samples = np.zeros(rate * 2)
    marks = [rate // 3, len(samples) - 5]
    samples[marks] = 0.75
    sf.write(path, samples, rate)
    chain = cleanup_filters(rate, hum_frequencies(path))
    processed = _ffmpeg("-i", path, "-af", ",".join(chain), "-f", "f32le", "-")
    audio = np.frombuffer(processed, dtype="<f4")
    assert len(audio) == len(samples)
    assert sorted(np.argsort(np.abs(audio))[-2:]) == marks


@MEDIA
def test_followup_binds_originals_without_transcoding_old_exports(api, tmp_path):
    client, store, app = api
    path = _tone(tmp_path / "晚间 录音.wav", seconds=34, rate=16000)
    initial = _start(client, [path], "统一响度，清理录音并转成 MP3", lang="zh")
    session = _wait(client, initial)
    first = session["items"][0]
    assert any("30 秒" in text for text in first["review"])
    assert all(sf.info(io.BytesIO(client.get(first[k]).content)).duration == 30 for k in ("preview", "original"))
    original = client.get(first["original"]).content
    old = Path(app.state.files.jobs[session["id"]].folder.name)
    follow = _start(client, message="再小一点", previous=session["id"])
    assert client.delete(initial).status_code == 200 and not old.exists()
    updated = _wait(client, follow)["items"][0]
    assert updated["state"] == "ready" and updated["ext"] == "mp3"
    assert client.get(updated["original"]).content == original
    assert abs(updated["report"]["evidence"]["loudness"]["integrated_lufs"] + 19) <= 0.5
    saved = _act(client, follow, "save", path=str(tmp_path / "night.mp3"))["items"][0]
    assert abs(sf.info(saved["saved"]).duration - 34) < 0.1
    assert not store.list()


@MEDIA
def test_video_preserves_picture_and_open_project_reference(api, tmp_path):
    client, store, _ = api
    source = _encode(_tone(tmp_path / "screen.wav"), "mp4")
    url = _start(client, [source], "Please remove the hum and turn it down by 2 dB")
    row = _wait(client, url)["items"][0]
    assert row["ext"] == "mp4" and row["state"] == "ready"
    dest = _act(client, url, "save", path=str(source))["items"][0]["saved"]
    assert Path(dest) != source and Path(dest).is_file()

    def picture(path):
        return _ffmpeg("-i", path, "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-")

    assert picture(dest) == picture(source)
    opened = _act(client, url, "open")["items"][0]
    project = store.load(opened["project"])
    assert project.reference["kind"] == "video"
    assert store.artifacts.path(project.reference["artifact"]).read_bytes() == source.read_bytes()
    assert len(project.tracks) == 1 and project.tracks[0].kind == "reference"


@MEDIA
@pytest.mark.parametrize("rate", [24000, 44100])
def test_delayed_movie_audio_stays_on_picture_clock_across_both_takes_and_save(api, tmp_path, rate):
    client, store, _ = api
    source = tmp_path / "Interview.mp4"
    wav = _tone(tmp_path / "Dialogue.wav", amp=.2, rate=rate)
    _ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=48x48:r=12:d=6",
            "-itsoffset", "1.6", "-i", wav, "-c:v", "mpeg4", "-c:a", "aac", source)

    def onset(data):
        return np.flatnonzero(np.abs(data) > .03)[0] / rate

    def movie_onset(path):
        # Compare audible samples. The first AAC packet can precede the signal by a codec frame.
        raw = _ffmpeg("-i", path, "-map", "0:a:0", "-af", "aresample=first_pts=0", "-f", "f32le", "-")
        return onset(np.frombuffer(raw, dtype="<f4"))

    expected = movie_onset(source)
    assert expected == pytest.approx(1.6, abs=.002)
    url = _start(client, [source], "Clean up and lower by 3 dB")
    assert _wait(client, url)["state"] == "ready"
    saved = _act(client, url, "save", directory=str(tmp_path))["items"][0]["saved"]
    assert movie_onset(saved) == pytest.approx(expected, abs=.001)
    project = store.load(_act(client, url, "open")["items"][0]["project"])
    [(cid, (start, _))] = store.times(project).items()
    assert len(project.clip(cid).takes) == 2
    for key in project.clip(cid).takes:
        samples, sr = sf.read(store.artifacts.path(key))
        assert sr == rate
        assert start + onset(samples) == pytest.approx(expected, abs=.001)


@MEDIA
def test_cancel_running_and_queued_retry_without_implicit_save(api, tmp_path, monkeypatch):
    import threading

    from kakapo.studio.conversation.files import media, storage

    client, store, app = api
    sources = [_tone(tmp_path / f"job {n}.wav") for n in range(2)]
    started = threading.Event()
    actual = media._run

    def hold_once(source, args, stop, **kwargs):
        if not started.is_set():
            started.set()
            assert stop.wait(5)
            storage.checkpoint(stop)
        return actual(source, args, stop, **kwargs)

    monkeypatch.setattr(media, "_run", hold_once)
    url = _start(client, sources, "3 dB quieter")
    assert started.wait(3)
    assert client.post(url + "/save", json={"directory": str(tmp_path)}).status_code == 409
    assert client.post(url + "/retry").status_code == 409
    job = _act(client, url, "cancel")
    assert job["state"] == "cancelled"
    assert [i["state"] for i in job["items"]] == ["cancelled", "cancelled"]
    folder = Path(app.state.files.jobs[job["id"]].folder.name)
    assert not list(folder.rglob("*"))
    assert not store.list() and not list(tmp_path.glob("*Edited*"))
    retried = _act(client, url, "retry")
    assert all(i["state"] == "ready" for i in retried["items"])
    assert not list(tmp_path.glob("*Edited*"))
    app.state.files.close()
    assert not folder.exists()


@MEDIA
def test_stale_approval_and_symlink_are_refused(api, tmp_path):
    client, store, app = api
    source = _tone(tmp_path / "Meeting.wav")
    link = tmp_path / "other.wav"
    link.symlink_to(source)
    named_pipe = tmp_path / "pipe.wav"
    os.mkfifo(named_pipe)
    fake = tmp_path / "fake.mp3"
    fake.write_text(f"#EXTM3U\n#EXTINF:3,\n{source}\n")
    url = _start(client, [link, named_pipe, fake, tmp_path, Path("relative.wav")])
    assert all(row["state"] == "failed" for row in _wait(client, url)["items"])
    url = _start(client, [source])
    first = _wait(client, url)
    source.write_bytes(b"replacement")
    failed = _act(client, url, "save", path=str(tmp_path / "should not exist.wav"))
    assert failed["items"][0]["state"] == "failed" and not (tmp_path / "should not exist.wav").exists()
    follow = _start(client, message="quieter", previous=first["id"])
    assert _wait(client, follow)["state"] == "failed"
    _tone(source, amp=0.25)
    original_bytes = source.read_bytes()
    old = first["items"][0]
    old_folder = Path(app.state.files.jobs[first["id"]].folder.name) / old["id"]
    assert old_folder.exists()
    retried = _act(client, url, "retry")
    assert retried["state"] == "ready"
    assert retried["items"][0]["id"] != old["id"] and not old_folder.exists()
    assert client.get(old["preview"]).status_code == 400
    stale = dict(items=[old["id"]])
    assert client.post(url + "/open", json=stale).status_code == 400
    assert client.post(url + "/save", json=dict(stale, directory=str(tmp_path))).status_code == 400
    assert not list(tmp_path.glob("*Edited*")) and source.read_bytes() == original_bytes
    app.state.files.jobs[first["id"]].items[0].render.output.write_bytes(b"bad")
    assert _act(client, url, "open")["state"] == "failed"
    assert not store.list()


@MEDIA
def test_save_binds_the_directory_selected_in_the_native_dialog(api, tmp_path):
    client, _, _ = api
    source = _tone(tmp_path / "Original.wav")
    url = _start(client, [source])
    assert _wait(client, url)["state"] == "ready"
    folder = tmp_path / "Approved"
    folder.mkdir()
    info = folder.stat()
    body = dict(path=str(folder / "Copy.wav"), directory_device=info.st_dev)
    assert client.post(url + "/save", json=body).status_code == 400
    assert client.post(url + "/save", json=dict(body, directory_inode=False)).status_code == 400
    assert client.post(url + "/save", json=dict(body, directory_inode=info.st_ino + 1)).status_code == 409
    assert client.post(url + "/save", json=dict(body, directory_inode=info.st_ino, directory_device=info.st_dev + 1)).status_code == 409
    folder.rename(tmp_path / "Old")
    folder.mkdir()
    body.update(directory_inode=info.st_ino)
    assert client.post(url + "/save", json=body).status_code == 409
    assert not list(folder.iterdir())
    # No publication was queued. The original approval can still be used with a newly selected folder.
    body.update(directory_inode=folder.stat().st_ino)
    result = _act(client, url, "save", **body)
    assert result["items"][0]["saved"] == body["path"] and Path(body["path"]).is_file()


@pytest.mark.parametrize("stem", ["t" * 250, "声" * 81 + "🎧"])
def test_long_names_preserve_unicode_and_reserve_collision_suffixes(tmp_path, stem):
    import threading

    from kakapo.studio.conversation.files import storage

    original = tmp_path / (stem + ".wav")
    original.write_bytes(b"original")
    preview = tmp_path / "preview.flac"
    preview.write_bytes(b"edited")
    item = SimpleNamespace(path=original, render=SimpleNamespace(output=preview), check=lambda: None)
    target = storage.approved_destination(files.Save(directory=str(tmp_path)))
    first, second = (Path(storage.save(item, target, threading.Event())) for _ in range(2))
    assert first.name.endswith(" - Edited.flac") and second.name.endswith(" - Edited (2).flac")
    assert all(stem.startswith(p.name.split(" - Edited")[0]) for p in (first, second))
    assert first.read_bytes() == second.read_bytes() == b"edited"
    assert original.read_bytes() == b"original"


@pytest.mark.parametrize("hard_links", [
    True, pytest.param(False, marks=pytest.mark.skipif(sys.platform != "darwin", reason="macOS exclusive rename")),
])
def test_simultaneous_saves_never_replace_files_or_follow_links(tmp_path, monkeypatch, hard_links):
    import errno
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from kakapo.studio.conversation.files import storage

    folder = tmp_path / "copies"
    folder.mkdir()
    existing = folder / "Host - Edited.wav"
    existing.write_bytes(b"earlier take")
    link = folder / "Host - Edited (2).wav"
    original = tmp_path / "Host.wav"
    original.write_bytes(b"original")
    link.symlink_to(original)
    request = files.Save(directory=str(folder))
    destination = storage.approved_destination(request)
    barrier = threading.Barrier(2, timeout=5)

    def save(number):
        output = tmp_path / f"{number}.wav"
        output.write_bytes(bytes([number]) * 1048622)
        item = SimpleNamespace(path=original, render=SimpleNamespace(output=output), check=barrier.wait)
        saved = Path(storage.save(item, destination, threading.Event()))
        assert saved.read_bytes() == output.read_bytes()
        return saved.name

    if not hard_links:
        def unsupported(*args, **kwargs):
            raise OSError(errno.ENOTSUP, "volume does not support links")

        monkeypatch.setattr(storage.os, "link", unsupported)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(save, [1, 2])) == {"Host - Edited (3).wav", "Host - Edited (4).wav"}
    assert original.read_bytes() == b"original" and link.is_symlink()
    assert existing.read_bytes() == b"earlier take"
    assert len(list(folder.iterdir())) == 4


@MEDIA
@pytest.mark.parametrize("when", ["queued", "copying"])
def test_save_refuses_replaced_directory_even_for_an_older_client(api, tmp_path, monkeypatch, when):
    from kakapo.studio.conversation.files import storage

    client, _, app = api
    source = _tone(tmp_path / "Original.wav")
    url = _start(client, [source])
    assert _wait(client, url)["state"] == "ready"
    folder = tmp_path / "Approved"
    moved = tmp_path / "Moved"
    folder.mkdir()

    def replace():
        folder.rename(moved)
        folder.mkdir()

    copy = storage._copy

    def during_copy(*args):
        copy(*args)
        replace()

    with app.state.files.worker:
        if when == "copying":
            monkeypatch.setattr(storage, "_copy", during_copy)
        posted = client.post(url + "/save", json=dict(directory=str(folder)))
        assert posted.status_code == 200 and posted.json()["state"] == "working"
        if when == "queued":
            replace()
    result = _wait(client, url)
    assert result["state"] == "failed" and "folder changed" in result["items"][0]["detail"]
    assert not list(folder.iterdir()) and not list(moved.iterdir())


def test_unattended_preview_expires_even_if_native_window_disappears(api, tmp_path, monkeypatch):
    from kakapo.studio.conversation.files import jobs

    monkeypatch.setattr(jobs, "EXPIRY", 0.25)
    client, _, app = api
    url = _start(client, [tmp_path / "missing.wav"])
    session = _wait(client, url)
    folder = Path(app.state.files.jobs[session["id"]].folder.name)
    deadline = time.monotonic() + 3
    while folder.exists() and time.monotonic() < deadline:
        time.sleep(0.025)
    assert not folder.exists()
    assert client.get(url).status_code == 404


@MEDIA
def test_cancel_terminates_and_joins_the_actual_decoder(api, tmp_path, monkeypatch):
    import threading

    client, _, app = api
    child_started = threading.Event()
    children = []
    popen = subprocess.Popen

    def realtime(command, **kwargs):
        # Read the test tone at playback speed to keep the actual decoder alive until cancellation.
        command.insert(command.index("-i"), "-re")
        process = popen(command, **kwargs)
        children.append(process)
        child_started.set()
        return process

    monkeypatch.setattr(subprocess, "Popen", realtime)
    url = _start(client, [_tone(tmp_path / "long.wav", seconds=8)])
    assert child_started.wait(timeout=3) and children[0].poll() is None
    result = _act(client, url, "cancel")
    assert result["state"] == "cancelled" and len(children) == 1
    assert children[0].poll() is not None
    assert not list(Path(app.state.files.jobs[result["id"]].folder.name).iterdir())


@MEDIA
def test_finder_uses_only_the_scoped_model_tool_and_never_exposes_paths(api, tmp_path, monkeypatch):
    from kakapo import llm
    from kakapo.studio.conversation.director import Director

    seen = []

    def decide(self, frame, schema):
        seen.append(frame)
        assert set(frame["tools"]) == {"plan"}
        assert set(frame["tools"]["plan"]["operations"]) == {"edit_files"}
        if len(seen) == 1:
            return dict(kind="tool", name="plan", arguments=dict(steps=[
                dict(op="edit_files", gain=3., target=-18.)]))
        assert frame["rejected"][-1]["nothing_ran"]
        return dict(kind="tool", name="plan", arguments=dict(steps=[
            dict(op="edit_files", clean=True, target=-18., audio="mp3")]))

    monkeypatch.setattr(llm, "assistant_label", lambda: "local")
    monkeypatch.setattr(Director, "assistant_turn", decide)
    client, _, _ = api
    paths = [_tone(tmp_path / "private-name.wav"), _encode(_tone(tmp_path / "private-two.wav"), "m4a")]
    originals = [p.read_bytes() for p in paths]
    url = _start(client, paths, "Get these ready for a consistent podcast release.")
    job = _wait(client, url)
    assert job["state"] == "ready" and len(seen) == 2, job
    assert "private-" not in str(seen) and str(tmp_path) not in str(seen)
    assert all(row["state"] == "ready" for row in job["items"])
    assert "MP3" in job["detail"] and "-18 LUFS" in job["detail"]
    assert [p.read_bytes() for p in paths] == originals and not list(tmp_path.glob("*.mp3"))


def test_without_a_chat_model_a_sentence_is_refused_and_nothing_starts(api, tmp_path, monkeypatch):
    from kakapo import llm

    monkeypatch.setattr(llm, "assistant_label", lambda: None)
    client, _, app = api
    reply = client.post(PREFIX + "/preview", json=dict(paths=[str(_tone(tmp_path / "a.wav"))], message="clean up"))
    assert reply.status_code == 400 and "need a chat model" in reply.text
    assert not app.state.files.jobs
