"""Community browsing and installation, exercising the same upload staging and review as local files."""
import hashlib
import io
import json
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.studio import plugin_marketplace as market
from kakapo.studio import plugins_api
from kakapo.studio.plugin_upload import UploadRefused
from tests.test_plugin_add_api import folder_files, zip_bytes

GITHUB = "https://github.com/publisher/project"
RELEASE = GITHUB + "/releases/download/v1.0.0/example.production-1.0.0.zip"
LINK = "/api/plugins/add/link"
MARKET = "/api/plugins/marketplace"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    app = FastAPI()
    changed = Mock()
    router = plugins_api.mount(app, tmp_path, on_change=changed)
    archive = zip_bytes(folder_files(Path(__file__).parent / "fixtures" / "book-workflow"))
    item = dict(id="example.production", name="Example production", version="1.0.0", kind="workflow",
                operations=["book_workflow/1"], backends=["studio"], sha256=hashlib.sha256(archive).hexdigest(),
                revision="1" * 40, description="Audio production", code_licence="AGPL-3.0-only", repository=GITHUB,
                download_url=RELEASE)
    calls = []

    def fetch(url, limit, deadline, **kw):
        calls.append(url)
        assert deadline > time.monotonic()
        if url == market.INDEX:
            return json.dumps({"plugins": [item]}).encode()
        if url == item["download_url"]:
            return archive
        raise AssertionError(url)

    monkeypatch.setattr(market, "_fetch", fetch)
    client = TestClient(app, client=("127.0.0.1", 50000))
    return SimpleNamespace(app=app, client=client, archive=archive, root=tmp_path / "work/plugins/example.production", item=item,
                           change=changed, calls=calls, staging=router.staging, choice={"id": item["id"], "sha256": item["sha256"]})


def test_directory_preview_confirm_update_and_remove(studio):
    s = studio
    assert not s.calls
    assert s.client.post(MARKET, json={}).json() == {"plugins": [s.item]}
    assert s.calls == [market.INDEX]
    response = s.client.post(LINK, json=s.choice)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert s.calls == [market.INDEX, market.INDEX, RELEASE]
    assert preview["ok"] and preview["listed"] and preview["kind"] == "workflow" and preview["runs_here"]
    assert preview["source_url"] == RELEASE and preview["sha256"] == s.choice["sha256"]
    assert not s.root.exists() and not s.change.called
    confirm = f"/api/plugins/add/{preview['token']}/confirm"
    assert TestClient(s.app).post(confirm, json={}).status_code == 403
    assert not s.root.exists()
    installed = s.client.post(confirm, json={})
    assert installed.status_code == 200, installed.text
    assert installed.json()["task"] == "book_workflow" and installed.json()["state"]["ready"]
    assert s.client.post(confirm, json={}).status_code == 404
    assert (s.root / "plugin.toml").is_file() and s.change.call_count == 1
    replacement = s.client.post(LINK, json=s.choice).json()
    assert replacement["replaces"]["id"] == s.choice["id"]
    replace = f"/api/plugins/add/{replacement['token']}/confirm"
    assert s.client.post(replace, json={}).status_code == 409
    assert s.client.post(replace, json={"replace": True}).status_code == 200
    assert s.change.call_count == 2
    assert s.client.delete("/api/plugins/example.production").status_code == 200
    assert not s.root.exists() and s.change.call_count == 3


def test_unlisted_zip_never_consults_the_directory_and_still_needs_review(studio):
    s = studio
    preview = s.client.post(LINK, json={"url": RELEASE}).json()
    assert s.calls == [RELEASE] and not preview["listed"]
    assert preview["ok"] and preview["source_url"] == RELEASE and preview["sha256"] == s.choice["sha256"]
    assert not s.root.exists()
    assert s.client.delete("/api/plugins/add/" + preview["token"]).status_code == 200
    assert not s.staging.items and not s.change.called


@pytest.mark.parametrize("alter", ["stale", "digest", "version", "id", "kind", "index"])
def test_changed_or_malformed_listing_cannot_stage_a_plugin(studio, alter):
    s = studio
    if alter == "stale":
        s.item["sha256"] = "0" * 64
    elif alter == "digest":
        s.item["sha256"] = s.choice["sha256"] = "0" * 64
    elif alter == "version":
        s.item["version"] = "1.0.1"
        s.item["download_url"] = RELEASE.replace("1.0.0", "1.0.1")
    elif alter == "id":
        s.item["id"] = s.choice["id"] = "publisher.other"
        s.item["download_url"] = RELEASE.replace("example.production", "publisher.other")
    elif alter == "kind":
        s.item["kind"] = "worker"
    else:
        s.item["download_url"] = "https://other.example/plugin.zip"
    result = s.client.post(LINK, json=s.choice)
    assert result.status_code == (502 if alter == "index" else 409), result.text
    if alter in {"stale", "index"}:
        assert s.calls == [market.INDEX]
    assert not s.staging.items and not s.root.exists() and not s.change.called


def test_link_is_local_only_and_requires_one_input(studio):
    s = studio
    for path in (LINK, MARKET):
        assert TestClient(s.app).post(path, json={"url": RELEASE}).status_code == 403
        forwarded = s.client.post(path, json={"url": RELEASE}, headers={"x-forwarded-for": "127.0.0.1"})
        assert forwarded.status_code == 403
    for req in ({}, {"id": "publisher.plugin"}, {"url": RELEASE, **s.choice}):
        assert s.client.post(LINK, json=req).status_code == 400
    assert not s.calls


def test_unlisted_url_cannot_bypass_zip_checks(studio, monkeypatch):
    s = studio
    monkeypatch.setattr(market, "_fetch", lambda *args: zip_bytes([("../escape", b"no")]))
    result = s.client.post(LINK, json={"url": "https://plugins.example.org/plugin.zip"})
    assert result.status_code == 400 and not s.staging.items and not s.root.exists()


@pytest.mark.parametrize("release", [True, False])
def test_github_project_finds_release_or_default_branch(monkeypatch, release):
    def fetch(url, limit, deadline, **kw):
        assert url == "https://api.github.com/repos/publisher/project/releases/latest" and kw["release_lookup"]
        if not release:
            return None
        return json.dumps({"assets": [dict(name="package.zip", browser_download_url=RELEASE)]}).encode()

    monkeypatch.setattr(market, "_fetch", fetch)
    expected = RELEASE if release else "https://codeload.github.com/publisher/project/zip/HEAD"
    assert market._github_zip(GITHUB + ".git", time.monotonic() + 5) == expected


@pytest.mark.parametrize("url", ["http://example.org/plugin.zip", "file:///tmp/p.zip", "https://user@example.org/plugin.zip",
                                 "https://localhost/plugin.zip", "https://host:8080/p.zip", "https://invalid\\name/file", "https://bad\nhost"])
def test_nonpublic_or_ambiguous_links_rejected(url):
    with pytest.raises(UploadRefused):
        market._parse(url)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.20.30.40", "169.254.169.254", "224.0.0.1", "::1", "::ffff:192.168.0.1", "64:ff9b::7f00:1"])
def test_every_address_checked_before_connection(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(None, ("8.8.8.8", 443)), (None, (address, 443))])
    with pytest.raises(UploadRefused):
        market._connect("host.example", time.monotonic() + 5)


def test_socket_connects_to_checked_address_without_resolving_again(monkeypatch):
    answers = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443))])
    sock = MagicMock()
    tls = MagicMock()
    monkeypatch.setattr(socket, "getaddrinfo", answers)
    monkeypatch.setattr(socket, "socket", lambda *a: sock)
    monkeypatch.setattr(market.ssl, "create_default_context", lambda: tls)
    conn = market._connect("files.example", time.monotonic() + 5)
    assert answers.call_count == 1 and conn.host == "files.example"
    raw = sock.__enter__.return_value
    raw.connect.assert_called_once_with(("8.8.8.8", 443))
    tls.wrap_socket.assert_called_once_with(raw, server_hostname="files.example")


def test_redirect_rechecks_url_and_stream_enforces_size(monkeypatch):
    conn = MagicMock()
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = 302
    response.getheader.return_value = "http://other.invalid/plugin.zip"
    connect = Mock(return_value=conn)
    monkeypatch.setattr(market, "_connect", connect)
    with pytest.raises(UploadRefused):
        market._fetch(RELEASE, 12, time.monotonic() + 2)
    assert connect.call_count == 1
    response.status, response.length = 200, None
    response.read1 = io.BytesIO(b"123456789").read1
    with pytest.raises(UploadRefused, match="size"):
        market._fetch(RELEASE, 8, time.monotonic() + 2)
