#!/bin/bash
# Build x86-64 Linux and Windows/WSL2 setup programs with the Go standard library.
set -euo pipefail
cd "$(dirname "$0")/.."
git diff --quiet HEAD -- scripts requirements src sdk pyproject.toml LICENSE NOTICE docs/LICENSING-SCOPE.md || {
  echo "Commit packaging inputs before building a release." >&2
  exit 1
}
version=$(git show HEAD:pyproject.toml | sed -n 's/^version = "\(.*\)"/\1/p')
tag="${1:-v$version-preview}"
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9][A-Za-z0-9.-]*)?$ && "${tag%%-*}" == "v$version" ]] ||
  { echo "Tag must match v$version, optionally with a prerelease suffix." >&2; exit 1; }
out="${KAKAPO_DIST:-$PWD/dist}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
linux="Kakapo-$tag-Linux-x86_64-Setup"
windows="Kakapo-$tag-Windows-x64-WSL2-Setup.exe"
sum="Kakapo-$tag-Setup.sha256"
for name in "$linux" "$windows" "$sum"; do
  [ ! -e "$out/$name" ] || { echo "Output exists: $out/$name" >&2; exit 1; }
done
bash scripts/installer_docs.sh "$tmp"
# Include only tracked application inputs from this revision, never local workspaces or model downloads.
git archive --add-file="$tmp/SOURCE.txt" --add-file="$tmp/README.md" --add-file="$tmp/README_zh-CN.md" \
  HEAD -- .python-version pyproject.toml MANIFEST.in LICENSE NOTICE \
  src sdk requirements/pipeline-linux-py313.txt scripts/install.sh scripts/launch.sh \
  scripts/make_desktop.sh scripts/windows docs/LICENSING-SCOPE.md docs/ASSISTANT_MODELS.md \
  docs/USAGE.md docs/MODELS.md docs/media/last-train.vsproj docs/media/last-train-zh.vsproj \
  | gzip -n > "$tmp/studio.tar.gz"
cp scripts/setup/{setup.go,setup.sh} "$tmp/"
export GOTOOLCHAIN=go1.27.5
[ "$(go env GOVERSION)" = "$GOTOOLCHAIN" ] || { echo "Build with $GOTOOLCHAIN." >&2; exit 1; }
cp "$(go env GOROOT)/LICENSE" "$tmp/GO-LICENSE"
cd "$tmp"
digest="$(shasum -a 256 studio.tar.gz | cut -d ' ' -f 1)"
build() {
  CGO_ENABLED=0 GOOS="$1" GOARCH=amd64 go build -trimpath -buildvcs=false \
    -ldflags="-s -w -X main.version=$tag -X main.digest=$digest" -o "$2" setup.go
}
build linux "$linux"
build windows "$windows"
# Run the identical Go payload verifier for the build host, even when cross-compiling.
CGO_ENABLED=0 go run -trimpath -ldflags="-X main.version=$tag -X main.digest=$digest" setup.go --verify
shasum -a 256 "$linux" "$windows" > "$sum"
mv "$linux" "$windows" "$sum" "$out/"
(cd "$out" && shasum -a 256 -c "$sum")
