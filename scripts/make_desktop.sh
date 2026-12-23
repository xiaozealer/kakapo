#!/bin/bash
# Linux: add Kakapo to the desktop's applications menu. The entry opens the studio of one install folder in a
# window of its own (`kakapo app`: a native window with pywebview, else Chrome, Chromium, Edge or Brave in app
# mode, else a browser tab) and closing that window stops the studio.
#   bash scripts/make_desktop.sh <install folder> [folder for the entry; default ~/.local/share/applications]
set -euo pipefail
HOME_DIR="$(cd "${1:?install folder}" && pwd)"
APPS="${2:-${XDG_DATA_HOME:-$HOME/.local/share}/applications}"
FILE="$APPS/kakapo.desktop"
# a program's path in a desktop entry's Exec: in double quotes with \ before " ` $ and \, then every \ doubled (the
# rule for any text in an entry), and %% for %
quoted() { printf '"%s"' "$(printf '%s' "$1" | sed -e 's/[\\"`$]/\\&/g' -e 's/\\/\\\\/g' -e 's/%/%%/g')"; }
mkdir -p "$APPS"
cat > "$FILE" <<ENTRY
[Desktop Entry]
Type=Application
Version=1.0
Name=Kakapo
Comment=Create and edit speech, music and sound effects locally
Comment[zh_CN]=在本机创作和编辑语音、音乐与音效
Exec=$(quoted "$HOME_DIR/.venv/bin/kakapo") app
Path=$HOME_DIR
Icon=$HOME_DIR/src/kakapo/studio/icon.svg
Terminal=false
Categories=AudioVideo;Audio;
StartupWMClass=Kakapo
ENTRY
chmod 755 "$FILE"  # some desktops only start an entry that is marked as a program
if command -v update-desktop-database >/dev/null; then update-desktop-database "$APPS" 2>/dev/null || true; fi
echo "made $FILE"
