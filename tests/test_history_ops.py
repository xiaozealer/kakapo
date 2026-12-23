"""History proposals read disposable exports without modifying media, state or sidecars."""
import io
import json
import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo import exports
from kakapo.studio.conversation import history_ops
from kakapo.studio.conversation.director import Director
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import desk as desk

CTX = {"workspace": "exports"}


def audio(folder, name, *, stamp=10, seconds=2):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    data = .12 * np.sin(2 * np.pi * 330 * np.arange(24000) / 24000)
    with sf.SoundFile(path, "w", samplerate=24000, channels=1) as out:
        for _ in range(seconds):
            out.write(data)
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def history(desk):
    service = desk.service
    root = Path(service.workflow.shelf.root)
    library = service.exports = exports.Library(root, service.workflow.shelf)
    audio(root / exports.KEPT, "Overnight.wav", seconds=65)
    audio(root / exports.KEPT, "雨后.mp3", stamp=20)
    return library


def show(desk, op="audition_export", revision=None, **fields):
    return post(desk, "preview", CTX, steps=[dict(op=op, **fields)], revision=revision)


def test_private_read_only_actions_and_script_safety(desk, studio, history, monkeypatch):
    root = Path(history.root)
    folder = root / "studio/books" / studio.context["book"] / "export"
    audio(folder, "001 Monday.mp3", stamp=30)
    monkeypatch.setattr(history.shelf, "progress", lambda *args: pytest.fail("must not migrate a chapter"))
    names = {"list_exports", "audition_export"}
    assert names <= actions(desk, CTX).keys()
    assert not names.intersection(actions(desk, CTX, external=True))
    assert not names.intersection(actions(desk, studio.context))
    assert not names.intersection(actions(desk, dict(CTX, project=desk.p.id)))
    for name in names:
        post(desk, "preview", CTX, 403, message="List exports", external=True, steps=[dict(op=name)])
    reply = show(desk, "list_exports")
    assert [row.split(" · ")[1] for row in reply["details"]] == ["Monday", "雨后", "Overnight"]
    assert "token" not in reply and history.root not in json.dumps(reply)
    assert show(desk, "list_exports", first=3)["details"] == ["3 · Overnight · WAV"]


@pytest.mark.parametrize("selection,count", [
    (dict(number=1), 48000),
    (dict(title="雨后", start_s=1), 24000),
    (dict(title="Overnight", start_s=32, duration_s=30), 720000),
])
def test_snapshot_preserves_format_and_is_independent_of_future_file_changes(desk, history, selection, count):
    revision = post(desk, "list", CTX)["revision"]
    original = {p.name: p.stat().st_mtime_ns for p in Path(history.kept).iterdir()}
    card = show(desk, revision=revision, **selection)
    assert "token" not in card and "undo" not in card and history.root not in json.dumps(card)
    [item] = card["audio"]
    assert item["url"].startswith("/api/assistant/audio/")
    assert original == {p.name: p.stat().st_mtime_ns for p in Path(history.kept).iterdir()}
    (Path(history.kept) / "雨后.mp3").write_bytes(b"different")
    response = desk.client.get(item["url"])
    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    data, sr = sf.read(io.BytesIO(response.content))
    assert sr == 24000 and len(data) == pytest.approx(count, abs=2) and np.max(np.abs(data)) > .08
    probe = desk.client.get(item["url"], headers={"Range": "bytes=0-1"})
    assert probe.status_code == 206 and probe.content == b"RI"


def test_refuse_stale_numbers_and_duplicate_titles(desk, history):
    version = post(desk, "list", CTX)["revision"]
    audio(Path(history.kept), "Overnight.mp3", stamp=50)
    step = dict(op="audition_export", number=1)
    post(desk, "preview", CTX, 409, steps=[step], revision=version)
    post(desk, "preview", CTX, 409, steps=[dict(op="audition_export", title="overnight")])
    assert show(desk, number=1)["detail"].startswith("1 · Overnight")


def test_only_local_regular_export_media_may_be_auditioned(desk, history):
    root, kept = Path(history.root), Path(history.kept)
    hidden = audio(root, "elsewhere.wav", stamp=70)
    (kept / "Secret.wav").symlink_to(hidden)
    (kept / "Broken.wav").write_bytes(b"not audio")
    (kept / "index.json").write_text(json.dumps({"Overnight.wav": {"title": "Evening show"}}))
    reply = show(desk, "list_exports")
    assert "Evening show" in str(reply) and "Secret" not in str(reply)
    for which in [dict(title="Secret"), dict(title="Broken"), dict(number=1, title="Evening show"),
                  dict(title="Evening show", start_s=70), dict(title=str(hidden)), {}]:
        post(desk, "preview", CTX, 409, steps=[dict(op="audition_export", **which)])
    for fields in [dict(path=str(hidden)), dict(number=1, duration_s=31), dict(number=0)]:
        post(desk, "preview", CTX, 422, steps=[dict(op="audition_export", **fields)])


def test_selection_cannot_change_during_audition(desk, history, monkeypatch):
    before = history_ops._excerpt

    def swap(entry, step, t):
        result = before(entry, step, t)
        audio(Path(history.kept), "New.wav", stamp=120)
        return result

    monkeypatch.setattr(history_ops, "_excerpt", swap)
    post(desk, "preview", CTX, 409, steps=[dict(op="audition_export", number=1)])


def test_assistant_follow_up_uses_the_list_the_user_saw(desk, history, model):
    queue, _ = model
    queue.extend([plan("list_exports"), dict(kind="reply", text="最近的导出如下。"),
                  plan(dict(op="audition_export", number=1)), KEEP,
                  plan(dict(op="audition_export", number=1))])

    def ask(message, previous=None):
        r = desk.client.post("/api/assistant", json=dict(context=CTX, message=message, previous=previous))
        assert r.is_success, r.text
        return r.json()

    listed = ask("列出最近的导出。")
    assert listed["action"] == "list_exports" and "雨后" in str(listed["details"])
    sample = ask("试听第1项", listed["turn"])
    assert sample["audio"][0]["label"] == "雨后"
    audio(Path(history.kept), "New.wav", stamp=100)
    stale = ask("Replay item 1.", sample["turn"])
    assert "audio" not in stale and "token" not in stale


def test_number_cannot_drift_during_planning(desk, history, model, monkeypatch):
    queue, _ = model
    queue.append(plan(dict(op="audition_export", number=1)))
    original = Director.assistant_turn

    def move(self, frame, schema):
        audio(Path(history.kept), "Added during planning.wav", stamp=100)
        return original(self, frame, schema)

    monkeypatch.setattr(Director, "assistant_turn", move)
    card = desk.client.post("/api/assistant", json=dict(context=CTX, message="Play export 1")).json()
    assert "audio" not in card and "token" not in card and "changed" in card["detail"]
