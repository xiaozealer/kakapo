"""Studio access to a locally managed speech server. No models or network required."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.runtime import manifest, registry, remote_config
from kakapo.studio import plugins_api

PID = "fishaudio.drama3"
URL = f"/api/plugins/{PID}/local-server"


@pytest.fixture()
def studio(tmp_path):
    app = FastAPI()
    reg = registry.load(backend="cuda", platform="linux-x86_64", installed=False)
    plugins_api.mount(app, tmp_path, registry=reg)
    with TestClient(app, client=("127.0.0.1", 34567)) as client:
        yield client


def test_connect_validate_and_disconnect(studio, tmp_path):
    with patch.object(remote_config, "check_local") as probe:
        assert studio.post(URL, json={"port": 8081}).json()["host"] == "127.0.0.1:8081"
        probe.assert_called_once_with(8081)
        probe.side_effect = remote_config.RemoteConfigError("Unreachable")
        assert studio.post(URL, json={"port": 9000}).status_code == 400
        assert remote_config.get(tmp_path, PID).base_url == "http://127.0.0.1:8081/v1"
        assert not studio.post(URL, json={"port": None}).json()["set_up"]
        assert remote_config.get(tmp_path, PID) is None
        assert probe.call_count == 2


def test_reject_arbitrary_destinations_and_remote_clients(studio, tmp_path):
    with patch.object(remote_config, "check_local") as probe:
        for payload in ({}, {"port": True}, {"port": 80}, {"port": 65536}, {"port": 9000, "host": "other"}):
            assert studio.post(URL, json=payload).status_code == 422
        for key in ("forwarded", "x-forwarded-for", "x-real-ip"):
            assert studio.post(URL, json={"port": 8000}, headers={key: "10.0.0.8"}).status_code == 403
        with TestClient(studio.app, client=("192.168.0.5", 4321)) as phone:
            assert phone.post(URL, json={"port": 8000}).status_code == 403
        assert studio.post(URL.replace(PID, "generic.http-speech"), json={"port": 8000}).status_code == 400
        assert studio.post(f"/api/plugins/{PID}/setup").status_code == 400
        probe.assert_not_called()
        assert not remote_config.path(tmp_path).exists()


def test_host_filters_platform_limited_cpu_builds(monkeypatch):
    monkeypatch.delenv("KAKAPO_BACKEND", raising=False)
    monkeypatch.setattr(manifest, "current_platform", lambda: "linux-aarch64")
    runtime = registry.load(installed=False).get("kakapo.audio-cpp")
    assert runtime.variant is None
    reason = manifest.unavailable(runtime.name, runtime.manifest.variants)
    assert "MLX" not in reason["en"]
    assert "linux-aarch64" in reason["en"] and "Apple" in reason["zh"]


def test_unconnected_server_is_never_the_startup_choice(tmp_path, monkeypatch):
    from kakapo import config, models

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    monkeypatch.setenv("KAKAPO_SPEECH", "drama3")
    assert config.speech_model() != "drama3"
    with pytest.raises(SystemExit, match="Connect local server"):
        models.main(["install", "drama3"])
    remote_config.set_local(tmp_path, PID, 8011)
    assert config.speech_model() == "drama3"


def test_a_connected_server_narrates_after_a_restart_only_if_chosen(tmp_path, monkeypatch):
    from kakapo import config
    from kakapo.runtime import setup

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    monkeypatch.delenv("KAKAPO_SPEECH", raising=False)
    before = config.speech_model()
    remote_config.set_local(tmp_path, PID, 8011)
    assert config.speech_model() == before != "drama3"  # no other narrator is set up

    real = setup.state
    monkeypatch.setattr(setup, "state", lambda p, *a, **k: {**real(p, *a, **k), "ready": p.id in (PID, "openbmb.voxcpm2")})
    assert config.speech_model() == "voxcpm2"  # Drama 3 comes first in the catalogue, but nobody chose it
    monkeypatch.setenv("KAKAPO_SPEECH", "drama3")  # Use for narration saves this
    assert config.speech_model() == "drama3"


def test_active_server_cannot_be_replaced_or_disconnected(tmp_path):
    app = FastAPI()
    reg = registry.load(backend="cuda", platform="linux-x86_64", installed=False)
    plugins_api.mount(app, tmp_path, registry=reg, in_use=lambda p: "Switch narrators first.")
    remote_config.set_local(tmp_path, PID, 8011)
    with TestClient(app, client=("127.0.0.1", 34567)) as client, patch.object(remote_config, "check_local"):
        for port in (8012, None):
            assert client.post(URL, json={"port": port}).status_code == 409
            assert remote_config.get(tmp_path, PID).host == "127.0.0.1:8011"


def test_stopped_server_keeps_the_previous_narrator(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kakapo.studio import models_api

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    engine = SimpleNamespace(root=tmp_path, version="voxcpm2")
    remote_config.set_local(tmp_path, PID, 8021)
    app = FastAPI()
    models_api.mount(app, engine)
    with TestClient(app) as client, patch.object(remote_config, "check_local", side_effect=remote_config.RemoteConfigError("Stopped")) as health:
        result = client.post("/api/model", json={"speech": "drama3"})
        health.assert_called_once_with(8021)
        assert result.status_code == 503 and result.json()["detail"] == "Stopped"
        assert engine.version == "voxcpm2"
        assert remote_config.get(tmp_path, PID).host == "127.0.0.1:8021"
