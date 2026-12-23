"""Assistant approvals run the actual local edits against a disposable timeline and real audio."""
import io
import shutil
import time
from collections import deque
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.artifacts import sha256_file
from kakapo.studio import conversation
from kakapo.studio.conversation import preview
from kakapo.studio.conversation.director import Director
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_projects_api import wav_bytes


@pytest.fixture
def desk(studio, monkeypatch):
    monkeypatch.delenv("KAKAPO_FILES_TOKEN", raising=False)
    monkeypatch.setattr(Director, "available", property(lambda self: False))
    app = FastAPI()
    store = studio.workflow.plans.store
    p = store.create("Corrections desk")
    for index, (label, role) in enumerate([("Interview", "dialogue"), ("Theme", "music"), ("Room tone", "effects")]):
        key = store.artifacts.put_bytes(wav_bytes(5, sr=24000, ch=2, freq=244 + index * 50, amp=.05), "wav")
        p, c = store.attach_media(p.id, label + ".wav", key)
        track = p.track(c.track)
        track.kind = role
        if index == 0:
            c.trim = {"start_s": .6, "end_s": 4.7, "fade_out_s": .3}
            c.placement["start_s"] = 1.125
            c.checks["transcript"] = dict(take=key, text="A reference")
            c.pan = -.2
        elif index == 2:
            track.extra["layer"] = "ambience"
        store.save(p)
    studio.workflow.plans.refresh = lambda: None
    studio.workflow.plans.artifacts = store.artifacts
    studio.workflow.plans.registry = SimpleNamespace(plugins=lambda: [])
    service = conversation.mount(app, studio.workflow, studio.url_of, models=(None, None), voices=(None, None), books=(None, None))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, p=p, store=store, service=service)
    service.turns.close()


def ask(desk, message, *, clip="c1", previous=None, status=200, **kwargs):
    context = {"workspace": "timeline", "project": desk.p.id, "clip": clip, **kwargs}
    payload = {"context": context, "message": message, "previous": previous and previous["turn"]}
    r = desk.client.post("/api/assistant", json=payload)
    assert r.status_code == status, r.text
    return r.json()


def act(desk, reply, *, undo=False, status=200):
    action = "undo" if undo else "confirm"
    r = desk.client.post("/api/assistant/" + action, json=dict(token=reply["undo" if undo else "token"]))
    start = time.monotonic()
    while r.is_success and r.json().get("job"):
        assert time.monotonic() - start < 20
        time.sleep(.02)
        r = desk.client.get("/api/assistant/jobs/" + r.json()["job"])
    assert r.status_code == status, r.text
    return r.json()


def stamp(desk):
    return preview.fingerprint(desk.store.load(desk.p.id))


def _plan(**step):
    return dict(kind="tool", name="plan", arguments=dict(steps=[step]))


_KEEP = dict(kind="reply", text="Keep for listening.")


@pytest.fixture
def scripted(desk, monkeypatch):
    """A scripted local model. Studio's own checks, previews and approvals are real."""
    queue = deque()

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        assert queue, frame
        return queue.popleft()

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", turn)
    return queue


def test_help_and_local_advice_never_manufacture_an_operation(desk, monkeypatch):
    c = desk.client
    assert c.get("/api/assistant").json()["capabilities"]
    assert "token" not in ask(desk, "What can you do?")
    assert "token" not in ask(desk, "Make the music quieter", dirty=True)
    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "ask", lambda *a, **kw: {"direction": "Wait a beat.", "execute": True, "token": "opaque"})
    r = c.post("/api/assistant", json={"message": "How would you read this?"}).json()
    assert r["action"] == "advice" and r["detail"] == "Wait a beat." and "token" not in r


def test_proposals_bind_the_unmodified_audio_preview_and_single_use_ticket(desk, scripted):
    before = stamp(desk)
    scripted.extend([_plan(op="timeline_clip", gain_change_db=-4), dict(kind="reply", text="It is 4 dB quieter."),
                     _plan(op="timeline_clip", gain_change_db=-7)])
    draft = ask(desk, "Make this clip 4 dB quieter")
    assert draft.get("token") and len(draft["audio"]) == 2 and "state" not in draft and "execute" not in draft
    url = draft["audio"][1]["url"]
    client = desk.client
    res = client.get(url)
    assert sf.info(io.BytesIO(res.content)).duration > 4
    part = client.get(url, headers={"Range": "bytes=0-1"})
    assert part.status_code == 206 and part.content == b"RI"
    assert client.get(url, headers={"Range": "bytes=3-1"}).status_code == 416
    # Any follow-up retires the first approval before anything is applied.
    assert "token" not in ask(desk, "How much quieter is it?", previous=draft)
    act(desk, draft, status=409)
    quieter = ask(desk, "Make this clip 7 dB quieter.")
    assert stamp(desk) == before
    answer = act(desk, quieter)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -7
    assert desk.store.load(desk.p.id).clip("c2") == desk.p.clip("c2")
    act(desk, quieter, status=409)
    act(desk, draft, status=409)
    act(desk, answer, undo=True)
    act(desk, answer, undo=True, status=409)
    assert stamp(desk) == before


def test_newer_manual_changes_survive_stale_tickets_and_expired_undo(desk, scripted):
    scripted.extend([_plan(op="timeline_clip", pan=-.5), _plan(op="timeline_clip", gain_change_db=-3)])
    a = ask(desk, "Pan this clip slightly left")
    b = ask(desk, "Turn it down by 3 dB")
    applied = act(desk, b)
    copy = desk.store.load(desk.p.id)
    copy.clip("c3").gain_db = -1.5
    desk.store.save(copy)
    before = stamp(desk)
    act(desk, a, status=409)
    act(desk, applied, undo=True, status=409)
    assert before == stamp(desk)
    assert desk.store.load(desk.p.id).clip("c3").gain_db == -1.5


@pytest.mark.parametrize("text, step", [
    ("Make this section 4 dB quieter", dict(effect="level", gain_db=-4)), ("Mute the selection", dict(effect="mute")),
    ("Fade out", dict(effect="out")), ("选区淡入", dict(effect="in")), ("Clean up this region", dict(effect="level", clean=True)),
])
def test_interval_edit_is_exact_outside_the_trim_relative_selection(desk, scripted, text, step):
    if "Clean" in text and not shutil.which("ffmpeg"):
        pytest.skip("requires ffmpeg")
    p, store = desk.p, desk.store
    before = stamp(desk)
    first, last = .125, 2.875
    settings = dict(direct=True, rangeStart=first, rangeEnd=last)
    original = p.clip("c1")
    src = store.recording_path(original.take)
    data, sr = sf.read(src, dtype="float32", always_2d=True)
    scripted.extend([_plan(op="range", **step), _KEEP])
    proposed = ask(desk, text, **settings)
    assert proposed["action"] == "range-edit", proposed
    assert stamp(desk) == before
    # A follow-up on a different range or clip cannot reuse this turn.
    ask(desk, "Make it quieter", previous=proposed, status=409, rangeStart=first, rangeEnd=last + 1)
    ask(desk, "Make it quieter", clip="c2", previous=proposed, status=409, **settings)
    answer = act(desk, proposed)
    current = store.load(p.id)
    clip = current.clip("c1")
    assert clip.trim == original.trim and clip.pan == original.pan and clip.placement == original.placement
    assert current.tracks == p.tracks and current.clip("c2") == p.clip("c2")
    assert clip.take != original.take and original.take in clip.takes
    assert "transcript" not in clip.checks and clip.checks["transcript_history"][original.take]
    assert store.artifacts.record(clip.take)["inputs"] == [original.take]
    assert sha256_file(src) == original.take
    changed, rate = sf.read(store.recording_path(clip.take), dtype="float32", always_2d=True)
    a, b = (round((original.trim["start_s"] + position) * sr) for position in [first, last])
    assert sr == rate and changed.shape == data.shape
    assert np.array_equal(changed[:a], data[:a]) and np.array_equal(changed[b:], data[b:])
    assert not np.array_equal(changed[a:b], data[a:b])
    if step.get("gain_db"):
        np.testing.assert_allclose(changed[a+250:b-250], data[a+250:b-250] * 10 ** (-4 / 20), atol=1e-7)
    if step["effect"] == "mute":
        assert not changed[a+250:b-250].any()
    act(desk, answer, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("args", [
    dict(rangeStart=1), dict(rangeEnd=1), dict(rangeStart=-1, rangeEnd=1), dict(rangeStart=2, rangeEnd=1),
    dict(clip=None, rangeStart=0, rangeEnd=1), dict(clip=None, direct=True),
])
def test_invalid_selection_is_rejected_before_routing(desk, args):
    ask(desk, "Quieter", status=422, **args)
