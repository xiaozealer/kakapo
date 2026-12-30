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
VERSION=$(python3 scripts/release_version.py "$TAG")  # the tag decides, whatever version the repository has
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
python3 scripts/release_version.py "$TAG" "$TMP/source" >/dev/null
test -s "$TMP/source/src/kakapo/studio/web/index.html"
SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)" uv build --wheel --python 3.13 --out-dir "$TMP/wheels" "$TMP/source"
KAKAPO_UPDATE_TAG="$TAG" KAKAPO_APPLET='' bash scripts/make_app.sh "$TMP/source" "$APP"
test -x "$APP/Contents/MacOS/Kakapo"
mkdir -p "$STUDIO/scripts"
cp scripts/launch.sh scripts/mac/setup_runtime.sh "$STUDIO/scripts/"
bash scripts/installer_docs.sh "$STUDIO" "$TAG"
cp "$TMP/wheels/kakapo-$VERSION"-*.whl requirements/macos-{app,editor}-py313.txt "$STUDIO/"
# Reuse completed downloads across launches, but isolate incompatible versions.
key=$(cd "$STUDIO" && shasum -a 256 *.whl *.txt scripts/setup_runtime.sh | shasum -a 256 | cut -c1-20)
PLIST="$APP/Contents/Info.plist"
test "$(plutil -extract CFBundleShortVersionString raw "$PLIST")" = "$VERSION"
plutil -remove KakapoHome "$PLIST"
plutil -insert KakapoRuntime -string "$key" "$PLIST"
# Prevent an accidental return to shipping local runtimes or downloaded model files.
test ! -e "$STUDIO/runtime"
if find "$APP" \( -name site-packages -o -name '*.safetensors' -o -name '*.gguf' -o -name '*.pt' \) -print | grep .; then
  echo "Unexpected runtime or model files in the app." >&2
  exit 1
fi
ln -s /Applications "$TMP/image/Applications"
if [ "$IDENTITY" = - ]; then
  codesign --force --sign - "$APP"
  codesign --verify --deep --strict "$APP"
  "$APP/Contents/MacOS/Kakapo" --self-test
  hdiutil create -quiet -volname Kakapo -fs HFS+ -format UDZO -srcfolder "$TMP/image" "$TMP/$BASE.dmg"
  hdiutil verify -quiet "$TMP/$BASE.dmg"
else
  python3 -I scripts/mac/sign_release.py --local "$TMP/image" "$TMP/$BASE.dmg"
  "$APP/Contents/MacOS/Kakapo" --self-test
fi
mv "$TMP/$BASE.dmg" "$OUT/"
(cd "$OUT" && shasum -a 256 "$BASE.dmg" > "$BASE.dmg.sha256")
echo "$OUT/$BASE.dmg"
