"""POSIX process management for scripts/launch.sh (CLI, pywebview and Swift)."""
import http.client
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

from kakapo.studio.workspace_lock import WorkspaceBusy, clear_dead_pid, launch_workspace, running_owner


def session(work, port, home=None):
    """Require a held lock, the same PID file and our exact launch marker on the live process."""
    owner = running_owner(work)
    if owner is None:
        return None
    pid, marker = owner.get("pid"), owner.get("launch_id")
    home = Path(home or ".").resolve()
    if (owner.get("install") != str(home) or owner.get("workspace") != str(launch_workspace(home))
            or owner.get("mode") != "launcher" or owner.get("port") != port or type(pid) is not int
            or pid < 2 or not isinstance(marker, str) or not re.fullmatch("[0-9a-f]{32}", marker)):
        raise WorkspaceBusy()
    try:
        path = work / "studio.pid"
        if not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_size > 64 or path.read_bytes().strip() != str(pid).encode():
            raise WorkspaceBusy()
        command = subprocess.check_output(["ps", "-ww", "-p", str(pid), "-o", "command="],
                                          env={"PATH": "/usr/bin:/bin"}, timeout=3, text=True)
        if f"--launch-id={marker}" not in command.split():
            raise WorkspaceBusy()
    except (OSError, subprocess.SubprocessError):
        raise WorkspaceBusy() from None
    return pid, marker


def info(port, marker):
    """A random listener on the right port isn't the server we started."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/info")
        reply = connection.getresponse()
        if reply.status == 200:
            data = json.loads(reply.read())
            if isinstance(data, dict) and data.get("launchId") == marker:
                return data
    except (http.client.HTTPException, OSError, ValueError):
        pass
    finally:
        connection.close()
    return None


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


def workers(pid):
    table = processes()
    found = {}
    parents = {pid}
    while parents:
        parents = {n for n, (p, _) in table.items() if p in parents and n not in found}
        found.update({n: table[n][1] for n in parents})
    return found


def reap(owned):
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


def shutdown(child, work):
    if child.poll() is None:
        owned = workers(child.pid)
        child.terminate()
        try:
            child.wait(timeout=20)
        except subprocess.TimeoutExpired:
            owned.update(workers(child.pid))
            child.kill()
            child.wait()
        reap(owned)
    clear_dead_pid(work, child.pid)


def stop_session(work, port, owner):
    pid, marker = owner
    # A pywebview closing after a restart must leave the replacement session alone.
    if os.environ.get("KAKAPO_LAUNCH_ID", marker) != marker:
        raise WorkspaceBusy()
    owned = workers(pid)
    if session(work, port) != owner:
        raise WorkspaceBusy()
    os.kill(pid, signal.SIGTERM)
    for _ in range(80):
        owner_now = running_owner(work)
        if not owner_now or (owner_now.get("pid"), owner_now.get("launch_id")) != owner:
            break
        time.sleep(0.25)
    else:
        owned.update(workers(pid))
        if session(work, port) == owner:
            os.kill(pid, signal.SIGKILL)
    reap(owned)
    clear_dead_pid(work, pid)
    print("Kakapo stopped.")


def spawn(work, port, marker=None):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
            probe.listen()
        except OSError:
            refuse("The Studio port is unavailable. Leave the existing session running and choose a free port.")
    work.mkdir(exist_ok=True)
    fd = os.open(work / "studio.log", os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "ab") as log:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            refuse("Check the Studio log file before starting the app.")
        launcher = [sys.executable, "-I", "-B", "-m", "kakapo"] if sys.flags.isolated else [".venv/bin/kakapo"]
        cmd = [*launcher, "studio", "--port", str(port)]
        if marker:
            cmd.append(f"--launch-id={marker}")
        env = os.environ.copy()
        env.pop("KAKAPO_LAUNCH_ID", None)
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=env)


def native(work, port):
    parent = os.environ.get("KAKAPO_PARENT_PID", "")
    if not parent.isdigit() or int(parent) < 2 or len(os.environ.get("KAKAPO_FILES_TOKEN", "")) != 64:
        refuse("Use the native Kakapo app for an owned session.")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, request_stop)
    os.kill(int(parent), 0)
    child = spawn(work, port)
    try:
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
        shutdown(child, work)


def main():
    command, port = sys.argv[1], int(sys.argv[2])
    if not 1 <= port <= 65535:
        refuse("Choose a valid Studio port.")
    root = launch_workspace(Path.cwd())
    work = (root / "work").resolve()
    if command == "native":
        if running_owner(work):
            raise WorkspaceBusy()
        return native(work, port)
    owner = session(work, port)
    if command == "stop":
        if owner:
            stop_session(work, port, owner)
        else:
            print("Kakapo was not running.")
        return 0
    if owner:
        if info(port, owner[1]) is None:
            refuse("The existing Studio is not responding. Stop it before trying again.")
        already = "already " if command == "start" else ""
        print(f"Kakapo is {already}running at http://localhost:{port}")
        return 0
    if command == "status":
        return 1
    marker = os.environ.get("KAKAPO_LAUNCH_ID") or uuid.uuid4().hex
    print("Starting Kakapo (a few seconds; up to a minute the first time)", flush=True)
    child = spawn(work, port, marker)
    try:
        until = time.monotonic() + 120
        while child.poll() is None and time.monotonic() < until:
            if info(port, marker) is not None and session(work, port) == (child.pid, marker):
                print(f"Kakapo is running at http://localhost:{port}")
                return 0
            time.sleep(.25)
    except BaseException:
        shutdown(child, work)
        raise
    shutdown(child, work)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except WorkspaceBusy as exc:
        refuse(str(exc))
    except (OSError, OverflowError, ValueError) as exc:
        refuse(f"Could not start or verify Studio. Check the folder, port and permissions. {exc}")
