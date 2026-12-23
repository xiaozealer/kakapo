#!/bin/bash
# Build Kakapo for iPhone (ios/) and install it on your iPhone: a remote for the studio on this Mac (add an ebook,
# have the studio make it, listen to each chapter as it is finished). Needs Xcode, and the iPhone paired with this Mac
# (connected by cable the first time) with Developer Mode on (Settings > Privacy & Security).
#
#   scripts/make_iphone.sh            build, install and open it on the iPhone
#   scripts/make_iphone.sh build      only build and sign it
#
# Signing: the team of this Mac's "Apple Development" certificate (KAKAPO_TEAM to choose another). With a free
# Apple Account the app opens for 7 days, then run this again; a paid developer account makes it a year.
# The iPhone: the first paired one (KAKAPO_DEVICE: its UDID or name).
set -euo pipefail
cd "$(dirname "$0")/../ios"

TEAM="${KAKAPO_TEAM:-$(security find-certificate -c "Apple Development" -p 2>/dev/null | openssl x509 -noout -subject 2>/dev/null | sed -n 's/.*OU=\([A-Z0-9]*\).*/\1/p')}"
if [ -z "$TEAM" ]; then
  echo "No Apple Development certificate on this Mac. Open ios/Kakapo.xcodeproj in Xcode, sign in under Settings > Accounts," >&2
  echo "pick your team under Signing & Capabilities, and run this again (or set KAKAPO_TEAM)." >&2
  exit 1
fi
BUNDLE="dev.kakapo.iphone.$TEAM"  # a bundle id is unique to one team
DERIVED="build"

DEVICE="${KAKAPO_DEVICE:-}"
if [ -z "$DEVICE" ] && [ "${1:-}" != "build" ]; then
  LIST="$(mktemp)"
  xcrun devicectl list devices --json-output "$LIST" >/dev/null
  DEVICE="$(python3 -c '
import json, sys
for d in json.load(open(sys.argv[1]))["result"]["devices"]:
    hw, conn = d["hardwareProperties"], d["connectionProperties"]
    if hw.get("platform") == "iOS" and hw.get("reality") == "physical" and conn.get("pairingState") == "paired":
        print(hw["udid"]); break' "$LIST")"
  rm -f "$LIST"
  if [ -z "$DEVICE" ]; then
    echo "No paired iPhone. Connect it by cable, unlock it and tap Trust, then run this again." >&2
    exit 1
  fi
fi

# The phone key: the studio answers the iPhone on this network only when it brings it (studio/custom/phone_key, made
# once; the studio listens on the network only when it is there). Built into the app, so there is nothing to type.
KEYFILE="../studio/custom/phone_key"
if [ ! -s "$KEYFILE" ]; then
  mkdir -p "$(dirname "$KEYFILE")"
  (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$KEYFILE")
  echo "Made the studio's phone key ($KEYFILE). Quit and reopen Kakapo on the Mac so the iPhone can reach it."
fi
KEY="$(tr -d '[:space:]' < "$KEYFILE")"

# The studio's address the app starts with: KAKAPO_ADDRESS, else this Mac on the local network
# (http://<name>.local:8770: the iPhone reaches it on the same Wi-Fi).
ADDRESS="${KAKAPO_ADDRESS:-http://$(scutil --get LocalHostName).local:8770}"
echo "The app starts with the studio at $ADDRESS"

DEST="generic/platform=iOS"
[ -n "$DEVICE" ] && DEST="id=$DEVICE"
echo "Building Kakapo for iPhone (team $TEAM)…"
if ! xcodebuild -project Kakapo.xcodeproj -scheme Kakapo -configuration Release -destination "$DEST" \
  -derivedDataPath "$DERIVED" -allowProvisioningUpdates DEVELOPMENT_TEAM="$TEAM" PRODUCT_BUNDLE_IDENTIFIER="$BUNDLE" \
  KAKAPO_ADDRESS="$ADDRESS" KAKAPO_KEY="$KEY" \
  build -quiet; then
  echo >&2
  echo "The build failed. If it says \"No Accounts\" or \"No profiles\": open Xcode > Settings > Accounts, sign in with your" >&2
  echo "Apple Account (a free one will do), and run this again; Xcode then makes the app's signing profile itself." >&2
  exit 1
fi
APP="$DERIVED/Build/Products/Release-iphoneos/Kakapo.app"
echo "Built $APP"
[ "${1:-}" = "build" ] && exit 0

echo "Installing on the iPhone (unlock it if asked)…"
xcrun devicectl device install app --device "$DEVICE" "$APP"
if ! xcrun devicectl device process launch --device "$DEVICE" "$BUNDLE" >/dev/null 2>&1; then
  echo "Installed, but the iPhone has not trusted your developer profile yet (the first time only): on the iPhone, open"
  echo "Settings > General > VPN & Device Management, tap your Apple Development profile, and tap Trust. Then open Kakapo."
fi
echo "Kakapo is on your iPhone, set to the studio at $ADDRESS. On the same Wi-Fi as this Mac, open a book and tap"
echo "the download button to keep its chapters on the iPhone (docs/IPHONE.md)."
