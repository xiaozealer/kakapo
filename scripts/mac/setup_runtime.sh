#!/bin/bash
# Only called after a choice in the Mac app. No shell profile, existing Python or developer tools required for the editor.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
cd "$(dirname "$0")/.."
case "$1" in
  editor) pins=macos-editor-py313.txt ;;
  ai) pins=macos-app-py313.txt ;;
  *) exit 2 ;;
esac
root="$2"
target="$root/$1"
mkdir -p "$root"
# Install into a separate environment. A failed optional download never alters a working editor.
if ! shlock -p "$$" -f "$root/.installing"; then
  echo 'Setup is already running. Wait for it to finish before retrying.' >&2
  exit 1
fi
lock=$(mktemp -d "$root/download.XXXXXXXX")
child=
trap 'rm -rf "$lock"; rm -f "$root/.installing"' EXIT
trap 'if [ -n "$child" ]; then kill "$child" 2>/dev/null || true; wait "$child" || true; fi; exit 130' INT TERM HUP
run() {
  "$@" &
  child=$!
  wait "$child"
  child=
}
[ ! -f "$target/.ready" ] || [ ! -x "$target/bin/python" ] || exit 0
export UV_PYTHON_INSTALL_DIR="$(dirname "$root")/python"
export UV_NO_PROGRESS=1 UV_NO_CONFIG=1 UV_NO_MODIFY_PATH=1
uv="$(dirname "$root")/uv-0.13.10/uv"
if [ ! -x "$uv" ]; then
  echo "Downloading the package manager"
  url=https://files.pythonhosted.org/packages/5b/d6/78204b698ed27b425b9660105af4b388a379b0435ea2e77e783feca3f180/uv-0.13.10-py3-none-macosx_11_0_arm64.whl
  run /usr/bin/curl -q -fsSL --proto '=https' --retry 2 --connect-timeout 20 --max-time 600 "$url" -o "$lock/uv.whl"
  expected=2a9ff188b442419c7aadebc445fcc1f287b25f99af50fa6d563b90cc0047b7cf
  [ "$(shasum -a 256 "$lock/uv.whl" | cut -d' ' -f1)" = "$expected" ] || { echo 'Package manager checksum mismatch.' >&2; exit 1; }
  mkdir -p "$(dirname "$uv")"
  unzip -p "$lock/uv.whl" 'uv-0.13.10.data/scripts/uv' > "$lock/uv"
  chmod 700 "$lock/uv"
  mv "$lock/uv" "$uv"
fi
echo "Preparing Python"
run "$uv" python install 3.13.18 --no-bin
run "$uv" venv --managed-python --python 3.13.18 --allow-existing "$target"
echo "Installing audio tools"
run "$uv" pip install --python "$target/bin/python" --no-deps -r "$pins" ./kakapo-*.whl
echo "Checking installation"
run "$uv" pip check --python "$target/bin/python"
run "$target/bin/python" -I -B -c 'from kakapo.studio import server; import imageio_ffmpeg, soundfile, numpy'
if [ "$1" = ai ]; then
  run "$target/bin/python" -I -B -c 'import torch, mlx.core, transformers'
fi
touch "$target/.ready"
