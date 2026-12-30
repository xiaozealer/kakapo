"""Exercise the release steps without Apple credentials, network access or a user's keychain."""
import base64
import contextlib
import hashlib
import json
import plistlib
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SIGN = ROOT / "scripts/mac/sign_release.py"
SETUP = ROOT / "scripts/mac/configure_signing.py"


def script(path=SIGN):
    return runpy.run_path(str(path))["release" if path == SIGN else "configure"].__globals__


def config(tmp_path):
    return dict(KAKAPO_MAC_P12_BASE64=base64.b64encode(b"test certificate").decode(), KAKAPO_MAC_P12_PASSWORD="wrap",
                KAKAPO_APPLE_TEAM_ID="TEAM123456", KAKAPO_APPLE_ID="dev@example.invalid", KAKAPO_APPLE_APP_PASSWORD="app-secret",
                GITHUB_REF="refs/heads/main", GITHUB_REF_PROTECTED="true", RUNNER_TEMP=str(tmp_path),
                TAG="v1.2.3-preview.2", KAKAPO_UPDATE_PUBLIC_KEY="update-public-key")


def test_only_the_signing_step_can_access_apple_secrets():
    workflow = yaml.load((ROOT / ".github/workflows/release.yml").read_text(), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["release"]
    assert job["environment"] == "release" and "github.ref_protected" in job["if"]
    steps = job["steps"]
    assert "scripts/mac" in steps[0]["with"]["sparse-checkout"]
    assert "ref" not in steps[0]["with"]
    assert steps[-1]["id"] == "upload" and "shasum -a 256 -c" in steps[-1]["run"]
    sign = steps.pop(-2)
    assert sign["run"] == "python3 -I scripts/mac/sign_release.py --release"
    assert "working-directory" not in sign and "github.token" not in json.dumps(sign)
    assert sign["env"]["KAKAPO_APPLE_TEAM_ID"] == "${{ vars.KAKAPO_APPLE_TEAM_ID }}"
    for name in script()["SECRETS"]:
        assert sign["env"][name] == "${{ secrets." + name + " }}"
        assert name not in json.dumps(workflow)


def test_no_credentials_is_the_only_ad_hoc_case(tmp_path, capsys):
    s = script()
    s["release"]({})
    assert "::warning::" in capsys.readouterr().out
    for name in (s["TEAM"], *s["SECRETS"]):
        with pytest.raises(SystemExit, match="Incomplete"):
            s["release"]({name: "one"})
        env = config(tmp_path)
        del env[name]
        with pytest.raises(SystemExit, match="Incomplete"):
            s["release"](env)
    for override in ({"GITHUB_REF": "refs/heads/feature"}, {"GITHUB_REF_PROTECTED": "false"},
                     {"TAG": "../test"}, {"KAKAPO_APPLE_TEAM_ID": "invalid"}):
        with pytest.raises(SystemExit):
            s["release"](config(tmp_path) | override)


@pytest.mark.parametrize("field", ["CFBundleIdentifier", "CFBundleShortVersionString", "KakapoReleaseTag", "SUPublicEDKey"])
def test_reject_unexpected_app_before_opening_keychain(tmp_path, field):
    s = script()
    env = config(tmp_path)
    app = tmp_path / "Kakapo.app"
    (app / "Contents").mkdir(parents=True)
    info = dict(CFBundleIdentifier="dev.kakapo.studio", CFBundleShortVersionString="1.2.3",
                KakapoReleaseTag=env["TAG"], SUPublicEDKey=env["KAKAPO_UPDATE_PUBLIC_KEY"])
    info[field] = "mismatch"
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    calls = []
    s.update(mounted=lambda *_: contextlib.nullcontext(app), run=lambda tool, *args: calls.append(tool))
    with pytest.raises(SystemExit, match="Unexpected Kakapo"):
        s["release"](env)
    assert calls == ["codesign"]


@pytest.mark.parametrize("failure", ["", "import", "wrong team", "notary rejected", "staple", "validate", "open", "execute"])
def test_only_a_verified_image_replaces_the_build(tmp_path, monkeypatch, failure):
    monkeypatch.chdir(tmp_path)
    env = config(tmp_path)
    s = script()
    dmg = Path("source/dist/Kakapo-v1.2.3-preview.2-macOS-arm64.dmg")
    dmg.parent.mkdir(parents=True)
    dmg.write_bytes(b"original")
    calls = []

    def run(*args, private=False):
        assert all(name not in env for name in s["SECRETS"])
        calls.append(tuple(map(str, args)))
        if failure and failure in args:
            raise SystemExit("mock failure")
        if args[:2] == ("security", "find-identity"):
            team = "WRONG12345" if failure == "wrong team" else "TEAM123456"
            return f' 1) {"A" * 40} "Developer ID Application: Test ({team})"'.encode()
        if args[:2] == ("hdiutil", "create"):
            args[-1].write_bytes(b"signed")
        if args[:3] == ("xcrun", "notarytool", "submit"):
            return json.dumps({"status": "Invalid" if failure == "notary rejected" else "Accepted"})
        if args[:3] == ("xcrun", "stapler", "staple"):
            args[-1].write_bytes(b"stapled")

    def extract(path, work, tag, key):
        assert path == dmg and tag == env["TAG"] and key == "update-public-key"
        image = work / "image"
        (image / "Kakapo.app/Contents/Frameworks/Sparkle.framework").mkdir(parents=True)
        return image

    s.update(run=run, extract=extract)
    if failure:
        with pytest.raises(SystemExit):
            s["release"](env)
        assert dmg.read_bytes() == b"original"
        assert not dmg.with_suffix(".dmg.sha256").exists()
    else:
        s["release"](env)
        assert dmg.read_bytes() == b"stapled"
        assert dmg.with_suffix(".dmg.sha256").read_text().split() == [hashlib.sha256(b"stapled").hexdigest(), dmg.name]
        signed = [args for args in calls if args[0] == "codesign" and "--sign" in args]
        assert [Path(args[-1]).name for args in signed] == [
            "Downloader.xpc", "Installer.xpc", "Autoupdate", "Updater.app", "Sparkle.framework", "Kakapo.app", dmg.name]
        assert all("--timestamp" in args and "--keychain" in args for args in signed)
        assert all("runtime" in args for args in signed[:-1])
        assert "--entitlements" in signed[-2]
        assert [c[2] for c in calls if c[0] == "xcrun"] == ["store-credentials", "submit", "staple", "validate"]
        assert [c[3] for c in calls if c[0] == "spctl"] == ["open", "execute"]
    assert calls[-1][:2] == ("security", "delete-keychain")
    assert not list(tmp_path.rglob("*.p12"))


def test_setup_only_passes_secrets_to_gh_on_stdin(tmp_path):
    c = script(SETUP)
    cert = tmp_path / "test.p12"
    cert.write_bytes(b"test certificate")
    answers = iter(["TEAM123456", "dev@example.invalid", c["REPO"]])
    passwords = iter(["wrap", "app-secret"])
    commands = []
    c.update(sys=SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)), input=lambda _: next(answers),
             getpass=lambda _: next(passwords), subprocess=SimpleNamespace(
                 check_output=lambda _: json.dumps({"total_count": 1, "branch_policies": [{"type": "branch", "name": "main"}]}),
                 run=lambda args, **kw: commands.append((args, kw.get("input")))))
    c["configure"](cert)
    assert commands[0][0][1:4] == ["variable", "set", "KAKAPO_APPLE_TEAM_ID"]
    assert all("--env" in args and "release" in args and "github.com/xiaozealer/kakapo" in args for args, _ in commands)
    assert {args[3]: value.decode() for args, value in commands[1:]} == {k: config(tmp_path)[k] for k in script()["SECRETS"]}
    for args, value in commands[1:]:
        assert value.decode() not in args
