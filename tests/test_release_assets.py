"""Exercise the upload and replacement sequence without publishing a release."""

import hashlib
import json
import runpy
import subprocess
from pathlib import Path

import pytest

TAG = "v0.4.0-preview"
SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/release_assets.py"


@pytest.fixture
def build(tmp_path, monkeypatch):
    module = runpy.run_path(str(SCRIPT))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    files = module["installers"](TAG)
    files[0].parent.mkdir(parents=True)
    for path in files:
        path.write_bytes(path.name.encode())
    return module["attach"], files


def test_draft_never_publishes(build, monkeypatch):
    attach, files = build
    calls = []
    monkeypatch.setitem(attach.__globals__, "gh", lambda *args: calls.append(args))
    attach(TAG, "")
    assert calls == [("release", "create", TAG, *files, "--draft", "--prerelease", "--verify-tag",
                      "--title", f"Kakapo {TAG}", "--generate-notes")]


@pytest.mark.parametrize("scenario", ["empty", "replace", "upload error", "bad digest", "rename error"])
def test_published_release(build, monkeypatch, scenario):
    attach, files = build
    base = "repos/owner/repo/releases"
    assets = {1: "manual.pdf"}
    if scenario != "empty":
        assets.update({i: file.name for i, file in enumerate(files, 2)})
    original = assets.copy()
    digests = {}

    def gh(*args):
        if args[:3] == ("release", "upload", TAG):
            for i, path in enumerate(args[3:], 10):
                assets[i] = path.name
                digests[i] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
                if scenario == "upload error":
                    raise subprocess.CalledProcessError(1, "upload")
            if scenario == "bad digest":
                digests[12] = "wrong"
        elif args == ("api", base + "/77"):
            return json.dumps({"tag_name": TAG, "draft": False, "assets": [
                dict(name=name, id=i, state="uploaded", digest=digests.get(i)) for i, name in assets.items()]})
        else:
            assert args[:2] == ("api", "-X")
            i = int(args[3].removeprefix(base + "/assets/"))
            if args[2] == "DELETE":
                del assets[i]
            else:
                assert args[2] == "PATCH" and args[4] == "-f"
                name = args[5].removeprefix("name=")
                assert name not in assets.values()
                if scenario == "rename error" and i == 10:
                    raise subprocess.CalledProcessError(1, "rename")
                assets[i] = name

    monkeypatch.setitem(attach.__globals__, "gh", gh)
    if scenario in ("empty", "replace"):
        attach(TAG, "77")
        assert assets == {1: "manual.pdf", **{i: file.name for i, file in enumerate(files, 10)}}
    else:
        with pytest.raises((SystemExit, subprocess.CalledProcessError)):
            attach(TAG, "77")
        assert assets == original
