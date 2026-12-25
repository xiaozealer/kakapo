#!/bin/bash
# Start, stop or check the studio in the background (used by Kakapo.app on a Mac; also fine by hand, on Linux too).
#   scripts/launch.sh start     start it unless it is running, wait until it answers, open it in the browser
#   scripts/launch.sh stop      stop it, and whatever it started that did not stop with it
#   scripts/launch.sh restart   stop, then start (after an update)
#   scripts/launch.sh fresh     restart only a Studio owned by this launcher
#   scripts/launch.sh native    foreground app-owned session, never replaces or stops an existing server
#   scripts/launch.sh status    is it running, and does it have a speech model and a chat model
#   scripts/launch.sh log       the last lines of its log
# The studio's log is work/studio.log; its port is KAKAPO_PORT (default 8770); KAKAPO_NO_BROWSER=1 opens no page.
set -uo pipefail
cd "$(dirname "$0")/.."
HERE="$(pwd)"
case "$HERE" in "$HOME"/*) ME="~${HERE#"$HOME"}/scripts/launch.sh" ;; *) ME="$HERE/scripts/launch.sh" ;; esac  # as the user would type it
PORT="${KAKAPO_PORT:-8770}"
URL="http://localhost:$PORT"
HOST="http://127.0.0.1:$PORT"  # where the studio listens; asked directly, so another program on localhost's IPv6 address is not taken for it
LOG="${KAKAPO_WORKSPACE:-$HERE}/work/studio.log"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
launcher() { .venv/bin/python -m kakapo.studio.launcher "$1" "$PORT"; }

checks() {  # what the studio still needs, from its own Models view
  curl -s --max-time 20 "$HOST/api/setup" | .venv/bin/python -c '
import json, sys
try:
    s = json.load(sys.stdin)
except ValueError:
    sys.exit()
speech = [m["name"] for m in s["models"] if m["task"] == "speech" and m["installed"]]
print("Speech model: " + (", ".join(speech) if speech else "none yet. In the studio: Models -> Manage Models..., then Download one"))
llm = s["llm"]
name = llm["path"].rstrip("/").split("/")[-1]
if not name:
    print("Chat model:   none yet. In the studio: Models -> Manage Models..., then Download Director 0.8B")
else:
    print("Chat model:   " + name + (" (" + llm["problem"] + ")" if llm.get("problem") else ""))
' 2>/dev/null
}

case "${1:-start}" in
  native)
    # Keep a direct child handle for the whole GUI session. Never infer ownership from a listener or a PID file.
    python=(.venv/bin/python)
    if [ -f "$HERE/scripts/setup_runtime.sh" ] && [ -n "${KAKAPO_RUNTIME:-}" ]; then
      # The DMG may be mounted read-only. Never put user data inside the application.
      export KAKAPO_WORKSPACE="${KAKAPO_WORKSPACE:-$HOME/.local/share/kakapo}"
      export KAKAPO_UV="$KAKAPO_RUNTIME/../../uv-0.13.10/uv"
      export UV_PYTHON_INSTALL_DIR="$KAKAPO_RUNTIME/../../python"
      export PATH="$KAKAPO_RUNTIME/bin:$(dirname "$KAKAPO_UV"):$PATH"
      export NUMBA_CACHE_DIR="$KAKAPO_WORKSPACE/work/cache/numba"
      export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
      unset PYTHONHOME PYTHONPATH VIRTUAL_ENV
      mkdir -p "$KAKAPO_WORKSPACE" && cd "$KAKAPO_WORKSPACE" || exit 1
      python=("$KAKAPO_RUNTIME/bin/python" -I -B)
    elif [ ! -x .venv/bin/kakapo ] || [ ! -x .venv/bin/python ]; then
      echo "Studio is not installed in this folder. Check the app's install location."
      exit 1
    fi
    exec "${python[@]}" -m kakapo.studio.launcher native "$PORT"
    ;;
  start)
    if [ ! -x .venv/bin/kakapo ] || [ ! -x .venv/bin/python ]; then
      echo "Kakapo is not set up in $HERE yet. Run bash $HERE/scripts/install.sh, then $ME start"
      exit 1
    fi
    launcher start
    result=$?
    if [ "$result" -ne 0 ]; then
      if [ "$result" -eq 1 ] && [ -f "$LOG" ]; then
        echo "Kakapo did not start. The end of its log ($LOG):"
        tail -n 15 "$LOG" | sed 's/^/  /'
        echo "More of the log: $ME log 100"
      fi
      exit "$result"
    fi
    if [ -z "${KAKAPO_NO_BROWSER:-}" ]; then
      if command -v open >/dev/null && [ "$(uname -s)" = Darwin ]; then open "$URL"; echo "Opened it in your browser."
      elif command -v xdg-open >/dev/null && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then xdg-open "$URL" >/dev/null 2>&1 & echo "Opened it in your browser."
      else echo "Open $URL in your browser (on a remote machine, first: ssh -L $PORT:localhost:$PORT <this machine>)."; fi
    fi
    echo "Stop it with: $ME stop"
    ;;
  stop)
    launcher stop
    ;;
  restart|fresh)
    launcher stop && exec "$HERE/scripts/launch.sh" start
    ;;
  status)
    if [ -x .venv/bin/python ] && launcher status; then
      checks
      echo "Stop it with: $ME stop"
    else
      echo "Kakapo is not running on this port under this launcher. Start it with: $ME start"
    fi
    ;;
  log)
    if [ -f "$LOG" ]; then tail -n "${2:-40}" "$LOG"; echo "(the whole log: $LOG)"; else echo "No log yet ($LOG)."; fi
    ;;
  *)
    echo "usage: $ME start|stop|restart|fresh|status|log"
    exit 2
    ;;
esac
