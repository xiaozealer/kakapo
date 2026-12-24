#!/bin/bash
# Install Kakapo in one step, on a Mac with Apple silicon or on Linux with an NVIDIA GPU:
#
#   KAKAPO_APP=none bash scripts/install.sh
#
# Run from the checkout. A packaged installer supplies its source repository at build time.
# It installs uv (the Python package manager, from astral.sh) when missing, puts Kakapo in ~/Kakapo, sets up
# the studio's Python environment and offers to download the default speech model. On a Mac it also adds Kakapo to
# Applications (/Applications when it can write there, else ~/Applications). On Linux the models are the makers' own PyTorch builds for NVIDIA GPUs (docs/MODELS.md).
# Not supported: Intel Macs, Linux on ARM, Windows (use WSL2 with the NVIDIA driver for WSL, then this script inside it).
# Settings: KAKAPO_HOME (install folder), KAKAPO_REF (branch or tag), KAKAPO_MODELS ("drama3 ...", "voxcpm2 ..." or "none"),
# KAKAPO_APP (macOS: where to put the app; default /Applications/Kakapo.app, or ~/Applications when
# /Applications is not writable; "none" for no app, also for no entry in a Linux desktop's menu or the Windows Start menu).
set -euo pipefail

REPO=""
REF="${KAKAPO_REF:-main}"
DIR="${KAKAPO_HOME:-$HOME/Kakapo}"
trap stopped ERR
MIN_DRIVER=580  # the main environment's PyTorch is a CUDA 13 build; the speech and editing ones are CUDA 12.8 (570+)
bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
STEP="Checking this computer"
step() { STEP="$1"; bold "$1"; }
stopped() {  # set -e stopped the script: say where, and that running it again continues
  printf '\n\033[1mThe install stopped at: %s\033[0m\n' "$STEP"
  echo "Nothing is lost: run the same command again and it continues from where it stopped."
  if [ -n "$REPO" ]; then echo "Report repeat failures at https://github.com/$REPO/issues after removing private details."; fi
}
ask() {  # a yes/no question on the terminal, also when this script is piped in; Enter means yes, no terminal means no
  local answer
  if { read -r -p "$1 [Y/n] " answer < /dev/tty; } 2>/dev/null; then [[ ! "$answer" =~ ^[Nn] ]]; else return 1; fi
}

OS="$(uname -s)"; ARCH="$(uname -m)"
if [ "$OS" = Darwin ] && [ "$ARCH" = arm64 ]; then
  KIND=mac
elif [ "$OS" = Linux ] && [ "$ARCH" = x86_64 ]; then
  KIND=linux
else
  echo "Kakapo runs on a Mac with Apple silicon (M1 or later) or on 64-bit Intel/AMD Linux with an NVIDIA GPU."
  echo "This is $OS on $ARCH. On Windows, install WSL2 and the NVIDIA driver for WSL, then run this script inside WSL."
  exit 1
fi

# 0. Linux: the NVIDIA GPU and its driver (the models run without one, on the CPU, but very slowly)
if [ "$KIND" = linux ]; then
  if command -v nvidia-smi >/dev/null && GPU="$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null | head -1)" && [ -n "$GPU" ]; then
    echo "NVIDIA GPU: $GPU"
    DRIVER="$(echo "$GPU" | awk -F', ' '{print $3}' | cut -d. -f1)"
    if [ -n "$DRIVER" ] && [ "$DRIVER" -lt "$MIN_DRIVER" ] 2>/dev/null; then
      echo "Warning: NVIDIA driver $DRIVER is older than $MIN_DRIVER; PyTorch's CUDA builds here need $MIN_DRIVER or newer."
      echo "Update the driver (https://www.nvidia.com/Download/index.aspx), or the models will fall back to the CPU."
    fi
  else
    echo "No NVIDIA GPU was found (nvidia-smi is missing or lists none). Kakapo would run its models on the CPU,"
    echo "which takes minutes per line. Install the NVIDIA driver first if this machine has an NVIDIA GPU."
    ask "Install anyway?" || exit 1
  fi
fi

# 0b. Linux: the system tools the install uses, named for this distribution (apt-get on Ubuntu, dnf on Fedora)
export PATH="$HOME/.local/bin:$PATH"
PM=""; BUILD="gcc g++ make"; PROCPS="procps"
if [ "$KIND" = linux ]; then
  if command -v apt-get >/dev/null; then PM="apt-get"; BUILD="build-essential"
  elif command -v dnf >/dev/null || command -v yum >/dev/null; then
    if command -v dnf >/dev/null; then PM="dnf"; else PM="yum"; fi
    BUILD="gcc gcc-c++ make"; PROCPS="procps-ng"
  fi
fi
by_hand() {  # how to install these packages yourself
  if [ -n "$PM" ]; then echo "sudo $PM install $1"; else echo "$1, from your distribution's package manager"; fi
}
add_packages() {  # $1 is a list: split on purpose
  local run="sudo"
  if [ "$(id -u)" = 0 ]; then run=""; fi
  # shellcheck disable=SC2086
  case "$PM" in
    apt-get) $run apt-get update -qq && $run apt-get install -y -qq $1 ;;
    dnf|yum) $run "$PM" install -y -q $1 ;;
    *) return 1 ;;
  esac
}
if [ "$KIND" = linux ]; then
  NEED=""
  if ! command -v uv >/dev/null; then  # uv's own installer uses these
    for TOOL in curl tar; do command -v "$TOOL" >/dev/null || NEED="${NEED:+$NEED }$TOOL"; done
  fi
  if [ -n "$NEED" ]; then
    echo "The install needs: $NEED."
    if [ -z "$PM" ] || ! ask "Install with $PM now?" || ! add_packages "$NEED"; then
      echo "Install it, then run this again: $(by_hand "$NEED")"
      exit 1
    fi
  fi
  if ! command -v ps >/dev/null; then
    echo "Note: scripts/launch.sh needs ps to stop the studio. Install it with: $(by_hand "$PROCPS")"
  fi
  if ! command -v cc >/dev/null; then  # a few packages have no prebuilt wheels
    echo "No C compiler was found. Music removal and some local speech server dependencies need build tools."
    if [ -z "$PM" ] || ! ask "Install the build tools ($BUILD) with $PM now?"; then
      echo "Skipped. Install them later with: $(by_hand "$BUILD")"
    elif ! add_packages "$BUILD"; then
      echo "That did not work; the rest of the install continues. Install them later with: $(by_hand "$BUILD")"
    fi
  fi
fi

# 1. uv: installs Python and the packages; nothing else is needed beforehand
if ! command -v uv >/dev/null; then
  step "Installing uv, the Python package manager (astral.sh, about 40 MB)"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
fi

# 2. the code: this checkout when the script runs from one, else the release from GitHub
HERE=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; fi
if [ -n "$HERE" ] && grep -qs '^name = "kakapo"' "$HERE/pyproject.toml"; then
  DIR="$HERE"
else
  if [ -z "$REPO" ]; then echo "Run bash scripts/install.sh from the source checkout." >&2; exit 1; fi
  step "Downloading Kakapo ($REF) into $DIR"
  mkdir -p "$DIR"
  curl -fsSL "https://github.com/$REPO/archive/$REF.tar.gz" | tar -xz -C "$DIR" --strip-components 1
fi
cd "$DIR"

# 3. the studio's environment (Python 3.13, PyTorch for listening; a few minutes the first time)
if [ "$KIND" = mac ]; then PINS=requirements/pipeline-py313.txt; SIZE="about 2 GB"; else PINS=requirements/pipeline-linux-py313.txt; SIZE="about 6 GB with PyTorch's CUDA libraries"; fi
step "Setting up the studio's Python packages ($SIZE the first time)"
uv venv --allow-existing --python "$(cat .python-version)" .venv
uv pip install --python .venv/bin/python -r "$PINS"
uv pip install --python .venv/bin/python -e ".[pipeline,studio,books,llm]"

# 4. Offer the recommended narrator and the licence supplied by its plugin.
DEFAULT="$(.venv/bin/python -c 'from kakapo import models; print(models.default_speech())')"
MODELS="${KAKAPO_MODELS:-}"
if [ -z "$MODELS" ] && .venv/bin/python -c 'import sys; from kakapo import models as m; sys.exit(not m.status(m.BY_ID[sys.argv[1]])["installed"])' "$DEFAULT"; then
  MODELS="none"
fi
if [ -z "$MODELS" ]; then
  .venv/bin/python - "$DEFAULT" <<'PYTHON'
import sys
from kakapo import models
from kakapo.runtime import registry

model = models.BY_ID[sys.argv[1]]
plugin = registry.load(installed=False).get(model["plugin"])
print(f"{model['name']} uses about {model['memory_gb']:g} GB of memory.")
if not models.weights_ready(model):
    print(f"The weights are a {model['mb'] / 1000:.1f} GB download. Setup also installs the runtime.")
else:
    print("The weights are already here. Setup will install the runtime.")
print(model["licence_name"], model["licence_url"])
if note := plugin.manifest.catalogue.get("install_note"):
    print(note)
PYTHON
  if ask "Set it up now and accept that licence? (Enter = yes)"; then MODELS="$DEFAULT"
  else MODELS="none"; echo "Skipped. Download it later in the studio: Models -> Manage Models..."; fi
fi
if [ "$MODELS" != none ]; then
  step "Downloading the speech model ($MODELS); a stopped download continues next time"
  # shellcheck disable=SC2086
  .venv/bin/kakapo models install $MODELS
fi

# 5. macOS: Kakapo in Applications: the studio in its own window; Quit stops it
if [ "$KIND" = mac ]; then
  # /Applications is the Applications folder Finder shows; an earlier install's ~/Applications copy is updated in place
  if [ -w /Applications ] && [ ! -d "$HOME/Applications/Kakapo.app" ]; then APP_DEFAULT=/Applications/Kakapo.app
  else APP_DEFAULT="$HOME/Applications/Kakapo.app"; fi
  APP="${KAKAPO_APP:-$APP_DEFAULT}"
  if [ "$APP" != none ]; then
    step "Adding Kakapo to Applications"
    bash scripts/make_app.sh "$DIR" "$APP"
  fi
fi

# 6. Linux with a desktop: Kakapo in the applications menu (the studio in a window of its own; closing it stops it).
#    In WSL: a shortcut in the Windows Start menu instead (the window is Edge or Chrome on the Windows side).
DESKTOP=""
if [ "$KIND" = linux ] && [ "${KAKAPO_APP:-}" != none ]; then
  if grep -qi microsoft /proc/version 2>/dev/null && command -v powershell.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1; then
    step "Adding Kakapo to the Windows Start menu"
    if powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$DIR/scripts/windows/Install-Shortcut.ps1")" \
        -Distro "${WSL_DISTRO_NAME:-}" -Folder "$DIR" < /dev/null; then DESKTOP=windows
    else echo "That did not work; the studio is not affected. In Windows, run scripts\\windows\\Install-Shortcut.ps1 from this folder to try again."; fi
  elif [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}${XDG_CURRENT_DESKTOP:-}" ]; then
    step "Adding Kakapo to the applications menu"
    if bash scripts/make_desktop.sh "$DIR"; then DESKTOP=linux; fi
  fi
fi

trap - ERR

# what is there now, so the next steps name only what is still missing
STATE="$(.venv/bin/python - <<'PY' 2>/dev/null
from kakapo import config, models as m
have = m.catalogue()
print("speech=" + ", ".join(x["name"] for x in have if x["task"] == "speech" and x["installed"]))
print("chat=" + (config.llm_label(config.llm_path()) if config.llm_path() else ""))  # the chat model folder (in work/models/chat, or the one set)
PY
)"
get() { printf '%s\n' "$STATE" | sed -n "s/^$1=//p"; }
SPEECH="$(get speech)"; CHAT="$(get chat)"
LAUNCH="$DIR/scripts/launch.sh"
tilde() { case "$1" in "$HOME"/*) printf "~%s" "${1#"$HOME"}" ;; *) printf "%s" "$1" ;; esac; }
SHORT="$(tilde "$LAUNCH")"

bold "Done. Kakapo is installed in $(tilde "$DIR")"
echo "Speech model: ${SPEECH:-none yet}"
echo "Chat model:   ${CHAT:-none yet}"

bold "Next"
N=1
if [ -z "$CHAT" ]; then
  echo "$N. For AI features, choose a compatible local chat model in Models."
  echo "   See docs/ASSISTANT_MODELS.md. You can try the example mix without downloading a model."
  N=$((N + 1))
fi
if [ -z "$SPEECH" ]; then
  NAME="$(.venv/bin/python -c 'import sys; from kakapo import models; print(models.BY_ID[sys.argv[1]]["name"])' "$DEFAULT")"
  echo "$N. Get a speech model: in the studio, Models -> Manage Models... -> Download $NAME (the one for this computer),"
  echo "   or here:  $(tilde "$DIR")/.venv/bin/kakapo models install $DEFAULT"
  N=$((N + 1))
fi
if [ "$KIND" = mac ] && [ "${APP:-none}" != none ]; then
  echo "$N. Open Kakapo from $( [ "$(dirname "$APP")" = /Applications ] && echo Applications || tilde "$(dirname "$APP")" ), Launchpad or Spotlight (Cmd-Space, Kakapo)."
  echo "   The studio opens in its own window; quitting Kakapo (Cmd-Q) stops it."
elif [ "$DESKTOP" = linux ]; then
  echo "$N. Open Kakapo from the applications menu (or run: $(tilde "$DIR")/.venv/bin/kakapo app)."
  echo "   The studio opens in a window of its own; closing the window stops it."
elif [ "$DESKTOP" = windows ]; then
  echo "$N. Open Kakapo from the Windows Start menu. The studio opens in a window of its own; closing it stops it."
else
  echo "$N. Start the studio:  $SHORT start     then open http://localhost:8770"
  [ "$KIND" = linux ] && echo "   On a remote machine, first:  ssh -L 8770:localhost:8770 <this machine>   then open http://localhost:8770 there."
fi
N=$((N + 1))
echo "$N. Try the example mix. Open docs/media/last-train.vsproj in Projects."
echo "   See the README for the piano edit, preview and Undo."

bold "Commands"
echo "  $SHORT start     start the studio and open it in the browser"
echo "  $SHORT status    is it running, which models it has"
echo "  $SHORT stop      stop it"
echo "  Update: run the install command again (your voices and books are kept)."
echo "  Guide: $(tilde "$DIR")/README.md"
if [ "$KIND" = mac ] && [ "${APP:-none}" != none ] && ask $'\nOpen Kakapo now?'; then open "$APP"; fi
