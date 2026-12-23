#!/bin/bash
# The app icon as PNGs for the README: scripts/mac/Kakapo.icon rendered as Liquid Glass by Apple's own tool
# (ictool, inside Xcode's Icon Composer; Xcode 26 or later), in the light and the dark style, with clear corners.
#   bash scripts/mac/export_icon.sh [pixels, default 512] [folder, default docs/media]
# Writes <folder>/icon.png and <folder>/icon-dark.png. Run it again when the icon changes.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PX="${1:-512}"
OUT="${2:-$HERE/../../docs/media}"
ICTOOL="$(xcode-select -p)/../Applications/Icon Composer.app/Contents/Executables/ictool"
[ -x "$ICTOOL" ] || { echo "Icon Composer's ictool was not found: it comes with Xcode 26 or later"; exit 1; }
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
for style in Default:icon.png Dark:icon-dark.png; do
  "$ICTOOL" "$HERE/Kakapo.icon" --export-image --output-file "$OUT/${style#*:}" --platform macOS --rendition "${style%%:*}" \
    --width "$PX" --height "$PX" --scale 1 >/dev/null
  [ -s "$OUT/${style#*:}" ] || { echo "ictool wrote no ${style#*:}"; exit 1; }
done
# the same pixels in a third of the bytes, when Pillow is there (it is in the studio's environment)
PY="$(command -v python3 || true)"; [ -x "$HERE/../../.venv/bin/python" ] && PY="$HERE/../../.venv/bin/python"
if [ -n "$PY" ] && "$PY" -c "import PIL" 2>/dev/null; then
  "$PY" - "$OUT/icon.png" "$OUT/icon-dark.png" <<'PYEOF'
import sys
from PIL import Image
for path in sys.argv[1:]:
    Image.open(path).save(path, optimize=True)
PYEOF
fi
echo "wrote $OUT/icon.png and $OUT/icon-dark.png ($PX px)"
