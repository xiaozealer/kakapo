"""Parity of long-form review blocks and the editor's ordinary export mixer."""

import io
import math
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.reviewer import mix_stream

BLOCK = mix_stream.BLOCK


def put(store, samples, rate):
    data = io.BytesIO()
    sf.write(data, samples, rate, format="WAV", subtype="FLOAT")
    return store.artifacts.put_bytes(data.getvalue(), "wav")


def fixture(tmp_path, src_rate, rate, channels):
    store = ProjectStore(tmp_path)
    project = store.create("Comparison", sample_rate=rate, channels=channels)
    _, track = store.add_track(project.id, "Narration", layout="flow")
    _, music = store.add_track(project.id, "Score", "music")
    _, effect = store.add_track(project.id, "Doors", "effects")
    rng = np.random.default_rng(12)
    size = round((3 * BLOCK + 7387) * src_rate / rate)
    take = put(store, rng.normal(0, 0.18, (size, 2)), src_rate)
    second = put(store, rng.normal(0, 0.09, (size // 2, 1)), src_rate)
    _, line = store.add_clip(project.id, track.id, [take, second], gap_s=0.1234)
    _, bed = store.add_clip(project.id, music.id, [second], start_s=1)
    _, hit = store.add_clip(project.id, effect.id, [second], start_s=0)
    project = store.load(project.id)
    first = project.clip(line.id)
    first.pan = 0.55
    first.trim = dict(start_s=0.03213, end_s=(size - 301) / src_rate, fade_out_s=1.3741)
    project.track(track.id).gain_db = 2.75
    project.track(track.id).extra[LOCKED] = "Keep this narration."
    project.clip(bed.id).pan = -0.84
    project.clip(bed.id).gain_db = -5.4
    project.clip(bed.id).placement = dict(anchor=line.id, offset_s=0.23513)
    project.clip(hit.id).gain_db = 0.59
    return project, store.artifacts


def compare(tmp_path, project, artifacts):
    raw = mixdown.mix(project, artifacts, apply_limit=False)
    before = np.concatenate(list(mix_stream.Timeline(project, artifacts).blocks()))
    np.testing.assert_array_equal(before, raw.audio)
    expected = mixdown.mix(project, artifacts)
    sf.write(tmp_path / "expected.wav", expected.audio, project.sample_rate, subtype="PCM_24")
    path = tmp_path / "actual.wav"
    peak, seconds = mix_stream.render(project, artifacts, path)
    assert peak == expected.peak_before_limit and seconds == expected.duration_s
    assert sf.info(path).subtype == "PCM_24"
    assert path.read_bytes() == (tmp_path / "expected.wav").read_bytes()


@pytest.mark.parametrize("src_rate,rate,channels", [
    (24000, 24000, 1), (44100, 44100, 2), (48000, 44100, 2),
    (24000, 48000, 2), (16000, 24000, 1), (44100, 8000, 1),
])
@pytest.mark.parametrize("linear", [True, False])
def test_same_and_mixed_rates_match_pcm24_export(tmp_path, src_rate, rate, channels, linear, monkeypatch):
    if linear:
        monkeypatch.setattr(mixdown, "soxr", None)
    elif mixdown.soxr is None:
        pytest.skip("optional soxr not installed")
    compare(tmp_path, *fixture(tmp_path, src_rate, rate, channels))


@pytest.mark.parametrize("src_rate", [24000, 48000])
def test_half_frame_ending_matches_export_and_one_frame_seek(tmp_path, src_rate):
    if mixdown.soxr is None:
        pytest.skip("optional soxr not installed")
    store = ProjectStore(tmp_path)
    project = store.create("Loop ending", sample_rate=44100)
    _, track = store.add_track(project.id, "Score", "music")
    # Both conversions end at 230422.5 output frames. SOXR may round down.
    data = np.full((round(5.225 * src_rate), 2), 0.15, dtype=np.float32)
    project, _ = store.add_clip(project.id, track.id, [put(store, data, src_rate)])
    compare(tmp_path, project, store.artifacts)
    stream = mix_stream.Timeline(project, store.artifacts)
    assert stream.frames == 230423
    tail, = stream.blocks(start=stream.frames - 1)
    np.testing.assert_array_equal(tail, mixdown.mix(project, store.artifacts).audio[-1:])


@pytest.mark.parametrize("delta", [-2, -1, 1, 2])
def test_stream_only_corrects_one_terminal_frame(monkeypatch, delta):
    # Cover both signs independently of the installed SOXR version.
    expected = 74
    output = np.arange((expected + delta) * 2, dtype=np.float32).reshape(-1, 2)
    converter = SimpleNamespace(resample_chunk=lambda x, last: output)
    monkeypatch.setattr(mixdown, "soxr", SimpleNamespace(ResampleStream=lambda *a, **kw: converter))
    file = io.BytesIO()
    sf.write(file, np.zeros((40, 2)), 24000, format="WAV")
    file.seek(0)
    with sf.SoundFile(file) as audio:
        def read(first, stop):
            return np.concatenate(list(mix_stream._converted(audio, 0, 40, 0, 44100, expected, first, stop)))

        if abs(delta) > 1:
            with pytest.raises(ProjectError, match="resampled length"):
                read(0, expected)
            return
        corrected = np.zeros((expected, 2), dtype=np.float32)
        corrected[:len(output)] = output[:expected]
        np.testing.assert_array_equal(read(0, expected), corrected)
        np.testing.assert_array_equal(read(expected - 1, expected), corrected[-1:])
        np.testing.assert_array_equal(read(8, 24), corrected[8:24])


def test_limiter_sees_across_both_block_edges_and_clip_boundaries(tmp_path):
    rate = 44100
    store = ProjectStore(tmp_path)
    project = store.create("Impulses", sample_rate=rate, channels=2)
    _, track = store.add_track(project.id, "Foley", "effects", layout="flow")
    for i in range(3):
        data = np.full((BLOCK, 2), 0.37)
        data[-(i + 1), 0] = 1.9 + i
        data[i, 1] = -1.2 - i
        project, _ = store.add_clip(project.id, track.id, [put(store, data, rate)])
    expected = mixdown.mix(project, store.artifacts).audio
    assert expected[BLOCK + 42, 0] < 0.36 and expected[2 * BLOCK - 17, 1] < 0.36
    compare(tmp_path, project, store.artifacts)


def test_muted_and_solo_tracks_keep_project_length_and_anchor_placement(tmp_path):
    project, artifacts = fixture(tmp_path, 24000, 24000, 2)
    narration, music, effects = project.tracks
    music.solo = effects.solo = True
    effects.mute = True
    assert not narration.solo
    compare(tmp_path, project, artifacts)


def test_render_never_reads_an_episode_at_once(tmp_path, monkeypatch):
    project, artifacts = fixture(tmp_path, 48000, 24000, 2)
    original = sf.SoundFile.read
    requests = []

    def read(file, frames=-1, *args, **kwargs):
        requests.append(frames)
        return original(file, frames, *args, **kwargs)

    monkeypatch.setattr(sf.SoundFile, "read", read)
    mix_stream.render(project, artifacts, tmp_path / "output.wav")
    assert len(requests) > 5 and 0 < min(requests) <= max(requests) <= BLOCK


def test_render_rejects_oversize_missing_and_invalid_without_overwriting(tmp_path):
    project, artifacts = fixture(tmp_path, 24000, 24000, 2)
    path = tmp_path / "output.wav"
    path.write_bytes(b"existing")
    with pytest.raises(ProjectError):
        mix_stream.render(project, artifacts, path)
    assert path.read_bytes() == b"existing"
    path.unlink()
    project.clip("c3").placement = dict(start_s=40000)
    with pytest.raises(ProjectError, match="large"):
        mix_stream.render(project, artifacts, path)
    assert not path.exists()
    project.clip("c3").placement = dict(start_s=0)
    project.clip("c3").takes = [put(ProjectStore(tmp_path), np.full(1000, math.nan), 24000)]
    with pytest.raises(ProjectError):
        mix_stream.render(project, artifacts, path)
    assert not path.exists()
    project.clip("c3").takes.clear()
    with pytest.raises(ProjectError):
        mix_stream.render(project, artifacts, path)
    assert not path.exists()


@pytest.mark.parametrize("rate,source_rate,linear", [(24000, 24000, False), (16000, 24000, False), (16000, 22050, True)])
def test_short_auditions_match_the_limited_export_at_both_edges(tmp_path, monkeypatch, rate, source_rate, linear):
    if linear:
        monkeypatch.setattr(mixdown, "soxr", None)
    project, artifacts = fixture(tmp_path, source_rate, rate, 2)
    mix = mixdown.mix(project, artifacts)
    path = tmp_path / "full.wav"
    sf.write(path, mix.audio, rate, subtype="PCM_24")
    for at in (0, 3.72, mix.duration_s - 1, mix.duration_s):
        expected = io.BytesIO()
        start = max(0, round((at - 2) * rate))
        samples = sf.read(path, start=start, frames=rate * 8, dtype="float32")[0]
        sf.write(expected, samples, rate, format="WAV", subtype="PCM_16")
        assert mix_stream.excerpt(project, artifacts, at) == expected.getvalue()
    for bad in (float("nan"), True, -1, "2", mix.duration_s + 1):
        with pytest.raises(ProjectError):
            mix_stream.excerpt(project, artifacts, bad)


def test_audition_seeks_into_a_long_recording_without_rendering_preceding_clips(tmp_path, monkeypatch):
    rate = 24000
    store = ProjectStore(tmp_path)
    project = store.create("A long conversation", sample_rate=rate, channels=1)
    _, track = store.add_track(project.id, "Speech")
    key = put(store, np.full(rate * 20, 0.3), rate)
    store.add_clip(project.id, track.id, [key], start_s=0)
    project, _ = store.add_clip(project.id, track.id, [key], start_s=5350)
    read = sf.SoundFile.read
    reads = []

    def traced(file, frames=-1, *args, **kwargs):
        if isinstance(file.name, str):
            reads.append((file.tell(), frames))
        return read(file, frames, *args, **kwargs)

    monkeypatch.setattr(sf.SoundFile, "read", traced)
    result = mix_stream.excerpt(project, store.artifacts, 5362)
    assert sf.info(io.BytesIO(result)).duration == 8
    assert reads[0][0] > rate * 9.9
    assert sum(n for _, n in reads) < rate * 8.1
