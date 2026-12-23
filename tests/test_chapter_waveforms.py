"""The chapter strip loads real, versioned line envelopes only as they come into view."""

from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.studio import chapter_waveforms as waves


def write_audio(path):
    samples = np.zeros((16000, 2))
    samples[1000:8000, 1] = -0.6
    samples[8000:, 0] = 0.8
    sf.write(path, samples, 16000, subtype="FLOAT", format="WAV")


def offer(view, name="line.wav", duration=1, audio=True):
    layout = view.offer({"lines": [dict(path=name, dur_s=duration, audio=audio)]})
    return layout["lines"][0].get("wave")


def test_lazy_bounded_peaks_are_versioned_and_leave_no_files(monkeypatch, tmp_path):
    source = tmp_path / "line.wav"
    write_audio(source)
    view = waves.ChapterWaves(tmp_path)
    measure = Mock(wraps=waves.mixdown.peaks)
    monkeypatch.setattr(waves.mixdown, "peaks", measure)
    key = offer(view)
    assert len(key) == 32 and offer(view) == key and not measure.called
    values = view.read([key, key])
    assert list(values) == [key]
    bins = values[key]
    assert len(bins) == 256 and bins[0] == 0 and bins[100] == 153 and bins[-1] == 204
    assert view.read([key]) == values and measure.call_count == 1
    assert list(tmp_path.iterdir()) == [source]
    sf.write(source, np.zeros(16000), 16000)
    assert view.read([key]) == {}
    replacement = offer(view)
    assert key != replacement
    assert view.read([replacement])[replacement] == [0] * 256


def test_expired_foreign_and_replaced_sources_cannot_be_read(monkeypatch, tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    source = root / "line.wav"
    write_audio(source)
    write_audio(root / "again.wav")
    write_audio(root / "private.txt")
    outside = tmp_path / "elsewhere.wav"
    write_audio(outside)
    monkeypatch.setattr(waves, "MAX_HANDLES", 1)
    view = waves.ChapterWaves(root)
    assert not offer(view, "../elsewhere.wav")
    assert not offer(view, "private.txt")
    assert not offer(view, audio=False)
    assert not offer(view, duration=125)
    old = offer(view)
    key = offer(view, "again.wav")
    assert view.read([old]) == {}
    assert waves.ChapterWaves(root).read([key]) == {}
    source.unlink()
    source.symlink_to(outside)
    assert not offer(view)
    (root / "again.wav").unlink()
    (root / "again.wav").symlink_to(outside)
    assert not view.read([key])
    for bad in (None, "line.wav", [1], [key] * 17):
        with pytest.raises(ProjectError):
            view.read(bad)


def test_own_timeline_offers_only_playable_lines_and_accepts_opaque_ids(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from kakapo.studio.chapter_strip_api import make_router

    app = fastapi.FastAPI()
    app.include_router(make_router(tmp_path))
    write_audio(tmp_path / "line.wav")
    with TestClient(app) as client:
        payload = {"lines": [dict(text="Listen.", res={"path": "line.wav"}), dict(text="Next line.")]}
        result = client.post("/api/own/timeline", json=payload)
        first, missing = result.json()["lines"]
        assert first["wave"] and "wave" not in missing and missing["estimated"]
        route = "/api/timeline/waveforms"
        reply = client.post(route, json={"ids": [first["wave"], "a" * 32]})
        assert list(reply.json()) == [first["wave"]]
        assert client.post(route, json={"ids": ["line.wav"]}).status_code == 400
