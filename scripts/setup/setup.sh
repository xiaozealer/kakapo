# Executed by setup.go inside Linux or the default WSL2 distribution.
set -euo pipefail
umask 077
phase=$1
tag=$2
digest=$3
[[ "$tag" =~ ^v[0-9][A-Za-z0-9.-]*$ && "$digest" =~ ^[0-9a-f]{64}$ ]] || exit 1
[[ "$(uname -sm)" = "Linux x86_64" ]] || { echo "Kakapo requires x86-64 Linux." >&2; exit 1; }
if grep -qi microsoft /proc/version && ! grep -Eqi 'wsl2|microsoft-standard' /proc/version; then
  echo "Select a WSL2 distribution before running setup." >&2
  exit 1
fi
root="$HOME/.local/share/kakapo"
dir="$root/releases/$tag-${digest:0:12}"
mkdir -p "$root/releases"
cd "$root"
if [ "$phase" = extract ]; then
  tmp=$(mktemp -d "$root/releases/.setup-XXXXXXXX")
  trap 'rm -rf "$tmp"' EXIT
  cat > "$tmp/studio.tar.gz"
  (cd "$tmp" && printf '%s  studio.tar.gz\n' "$digest" | sha256sum -c -)
  if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then
    mkdir "$tmp/app"
    tar -xzf "$tmp/studio.tar.gz" -C "$tmp/app" --no-same-owner
    test -s "$tmp/app/src/kakapo/studio/web/index.html"
    test -x "$tmp/app/scripts/launch.sh"
    # Keep projects and models across releases. Do not overwrite another checkout.
    for name in work studio; do
      mkdir -p "$root/$name"
      ln -s "$root/$name" "$tmp/app/$name"
    done
    echo "$digest" > "$tmp/app/.kakapo-release"
    mv -Tn "$tmp/app" "$dir"
  fi
fi
if [ -L "$dir" ] || [ "$(cat "$dir/.kakapo-release")" != "$digest" ]; then
  echo "This folder is not managed by Kakapo setup: $dir" >&2
  exit 1
fi
if [ "$phase" = install ]; then
  cd "$dir"
  export KAKAPO_MODELS=none
  bash scripts/install.sh
fi
