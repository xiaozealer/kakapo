"""A range edit stays inside the selected waveform range. Studio enforces it for any proposal."""
import numpy as np
import pytest
import soundfile as sf

from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk  # noqa: F401


@pytest.mark.parametrize("step", [
    dict(effect="level", gain_db=-3), dict(effect="mute"), dict(effect="out"), dict(effect="in"),
])
def test_waveform_range_never_changes_audio_outside_it(desk, model, step):
    queue, _ = model
    queue.extend([plan(dict(op="range", **step)), KEEP])
    original = desk.store.load(desk.p.id)
    before = stamp(desk)
    draft = ask(desk, "Change this part", direct=True, rangeStart=1.25, rangeEnd=3.5)
    assert draft["action"] == "range-edit" and len(draft["audio"]) == 2 and stamp(desk) == before, draft
    subject, = draft["subjects"]
    assert (subject["kind"], subject["id"]) == ("clip", "c1")
    receipt = act(desk, draft)
    saved = desk.store.load(desk.p.id)
    assert saved.tracks == original.tracks and saved.clip("c1").trim == original.clip("c1").trim
    assert saved.clip("c2") == original.clip("c2") and saved.clip("c3") == original.clip("c3")
    source, rate = sf.read(desk.store.recording_path(original.clip("c1").take))
    output, out_rate = sf.read(desk.store.recording_path(saved.clip("c1").take))
    assert rate == out_rate and source.shape == output.shape
    a, b = round((.6 + 1.25) * rate), round((.6 + 3.5) * rate)
    assert np.array_equal(source[:a], output[:a]) and np.array_equal(source[b:], output[b:])
    assert np.linalg.norm(output[a:b]) < np.linalg.norm(source[a:b])
    act(desk, receipt, undo=True)
    assert stamp(desk) == before
