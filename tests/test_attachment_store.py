"""Reference uploads pin current content in a disposable Studio, never edit it."""
import shutil
import subprocess

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.studio.conversation import attachments
from kakapo.tts import banks
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_conversation import stamp
from tests.test_projects_api import wav_bytes

URL = "/api/assistant/attachments"
MEDIA = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")


@pytest.fixture(autouse=True)
def cleanup(desk):
    yield
    desk.service.attachments.close()


def upload(desk, name, data):
    return desk.client.post(URL, files={"file": (name, data)})


def pin(desk, **payload):
    result = desk.client.post(URL + "/reference", json=payload)
    assert result.status_code == 200, result.text
    return result.json()


def test_order_private_copies_detach_and_close(desk):
    registry = desk.service.attachments
    text = '第一段\nA second line'
    before = stamp(desk)
    first = upload(desk, "../secret/notes.txt", text.encode("utf-8-sig")).json()
    second = upload(desk, "notes.txt", b"A").json()
    assert "secret" not in str(first) and text not in str(first) and "path" not in first
    assert first["name"] == "notes.txt" and first["id"] != second["id"]
    a, b = registry.resolve([second["id"], first["id"]])
    assert a.text == "A" and b.text == text == b.path.read_text(encoding="utf-8")
    assert a.path.parent != b.path.parent and b.digest == sha256_file(b.path)
    for ids in ([a.id, a.id], ["other"], [a.id, "unknown"]):
        with pytest.raises(ProjectError):
            registry.resolve(ids)
    assert desk.client.delete(f"{URL}/{a.id}").is_success
    assert not a.path.exists() and b.path.exists()
    with pytest.raises(ProjectError):
        registry.resolve([a.id])
    assert stamp(desk) == before
    registry.close()
    assert not b.path.exists()


@MEDIA
@pytest.mark.parametrize("ext", ["wav", "mp3", "m4a", "mp4"])
def test_import_local_audio_is_readable(desk, tmp_path, ext):
    data = wav_bytes(.5, sr=24000)
    if ext != "wav":
        dest = tmp_path / ("source." + ext)
        movie = ["-f", "lavfi", "-i", "color=c=red:s=16x16:d=0.5", "-c:v", "mpeg4"] if ext == "mp4" else []
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", *movie, str(dest)], input=data, check=True)
        data = dest.read_bytes()
    response = upload(desk, "Preview." + ext.upper(), data)
    assert response.status_code == 200, response.text
    item, = desk.service.attachments.resolve([response.json()["id"]])
    assert item.kind == ("video" if ext == "mp4" else "audio")
    assert item.duration_s == pytest.approx(.5, abs=.07)
    assert item.path.suffix == ".wav" and sf.info(item.path).duration == item.duration_s
    assert list(item.path.parent.iterdir()) == [item.path]


@pytest.mark.parametrize(("name", "data"), [
    ("a.md", b"\x00hidden"), ("b.srt", b"\xff\xfe"), ("bad.txt", b""), ("bad.vtt", b" "),
    ("clip.m3u", b"file:///tmp/secret"), ("a.exe", b"no"), ("foo.bat", b"no"),
])
def test_invalid_attachments_are_never_published(desk, name, data):
    res = upload(desk, name, data)
    assert res.status_code == 422 and "secret" not in res.text
    assert not desk.service.attachments._items


@MEDIA
def test_renamed_playlist_cannot_open_another_file(desk, tmp_path):
    wav = tmp_path / "elsewhere.wav"
    wav.write_bytes(wav_bytes())
    r = upload(desk, "music.mp3", f"#EXTM3U\n{wav}\n".encode())
    assert r.status_code == 422 and str(tmp_path) not in r.text


def test_quota_tamper_expiry_and_early_stream_limit(desk, monkeypatch):
    registry = desk.service.attachments
    monkeypatch.setattr(attachments, "MAX_UPLOAD", 100)
    assert upload(desk, "big.txt", b"a" * 70000).status_code == 413
    monkeypatch.setattr(attachments, "MAX_TOTAL", 6)
    existing = upload(desk, "a.txt", b"hello").json()
    assert upload(desk, "b.txt", b"hi").status_code == 422
    item, = registry.resolve([existing["id"]])
    item.path.write_bytes(b"other")
    with pytest.raises(ProjectError):
        registry.resolve([item.id])
    registry.remove(item.id)
    monkeypatch.setattr(attachments, "IDLE_SECONDS", .1)
    current = upload(desk, "c.txt", b"ok").json()
    snapshot, = registry.resolve([current["id"]])
    later = attachments.time.monotonic() + 1
    monkeypatch.setattr(attachments.time, "monotonic", lambda: later)
    with pytest.raises(ProjectError):
        registry.resolve([snapshot.id])
    assert not snapshot.path.exists()


def test_clip_selection_is_relative_to_trim_and_never_edits_timeline(desk):
    clip = desk.p.clip("c1")
    clip.payload["voice"] = {"name": "Host"}
    desk.store.save(desk.p)
    before = stamp(desk)
    pick = dict(project=desk.p.id, clip="c1")
    full = pin(desk, **pick)
    piece = pin(desk, **pick, rangeStart=.25, rangeEnd=.75)
    registry = desk.service.attachments
    whole, section = registry.resolve([full["id"], piece["id"]])
    assert whole.text == "A reference" and not section.text
    assert section.kind == "clip" and section.source_take == clip.take and section.voice == "Host"
    assert (section.source_start_s, section.source_end_s) == (.85, 1.35)
    wav, sr = sf.read(desk.store.recording_path(clip.take))
    np.testing.assert_array_equal(sf.read(section.path)[0], wav[round(.85 * sr):round(1.35 * sr)])
    assert stamp(desk) == before
    for bad in [dict(rangeStart=0), dict(rangeStart=.5, rangeEnd=.1), dict(rangeStart=0, rangeEnd=4.5),
                dict(rangeStart=0, rangeEnd=0), dict(voice="Guest"), dict(path="secret.wav")]:
        assert desk.client.post(URL + "/reference", json={**pick, **bad}).status_code == 422


def test_book_line_and_voice_are_read_only_and_voice_rights_checked_again(desk, studio, tmp_path):
    engine = studio.workflow.engine
    engine.bank = {"Host": [dict(id="a", audio="studio/cache/sp_sample_1_0.wav", text="Spoken words")]}
    engine.pick_ref = lambda voice: engine.bank[voice][0]
    assert desk.client.get(URL + "/voices").json() == {"voices": ["Host"]}
    line = pin(desk, book=studio.context["book"], chapter=1, line=2)
    voice = pin(desk, voice="Host")
    row, ref = desk.service.attachments.resolve([line["id"], voice["id"]])
    assert row.kind == "line" and row.text == "Is anyone here? 1"
    assert ref.voice == "Host" and ref.bank == engine.bank_name and ref.basis == "unknown"
    assert ref.text == "Spoken words" and ref.ref_id == "a" and ref.ref_digest == sha256_file(tmp_path / engine.bank["Host"][0]["audio"])
    banks.write_meta(tmp_path, engine.bank_name, {"rights": {"Host": {"basis": "mine"}}})
    with pytest.raises(ProjectError):
        desk.service.attachments.resolve([voice["id"]])
    engine.bank["Host"][0]["audio"] = "../../outside.wav"
    assert desk.client.post(URL + "/reference", json={"voice": "Host"}).status_code == 422
