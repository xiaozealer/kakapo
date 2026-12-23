"""Seekable chat auditions use the ordinary mixer, including both limiter handles."""
import asyncio
import io
import wave

import numpy as np
import pytest
import soundfile as sf
from starlette.responses import StreamingResponse

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer.mix_stream import BLOCK
from kakapo.studio.conversation import mix_audio, preview

RATE = 16000


def put(store, data, rate=RATE):
    buf = io.BytesIO()
    sf.write(buf, data, rate, format="WAV", subtype="FLOAT")
    return store.artifacts.put_bytes(buf.getvalue(), "wav")


def read(response):
    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])

    body = asyncio.run(collect()) if isinstance(response, StreamingResponse) else response.body
    assert len(body) == int(response.headers["content-length"])
    return body


def chapter(tmp_path, channels=2):
    store = ProjectStore(tmp_path)
    project = store.create("Chapter", sample_rate=RATE, channels=channels)
    _, speech = store.add_track(project.id, "Speech")
    _, score = store.add_track(project.id, "Score", "music")
    voice = np.full(RATE * 10, 0.24, np.float32)
    voice[BLOCK - 1], voice[BLOCK + 2] = 2., -2.
    _, line = store.add_clip(project.id, speech.id, [put(store, voice)])
    bed = np.random.default_rng(12).normal(0, .08, (24000 * 6, 2))
    project, layer = store.add_clip(project.id, score.id, [put(store, bed, 24000)], start_s=2.)
    project.clip(line.id).pan = .5
    project.clip(layer.id).trim = dict(start_s=.5, fade_out_s=.4)
    project.track(score.id).gain_db = -2.
    return project, store.artifacts


@pytest.mark.parametrize("channels", [1, 2])
def test_full_wav_and_unaligned_ranges_match_preview(tmp_path, channels):
    project, assets = chapter(tmp_path, channels)
    track = mix_audio.Track(project, assets)
    full = track.response(None)
    assert full.status_code == 200 and full.headers["content-type"] == "audio/wav"
    assert full.headers["accept-ranges"] == "bytes" and "no-store" in full.headers["cache-control"]
    wav = read(full)
    with wave.open(io.BytesIO(wav)) as audio:
        assert audio.getnchannels() == channels and audio.getsampwidth() == 2
        assert audio.getframerate() == RATE and audio.getnframes() / RATE == track.duration == 10.
    samples = np.frombuffer(wav[44:], "<i2")
    reference = sf.read(io.BytesIO(preview.sample(project, assets)), dtype="int16")[0]
    np.testing.assert_allclose(samples, reference.ravel(), atol=1, rtol=0)
    assert np.abs(samples).max() <= mixdown.CEILING * 32768 + 1
    # Both sides of an over-ceiling peak, inside the limiter's look-around.
    edge = 44 + BLOCK * 2 * channels
    for request, first, stop in [
        ("0-1", 0, 2), ("39-52", 39, 53), ("45-45", 45, 46),
        (f"{edge - 177}-{edge - 12}", edge - 177, edge - 11),
        (f"{edge + 27}-{edge + 135}", edge + 27, edge + 136),
        ("71511-439151", 71511, min(439152, len(wav))),
        ("131053-", 131053, len(wav)), ("-33", len(wav) - 33, len(wav)),
    ]:
        response = track.response("bytes=" + request)
        assert response.status_code == 206
        assert response.headers["content-range"] == f"bytes {first}-{stop - 1}/{len(wav)}"
        assert read(response) == wav[first:stop]


def test_solo_and_overlapping_requests_have_independent_clocks(tmp_path):
    project, assets = chapter(tmp_path)
    selected = {project.tracks[1].id}
    track = mix_audio.Track(project, assets, selected=selected)
    reference = preview.sample(project, assets, selected=selected)
    assert track.duration == 10. and not any(reference[44:44 + RATE * 2 * 4])

    async def overlap():
        full = track.response(None).body_iterator
        head = await anext(full) + await anext(full)
        seek = track.response("bytes=200001-250003").body_iterator
        part = b"".join([chunk async for chunk in seek])
        rest = b"".join([chunk async for chunk in full])
        return head + rest, part

    actual, part = asyncio.run(overlap())
    assert part == actual[200001:250004]
    np.testing.assert_allclose(np.frombuffer(actual[44:], "<i2"), np.frombuffer(reference[44:], "<i2"), atol=1)


def test_long_chapter_seeks_without_reading_preceding_audio(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    project = store.create("Long chapter", sample_rate=RATE, channels=1)
    _, speech = store.add_track(project.id, "Speech")
    key = put(store, np.full(RATE * 10, .25))
    store.add_clip(project.id, speech.id, [key])
    project, _ = store.add_clip(project.id, speech.id, [key], start_s=5350.)
    reads = []
    original = sf.SoundFile.read

    def trace(file, frames=-1, *args, **kwargs):
        reads.append((file.tell(), frames))
        return original(file, frames, *args, **kwargs)

    monkeypatch.setattr(sf.SoundFile, "read", trace)
    track = mix_audio.Track(project, store.artifacts)
    assert track.duration == 5360.
    size = 44 + 5360 * RATE * 2
    probe = track.response("bytes=0-1")
    assert read(probe) == b"RI" and probe.headers["content-range"] == f"bytes 0-1/{size}"
    assert reads == []
    first = 44 + 5357 * RATE * 2
    assert read(track.response(f"bytes={first + 1}-{first + 10}")) == b"\x20\x00" * 5
    assert reads[0][0] > 6.9 * RATE and sum(n for _, n in reads) < RATE * .03


def test_invalid_ranges_and_stale_media_do_not_stream(tmp_path):
    project, assets = chapter(tmp_path)
    track = mix_audio.Track(project, assets)
    size = 44 + RATE * 4 * 10
    for value in ["bytes=-", "bytes=-0", "bytes=4-2", "bytes=0-2,4-5", "bytes=a-b", f"bytes={size}-", "items=0-2"]:
        result = track.response(value)
        assert result.status_code == 416 and result.headers["content-range"] == f"bytes */{size}"
        assert read(result) == b""
    path = assets.path(project.clip(project.tracks[0].clips[0]).take)
    replacement = tmp_path / "replacement.wav"
    sf.write(replacement, np.zeros(10 * RATE), RATE, subtype="FLOAT")
    in_flight = track.response("bytes=44-77")
    replacement.replace(path)
    with pytest.raises(ProjectError, match="changed"):
        read(in_flight)
    assert track.response("bytes=0-1").status_code == 410
    path.unlink()
    assert track.response(None).status_code == 410
    with pytest.raises(ProjectError):
        mix_audio.Track(project, assets)


def test_refuse_riff_overflow_without_rendering(tmp_path):
    project, assets = chapter(tmp_path)
    project.clip(project.tracks[0].clips[0]).placement = {"start_s": 70000.}
    with pytest.raises(ProjectError, match="too large"):
        mix_audio.Track(project, assets)
