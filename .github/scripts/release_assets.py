"""Create a private draft, or refresh only the managed installer assets. `desktop` adds this system's desktop app."""

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True)


def installers(tag):
    return [Path("source/dist") / f"Kakapo-{tag}-{suffix}" for suffix in
            ("macOS-arm64.dmg", "Linux-x86_64-Setup", "Windows-x64-WSL2-Setup.exe")]


def desktop(tag, platform):
    """The desktop app's installer built on this system, renamed as the release names it."""
    pattern, suffix = {"win32": ("*Setup*.exe", "Windows-x64-Desktop-Experimental.exe"),
                       "linux": ("*_amd64.deb", "Linux-x86_64-Desktop-Experimental.deb")}[platform]
    built, = Path("source/desktop/dist").glob(pattern)
    return [built.rename(built.with_name(f"Kakapo-{tag}-{suffix}"))]


def refresh(tag, release_id, files):
    base = f"repos/{os.environ['GITHUB_REPOSITORY']}/releases"

    def assets():
        release = json.loads(gh("api", f"{base}/{release_id}"))
        if release["tag_name"] != tag or release["draft"] or release.get("immutable"):
            raise SystemExit("Published release changed")
        return {a["name"]: a for a in release["assets"]}

    def rename(asset, name):
        gh("api", "-X", "PATCH", f"{base}/assets/{asset['id']}", "-f", f"name={name}")

    # Upload under temporary names first. A failed upload must not remove a working installer.
    token = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    current = assets()
    staged = {f"pending-{token}-{f.name}": f for f in files}
    try:
        with tempfile.TemporaryDirectory(dir=files[0].parent) as temp:
            for name, path in staged.items():
                (Path(temp) / name).hardlink_to(path)
            gh("release", "upload", tag, *(Path(temp) / name for name in staged))
        uploaded = assets()
        for name, path in staged.items():
            with path.open("rb") as stream:
                digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            if uploaded[name]["state"] != "uploaded" or uploaded[name]["digest"] != digest:
                raise SystemExit(f"Upload verification failed for {name}")
        # Stop advertising the old signatures before the first file is replaced.
        if any(path.suffix == ".dmg" for path in files):
            for name in ("kakapo-update.json", "kakapo-appcast.xml"):
                if name in current:
                    gh("api", "-X", "DELETE", f"{base}/assets/{current[name]['id']}")
        for name, path in staged.items():
            old = current.get(path.name)
            if old:
                rename(old, f"previous-{token}-{path.name}")
            try:
                rename(uploaded[name], path.name)
            except subprocess.CalledProcessError:
                if old:
                    rename(old, path.name)
                raise
            if old:
                gh("api", "-X", "DELETE", f"{base}/assets/{old['id']}")
    except (subprocess.CalledProcessError, SystemExit, KeyError):
        # A multi-file upload can stop partway through. Only clean up temporary
        # names from this attempt, never an already promoted or previous asset.
        with contextlib.suppress(subprocess.CalledProcessError, SystemExit):
            for name, asset in assets().items():
                if name in staged and name not in current:
                    gh("api", "-X", "DELETE", f"{base}/assets/{asset['id']}")
        raise


def attach(tag, release_id, files=None):
    added = files is not None  # to the draft that the three installers made
    files = files or installers(tag)
    if not all(f.stat().st_size for f in files):
        raise SystemExit("Empty installer")
    if release_id:
        refresh(tag, release_id, files)
    elif added:
        gh("release", "upload", tag, *files, "--clobber")
    else:
        preview = ["--prerelease"] if "-" in tag else []
        gh("release", "create", tag, *files, "--draft", *preview, "--verify-tag",
           "--title", f"Kakapo {tag}", "--generate-notes")


if __name__ == "__main__":
    more = desktop(os.environ["TAG"], sys.platform) if sys.argv[1:] == ["desktop"] else None
    tag = os.environ["TAG"]
    attach(tag, os.environ["RELEASE_ID"], more)
    if os.environ.get("GITHUB_OUTPUT"):
        package = more[0] if more else installers(tag)[0]
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"{sys.platform if more else 'mac'}={digest}", file=output)
