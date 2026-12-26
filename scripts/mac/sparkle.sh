#!/bin/bash
# Sourced only by packaged Mac builds with a pinned public key.
sparkle_sdk() {
  local folder="$1"
  mkdir -p "$folder"
  (
    cd "$folder"
    curl -fLsS --retry 3 --proto '=https' --proto-redir '=https' \
      https://github.com/sparkle-project/Sparkle/releases/download/2.11.1/Sparkle-2.11.1.tar.xz -o dist.tar.xz
    echo 'd1ab0b72bb04127d1bc3c530a65521a69399149c772d18937e4b5a18a73ade98  dist.tar.xz' | shasum -a 256 -c -
    tar -xf dist.tar.xz
  )
}

configure_updates() {
  local plist="$1" tag="$2" version="$3" sdk="$4" build
  local key="${KAKAPO_UPDATE_PUBLIC_KEY:?missing update key}"
  [[ "$key" =~ ^[a-zA-Z0-9+/]{43}=$ ]] && [ "$(printf '%s' "$key" | base64 -D | base64)" = "$key" ] || {
    echo "Invalid update public key" >&2
    exit 1
  }
  build="$version"
  if [ "$tag" != "v$version" ]; then
    [[ "$tag" == "v$version-preview"* && "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-preview(\.([1-9][0-9]*))?$ ]] || {
      echo "Use the package version tag, optionally followed by -preview or -preview.N" >&2
      exit 1
    }
    build="${version}b${BASH_REMATCH[2]:-0}"
  fi
  cp "$sdk/LICENSE" "$NEW/Contents/Resources/Sparkle-LICENSE.txt"
  plutil -replace CFBundleVersion -string "$build" "$plist"
  plutil -insert KakapoReleaseTag -string "$tag" "$plist"
  plutil -insert SUPublicEDKey -string "$key" "$plist"
  plutil -insert SUFeedURL -string 'https://github.com/xiaozealer/kakapo/releases/latest/download/kakapo-appcast.xml' "$plist"
  for flag in SUEnableAutomaticChecks SUAllowsAutomaticUpdates SUAllowsPackageUpdates SUAutomaticallyUpdate SUAllowsKeyRotationBeforeExtraction; do
    plutil -insert "$flag" -bool NO "$plist"
  done
  for flag in SUVerifyUpdateBeforeExtraction SURequireSignedFeed SURequireFeedBundleIdentifier; do
    plutil -insert "$flag" -bool YES "$plist"
  done
}
