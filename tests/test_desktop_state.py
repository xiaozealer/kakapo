"""A renderer may be replaced while the old renderer's last write is in flight."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.studio import desktop_state

URL = "/api/desktop/state"


def client(workspace):
    app = FastAPI()
    desktop_state.mount(app, workspace)
    return TestClient(app)


def test_desktop_state_survives_relaunch_only_in_this_workspace(tmp_path):
    studio = client(tmp_path)
    response = studio.get(URL)
    assert response.headers["cache-control"] == "no-store"
    initial = response.json()
    draft = {"text": "第二章", "lines": [{"text": "Here I am.", "voice": "Ann", "label": "A"}]}
    edit = {**initial, "preferences": {"lang": "zh", "pool.声音": '["Ann"]'}, "drafts": {str(uuid4()): draft}}
    assert studio.post(URL, json=edit).json() == {"revision": 1}
    assert studio.post(URL, json=edit).json() == {"revision": 1}
    assert client(tmp_path).get(URL).json() == {**edit, "revision": 1}
    assert client(tmp_path / "different").get(URL).json() == initial


def test_stale_renderer_cannot_replace_a_newer_draft(tmp_path):
    studio = client(tmp_path)
    initial = studio.get(URL).json()

    def save(text):
        draft = {"text": text, "lines": []}
        return studio.post(URL, json={**initial, "drafts": {str(uuid4()): draft}}).status_code

    with ThreadPoolExecutor(2) as workers:
        statuses = list(workers.map(save, ["first", "second"]))
    assert sorted(statuses) == [200, 409]
    assert studio.post(URL, json=initial).status_code == 409
    assert len(studio.get(URL).json()["drafts"]) == 1


@pytest.mark.parametrize("changes", [
    {"preferences": {"access_token": "secret"}},
    {"drafts": {str(uuid4()): {"text": "", "lines": [{"text": "a", "voice": "", "label": "", "req": {"path": "a.wav"}}]}}},
    {"revision": -1}, {"version": 2},
])
def test_reject_foreign_state(tmp_path, changes):
    studio = client(tmp_path)
    initial = studio.get(URL).json()
    assert studio.post(URL, json={**initial, **changes}).status_code == 422
    assert studio.get(URL).json() == initial


@pytest.mark.parametrize("corrupt", ["{", "{}", '{"version":2}'])
def test_unreadable_state_is_preserved(tmp_path, corrupt):
    studio = client(tmp_path)
    initial = studio.get(URL).json()
    path = tmp_path / "work" / "desktop-state.json"
    path.parent.mkdir()
    path.write_text(corrupt)
    assert studio.get(URL).status_code == 500
    assert studio.post(URL, json=initial).status_code == 500
    assert path.read_text() == corrupt


def test_preferences_used_by_the_editor_are_supported():
    # Any rejected key would otherwise prevent both drafts and the close acknowledgement.
    import re
    from pathlib import Path

    from pydantic import TypeAdapter

    root = Path(__file__).resolve().parents[1]
    key = TypeAdapter(desktop_state.Preference)
    for folder in [root / "frontend/src", root / "src/kakapo/studio/editor"]:
        for path in folder.rglob("*"):
            if path.suffix not in {".ts", ".js", ".vue"}:
                continue
            for name in re.findall(r"""\bpref\(["']([^"']+)["']""", path.read_text(encoding="utf-8")):
                if name != "ownmoved":
                    key.validate_python("pool.narrator" if name == "pool." else name)
