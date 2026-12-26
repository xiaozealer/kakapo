#!/bin/bash
# The Apple silicon app in a disk image. Signed ad hoc, unless these are set:
#   KAKAPO_SIGN_IDENTITY   a "Developer ID Application: ..." certificate in the keychain
#   KAKAPO_NOTARY_PROFILE  credentials saved with `xcrun notarytool store-credentials <profile>`; Apple then checks the
#                          image and its ticket is stapled on, so it opens without a Gatekeeper warning
set -euo pipefail
cd "$(dirname "$0")/.."
git diff --quiet HEAD -- scripts requirements src sdk pyproject.toml LICENSE NOTICE docs/LICENSING-SCOPE.md || {
  echo "Commit packaging inputs before building a release." >&2
  exit 1
}
[ "$(uname -sm)" = "Darwin arm64" ] || { echo "Build on an Apple silicon Mac." >&2; exit 1; }
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
TAG="${1:-v$VERSION-preview}"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9][A-Za-z0-9.-]*)?$ ]] && [ "${TAG%%-*}" = "v$VERSION" ] ||
  { echo "Tag must match v$VERSION, optionally with a prerelease suffix." >&2; exit 1; }
IDENTITY="${KAKAPO_SIGN_IDENTITY:--}"
PROFILE="${KAKAPO_NOTARY_PROFILE:-}"
if [ -n "$PROFILE" ] && [[ "$IDENTITY" != "Developer ID Application:"* ]]; then
  echo "Notarization needs KAKAPO_SIGN_IDENTITY to name a Developer ID Application certificate." >&2; exit 1
fi
BASE="Kakapo-$TAG-macOS-arm64"
OUT="${KAKAPO_DIST:-$PWD/dist}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
if [ -e "$OUT/$BASE.dmg" ] || [ -e "$OUT/$BASE.dmg.sha256" ]; then
  echo "Use a fresh KAKAPO_DIST or a new tag. The output already exists." >&2; exit 1
fi
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
APP="$TMP/image/Kakapo.app"
STUDIO="$APP/Contents/Resources/Studio"
mkdir -p "$TMP/source" "$TMP/image"
# Include only Kakapo itself. Models, Python and third-party libraries are all opt-in downloads.
git archive HEAD -- src sdk LICENSE NOTICE MANIFEST.in README.md pyproject.toml docs/LICENSING-SCOPE.md \
  | tar -xf - -C "$TMP/source"
test -s "$TMP/source/src/kakapo/studio/web/index.html"
SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)" uv build --wheel --python 3.13 --out-dir "$TMP/wheels" "$TMP/source"
KAKAPO_UPDATE_TAG="$TAG" KAKAPO_APPLET='' bash scripts/make_app.sh "$PWD" "$APP"
test -x "$APP/Contents/MacOS/Kakapo"
mkdir -p "$STUDIO/scripts"
cp scripts/launch.sh scripts/mac/setup_runtime.sh "$STUDIO/scripts/"
bash scripts/installer_docs.sh "$STUDIO"
cp "$TMP/wheels"/kakapo-*.whl requirements/macos-{app,editor}-py313.txt "$STUDIO/"
# Reuse completed downloads across launches, but isolate incompatible versions.
key=$(cd "$STUDIO" && shasum -a 256 *.whl *.txt scripts/setup_runtime.sh | shasum -a 256 | cut -c1-20)
PLIST="$APP/Contents/Info.plist"
plutil -remove KakapoHome "$PLIST"
plutil -insert KakapoRuntime -string "$key" "$PLIST"
# Prevent an accidental return to shipping local runtimes or downloaded model files.
test ! -e "$STUDIO/runtime"
if find "$APP" \( -name site-packages -o -name '*.safetensors' -o -name '*.gguf' -o -name '*.pt' \) -print | grep .; then
  echo "Unexpected runtime or model files in the app." >&2
  exit 1
fi
ln -s /Applications "$TMP/image/Applications"
if [ "$IDENTITY" = - ]; then codesign --force --sign - "$APP"
else
  # Sign inside out so the hardened app and its embedded framework have the same team.
  framework="$APP/Contents/Frameworks/Sparkle.framework"
  if [ -d "$framework" ]; then
    for component in XPCServices/Downloader.xpc XPCServices/Installer.xpc Autoupdate Updater.app; do
      codesign --force --options runtime --timestamp --sign "$IDENTITY" "$framework/Versions/Current/$component"
    done
    codesign --force --options runtime --timestamp --sign "$IDENTITY" "$framework"
  fi
  codesign --force --options runtime --timestamp --entitlements scripts/mac/Kakapo.entitlements --sign "$IDENTITY" "$APP"
fi
codesign --verify --deep --strict "$APP"
"$APP/Contents/MacOS/Kakapo" --self-test
hdiutil create -quiet -volname Kakapo -fs HFS+ -format UDZO -srcfolder "$TMP/image" "$TMP/$BASE.dmg"
hdiutil verify -quiet "$TMP/$BASE.dmg"
if [ "$IDENTITY" != - ]; then codesign --timestamp --sign "$IDENTITY" "$TMP/$BASE.dmg"; fi
if [ -n "$PROFILE" ]; then
  xcrun notarytool submit "$TMP/$BASE.dmg" --keychain-profile "$PROFILE" --wait
  xcrun stapler staple "$TMP/$BASE.dmg"  # fails when Apple did not accept the image
  spctl --assess --type open --context context:primary-signature --verbose "$TMP/$BASE.dmg"
fi
mv "$TMP/$BASE.dmg" "$OUT/"
(cd "$OUT" && shasum -a 256 "$BASE.dmg" > "$BASE.dmg.sha256")
echo "$OUT/$BASE.dmg"
