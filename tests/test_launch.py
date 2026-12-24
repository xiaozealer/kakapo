"""scripts/launch.sh stop leaves nothing behind: the studio, the workers it started (also ones in their own session, their
children, ones that ignore SIGTERM) and the studio itself when it does not stop by itself. Mac and Linux."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# a stand-in for `.venv/bin/kakapo studio`: answers /api/info, starts workers that are hard to stop, writes their
# pids, and on SIGTERM exits after FAKE_HANG seconds without stopping them
FAKE = '''#!{python}
import http.server, json, os, signal, subprocess, sys, time
port = int(sys.argv[sys.argv.index("--port") + 1])
from kakapo.studio.workspace_lock import hold_workspace, WorkspaceBusy
marker = next((a.split("=")[1] for a in sys.argv if a.startswith("--launch-id=")), None)
lock = hold_workspace("work", mode="launcher" if marker else "server", port=port, launch_id=marker)
try:
    lock.__enter__()
except WorkspaceBusy:
    sys.exit(73)
if os.environ.get("FAKE_STARTING"):
    open("work/starting", "w").write(str(os.getpid()))
    time.sleep(60)
sleep = "import time; time.sleep(600)"
kids = [
    subprocess.Popen([sys.executable, "-c", sleep], start_new_session=True),
    subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"]),
    subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); "
                                            "open('work/grandchild', 'w').write(str(p.pid)); time.sleep(600)"]),
]
open("work/kids", "w").write(" ".join(str(k.pid) for k in kids))
def stop(*_):
    time.sleep(int(os.environ.get("FAKE_HANG", "0")))
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps({{"launchId": marker}}).encode())
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie (exited, not yet collected by its parent) counts as gone
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


@unittest.skipUnless(sys.platform != "win32" and shutil.which("bash") and shutil.which("curl") and shutil.which("ps"), "needs bash, curl and ps")
class LaunchFixture(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/launch.sh", self.home / "scripts/launch.sh")
        (self.home / ".venv/bin").mkdir(parents=True)
        (self.home / ".venv/bin/python").symlink_to(sys.executable)
        fake = self.home / ".venv/bin/kakapo"
        fake.write_text(FAKE.format(python=sys.executable))
        fake.chmod(0o755)
        self.env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "KAKAPO_PORT": str(free_port()), "KAKAPO_NO_BROWSER": "1"}
        self.pids = []
        self.addCleanup(self.kill_all)

    def kill_all(self):  # whatever a failing test left
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def launch(self, cmd, **env):
        return subprocess.run(["bash", str(self.home / "scripts/launch.sh"), cmd], capture_output=True, text=True, timeout=120,
                              env={**self.env, **env}, cwd=self.home)


class StopTest(LaunchFixture):
    def start(self, **env):
        r = self.launch("start", **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        work = self.home / "work"
        for _ in range(50):
            if (work / "grandchild").exists():
                break
            time.sleep(0.1)
        main = int((work / "studio.pid").read_text())
        self.pids = [main, *map(int, (work / "kids").read_text().split()), int((work / "grandchild").read_text())]
        self.assertTrue(all(alive(p) for p in self.pids))
        (work / "grandchild").unlink()

    def test_stop_ends_the_studio_and_everything_it_started(self):
        self.start()
        r = self.launch("stop")
        self.assertIn("Kakapo stopped.", r.stdout)
        self.assertEqual([p for p in self.pids if alive(p)], [])
        self.assertFalse((self.home / "work/studio.pid").exists())
        self.assertIn("was not running", self.launch("stop").stdout)

    def test_real_cli_uses_the_same_workspace_and_refuses_a_second_launch(self):
        launcher = self.home / ".venv/bin/kakapo"
        launcher.write_text(f"#!{sys.executable}\nfrom kakapo.cli import main\nraise SystemExit(main())\n")
        root = self.home / "my studio"
        root.mkdir()
        self.env.update(KAKAPO_WORKSPACE=root.name, HF_HUB_OFFLINE="1", KAKAPO_CHECK_LINES="0",
                        PYTHONPATH=os.pathsep.join((str(ROOT / "src"), str(ROOT / "sdk"), os.environ.get("PYTHONPATH", ""))))
        result = self.launch("start")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pid = root / "work/studio.pid"
        self.pids = [int(pid.read_text())]
        try:
            self.assertIn("already running", self.launch("start").stdout)
            other = subprocess.run([str(launcher), "studio", "--port", str(free_port())], env=self.env, cwd=self.home,
                                   timeout=15, capture_output=True, text=True)
            self.assertEqual(other.returncode, 73, other.stdout + other.stderr)
            self.assertIn("workspace", other.stdout)
            self.assertEqual(int(pid.read_text()), self.pids[0])
            self.assertTrue(alive(self.pids[0]))
        finally:
            self.launch("stop")
        self.assertFalse(pid.exists())
        self.assertFalse((self.home / "work").exists())

    def test_a_studio_that_does_not_stop_is_made_to(self):
        self.start(FAKE_HANG="300")
        t = time.time()
        self.launch("stop")
        self.assertEqual([p for p in self.pids if alive(p)], [])
        self.assertLess(time.time() - t, 40)

    def test_never_adopt_or_stop_an_unowned_listener(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread

        class Other(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        with HTTPServer(("127.0.0.1", int(self.env["KAKAPO_PORT"])), Other) as listener:
            Thread(target=listener.serve_forever, daemon=True).start()
            try:
                for command in ("start", "fresh", "restart"):
                    self.assertNotEqual(self.launch(command).returncode, 0)
                self.assertIn("not running", self.launch("status").stdout)
                self.assertFalse((self.home / "work/studio.pid").exists())
                self.assertTrue(listener.fileno() >= 0)
            finally:
                listener.shutdown()

    def test_fresh_restarts_only_its_own_session(self):
        self.start()
        old = self.pids
        result = self.launch("fresh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(alive(pid) for pid in old))
        self.pids = [int((self.home / "work/studio.pid").read_text())]
        self.assertIn("Kakapo is running", self.launch("status").stdout)
        self.launch("stop")

    def test_mismatched_port_and_replaced_pid_are_refused(self):
        self.start()
        path = self.home / "work/studio.pid"
        try:
            for command in ("start", "stop", "fresh", "restart"):
                result = self.launch(command, KAKAPO_PORT=str(free_port()))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(int(path.read_text()), self.pids[0])
            self.assertNotEqual(self.launch("stop", KAKAPO_LAUNCH_ID="1" * 32).returncode, 0)
            path.write_text(str(self.pids[1]))
            self.assertNotEqual(self.launch("stop").returncode, 0)
            self.assertTrue(all(alive(pid) for pid in self.pids))
        finally:
            path.write_text(str(self.pids[0]))
            self.launch("stop")

    def test_another_install_cannot_take_over_the_same_workspace(self):
        self.start()
        other = self.home / "upgrade"
        (other / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/launch.sh", other / "scripts/launch.sh")
        (other / "work").symlink_to(self.home / "work")
        (other / ".venv").symlink_to(self.home / ".venv")
        try:
            for command in ("start", "stop", "fresh"):
                r = subprocess.run(["bash", "scripts/launch.sh", command], cwd=other, env=self.env, capture_output=True, timeout=10)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(int((other / "work/studio.pid").read_text()), self.pids[0])
                self.assertTrue(alive(self.pids[0]))
        finally:
            self.launch("stop")

    def test_a_reused_process_number_is_not_killed(self):
        # the pid file names a process that is not the studio any more (it ended, its number went to another program)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        self.addCleanup(other.kill)
        (self.home / "work").mkdir()
        (self.home / "work/studio.pid").write_text(str(other.pid))
        self.launch("stop")
        self.assertTrue(alive(other.pid))  # not `kakapo studio`, so not taken for it


class NativeTest(LaunchFixture):
    """The GUI must never replace another session, even when a stale PID or listener looks like Studio."""

    def setUp(self):
        super().setUp()
        self.env.update(KAKAPO_PARENT_PID=str(os.getpid()), KAKAPO_FILES_TOKEN="a" * 64)
        self.pid = self.home / "work/studio.pid"
        self.pid.parent.mkdir()

    @staticmethod
    def close(process):
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=30)

    def other(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(self.close, process)
        return process

    def start(self, **env):
        launcher = subprocess.Popen(["bash", "scripts/launch.sh", "native"], cwd=self.home, env={**self.env, **env})
        self.addCleanup(self.close, launcher)
        marker = self.pid.parent / ("starting" if env.get("FAKE_STARTING") else "grandchild")
        for _ in range(100):
            if marker.is_file() and marker.read_text().strip():
                break
            self.assertIsNone(launcher.poll())
            time.sleep(0.05)
        else:
            self.fail("synthetic Studio did not start")
        server = int(self.pid.read_text())
        self.assertNotEqual(server, launcher.pid)
        self.pids = [server]
        if not env.get("FAKE_STARTING"):
            self.pids.extend(map(int, (self.pid.parent / "kids").read_text().split()))
            self.pids.append(int(marker.read_text()))
        self.assertTrue(all(alive(p) for p in self.pids))
        return launcher

    def assert_stopped(self, launcher):
        self.assertEqual(launcher.wait(timeout=30), 0)
        for _ in range(25):
            if not any(alive(pid) for pid in self.pids):
                self.pids.clear()
                return
            time.sleep(.05)
        self.fail("an owned child remained after shutdown")

    def test_quit_reaps_owned_workers_and_refuses_second_session(self):
        launcher = self.start()
        other = self.launch("native", KAKAPO_PORT=str(free_port()))
        self.assertEqual(other.returncode, 73)
        self.assertEqual(int(self.pid.read_text()), self.pids[0])
        self.assertTrue(all(alive(p) for p in self.pids))
        launcher.terminate()
        self.assert_stopped(launcher)
        self.assertFalse(self.pid.exists())

    def test_quit_during_startup_leaves_no_server_or_pid(self):
        launcher = self.start(FAKE_STARTING="1")
        self.assertEqual(int((self.pid.parent / "starting").read_text()), self.pids[0])
        launcher.terminate()
        self.assert_stopped(launcher)
        self.assertFalse(self.pid.exists())

    def test_parent_crash_ends_just_its_own_server(self):
        parent = self.other()
        launcher = self.start(KAKAPO_PARENT_PID=str(parent.pid))
        self.close(parent)
        self.assert_stopped(launcher)
        self.assertFalse(self.pid.exists())

    def test_quit_leaves_a_replaced_pid_file_and_its_owner_alone(self):
        launcher = self.start()
        other = self.other()
        replacement = self.pid.with_suffix(".replacement")
        replacement.write_text(str(other.pid))
        replacement.replace(self.pid)
        launcher.terminate()
        self.assert_stopped(launcher)
        self.assertEqual(self.pid.read_text(), str(other.pid))
        self.assertIsNone(other.poll())

    def test_port_in_use_is_not_a_success(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen(1)
            result = self.launch("native", KAKAPO_PORT=str(other.getsockname()[1]))
            self.assertEqual(result.returncode, 73)
            self.assertIn("port", result.stdout)
            self.assertFalse(self.pid.exists())
            with socket.create_connection(other.getsockname(), timeout=1) as client, other.accept()[0] as peer:
                client.sendall(b"still here")
                self.assertEqual(peer.recv(32), b"still here")

    def test_existing_process_record_and_invalid_capability_are_refused(self):
        self.assertEqual(self.launch("native", KAKAPO_FILES_TOKEN="").returncode, 73)
        self.assertFalse(self.pid.exists())
        other = self.other()
        self.pid.write_text(str(other.pid))
        self.assertEqual(self.launch("native").returncode, 73)
        self.assertEqual(self.pid.read_text(), str(other.pid))
        self.assertIsNone(other.poll())


if __name__ == "__main__":
    unittest.main()
