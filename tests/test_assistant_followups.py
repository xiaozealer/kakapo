"""A synthetic stereo timeline, disposable cache files and real assistant confirmations.

A scripted local model proposes the range edits. The safety checks are Studio's own:
samples outside the range survive, approval re-verifies the previewed audio and undo
refuses to restore a changed original.
"""
import io

import numpy as np
import pytest
import soundfile as sf

from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk  # noqa: F401


def _range(model, **step):
    queue, _ = model
    queue.extend([plan(dict(op="range", **step)), KEEP])


@pytest.mark.parametrize("fmt,subtype", [
    ("WAV", "PCM_32"), ("WAV", "DOUBLE"), ("WAV", "PCM_24"), ("MP3", "MPEG_LAYER_III"),
])
def test_range_preserves_decoded_stereo_samples_outside_the_trimmed_window(desk, model, fmt, subtype):
    if not sf.check_format(fmt, subtype):
        pytest.skip(f"No local encoder for {subtype}")
    data = np.random.default_rng(211).uniform(-.25, .25, (117000, 2))
    raw = io.BytesIO()
    sf.write(raw, data, 24000, format=fmt, subtype=subtype)
    store = desk.store
    key = store.artifacts.put_bytes(raw.getvalue(), fmt.lower())
    project, clip = store.attach_media(desk.p.id, "Tape." + fmt.lower(), key)
    clip.trim = {"start_s": .25, "end_s": 4.5}
    store.save(project)
    before = stamp(desk)
    source, sr = sf.read(store.recording_path(key), dtype="float64")
    _range(model, effect="level", gain_db=-2)
    draft = ask(desk, "Lower the selection by 2 dB", clip=clip.id, direct=True, rangeStart=.5, rangeEnd=3.)
    assert "lossless WAV" in draft["detail"] and stamp(desk) == before
    applied = act(desk, draft)
    saved = store.load(project.id).clip(clip.id)
    output = store.recording_path(saved.take)
    assert saved.trim == clip.trim and key in saved.takes and sf.info(output).format == "WAV"
    assert store.recording_path(key).read_bytes() == raw.getvalue()
    updated, rate = sf.read(output, dtype="float64")
    assert rate == sr and updated.shape == source.shape
    start, end = round(.75 * sr), round(3.25 * sr)
    np.testing.assert_array_equal(updated[:start], source[:start])
    np.testing.assert_array_equal(updated[end:], source[end:])
    np.testing.assert_allclose(updated[start+200:end-200], source[start+200:end-200] * 10 ** (-2 / 20), atol=1e-7)
    act(desk, applied, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("damage", ["source", "preview"])
def test_the_approved_recording_and_replacement_must_still_match_the_preview(desk, model, damage):
    before = stamp(desk)
    _range(model, effect="level", gain_db=-2)
    draft = ask(desk, "Lower the selection by 2 dB", direct=True, rangeStart=.5, rangeEnd=1.)
    operation = "range_edit"
    assets = desk.store.artifacts
    key = next(k for k in assets.keys() if assets.record(k).get("op") == operation)
    if damage == "source":
        key = desk.p.clip("c1").take
    # Replace the bytes with another *playable* file, leaving all IDs intact.
    desk.store.recording_path(key).write_bytes(desk.store.recording_path(desk.p.clip("c3").take).read_bytes())
    assert "changed" in act(desk, draft, status=409)["detail"]
    assert stamp(desk) == before


def test_undo_refuses_to_restore_a_changed_original(desk, model):
    _range(model, effect="out")
    draft = ask(desk, "Fade out", direct=True, rangeStart=.5, rangeEnd=1.)
    approved = act(desk, draft)
    current = stamp(desk)
    desk.store.recording_path(desk.p.clip("c1").take).write_bytes(b"not the original audio")
    assert "changed" in act(desk, approved, undo=True, status=409)["detail"]
    assert stamp(desk) == current
