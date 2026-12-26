#!/bin/bash
# Package Kakapo for one install folder. The native app owns its own local server.
# The browser-only fallback uses the standalone launcher.
#   bash scripts/make_app.sh <install folder> <path of the .app>
# It is built here, from scripts/mac, with the Xcode command-line tools (swiftc; no Xcode project),
# so macOS does not ask about an app from an unidentified developer. Without them (xcode-select --install gets them)
# it makes the earlier small app that opens the studio in the browser instead; KAKAPO_APPLET=1 makes that one too.
set -euo pipefail
HOME_DIR="$(cd "${1:?install folder}" && pwd)"
APP="${2:?path of the app}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
NEW="$TMP/Kakapo.app"
LAUNCH="$HOME_DIR/scripts/launch.sh"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$HOME_DIR/pyproject.toml" 2>/dev/null | head -n 1)"

SWIFTC=""
if [ -z "${KAKAPO_APPLET:-}" ] && xcode-select -p >/dev/null 2>&1; then  # xcode-select -p asks nothing; xcrun alone may
  SWIFTC="$(xcrun --sdk macosx --find swiftc 2>/dev/null || true)"
fi

if [ -n "$SWIFTC" ]; then
  mkdir -p "$NEW/Contents/MacOS" "$NEW/Contents/Resources"
  # through xcrun, which names the SDK to the linker: an app that does not say which SDK it was built with is run by
  # macOS as an old app (WebKit then leaves out newer features, such as the popovers the studio's page uses)
  SPARKLE=()
  if [ -n "${KAKAPO_UPDATE_PUBLIC_KEY:-}" ] && [ -n "${KAKAPO_UPDATE_TAG:-}" ]; then
    source "$HERE/mac/sparkle.sh"
    sparkle_sdk "$TMP/sdk"
    # The icon renderer below also loads Sparkle at launch.
    mkdir -p "$NEW/Contents/Frameworks"
    ditto "$TMP/sdk/Sparkle.framework" "$NEW/Contents/Frameworks/Sparkle.framework"
    SPARKLE=(-D KAKAPO_UPDATES -F "$TMP/sdk" -framework Sparkle -Xlinker -rpath -Xlinker @executable_path/../Frameworks "$HERE/mac/AppUpdates.swift")
  fi
  xcrun --sdk macosx swiftc ${SPARKLE[@]+"${SPARKLE[@]}"} -O -swift-version 5 -target "$(uname -m)-apple-macos12.0" -o "$NEW/Contents/MacOS/Kakapo" \
    "$HERE/mac/Kakapo.swift" "$HERE/mac/FileEditor.swift" "$HERE/mac/FileService.swift" \
    -framework Cocoa -framework WebKit -framework AVFoundation -framework SwiftUI -framework Security
  # the icon. With Xcode (26 or later) it is the Liquid Glass one: the layers of scripts/mac/Kakapo.icon (an Icon
  # Composer document: a teal tile, and the kākāpō as stacked glass layers), compiled by Xcode's actool into Assets.car, where
  # macOS finds it by CFBundleIconName and renders the glass itself, also dark, tinted and clear. actool writes the
  # .icns of the same picture for macOS before 26.
  cp "$HERE/../src/kakapo/studio/icon.svg" "$NEW/Contents/Resources/kakapo.svg"
  GLASS=""
  ACTOOL="$(xcrun --find actool 2>/dev/null || true)"
  if [ -n "$ACTOOL" ] && [ -z "${KAKAPO_FLAT_ICON:-}" ]; then
    mkdir "$TMP/icon"
    if "$ACTOOL" "$HERE/mac/Kakapo.icon" --compile "$TMP/icon" --app-icon Kakapo --platform macosx --minimum-deployment-target 12.0 \
        --output-partial-info-plist "$TMP/icon/partial.plist" >/dev/null 2>&1 \
        && [ -s "$TMP/icon/Assets.car" ] && [ -s "$TMP/icon/Kakapo.icns" ] && grep -q CFBundleIconName "$TMP/icon/partial.plist"; then
      cp "$TMP/icon/Assets.car" "$TMP/icon/Kakapo.icns" "$NEW/Contents/Resources/"
      GLASS=1
    fi
  fi
  if [ -z "$GLASS" ]; then  # the command-line tools alone have no actool (or an Xcode before 26): the icon drawn by the app itself, flat
    "$NEW/Contents/MacOS/Kakapo" --render-icon "$TMP/icon.png"
    mkdir "$TMP/Kakapo.iconset"
    for s in 16 32 128 256 512; do
      sips -z $s $s "$TMP/icon.png" --out "$TMP/Kakapo.iconset/icon_${s}x${s}.png" >/dev/null
      sips -z $((s * 2)) $((s * 2)) "$TMP/icon.png" --out "$TMP/Kakapo.iconset/icon_${s}x${s}@2x.png" >/dev/null
    done
    iconutil -c icns -o "$NEW/Contents/Resources/Kakapo.icns" "$TMP/Kakapo.iconset"
  fi
  # the languages the app has (its words are in the app and the page): with these macOS runs it in the system's language,
  # or the one set for it in System Settings > Language & Region, and shows its own panels (the file chooser) in it
  mkdir -p "$NEW/Contents/Resources/en.lproj" "$NEW/Contents/Resources/zh-Hans.lproj"
  printf '/* Kakapo */\n' > "$NEW/Contents/Resources/en.lproj/Localizable.strings"
  printf '/* Kakapo */\n' > "$NEW/Contents/Resources/zh-Hans.lproj/Localizable.strings"
  PLIST="$NEW/Contents/Info.plist"
  cat > "$PLIST" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key><string>en</string>
	<key>CFBundleLocalizations</key><array><string>en</string><string>zh-Hans</string></array>
	<key>CFBundleExecutable</key><string>Kakapo</string>
	<key>CFBundleIconFile</key><string>Kakapo</string>
	<key>CFBundleIdentifier</key><string>dev.kakapo.studio</string>
	<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
	<key>CFBundleName</key><string>Kakapo</string>
	<key>CFBundleDisplayName</key><string>Kakapo</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>CFBundleShortVersionString</key><string>0</string>
	<key>CFBundleVersion</key><string>0</string>
	<key>LSApplicationCategoryType</key><string>public.app-category.music</string>
	<key>LSMinimumSystemVersion</key><string>12.0</string>
	<key>NSHighResolutionCapable</key><true/>
	<key>NSSupportsAutomaticGraphicsSwitching</key><true/>
	<key>NSMicrophoneUsageDescription</key><string>Kakapo records your voice when you add a voice by recording it.</string>
	<key>NSHumanReadableCopyright</key><string>Copyright 2026 Zile Xiao · Kakapo Studio (AGPL-3.0-only)</string>
	<key>CFBundleDocumentTypes</key>
	<array>
		<dict>
			<key>CFBundleTypeName</key><string>Audio and video</string>
			<key>CFBundleTypeRole</key><string>Editor</string>
			<key>LSHandlerRank</key><string>Alternate</string>
			<key>LSItemContentTypes</key>
			<array><string>public.audio</string><string>public.movie</string><string>public.video</string></array>
		</dict>
	</array>
	<key>NSServices</key>
	<array>
		<dict>
			<key>NSMenuItem</key>
			<dict><key>default</key><string>Edit with Kakapo…</string><key>zh-Hans</key><string>使用 Kakapo 编辑…</string></dict>
			<key>NSMessage</key><string>editWithKakapo</string>
			<key>NSPortName</key><string>Kakapo</string>
			<key>NSSendFileTypes</key>
			<array><string>public.audio</string><string>public.movie</string><string>public.video</string></array>
			<key>NSSendTypes</key>
			<array><string>public.file-url</string><string>NSFilenamesPboardType</string></array>
			<key>NSRequiredContext</key><dict/>
		</dict>
	</array>
	<key>KakapoHome</key><string></string>
</dict>
</plist>
EOF
  plutil -replace KakapoHome -string "$HOME_DIR" "$PLIST"  # plutil writes the folder's name safely (&, <, quotes)
  plutil -replace CFBundleShortVersionString -string "${VERSION:-0}" "$PLIST"
  plutil -replace CFBundleVersion -string "${VERSION:-0}" "$PLIST"
  if [ -n "$GLASS" ]; then plutil -insert CFBundleIconName -string Kakapo "$PLIST"; fi  # the icon in Assets.car
  if [ "${#SPARKLE[@]}" -gt 0 ]; then
    configure_updates "$PLIST" "$KAKAPO_UPDATE_TAG" "$VERSION" "$TMP/sdk"
  fi
  plutil -lint "$PLIST" >/dev/null
else
  if [ -z "${KAKAPO_APPLET:-}" ]; then
    echo "The Xcode command-line tools are not installed, so this Kakapo opens the studio in your browser."
    echo "For Kakapo in its own window: xcode-select --install, then: bash $HERE/make_app.sh $HOME_DIR $APP"
  fi
  cat > "$TMP/Kakapo.applescript" <<EOF
on run
	try
		do shell script quoted form of "$LAUNCH" & " start"
	on error errText
		display alert "Kakapo could not start" message errText as critical
		quit
	end try
end run

on reopen
	do shell script quoted form of "$LAUNCH" & " start"
end reopen

on quit
	try
		do shell script quoted form of "$LAUNCH" & " stop"
	end try
	continue quit
end quit
EOF
  osacompile -s -o "$NEW" "$TMP/Kakapo.applescript"  # -s: stays open, so Quit (Dock, Cmd-Q) stops the studio
  /usr/libexec/PlistBuddy -c "Set :CFBundleName Kakapo" "$NEW/Contents/Info.plist" 2>/dev/null || true
  /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string dev.kakapo.studio" "$NEW/Contents/Info.plist" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier dev.kakapo.studio" "$NEW/Contents/Info.plist"
fi
# Carry the same notices in the native and AppleScript launchers before signing.
TERMS="$NEW/Contents/Resources/Licenses"
mkdir -p "$TERMS/sdk" "$TERMS/docs"
cp "$HERE/../LICENSE" "$HERE/../NOTICE" "$TERMS/"
cp "$HERE/../sdk/LICENSE" "$TERMS/sdk/"
cp "$HERE/../docs/LICENSING-SCOPE.md" "$TERMS/docs/"
cp "$HERE/../src/kakapo/studio/web/licenses.txt" "$TERMS/web-licenses.txt"
codesign --force --sign - "$NEW" 2>/dev/null || true  # ad hoc, made on this Mac

# replace the old app only now that the new one is made
mkdir -p "$(dirname "$APP")"
rm -rf "$APP"
ditto "$NEW" "$APP"
touch "$APP"  # Finder and the Dock pick up the new icon
echo "made $APP"
