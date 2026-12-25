"""`kakapo app` (src/kakapo/desktop.py): the studio in a window of its own on Linux, and the launchers around
it (scripts/make_desktop.sh; scripts/windows/*.ps1 for the studio in WSL).

The window is a stand-in here (a program that asks the status page how things stand), except in one test that opens a
real Chrome under a virtual display when the machine has both (CI does). The Windows scripts run only on Windows, with
stand-ins for wsl.exe and the browser."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from kakapo import desktop

ROOT = Path(__file__).resolve().parent.parent
POSIX = sys.platform != "win32" and all(shutil.which(x) for x in ("bash", "curl", "ps"))

# a stand-in for `.venv/bin/kakapo studio`: answers like the studio (with its start time) and notes who asked for
# the page; FAKE_FAIL makes it die at once with a line in the log
STUDIO = '''#!{python}
import http.server, json, os, sys, time
if os.environ.get("FAKE_FAIL"):
    print("OSError: the stand-in studio does not start", flush=True)
    sys.exit(1)
port = int(sys.argv[sys.argv.index("--port") + 1])
from kakapo.studio.workspace_lock import hold_workspace, WorkspaceBusy
marker = next((a.split("=")[1] for a in sys.argv if a.startswith("--launch-id=")), None)
lock = hold_workspace("work", mode="launcher" if marker else "server", port=port, launch_id=marker)
try:
    lock.__enter__()
except WorkspaceBusy:
    sys.exit(73)
started = time.time()
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            open("work/page-hits", "a").write(self.headers.get("User-Agent", "") + "\\n")
        body = b"<title>stand-in studio</title>" if self.path == "/" else json.dumps({{"started": started, "launchId": marker}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''

# a stand-in for the browser: notes how it was called, waits until the status page says something other than
# "starting", notes that, then stays open for FAKE_OPEN seconds (as long as a window would)
BROWSER = '''#!{python}
import json, os, sys, time, urllib.request
url = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--app="))
out = os.environ["FAKE_BROWSER_OUT"]
state = {{}}
for _ in range(300):
    try:
        state = json.load(urllib.request.urlopen(url + "status", timeout=2))
    except OSError:
        state = {{"state": "no answer"}}
    if state["state"] != "starting":
        break
    time.sleep(0.1)
json.dump({{"argv": sys.argv[1:], "status": state}}, open(out, "w"))
time.sleep(float(os.environ.get("FAKE_OPEN", "0.5")))
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


class ChoiceTest(unittest.TestCase):
    """Which window, which browser: decided from what the computer has."""

    def test_the_window_is_the_best_there_is(self):
        self.assertEqual(desktop.choose_window("auto", True, "/usr/bin/chromium"), "webview")
        self.assertEqual(desktop.choose_window("auto", False, "/usr/bin/chromium"), "browser")
        self.assertEqual(desktop.choose_window("auto", False, None), "tab")
        self.assertEqual(desktop.choose_window("webview", False, "/usr/bin/chromium"), "browser")  # the wish cannot be had
        self.assertEqual(desktop.choose_window("browser", True, None), "tab")
        self.assertEqual(desktop.choose_window("browser", True, "/usr/bin/chromium"), "browser")
        self.assertEqual(desktop.choose_window("tab", True, "/usr/bin/chromium"), "tab")

    def test_a_browser_with_app_mode_is_found(self):
        on_path = {"chromium": "/usr/bin/chromium", "firefox": "/usr/bin/firefox"}
        self.assertEqual(desktop.find_browser(which=on_path.get, exists=lambda p: False, platform="linux", env={}), "/usr/bin/chromium")
        self.assertIsNone(desktop.find_browser(which={"firefox": "/usr/bin/firefox"}.get, exists=lambda p: False, platform="linux", env={}))
        edge = os.path.join("/Applications", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge")  # joined as the program joins it (this test also runs on Windows)
        self.assertEqual(desktop.find_browser(which=lambda n: None, exists=lambda p: p == edge, platform="darwin", env={"HOME": "/Users/x"}), edge)
        win = os.path.join("C:\\Program Files (x86)", "Microsoft\\Edge\\Application\\msedge.exe")
        self.assertEqual(desktop.find_browser(which=lambda n: None, exists=lambda p: p == win, platform="win32", env={"ProgramFiles(x86)": "C:\\Program Files (x86)"}), win)
        self.assertEqual(desktop.find_browser(which=on_path.get, env={"KAKAPO_BROWSER": "/opt/my-browser"}), "/opt/my-browser")

    def test_the_browser_is_started_as_an_app_with_its_own_profile(self):
        cmd = desktop.browser_command("/usr/bin/chromium", "http://127.0.0.1:18770/", "/home/x/Kakapo/work/app-profile")
        self.assertEqual(cmd[:3], ["/usr/bin/chromium", "--app=http://127.0.0.1:18770/", "--user-data-dir=/home/x/Kakapo/work/app-profile"])
        self.assertIn("--class=Kakapo", cmd)  # the window belongs to the launcher's entry (StartupWMClass)

    def test_a_native_window_needs_pywebview_and_a_toolkit(self):
        have = lambda *mods: lambda m: m in mods  # noqa: E731
        self.assertFalse(desktop.have_webview("linux", have("gi")))
        self.assertFalse(desktop.have_webview("linux", have("webview")))  # pywebview alone: no GTK or Qt for it
        self.assertTrue(desktop.have_webview("linux", have("webview", "gi")))
        self.assertTrue(desktop.have_webview("linux", have("webview", "qtpy")))
        self.assertTrue(desktop.have_webview("darwin", have("webview", "AppKit", "WebKit")))
        self.assertFalse(desktop.have_webview("win32", have("webview")))


class StatusPageTest(unittest.TestCase):
    def test_the_status_page_tells_how_things_stand(self):
        status = desktop.Status(desktop.Studio(ROOT, 8770))
        server = desktop.serve_status(status)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        get = lambda path: urllib.request.urlopen(url + path, timeout=5).read().decode()  # noqa: E731
        self.assertEqual(json.loads(get("status")), {"state": "starting", "url": "http://127.0.0.1:8770/", "log": ""})
        status.set("failed", "OSError: no")
        self.assertEqual(json.loads(get("status"))["log"], "OSError: no")
        page = get("")
        for word in ("Starting Kakapo", "正在启动 Kakapo", "Try Again", "location.replace(s.url)"):
            self.assertIn(word, page)
        self.assertFalse(status.again.is_set())
        urllib.request.urlopen(urllib.request.Request(url + "retry", method="POST"), timeout=5).read()
        self.assertTrue(status.again.is_set())

    def test_a_restarted_studio_is_seen_and_a_gone_one_too(self):
        class FakeStudio:
            url, owned = "http://127.0.0.1:1/", False
            answers = [{"started": 1.0}, {"started": 1.0}, {"started": 2.0}, None, None]  # up; the same; restarted; gone, gone

            def start(self):
                return True, ""

            def info(self):
                return self.answers.pop(0) if self.answers else None

        status, stop, seen = desktop.Status(FakeStudio()), threading.Event(), []
        t = threading.Thread(target=desktop.run_studio, args=(status,), kwargs={
            "stop": stop, "interval": 0.01, "on_restart": lambda: seen.append("restart"), "on_lost": lambda: (seen.append("lost"), stop.set())})
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(seen, ["restart", "lost"])
        self.assertEqual(status.state, "stopped")


@unittest.skipUnless(POSIX, "needs bash, curl and ps")
class AppTest(unittest.TestCase):
    """The whole program with a stand-in studio and a stand-in browser."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/launch.sh", self.home / "scripts/launch.sh")
        (self.home / ".venv/bin").mkdir(parents=True)
        (self.home / ".venv/bin/python").symlink_to(sys.executable)
        for path, text in ((self.home / ".venv/bin/kakapo", STUDIO), (self.home / "browser", BROWSER)):
            path.write_text(text.format(python=sys.executable))
            path.chmod(0o755)
        self.port = free_port()
        self.out = self.home / "browser-out.json"
        self.env = {**os.environ, "KAKAPO_HOME": str(self.home), "KAKAPO_BROWSER": str(self.home / "browser"), "FAKE_BROWSER_OUT": str(self.out),
                    "PYTHONPATH": str(ROOT / "src"), "DISPLAY": os.environ.get("DISPLAY") or ":0"}
        self.env.pop("KAKAPO_WINDOW", None)
        self.addCleanup(self.stop_studio)

    def stop_studio(self):
        subprocess.run(["bash", str(self.home / "scripts/launch.sh"), "stop"], capture_output=True, cwd=self.home,
                       env={**self.env, "KAKAPO_PORT": str(self.port)}, timeout=60)

    def app(self, *args, **env):
        return subprocess.Popen([sys.executable, "-m", "kakapo.desktop", "--port", str(self.port), *args], cwd=self.home, env={**self.env, **env},
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def studio_pid(self):
        try:
            return int((self.home / "work/studio.pid").read_text())
        except (OSError, ValueError):
            return None

    def test_it_starts_the_studio_shows_it_and_stops_it_when_the_window_closes(self):
        p = self.app("--window", "browser")
        p.wait(90)
        self.assertEqual(p.returncode, 0, p.stdout.read())
        seen = json.loads(self.out.read_text())
        self.assertEqual(seen["status"], {"state": "up", "url": f"http://127.0.0.1:{self.port}/", "log": ""})
        self.assertTrue(seen["argv"][0].startswith("--app=http://127.0.0.1:"))
        self.assertIn(f"--user-data-dir={self.home / 'work/app-profile'}", [a.replace(os.path.realpath(self.home), str(self.home)) for a in seen["argv"]])
        self.assertIsNone(self.studio_pid())  # stopped, its pid file gone
        self.assertIsNone(desktop.Studio(self.home, self.port).info())

    def test_a_studio_that_was_running_is_left_running(self):
        r = subprocess.run(["bash", str(self.home / "scripts/launch.sh"), "start"], capture_output=True, text=True, cwd=self.home,
                           env={**self.env, "KAKAPO_PORT": str(self.port), "KAKAPO_NO_BROWSER": "1"}, timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout)
        pid = self.studio_pid()
        p = self.app("--window", "browser")
        p.wait(90)
        self.assertEqual(json.loads(self.out.read_text())["status"]["state"], "up")
        self.assertTrue(alive(pid))

    def test_a_studio_that_does_not_start_shows_its_log(self):
        p = self.app("--window", "browser", FAKE_FAIL="1")
        p.wait(120)
        seen = json.loads(self.out.read_text())["status"]
        self.assertEqual(seen["state"], "failed")
        self.assertIn("the stand-in studio does not start", seen["log"])

    def test_ending_the_program_closes_the_window_and_stops_the_studio(self):
        p = self.app("--window", "browser", FAKE_OPEN="120")
        for _ in range(300):
            if self.out.exists() and self.studio_pid():
                break
            time.sleep(0.1)
        pid = self.studio_pid()
        self.assertTrue(pid and alive(pid))
        p.send_signal(signal.SIGTERM)
        p.wait(60)
        self.assertFalse(alive(pid))
        self.assertIsNone(self.studio_pid())

    def test_without_a_window_to_be_had_it_is_a_tab_and_the_studio_stays(self):
        # macOS can ignore BROWSER and open a real tab. Intercept the actual launch boundary.
        with (patch.dict(os.environ, self.env), patch.object(desktop.webbrowser, "open") as open_tab,
              patch("sys.stdout", new_callable=StringIO) as output):
            result = desktop.main(["--port", str(self.port), "--window", "tab"])
        self.assertEqual(result, 0, output.getvalue())
        open_tab.assert_called_once_with(f"http://localhost:{self.port}")
        self.assertIn("launch.sh stop", output.getvalue())
        self.assertTrue(alive(self.studio_pid()))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux says so; a Mac always has a desktop")
    def test_without_a_desktop_it_says_how_to_reach_the_studio(self):
        env = {k: v for k, v in self.env.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        r = subprocess.run([sys.executable, "-m", "kakapo.desktop", "--port", str(self.port)], cwd=self.home, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("ssh -L", r.stdout)
        self.assertIsNone(self.studio_pid())

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("xvfb-run") and desktop.find_browser(env={}), "needs Linux with Chrome and xvfb-run")
    def test_a_real_browser_window_opens_the_studio(self):
        # Chrome itself in app mode on a virtual display: it loads the status page, which sends it on to the studio
        env = {k: v for k, v in self.env.items() if k not in ("KAKAPO_BROWSER", "DISPLAY")}
        p = subprocess.Popen(["xvfb-run", "-a", sys.executable, "-m", "kakapo.desktop", "--port", str(self.port), "--window", "browser"],
                             cwd=self.home, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        hits = self.home / "work/page-hits"
        for _ in range(600):
            if hits.exists() and hits.read_text().strip():
                break
            time.sleep(0.1)
        try:
            self.assertTrue(hits.exists(), "no browser asked the studio for its page")
            self.assertIn("Chrome", hits.read_text())
        finally:
            # `kill` on the app itself (not on xvfb-run around it): the window closes, the studio stops, then it ends
            found = subprocess.run(["pgrep", "-f", f"kakapo.desktop --port {self.port}"], capture_output=True, text=True).stdout.split()
            args = {int(pid): subprocess.run(["ps", "-o", "args=", "-p", pid], capture_output=True, text=True).stdout for pid in found}
            app = [pid for pid, line in args.items() if "xvfb-run" not in line]
            for pid in app:
                os.kill(pid, signal.SIGTERM)
            for _ in range(600):
                if not any(alive(pid) for pid in app):
                    break
                time.sleep(0.1)
            try:
                p.wait(30)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        self.assertEqual(len(app), 1, args)
        self.assertFalse(alive(app[0]))
        self.assertIsNone(self.studio_pid())


@unittest.skipUnless(sys.platform != "win32" and shutil.which("bash"), "needs bash on Linux or a Mac")
class LauncherTest(unittest.TestCase):
    def test_the_linux_menu_entry_names_the_install_folder(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "Voice $tudio 100%"
            home.mkdir()
            r = subprocess.run(["bash", str(ROOT / "scripts/make_desktop.sh"), str(home), str(Path(d) / "apps")], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            entry = (Path(d) / "apps/kakapo.desktop").read_text()
            real = str(home)  # as `cd` and `pwd` give it in the script
            self.assertIn("Exec=\"" + real.replace("$", "\\\\$").replace("%", "%%") + "/.venv/bin/kakapo\" app\n", entry)
            self.assertIn(f"Path={real}\n", entry)
            self.assertIn(f"Icon={real}/src/kakapo/studio/icon.svg\n", entry)
            self.assertIn("StartupWMClass=Kakapo\n", entry)  # the browser window's class (browser_command)
            self.assertIn("Terminal=false\n", entry)

    def test_the_icon_and_the_scripts_are_there(self):
        self.assertIn("<svg", (ROOT / "src/kakapo/studio/icon.svg").read_text())
        self.assertIn('<link rel="icon" type="image/svg+xml" href="/icon.svg">', (ROOT / "src/kakapo/studio/index.html").read_text())
        self.assertIn('@app.get("/icon.svg")', (ROOT / "src/kakapo/studio/server.py").read_text())
        for name in ("install.sh", "make_desktop.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", str(ROOT / "scripts" / name)]).returncode, 0, name)
        install = (ROOT / "scripts/install.sh").read_text()
        self.assertIn('bash scripts/make_desktop.sh "$DIR"', install)
        self.assertIn("scripts/windows/Install-Shortcut.ps1", install)


@unittest.skipUnless(sys.platform == "win32", "the Windows launcher runs on Windows")
class WindowsLauncherTest(unittest.TestCase):
    """scripts/windows/Kakapo.ps1 with stand-ins for wsl.exe and the browser (both note how they were called)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = self.dir / "calls.txt"
        (self.dir / "wsl.cmd").write_text(
            '@echo off\r\necho wsl %* >> "%VS_LOG%"\r\n'
            'echo %* | findstr /C:"launch.sh start" >nul\r\nif errorlevel 1 exit /b 0\r\n'
            'echo %VS_START_SAYS%\r\nexit /b %VS_START_CODE%\r\n')
        (self.dir / "browser.cmd").write_text('@echo off\r\necho browser %* >> "%VS_LOG%"\r\n')

    def run_ps(self, script, *args, says="Kakapo is running at http://localhost:8770", code="0"):
        env = {**os.environ, "VS_LOG": str(self.log), "VS_START_SAYS": says, "VS_START_CODE": code, "LOCALAPPDATA": str(self.dir / "local")}
        return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts/windows" / script), *args],
                              capture_output=True, text=True, env=env, timeout=180)

    def launch(self, **kw):
        r = self.run_ps("Kakapo.ps1", "-Wsl", str(self.dir / "wsl.cmd"), "-Browser", str(self.dir / "browser.cmd"), "-Quiet", "-Folder", "~/Kakapo", **kw)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return r, [c for c in calls if "sleep" not in c]  # the keep-alive runs beside the others

    def test_it_starts_the_studio_opens_the_window_and_stops_the_studio(self):
        r, calls = self.launch()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(calls), 3, calls)
        self.assertIn("KAKAPO_NO_BROWSER=1 KAKAPO_PORT=8770 ~/Kakapo/scripts/launch.sh start", calls[0])
        self.assertIn("browser --app=http://localhost:8770/", calls[1])
        self.assertIn("--user-data-dir=", calls[1])
        self.assertIn("launch.sh stop", calls[2])
        marker = calls[0].split("KAKAPO_LAUNCH_ID=")[1].split()[0]
        self.assertRegex(marker, "^[0-9a-f]{32}$")
        self.assertIn("KAKAPO_LAUNCH_ID=" + marker, calls[2])

    def test_a_studio_that_was_running_is_left_running(self):
        r, calls = self.launch(says="Kakapo is already running at http://localhost:8770")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotIn("launch.sh stop", " ".join(calls))

    def test_a_studio_that_does_not_start_is_reported_and_no_window_opens(self):
        r, calls = self.launch(says="Kakapo did not start. The end of its log", code="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not start", r.stdout)
        self.assertEqual(len(calls), 1, calls)

    def test_the_shortcut_is_made(self):
        r = self.run_ps("Install-Shortcut.ps1", "-Distro", "Ubuntu", "-Folder", "/home/x/Kakapo", "-Dest", str(self.dir / "dest"), "-Menu", str(self.dir / "menu"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.dir / "dest/Kakapo.ps1").exists())
        link = self.dir / "menu/Kakapo.lnk"
        self.assertTrue(link.exists())
        read = subprocess.run(["powershell", "-NoProfile", "-Command", f"(New-Object -ComObject WScript.Shell).CreateShortcut('{link}').Arguments"],
                              capture_output=True, text=True, timeout=60).stdout
        for part in ("-File", "Kakapo.ps1", '-Folder "/home/x/Kakapo"', '-Distro "Ubuntu"', "-Port 8770"):
            self.assertIn(part, read)


if __name__ == "__main__":
    unittest.main()


def test_native_windows_app_uses_a_known_executable_without_a_shell(tmp_path):
    exe = tmp_path / "Programs" / "kakapo-desktop" / "Kakapo Preview.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    with (patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "KAKAPO_DESKTOP_EXE": ""}),
          patch.object(sys, "platform", "win32"), patch.object(subprocess, "Popen") as start):
        assert desktop.main([]) == 0
        start.assert_called_once_with([str(exe)], cwd=exe.parent)
        os.environ["KAKAPO_DESKTOP_EXE"] = "untrusted.exe"
        assert desktop.main([]) == 1
        assert start.call_count == 1
