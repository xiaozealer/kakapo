"""The voice reference picker's selection, pinned as an assistant attachment: its source is checked as attaching it
directly would be, and the trimmed artifact Studio resolves must be the one the picker made. A disposable Studio; the
reference API is a stand-in here."""
import json
import sys
from types import SimpleNamespace

import pytest

from kakapo.project.model import ProjectError
from kakapo.project.store import HIDDEN
from kakapo.tts import banks
from tests.test_assistant_books import studio as studio
from tests.test_attachment_store import cleanup as cleanup  # noqa: F401 (closes the registry after each test)
from tests.test_conversation import desk as desk
from tests.test_conversation import stamp
from tests.test_projects_api import wav_bytes

URL = "/api/assistant/attachments/selection"


@pytest.fixture
def reference(desk, monkeypatch):
    """resolve_selection as the reference API serves it: a trimmed artifact of the source, or a ValueError."""
    calls = []
    state = SimpleNamespace(calls=calls, error=None, key=None)

    def resolve_selection(workspace, project, source, start_s, end_s):
        calls.append((workspace, project, source, start_s, end_s))
        if state.error:
            raise ValueError(state.error)
        return state.key

    monkeypatch.setitem(sys.modules, "kakapo.studio.reference_api", SimpleNamespace(resolve_selection=resolve_selection))
    state.key = desk.store.artifacts.put_bytes(wav_bytes(1.0, sr=24000), "wav")
    return state


def select(desk, reference, source, project=None, start_s=.5, end_s=1.5, **more):
    body = dict(key=reference.key, name="My voice", source=source, start_s=start_s, end_s=end_s, **more)
    if project:
        body["project"] = project
    return desk.client.post(URL, json=body)


def test_an_upload_is_pinned_as_the_trimmed_artifact(desk, reference):
    upload = desk.store.artifacts.put_bytes(wav_bytes(3.0, sr=24000), "wav")
    before = stamp(desk)
    response = select(desk, reference, upload)
    assert response.status_code == 200, response.text
    public = response.json()
    assert public["kind"] == "audio" and public["name"] == "My voice" and public["duration_s"] == pytest.approx(1.0)
    assert "path" not in public and reference.key not in str(public)
    item, = desk.service.attachments.resolve([public["id"]])
    assert item.digest == reference.key and (item.source_start_s, item.source_end_s) == (.5, 1.5)
    assert item.path.read_bytes() == desk.store.artifacts.path(reference.key).read_bytes()
    assert item.path != desk.store.artifacts.path(reference.key)  # a private copy, never the artifact itself
    assert reference.calls == [(desk.store.workspace, None, upload, .5, 1.5)]
    assert stamp(desk) == before


def test_a_project_clip_keeps_its_voice_and_take_and_must_be_current(desk, reference):
    clip = desk.p.clip("c1")
    clip.payload["voice"] = {"name": "Host"}
    desk.store.save(desk.p)
    response = select(desk, reference, "c1", project=desk.p.id)
    assert response.status_code == 200, response.text
    item, = desk.service.attachments.resolve([response.json()["id"]])
    assert (item.kind, item.voice, item.source_take) == ("clip", "Host", clip.take)
    assert select(desk, reference, "c1").status_code == 422  # a clip only within its project
    assert select(desk, reference, "nope", project=desk.p.id).status_code == 422
    desk.p.track(clip.track).extra[HIDDEN] = True
    desk.store.save(desk.p)
    assert select(desk, reference, "c1", project=desk.p.id).status_code == 422
    assert len(reference.calls) == 1  # a refused source never asks for a trim


def test_a_saved_voice_clip_keeps_its_bank_and_consent_is_checked_again(desk, studio, tmp_path, reference):
    engine = studio.workflow.engine
    engine.bank = {"Host": [dict(id="a", audio="studio/cache/sp_sample_1_0.wav", text="Spoken words")]}
    source = "bank:" + json.dumps([engine.bank_name, "Host", "a"])
    response = select(desk, reference, source)
    assert response.status_code == 200, response.text
    assert response.json()["kind"] == "voice" and response.json()["basis"] == "unknown"
    item, = desk.service.attachments.resolve([response.json()["id"]])
    assert (item.voice, item.bank, item.ref_id, item.text) == ("Host", engine.bank_name, "a", "")
    banks.write_meta(tmp_path, engine.bank_name, {"rights": {"Host": {"basis": "mine"}}})
    with pytest.raises(ProjectError):
        desk.service.attachments.resolve([item.id])  # consent changed after pinning: attach it again
    calls = len(reference.calls)
    for bad in [["other-bank", "Host", "a"], [engine.bank_name, "Guest", "a"], [engine.bank_name, "Host", "b"], ["x", "y"], "nope"]:
        assert select(desk, reference, "bank:" + json.dumps(bad)).status_code == 422, bad
    assert select(desk, reference, "bank:{").status_code == 422
    engine.bank["Host"][0]["audio"] = "../../outside.wav"
    assert select(desk, reference, source).status_code == 422
    assert len(reference.calls) == calls


def test_the_artifact_must_be_the_one_the_picker_made(desk, reference):
    upload = desk.store.artifacts.put_bytes(wav_bytes(2.0, sr=24000), "wav")
    good = reference.key
    reference.key = desk.store.artifacts.put_bytes(wav_bytes(1.0, sr=24000, freq=300), "wav")
    changed = desk.client.post(URL, json=dict(key=good, name="x", source=upload, start_s=0, end_s=1))
    assert changed.status_code == 422 and "changed" in changed.json()["detail"]
    reference.error = "That range is outside the recording."
    refused = select(desk, reference, upload)
    assert refused.status_code == 422 and refused.json()["detail"] == "That range is outside the recording."
    assert not desk.service.attachments._items


@pytest.mark.parametrize("bad", [dict(start_s=1, end_s=1), dict(start_s=2, end_s=1), dict(start_s=-1), dict(key="abc"),
                                 dict(project="../p"), dict(path="/etc/passwd"), dict(name="")])
def test_invalid_selections_are_refused(desk, reference, bad):
    upload = desk.store.artifacts.put_bytes(wav_bytes(2.0, sr=24000), "wav")
    body = dict(key=reference.key, name="x", source=upload, start_s=0, end_s=1) | bad
    assert desk.client.post(URL, json=body).status_code == 422
    assert not reference.calls
