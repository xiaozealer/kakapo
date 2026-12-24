"""Completing an earlier setup must not undo a later narrator choice."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.runtime import setup
from kakapo.settings import WorkspaceSettings
from kakapo.studio import models_api, plugins_api

FIRST = "fishaudio.drama3"
SECOND = "openbmb.voxcpm2"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKAPO_BACKEND", "mlx")
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    app = FastAPI()
    engine = SimpleNamespace(root=tmp_path, version="voxcpm2", lock=threading.Lock(), speech=Mock())
    engine.set_version = lambda version: setattr(engine, "version", version)
    models_api.mount(app, engine)
    pending = {}
    event = threading.Event()

    def hold(self, job, plugin, local_folder, after):
        pending[plugin.id] = lambda: after(plugin)
        event.set()

    monkeypatch.setattr(plugins_api.Jobs, "_go", hold)
    monkeypatch.setattr(setup, "state", lambda *args, **kwargs: {"ready": True})
    with TestClient(app) as client:
        def begin(pid):
            event.clear()
            res = client.post(f"/api/plugins/{pid}/setup", json={"narrate": True})
            assert res.status_code == 200, res.text
            assert event.wait(5)
            return pending[pid]

        yield client, begin, engine, WorkspaceSettings(tmp_path)


def test_last_choice_wins_even_when_it_finishes_first(studio):
    _, begin, engine, settings = studio
    first, second = begin(FIRST), begin(SECOND)
    second()
    first()
    assert engine.version == settings.read()["speech"] == "voxcpm2"


def test_manual_choice_wins_over_pending_setup(studio):
    client, begin, engine, settings = studio
    finish = begin(FIRST)
    assert client.post("/api/model", json={"speech": "voxcpm2"}).status_code == 200
    finish()
    assert engine.version == settings.read()["speech"] == "voxcpm2"


def test_busy_engine_finishes_its_line_and_remembers_new_choice(studio):
    _, begin, engine, settings = studio
    finish = begin(FIRST)
    with engine.lock:
        finish()
    assert engine.version == "voxcpm2"
    assert settings.read()["speech"] == "drama3"
