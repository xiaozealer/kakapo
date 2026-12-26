"""Exercise the upload and replacement sequence without publishing a release."""

import hashlib
import json
import runpy
import subprocess
import tomllib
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
    if scenario in ("replace", "bad digest", "upload error"):
        assets.update({6: "kakapo-appcast.xml", 7: "kakapo-update.json"})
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


@pytest.mark.parametrize("platform, built, name", [
    ("win32", "Kakapo Preview Setup 0.4.0.exe", f"Kakapo-{TAG}-Windows-x64-Desktop-Experimental.exe"),
    ("linux", "kakapo-desktop_0.4.0_amd64.deb", f"Kakapo-{TAG}-Linux-x86_64-Desktop-Experimental.deb"),
])
def test_the_desktop_app_joins_the_draft_and_never_publishes(build, monkeypatch, platform, built, name):
    attach, _ = build
    dist = Path("source/desktop/dist")
    dist.mkdir(parents=True)
    (dist / built).write_bytes(b"app")
    (dist / f"{built}.blockmap").write_bytes(b"map")
    files = attach.__globals__["desktop"](TAG, platform)
    assert [f.name for f in files] == [name] and files[0].read_bytes() == b"app"
    calls = []
    monkeypatch.setitem(attach.__globals__, "gh", lambda *args: calls.append(args))
    attach(TAG, "", files)
    assert calls == [("release", "upload", TAG, *files, "--clobber")]


def test_every_app_has_the_release_version():
    root = SCRIPT.parents[2]
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    for name in ("package.json", "package-lock.json"):
        assert json.loads((root / "desktop" / name).read_text(encoding="utf-8"))["version"] == version
    assert f'__version__ = "{version}"' in (root / "src/kakapo/__init__.py").read_text(encoding="utf-8")
