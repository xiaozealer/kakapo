"""Use a scripted planner with the real upload routes, project mixer and approval tickets."""
import io

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.store import LOCKED
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes

API = "/api/assistant/attachments"


def attach(desk, name, content):
    response = desk.client.post(API, files={"file": (name, content)})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def ask(desk, model, refs, items, *, message="Place attached files on the timeline."):
    queue, log = model
    queue.append(plan(dict(op="place_attachments", items=items)))
    queue.append(KEEP)
    context = {"workspace": "timeline", "project": desk.p.id}
    if desk.p.clips:
        context["clip"] = "c1"
    response = desk.client.post("/api/assistant", json=dict(
        context=context,
        message=message, attachments=refs))
    assert response.status_code == 200, response.text
    assert "place_attachments" in log[-1][0]["tools"]["plan"]["operations"]
    assert all(r not in str(log[-1]) and r not in response.text for r in refs)
    return response.json()


def test_real_audio_on_private_timeline_exact_apply_and_undo(desk, model):
    p, locked = desk.store.add_track(desk.p.id, "Locked", "music")
    locked.extra[LOCKED] = True
    desk.store.save(p)
    p, free = desk.store.add_track(desk.p.id, "Vacant", "music")
    original = stamp(desk)
    keys = set(desk.store.artifacts.keys())
    refs = [attach(desk, "same.wav", wav_bytes(freq=641)), attach(desk, "same.wav", wav_bytes(freq=753))]
    card = ask(desk, model, refs, [
        dict(reference="ref2", start_s=1, gain_db=-3, role="music"),
        dict(reference="ref1", start_s=3, gain_db=-7, role="effects")],
        message="把第二段放在 1 秒，第一段放在 3 秒。")
    assert "token" in card and len(card["details"]) == 2, card
    assert stamp(desk) == original and set(desk.store.artifacts.keys()) == keys
    def load(item):
        r = desk.client.get(item["url"])
        assert r.is_success
        return sf.read(io.BytesIO(r.content))
    (before, rate), (after, _) = map(load, card["audio"])
    difference = np.abs(before - after)
    for seconds, present in [(.1, False), (.7, True), (1.8, False), (2.7, True), (3.8, False)]:
        value = difference[int(rate * seconds):int(rate * (seconds + .1))].max()
        assert (value > .01) == present
    done = act(desk, card)
    changed = desk.store.load(p.id)
    for cid, old in p.clips.items():
        assert changed.clip(cid) == old
    assert changed.track(locked.id) == locked
    assert changed.track(free.id).clips == ["c4"]
    added = [changed.clip(k) for k in ("c4", "c5")]
    assert [c.placement["start_s"] for c in added] == [1, 3]
    assert [c.gain_db for c in added] == [-3, -7]
    assert [c.take for c in added] == [ref.digest for ref in desk.service.attachments.resolve(refs[::-1])]
    act(desk, done, undo=True)
    assert stamp(desk) == original


def test_pinned_trim_preserves_take_and_newer_work_survives_undo(desk, model):
    src = desk.p.clip("c1")
    src.payload["voice"] = {"name": "Test Speaker"}
    desk.store.save(desk.p)
    response = desk.client.post(API + "/reference", json={
        "project": desk.p.id, "clip": "c1", "rangeStart": .4, "rangeEnd": 1.2})
    assert response.is_success, response.text
    ref = response.json()["id"]
    card = ask(desk, model, [ref], [dict(reference="ref1", start_s=10)])
    done = act(desk, card)
    p = desk.store.load(desk.p.id)
    c = p.clip("c4")
    assert c.take == src.take and c.trim == {"start_s": 1., "end_s": 1.8}
    assert p.clip("c1") == src
    assert c.payload["voice"] == src.payload["voice"]
    c.gain_db = -2
    desk.store.save(p)
    prior = stamp(desk)
    act(desk, done, undo=True, status=409)
    assert stamp(desk) == prior


@pytest.mark.parametrize("bad", ["ref2", "ref3"])
def test_unusable_second_reference_never_runs_first(desk, model, bad):
    refs = [attach(desk, "intro.wav", wav_bytes()), attach(desk, "notes.txt", b"lyrics")]
    before = stamp(desk)
    card = ask(desk, model, refs, [dict(reference="ref1", start_s=0), dict(reference=bad, start_s=1)])
    assert "token" not in card and stamp(desk) == before


@pytest.mark.parametrize("stale", ["detached", "timeline"])
def test_changes_block_approval_before_import(desk, model, stale):
    ref = attach(desk, "sound.wav", wav_bytes())
    keys = set(desk.store.artifacts.keys())
    card = ask(desk, model, [ref], [dict(reference="ref1", start_s=1)])
    if stale == "detached":
        assert desk.client.delete(API + "/" + ref).is_success
    else:
        desk.store.add_track(desk.p.id, "New")
    before = stamp(desk)
    act(desk, card, status=409)
    assert stamp(desk) == before and set(desk.store.artifacts.keys()) == keys


def test_distant_layers_have_separate_auditions_and_skip_unrequested_file(desk, model):
    refs = [attach(desk, f"{f}.wav", wav_bytes(freq=f)) for f in (555, 666, 777)]
    keys = set(desk.store.artifacts.keys())
    card = ask(desk, model, refs, [
        dict(reference="ref1", start_s=0), dict(reference="ref3", start_s=45)])
    assert [item["label"] for item in card["audio"]] == ["Before · 0 s", "Preview mix · 0 s", "Preview mix · 44.5 s"]
    assert all(desk.client.get(item["url"]).is_success for item in card["audio"])
    first, skipped, last = desk.service.attachments.resolve(refs)
    act(desk, card)
    assert set(desk.store.artifacts.keys()) - keys == {first.digest, last.digest}
    assert skipped.digest not in desk.store.artifacts.keys()


def test_empty_timeline_and_upload_removal_after_apply(desk, model):
    desk.p = desk.store.create("Empty")
    original = stamp(desk)
    ref = attach(desk, "first.wav", wav_bytes())
    card = ask(desk, model, [ref], [dict(reference="ref1", start_s=0)])
    assert [a["label"] for a in card["audio"]] == ["Preview mix · 0 s"]
    done = act(desk, card)
    assert desk.client.delete(API + "/" + ref).is_success
    clip = desk.store.load(desk.p.id).clip("c1")
    assert sf.info(desk.store.recording_path(clip.take)).frames > 0
    act(desk, done, undo=True)
    assert stamp(desk) == original
