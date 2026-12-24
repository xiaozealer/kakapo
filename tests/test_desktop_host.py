"""Exercise the same isolated interpreter, inherited pipes, TLS listener and Studio app that Electron uses."""
import hashlib
import http.client
import io
import json
import os
import queue
import re
import secrets
import ssl
import subprocess
import sys
import threading
from contextlib import contextmanager

import pytest

from kakapo import __version__
from kakapo.studio import desktop_host as host


def frame(**fields):
    return (json.dumps(fields) + "\n").encode()


def command(process, **fields):
    process.stdin.write(frame(**fields))
    process.stdin.flush()


@pytest.mark.parametrize("bad", [
    b"", b"\xff\n", b"{}\n", b"[" * 1500 + b"\n",
    frame(type="start", protocol=1, token="A" * 64),
    frame(type="start", protocol=True, token="a" * 64),
    frame(type="start", protocol=3, token="a" * 64),
])
def test_invalid_handshake(bad):
    owner = host.Owner()
    owner.read(io.BytesIO(bad))
    assert owner.received.is_set() and owner.token is None and owner.expired()


def test_heartbeat_extends_deadline_but_cannot_revive_expired_owner(monkeypatch):
    now = 0.0
    monkeypatch.setattr(host.time, "monotonic", lambda: now)
    owner = host.Owner()

    def messages():
        nonlocal now
        yield {"type": "start", "protocol": 1, "token": "a" * 64}
        now = 29
        yield {"type": "ping"}
        now = 58
        assert not owner.expired()
        now = 59
        assert owner.expired()
        yield {"type": "ping"}

    messages_iter = messages()
    monkeypatch.setattr(host, "_message", lambda _: next(messages_iter))
    owner.read(io.BytesIO())
    assert owner.expired() and owner.last_ping == 29


def test_failed_handshake_is_private_and_touches_no_workspace(tmp_path):
    secret = secrets.token_hex(32)
    result = subprocess.run([sys.executable, "-I", "-B", "-m", "kakapo.studio.desktop_host"], cwd=tmp_path,
                            env={**os.environ, "KAKAPO_WORKSPACE": str(tmp_path)}, capture_output=True, timeout=10,
                            input=frame(type="start", protocol=2, token=secret))
    assert result.returncode == 1
    assert json.loads(result.stdout)["type"] == "error"
    assert secret.encode() not in result.stdout + result.stderr
    assert not (tmp_path / "work").exists()


@contextmanager
def launch(root):
    env = {**os.environ, "KAKAPO_WORKSPACE": str(root), "KAKAPO_CHECK_LINES": "0", "HF_HUB_OFFLINE": "1"}
    with subprocess.Popen([sys.executable, "-I", "-B", "-m", "kakapo.studio.desktop_host"], cwd=root, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        token = secrets.token_hex(32)
        try:
            command(process, type="start", protocol=1, token=token)
            command(process, type="ping")
            # An anonymous pipe is not selectable on Windows.
            records = queue.Queue()
            threading.Thread(target=lambda: records.put(process.stdout.readline()), daemon=True).start()
            line = records.get(timeout=45)
            assert line, process.stderr.read()
            assert token.encode() not in line
            yield process, json.loads(line), token
            assert not process.stdout.read()
            assert token.encode() not in process.stderr.read()
        finally:
            if process.poll() is None:
                process.kill()


def request(ready, path, headers=None, method="GET", body=None):
    # The owner authenticates the self-signed leaf over the private pipe before sending any credential.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    client = http.client.HTTPSConnection("127.0.0.1", ready["port"], context=context, timeout=10)
    try:
        client.connect()
        assert hashlib.sha256(client.sock.getpeercert(binary_form=True)).hexdigest() == ready["fingerprint"]
        client.request(method, path, body=body, headers=headers or {})
        response = client.getresponse()
        return response.status, response.read()
    finally:
        client.close()


def test_private_studio_start_conflict_stop_and_restart(tmp_path):
    root = tmp_path / "My studio 鸮"
    phone = root / "studio" / "custom" / "phone_key"
    phone.parent.mkdir(parents=True)
    phone.write_text("my-phone-key")
    (root / "sample.wav").write_bytes(b"0123456789")
    with launch(root) as (process, ready, token):
        assert ready["type"] == "ready", ready
        assert ready["protocol"] == 1 and ready["version"] == __version__
        assert ready["workspace"] == str(root.resolve())
        assert 0 < ready["port"] <= 65535 and re.fullmatch("[a-f0-9]{64}", ready["fingerprint"])
        auth = {"X-Kakapo-Desktop": token}
        status, html = request(ready, "/", auth)
        assert status == 200 and token.encode() not in html
        script = re.search(rb'src="(/next/assets/[^"]+\.js)"', html)[1].decode()
        assert request(ready, script, auth)[0] == 200
        _, contents = request(ready, "/api/desktop/state", auth)
        state = json.loads(contents)
        state["preferences"]["lang"] = "en"
        assert request(ready, "/api/desktop/state", auth | {"Content-Type": "application/json"}, "POST", json.dumps(state))[0] == 200
        for path in ("/", script, "/icon.svg", "/api/health", "/api/desktop/state", "/audio?path=sample.wav", "/nonexistent"):
            assert request(ready, path)[0] == 401
        assert request(ready, "/", {"X-Kakapo-Key": phone.read_text()})[0] == 401
        assert request(ready, "/", {"X-Kakapo-Desktop": "x" * 64})[0] == 401
        for header in ({"Host": "localhost"}, {"Origin": "https://example.org"}, {"Origin": f"http://127.0.0.1:{ready['port']}"}, {"X-Forwarded-For": "127.0.0.1"}):
            assert request(ready, "/api/health", auth | header, "POST")[0] == 403
        origin = f"https://127.0.0.1:{ready['port']}"
        assert request(ready, "/audio?path=sample.wav", auth | {"Origin": origin, "Range": "bytes=3-5"}) == (206, b"345")
        with launch(root) as (other, error, _):
            assert error["type"] == "error" and "workspace" in error["message"].lower()
            assert other.wait(timeout=10) == 1
        assert request(ready, "/api/health", auth)[0] == 200
        command(process, type="stop")
        assert process.wait(timeout=15) == 0

    with launch(root) as (restarted, fresh, new_token):
        assert fresh["type"] == "ready" and fresh["fingerprint"] != ready["fingerprint"]
        assert request(fresh, "/", auth)[0] == 401
        _, contents = request(fresh, "/api/desktop/state", {"X-Kakapo-Desktop": new_token})
        assert json.loads(contents)["preferences"] == {"lang": "en"}
        restarted.stdin.close()  # lost Electron or WSL pipe
        assert restarted.wait(timeout=15) == 0


def test_guest_requires_wsl2_and_regular_user(monkeypatch):
    monkeypatch.setattr(host.sys, "platform", "linux")
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(host.platform, "release", lambda: "6.6.87.2-microsoft-standard-WSL2")
    assert host._supported_guest()
    monkeypatch.setattr(host.os, "geteuid", lambda: 0)
    assert not host._supported_guest()
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.platform, "release", lambda: "4.4.0-19041-Microsoft")
    assert not host._supported_guest()
