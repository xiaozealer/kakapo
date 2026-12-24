"""Exercise local Drama 3 on the CPU through a real worker and a loopback test double."""
import base64

import pytest

from kakapo.runtime import manifest, registry, remote_config, select, setup
from kakapo.runtime.pool import EnvironmentMissing, Pool
from kakapo.services import speak
from tests.test_http_speech_plugin import FakeSpeech, speak_item, wav_bytes

DRAMA = "fishaudio.drama3"


@pytest.fixture
def plugin():
    return registry.load(backend="cuda", platform="linux-x86_64", installed=False).get(DRAMA)


def test_only_bundled_loopback_clients_are_local(plugin, tmp_path):
    assert plugin.variant.name == "sglang-omni" and not plugin.remote
    assert speak.facts(plugin)["batch"] is None
    with pytest.raises(manifest.ManifestError, match="loopback"):
        manifest.load(plugin.folder, trusted=False)
    state = setup.state(plugin, tmp_path)
    assert state["local_server"] == {"set_up": False, "host": ""}
    assert not state["ready"] and not state["installed"] and not state["weights"]
    assert "sglang-omni" in state["next"]["en"]
    with pytest.raises(setup.SetupError, match="local server"):
        setup.set_up(plugin, tmp_path)
    args = ("speak", {"voice:clone"}, [plugin], "personal", "cuda", "linux-x86_64", 24)
    waiting = select.choose(*args, installed=set())
    assert not waiting and "local server" in waiting.reason["en"]
    assert select.choose(*args, installed={DRAMA}, remote=False).plugin is plugin
    mac = registry.load(backend="mlx", platform="darwin-arm64", installed=False).get(DRAMA)
    assert mac.variant.runtime == "kakapo.mlx-audio"
    assert speak.facts(mac)["batch"]["default"] == 8
    assert "local_server" not in setup.state(mac, tmp_path)


def test_cannot_repoint_local_worker_off_device(plugin, tmp_path):
    for port in (80, -1, 65536, "8000", True):
        with pytest.raises(remote_config.RemoteConfigError):
            remote_config.set_local(tmp_path, DRAMA, port)
    for base, opts in (("https://remote.example/v1", {}), ("http://127.0.0.1:8000/v1", {"port": 9000}),
                       ("http://127.0.0.1.example:8000/v1", {})):
        remote_config.set(tmp_path, DRAMA, base, options=opts)
        assert not setup.state(plugin, tmp_path)["ready"]
        with pytest.raises(EnvironmentMissing):
            Pool(workspace=tmp_path).client(plugin)
        with pytest.raises(remote_config.RemoteConfigError):
            remote_config.load_params(tmp_path, plugin, {})


def test_local_clone_direction_and_http_failure(plugin, tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    fake = FakeSpeech()
    pool = Pool(workspace=tmp_path)
    try:
        probes = []

        def health(handler):
            probes.append(handler.path)
            handler.send_response(fake.mode["status"])
            handler.send_header("Location", "/redirect")
            handler.end_headers()

        fake.server.RequestHandlerClass.do_GET = health
        remote_config.check_local(fake.port)
        assert probes == ["/health"] and not fake.requests
        fake.mode["body"] = wav_bytes(rate=44100)
        remote_config.set_local(tmp_path, DRAMA, fake.port)
        state = setup.state(plugin, tmp_path)
        assert state["ready"] and state["local_server"]["host"] == fake.host
        clip = tmp_path / "clip.wav"
        clip.write_bytes(wav_bytes())
        out = tmp_path / "take.wav"
        item = speak_item(out, voice={"refs": [{"audio": clip.as_uri(), "text": "First clip."},
                                              {"audio": str(clip), "text": "Second clip."}]},
                          direction={"style_text": "warm", "events": [{"kind": "sigh"}]})
        result = pool.run(plugin, "speak/1", [item])["items"][0]
        assert result["ok"] and result["audio"]["sample_rate"] == 44100
        assert out.is_file() and "seeds" not in result["lowering"]["native"]
        [request] = fake.requests
        assert request["path"] == "/v1/audio/speech" and "Authorization" not in request["headers"]
        body = request["body"]
        assert set(body) == {"input", "response_format", "references"}
        assert body["input"] == "[warm] [sighs] Hello there."
        assert [r["text"] for r in body["references"]] == ["First clip.", "Second clip."]
        for ref in body["references"]:
            prefix, data = ref["audio_path"].split(",")
            assert prefix == "data:audio/wav;base64" and base64.b64decode(data).startswith(b"RIFF")
        fake.mode["status"] = 307
        with pytest.raises(remote_config.RemoteConfigError, match="HTTP 307"):
            remote_config.check_local(fake.port)
        assert probes == ["/health", "/health"]
        item["out"] = str(tmp_path / "redirect.wav")
        error = pool.run(plugin, "speak/1", [item])["items"][0]["error"]
        assert "HTTP 307" in error["message"] and len(fake.requests) == 2
        assert not (tmp_path / "redirect.wav").exists()
        remote_config.remove(tmp_path, DRAMA)
        with pytest.raises(EnvironmentMissing):
            pool.run(plugin, "speak/1", [item])
    finally:
        pool.stop_all()
        fake.close()
