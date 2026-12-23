"""Speaker-region gain helpers shared by the layer tool tests, which build speaker-labelled clips."""
from __future__ import annotations

import io
import math

import numpy as np
import soundfile as sf

from kakapo.project.artifacts import sha256_file
from kakapo.reviewer.recordings import level_difference
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_conversation import desk as desk  # noqa: F401

RATE = 24000


def prepare(desk, guest="Guest", host="Host", *, subtype="PCM_16", peak=.07, secs=5):
    project = desk.store.load(desk.p.id)
    clip = project.clip("c1")
    clock = np.arange(RATE * secs, dtype="float64") / RATE
    samples = peak * np.column_stack([np.cos(371 * clock), np.sin(113 * clock)])
    data = io.BytesIO()
    sf.write(data, samples, RATE, format="WAV", subtype=subtype)
    key = desk.store.artifacts.put_bytes(data.getvalue(), "wav")
    clip.takes = [key]
    clip.gain_db = -3.5
    project.track(clip.track).gain_db = 1.5
    # Original recording coordinates. The clip is trimmed to [0.6, 4.7).
    # A labelled overlap, an unlabelled interruption, and an I/O block edge.
    turns = [(0., .4, guest), (.42, 1.2, host), (1., 2., guest),
             (1.8, 3.6, guest), (2., 2.4, None), (3.6, 4., host), (4.2, 4.9, guest)]
    rows = [dict(id=str(i), start=a, end=b, speaker=s, text=f"Words {i}") for i, (a, b, s) in enumerate(turns)]
    clip.checks["transcript"] = dict(take=key, lang="en", segments=rows)
    return desk.store.save(project)


def check_change(desk, original, gain, spans=((1.2, 2.), (2.4, 3.6), (4.2, 4.7))):
    project = desk.store.load(desk.p.id)
    old, new = original.clip("c1"), project.clip("c1")
    assert project.tracks == original.tracks
    for cid in ("c2", "c3"):
        assert original.clip(cid) == project.clip(cid)
    assert new.trim == old.trim and new.placement == old.placement
    assert (new.gain_db, new.pan) == (old.gain_db, old.pan)
    assert new.take != old.take and old.take in new.takes
    assert new.checks["transcript_history"][old.take] == old.checks["transcript"]
    transcript = new.checks["transcript"]
    assert transcript["take"] == new.take and transcript["segments"] == old.checks["transcript"]["segments"]
    assert transcript["derived_from"] == dict(take=old.take, op="speaker_level", timing="unchanged")
    record = desk.store.artifacts.record(new.take)
    assert record["op"] == "speaker_level" and record["inputs"] == [old.take]
    assert record["licence"] == desk.store.artifacts.record(old.take)["licence"]
    assert record["args"]["gain_db"] == gain and record["args"]["training_allowed"] is False
    paths = [desk.store.recording_path(c.take) for c in (old, new)]
    assert sha256_file(paths[0]) == old.take and sha256_file(paths[1]) == new.take
    assert level_difference(*paths, record["args"]) == math.inf
    data, rate = sf.read(paths[0])
    updated, rate2 = sf.read(paths[1])
    assert rate == rate2 == RATE and data.shape == updated.shape
    untouched = np.ones(len(data), dtype=bool)
    for a, b in spans:
        start, stop = round(a * rate), round(b * rate)
        untouched[start + 1:stop - 1] = False  # both endpoints are dry
        np.testing.assert_allclose(updated[start + 1200:stop - 1200], data[start + 1200:stop - 1200] * 10 ** (gain / 20), atol=1e-7)
    assert np.array_equal(data[untouched], updated[untouched])
    return record
