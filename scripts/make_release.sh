#!/bin/bash
# Build the release download: "Install Kakapo.command", the installer pinned to one tag, in a zip.
#   GITHUB_REPOSITORY=owner/kakapo bash scripts/make_release.sh v0.3.0    ->  dist/Install-Kakapo-v0.3.0.zip
# Double-clicked, it opens Terminal and installs that version (macOS asks once, because it was downloaded:
# System Settings -> Privacy & Security -> Open Anyway).
set -euo pipefail
TAG="${1:?tag, e.g. v0.3.0}"
cd "$(dirname "$0")/.."
REPO="${GITHUB_REPOSITORY:?Set GITHUB_REPOSITORY to the release owner/repository}"
[[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || exit 1
[[ "$TAG" =~ ^v[A-Za-z0-9_.-]+$ ]] || exit 1
mkdir -p dist
OUT="$(mktemp -d dist/installer.XXXXXXXX)"
sed -e "s|^REPO=.*|REPO=\"$REPO\"|" -e "s/^REF=\"\${KAKAPO_REF:-main}\"/REF=\"\${KAKAPO_REF:-$TAG}\"/" scripts/install.sh > "$OUT/Install Kakapo.command"
grep -q "KAKAPO_REF:-$TAG" "$OUT/Install Kakapo.command"
chmod +x "$OUT/Install Kakapo.command"
cp LICENSE NOTICE "$OUT/"
mkdir "$OUT/sdk" "$OUT/docs"
cp sdk/LICENSE "$OUT/sdk/"
cp docs/LICENSING-SCOPE.md "$OUT/docs/"
printf 'Kakapo Studio %s\nSource and build scripts: https://github.com/%s/tree/%s\n' "$TAG" "$REPO" "$TAG" > "$OUT/SOURCE.txt"
(cd "$OUT" && zip -q -X installer.zip "Install Kakapo.command" LICENSE NOTICE sdk/LICENSE docs/LICENSING-SCOPE.md SOURCE.txt)
mv "$OUT/installer.zip" "dist/Install-Kakapo-$TAG.zip"
rm "$OUT/Install Kakapo.command" "$OUT/LICENSE" "$OUT/NOTICE" "$OUT/sdk/LICENSE" "$OUT/docs/LICENSING-SCOPE.md" "$OUT/SOURCE.txt"
rmdir "$OUT/sdk" "$OUT/docs" "$OUT"
echo "dist/Install-Kakapo-$TAG.zip"
