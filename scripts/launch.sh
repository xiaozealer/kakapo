#!/bin/bash
# Start, stop or check the studio in the background (used by Kakapo.app on a Mac; also fine by hand, on Linux too).
#   scripts/launch.sh start     start it unless it is running, wait until it answers, open it in the browser
#   scripts/launch.sh stop      stop it, and whatever it started that did not stop with it
#   scripts/launch.sh restart   stop, then start (after an update)
#   scripts/launch.sh fresh     explicit CLI replacement of a studio of this folder or on the port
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
PID=work/studio.pid
LOG="$HERE/work/studio.log"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
up() { curl -sf -o /dev/null --max-time 2 "$HOST/api/info"; }  # -f: only the studio itself counts, not another program on the port
family() {  # a process and everything it started, as "pid start-time" lines (the time tells a reused number apart)
  local table todo="$1" all="$1" next p
  table="$(ps -A -o pid= -o ppid=)"
  while [ -n "$todo" ]; do
    next=""
    for p in $todo; do next="$next $(printf '%s\n' "$table" | awk -v p="$p" '$2 == p { printf "%s ", $1 }')"; done
    todo="$(echo $next)"; all="$all $todo"
  done
  for p in $all; do printf '%s %s\n' "$p" "$(started "$p")"; done
}
started() { echo $(ps -o lstart= -p "$1" 2>/dev/null); }  # when a process started, spaces evened out (ps pads it)
still() {  # the pids of those lines that are still the same processes
  local pid when
  printf '%s\n' "$1" | awk '!seen[$1]++' | while read -r pid when; do
    [ -n "$pid" ] && [ -n "$when" ] && [ "$(started "$pid")" = "$when" ] && printf '%s ' "$pid"
  done
}

is_studio() { ps -o command= -p "$1" 2>/dev/null | grep -q "kakapo studio"; }
stop_studio() {  # a studio's process: asked to stop (it stops its jobs and models' processes itself), then whatever is left
  local main="$1" all left
  all="$(family "$main")"  # noted now: once the studio is gone, its workers no longer show whose they were
  kill "$main" 2>/dev/null
  for _ in $(seq 40); do kill -0 "$main" 2>/dev/null || break; sleep 0.5; done  # up to 20 seconds
  kill -0 "$main" 2>/dev/null && all="$all"$'\n'"$(family "$main")"  # still there: what it started meanwhile too
  left="$(still "$all")"
  if [ -n "$left" ]; then  # whatever did not stop by itself: asked again, then made to
    echo "Stopping what is left of it (process $(echo $left | tr ' ' ','))."
    kill $left 2>/dev/null; sleep 2
    left="$(still "$all")"; [ -n "$left" ] && kill -9 $left 2>/dev/null
  fi
}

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
    exec "${python[@]}" - "$PORT" <<'NATIVE'
import fcntl
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

stop = False


def request_stop(*_):
    global stop
    stop = True


def refuse(message):
    print(message, flush=True)
    raise SystemExit(73)


def processes():
    # Birth times distinguish a detached worker from an unrelated reuse of its PID.
    try:
        rows = subprocess.check_output(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "lstart="],
                                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=3, text=True)
        return {int(pid): (int(parent), born) for pid, parent, born in (row.split(None, 2) for row in rows.splitlines())}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def workers(child):
    table = processes()
    if child.poll() is not None:
        return {}
    found = {}
    parents = {child.pid}
    while parents:
        parents = {pid for pid, (parent, _) in table.items() if parent in parents and pid not in found}
        found.update({pid: table[pid][1] for pid in parents})
    return found


def shutdown(child):
    # Take the snapshot before Studio's lifespan closes its models. Include workers in their own sessions.
    if child.poll() is not None:
        return
    owned = workers(child)
    child.terminate()
    try:
        child.wait(timeout=20)
    except subprocess.TimeoutExpired:
        owned.update(workers(child))
        child.kill()
        child.wait()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not owned:
            break
        now = processes()
        owned = {pid: born for pid, born in owned.items() if pid in now and now[pid][1] == born}
        for pid in owned:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        if owned and sig == signal.SIGTERM:
            time.sleep(1)


def launch():
    parent = os.environ.get("KAKAPO_PARENT_PID", "")
    if not parent.isdigit() or int(parent) < 2 or len(os.environ.get("KAKAPO_FILES_TOKEN", "")) != 64:
        refuse("Use the native Kakapo app for an owned session.")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, request_stop)
    try:
        port = int(sys.argv[1])
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
            probe.listen()
    except (OSError, ValueError, OverflowError):
        refuse("The Studio port is unavailable. Leave the existing session running and choose a free port.")
    if not 1 <= port <= 65535:
        refuse("Choose a valid Studio port.")
    work = Path("work")
    work.mkdir(exist_ok=True)
    pid = work / "studio.pid"
    fd = os.open(pid, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as record:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 64:
            refuse("Check the Studio PID record before starting the app.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse("Another Studio app is using this folder. Return to that session.")
        raw = record.read(64).strip()
        if raw:
            if not raw.isdigit() or len(raw) > 10 or int(raw) <= 1:
                refuse("Check the Studio PID record before starting the app.")
            try:
                os.kill(int(raw), 0)
            except ProcessLookupError:
                pass
            else:
                refuse("This workspace already has a running process. Return to it before trying again.")
        os.kill(int(parent), 0)
        if stop or not os.path.samestat(info, pid.lstat()):
            refuse("Startup was interrupted. Check the existing Studio session.")
        child = None
        try:
            logfd = os.open(work / "studio.log", os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(logfd, "ab") as log:
                if not stat.S_ISREG(os.fstat(logfd).st_mode):
                    refuse("Check the Studio log file before starting the app.")
                launcher = ([sys.executable, "-I", "-B", "-m", "kakapo"] if sys.flags.isolated
                            else [".venv/bin/kakapo"])
                child = subprocess.Popen([*launcher, "studio", "--port", str(port)],
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            record.seek(0)
            record.truncate()
            record.write(f"{child.pid}\n".encode())
            while not stop:
                try:
                    return child.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    try:
                        os.kill(int(parent), 0)
                    except ProcessLookupError:
                        break
            return 0
        finally:
            if child is not None:
                shutdown(child)
                # CLI restart or an administrator may already have replaced this record.
                record.seek(0)
                try:
                    if record.read(64).strip() == str(child.pid).encode() and os.path.samestat(info, pid.lstat()):
                        pid.unlink()
                except FileNotFoundError:
                    pass


try:
    raise SystemExit(launch())
except (OSError, OverflowError):
    refuse("Could not verify the workspace or start Studio. Check the folder and its permissions.")
NATIVE
    ;;
  start)
    if up; then
      echo "Kakapo is already running at $URL"
    else
      if [ ! -x .venv/bin/kakapo ]; then
        echo "Kakapo is not set up in $HERE yet (it has no .venv). Set it up with:"
        echo "  bash $HERE/scripts/install.sh"
        echo "then run: $ME start"
        exit 1
      fi
      mkdir -p work
      printf "Starting Kakapo (a few seconds; up to a minute the first time)"
      nohup .venv/bin/kakapo studio --port "$PORT" >> "$LOG" 2>&1 &
      STUDIO=$!
      echo "$STUDIO" > "$PID"
      for i in $(seq 240); do  # up to 2 minutes; stop waiting as soon as it has exited
        up && break
        kill -0 "$STUDIO" 2>/dev/null || break
        [ $((i % 4)) = 0 ] && printf "."
        sleep 0.5
      done
      echo
      if ! up; then
        kill "$STUDIO" 2>/dev/null  # still starting after 2 minutes: stop it rather than leave it behind
        rm -f "$PID"
        echo "Kakapo did not start. The end of its log ($LOG):"
        tail -n 15 "$LOG" | sed 's/^/  /'
        echo "More of the log: $ME log 100"
        exit 1
      fi
      echo "Kakapo is running at $URL"
    fi
    if [ -z "${KAKAPO_NO_BROWSER:-}" ]; then
      if command -v open >/dev/null && [ "$(uname -s)" = Darwin ]; then open "$URL"; echo "Opened it in your browser."
      elif command -v xdg-open >/dev/null && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then xdg-open "$URL" >/dev/null 2>&1 & echo "Opened it in your browser."
      else echo "Open $URL in your browser (on a remote machine, first: ssh -L $PORT:localhost:$PORT <this machine>)."; fi
    fi
    echo "Stop it with: $ME stop"
    ;;
  stop)
    MAIN="$(cat "$PID" 2>/dev/null)"
    # the pid file's process, if it is still the studio (after a restart of the computer its number may be another program's)
    if [ -n "$MAIN" ] && kill -0 "$MAIN" 2>/dev/null && is_studio "$MAIN"; then
      stop_studio "$MAIN"
      echo "Kakapo stopped."
    elif up; then
      echo "Kakapo at $URL was not started by this script; stop it where it was started (Ctrl-C in its window)."
    else
      echo "Kakapo was not running."
    fi
    rm -f "$PID"
    ;;
  restart)
    "$HERE/scripts/launch.sh" stop && "$HERE/scripts/launch.sh" start
    ;;
  fresh)
    "$HERE/scripts/launch.sh" stop >/dev/null
    # a studio on the port that the pid file does not know (started by hand, or by an older app): stopped too, so the
    # new one gets the port and nothing answers with old code
    for P in $(lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null); do
      if is_studio "$P"; then echo "Stopping the studio already on port $PORT (process $P)."; stop_studio "$P"; fi
    done
    rm -f "$PID"
    exec "$HERE/scripts/launch.sh" start
    ;;
  status)
    if up; then
      echo "Kakapo is running at $URL"
      checks
      echo "Stop it with: $ME stop"
    else
      echo "Kakapo is not running. Start it with: $ME start"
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
