"""Sign an assembled app locally, or finish the tagged release DMG on a GitHub-hosted Mac.

The release workflow runs this file from protected main. No package installation,
tagged build script or app is executed while the temporary keychain is available.
"""
import base64
import contextlib
import hashlib
import json
import os
import plistlib
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

TEAM = "KAKAPO_APPLE_TEAM_ID"
P12 = "KAKAPO_MAC_P12_BASE64"
P12_PASSWORD = "KAKAPO_MAC_P12_PASSWORD"
APPLE_ID = "KAKAPO_APPLE_ID"
APP_PASSWORD = "KAKAPO_APPLE_APP_PASSWORD"
SECRETS = (P12, P12_PASSWORD, APPLE_ID, APP_PASSWORD)
ENTITLEMENTS = Path(__file__).with_name("Kakapo.entitlements")
PROFILE = "kakapo-release"


def run(tool, *args, private=False):
    # Never include arguments in a traceback. security and notarytool take passwords.
    result = subprocess.run([tool, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE if private else None)
    if result.returncode:
        operation = " ".join((tool, *args[:2])) if tool == "xcrun" else f"{tool} {args[0]}"
        raise SystemExit(f"{operation} failed (exit {result.returncode})")
    return result.stdout


def credentials(env):
    values = {name: env.pop(name, "") for name in (TEAM, *SECRETS)}
    if not any(values.values()):
        return None
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise SystemExit("Incomplete Apple signing configuration. Missing " + ", ".join(missing))
    if not re.fullmatch("[A-Z0-9]{10}", values[TEAM]):
        raise SystemExit("Expected a ten-character Apple Team ID")
    return values


@contextlib.contextmanager
def signing_identity(work, config):
    keychain = work / "signing.keychain-db"
    cert = work / "identity.p12"
    password = secrets.token_hex(32)
    cert.write_bytes(base64.b64decode(config[P12].strip(), validate=True))
    run("security", "create-keychain", "-p", password, keychain, private=True)
    try:
        run("security", "set-keychain-settings", "-lut", "7200", keychain)
        run("security", "unlock-keychain", "-p", password, keychain, private=True)
        run("security", "import", cert, "-k", keychain, "-f", "pkcs12", "-P", config[P12_PASSWORD],
            "-T", "/usr/bin/codesign", private=True)
        cert.unlink()
        run("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s", "-k",
            password, keychain, private=True)
        identities = run("security", "find-identity", "-v", "-p", "codesigning", keychain).decode()
        matches = re.findall(r'([0-9A-Fa-f]{40}) "Developer ID Application: .*? \(' + config[TEAM] + r'\)"', identities)
        if len(matches) != 1:
            raise SystemExit("Expected one valid Developer ID Application identity for the configured team")
        run("xcrun", "notarytool", "store-credentials", PROFILE, "--keychain", keychain, "--validate",
            "--apple-id", config[APPLE_ID], "--team-id", config[TEAM], "--password", config[APP_PASSWORD], private=True)
        yield matches[0], keychain
    finally:
        run("security", "delete-keychain", keychain)


@contextlib.contextmanager
def mounted(dmg, folder):
    folder.mkdir()
    run("hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", folder, dmg)
    try:
        yield folder / "Kakapo.app"
    finally:
        run("hdiutil", "detach", folder)


def extract(dmg, work, tag, update_key):
    image = work / "image"
    image.mkdir()
    with mounted(dmg, work / "original") as app:
        run("codesign", "--verify", "--deep", "--strict", app)
        with (app / "Contents/Info.plist").open("rb") as fp:
            info = plistlib.load(fp)
        if (info.get("CFBundleIdentifier") != "dev.kakapo.studio"
                or info.get("CFBundleShortVersionString") != tag[1:].split("-")[0]
                or info.get("KakapoReleaseTag") != tag or not update_key or info.get("SUPublicEDKey") != update_key):
            raise SystemExit("Unexpected Kakapo identity, version or updater key")
        run("ditto", app, image / "Kakapo.app")
    (image / "Applications").symlink_to("/Applications")
    return image


def sign_image(image, dmg, identity, profile, keychain=None):
    app = image / "Kakapo.app"
    options = ["--sign", identity, "--timestamp"]
    if keychain:
        options.extend(["--keychain", keychain])
    framework = app / "Contents/Frameworks/Sparkle.framework"
    # Sign each nested service before signing its parent. Only the app needs microphone access.
    if framework.is_dir():
        for item in ("XPCServices/Downloader.xpc", "XPCServices/Installer.xpc", "Autoupdate", "Updater.app"):
            run("codesign", "--force", "--options", "runtime", *options, framework / "Versions/Current" / item)
        run("codesign", "--force", "--options", "runtime", *options, framework)
    run("codesign", "--force", "--options", "runtime", "--entitlements", ENTITLEMENTS, *options, app)
    run("codesign", "--verify", "--deep", "--strict", app)
    run("hdiutil", "create", "-quiet", "-volname", "Kakapo", "-fs", "HFS+", "-format", "UDZO", "-srcfolder", image, dmg)
    run("hdiutil", "verify", "-quiet", dmg)
    run("codesign", *options, dmg)
    if profile:
        auth = ["--keychain-profile", profile]
        if keychain:
            auth.extend(["--keychain", keychain])
        result = json.loads(run("xcrun", "notarytool", "submit", dmg, *auth, "--wait", "--timeout", "60m",
                                "--output-format", "json", "--no-progress"))
        print("Notary submission", result.get("id"), result.get("status"), flush=True)
        if result.get("status") != "Accepted":
            raise SystemExit("Apple did not accept the disk image. Review the submission ID with notarytool log.")
        run("xcrun", "stapler", "staple", dmg)
        run("xcrun", "stapler", "validate", dmg)
        run("codesign", "--verify", "--strict", dmg)
        run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", "--verbose", dmg)
        with mounted(dmg, image.parent / "verified") as installed:
            run("codesign", "--verify", "--deep", "--strict", installed)
            run("spctl", "--assess", "--type", "execute", "--verbose", installed)


def release(env):
    config = credentials(env)
    if not config:
        print("::warning::Apple signing is not configured. This ad hoc build will trigger Gatekeeper.")
        return
    if env.get("GITHUB_REF") != "refs/heads/main" or env.get("GITHUB_REF_PROTECTED") != "true":
        raise SystemExit("Apple signing requires protected main")
    tag = env["TAG"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-preview(?:\.[1-9][0-9]*)?)?", tag):
        raise SystemExit("Invalid release tag")
    dmg = Path("source/dist") / f"Kakapo-{tag}-macOS-arm64.dmg"
    with tempfile.TemporaryDirectory(dir=env["RUNNER_TEMP"]) as tmp:
        work = Path(tmp)
        image = extract(dmg, work, tag, env.get("KAKAPO_UPDATE_PUBLIC_KEY"))
        signed = work / dmg.name
        with signing_identity(work, config) as (identity, keychain):
            sign_image(image, signed, identity, PROFILE, keychain)
        signed.replace(dmg)
        sha = hashlib.sha256(dmg.read_bytes()).hexdigest()
        dmg.with_suffix(".dmg.sha256").write_text(f"{sha}  {dmg.name}\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["--release"]:
        release(os.environ)
    elif len(sys.argv) == 4 and sys.argv[1] == "--local":
        sign_image(Path(sys.argv[2]), Path(sys.argv[3]), os.environ["KAKAPO_SIGN_IDENTITY"], os.getenv("KAKAPO_NOTARY_PROFILE"))
    else:
        raise SystemExit("Expected --release or --local <image folder> <output.dmg>")
