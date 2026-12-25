"""The studio in a window of its own, on Linux and anywhere Python runs (on a Mac, Kakapo.app does this natively).

    kakapo app [--port 8770] [--window auto|webview|browser|tab]

Native Windows opens the installed Kakapo Preview, or KAKAPO_DESKTOP_EXE.
On Linux it starts the studio with scripts/launch.sh unless one is running, shows it, and stops it again when the window closes
(only a studio it started itself; `launch.sh stop` ends everything the studio started too). Until the studio answers,
the window shows a small page of this program's own: Starting, or the end of the log with Try Again when it did not
start. The window is the first of these that this computer has:

  webview   a native window (the pywebview package with a GUI toolkit it can use: GTK or Qt on Linux)
  browser   Chrome, Chromium, Edge, Brave or Vivaldi in app mode: a window without tabs or address bar, with a
            profile of its own (work/app-profile), so the window's end is the app's end
  tab       a tab in the default browser; nothing tells when a tab closes, so the studio keeps running
            (scripts/launch.sh stop stops it)

With a native window the page comes back by itself when the studio is restarted. Only the standard library is needed
here; pywebview is used when it is installed.
"""
import argparse
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kakapo.studio.launcher import info, session
from kakapo.studio.workspace_lock import WorkspaceBusy, launch_workspace

SIZE = (1320, 860)
MIN_SIZE = (900, 560)
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "microsoft-edge-stable",
            "brave-browser", "vivaldi", "vivaldi-stable")
MAC_BROWSERS = ("Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
                "Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Brave Browser.app/Contents/MacOS/Brave Browser")
WINDOWS_BROWSERS = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")

# The page shown until the studio answers. It asks this program how things stand (/status) and goes to the studio as
# soon as it is up. English or Chinese, as the studio's page chooses its own language.
STATUS_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Kakapo</title>
<meta name="color-scheme" content="light dark">
<style>
  html, body { height: 100%; margin: 0; }
  body { font: 13px/1.4 system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; background: #fff; color: rgba(0,0,0,.86);
         display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; text-align: center; padding: 0 24px; box-sizing: border-box; }
  h1 { margin: 0; font-size: 20px; font-weight: 600; }
  p { margin: 0; color: rgba(0,0,0,.56); max-width: 520px; }
  pre { text-align: left; font: 11px/1.45 ui-monospace, Menlo, Consolas, monospace; background: rgba(0,0,0,.05); border-radius: 8px; padding: 10px 12px;
        width: min(640px, 100%); max-height: 240px; overflow: auto; margin: 4px 0; white-space: pre-wrap; box-sizing: border-box; }
  button { font: inherit; height: 28px; padding: 0 14px; border: 0; border-radius: 14px; background: #0071e3; color: #fff; }
  .spin { width: 20px; height: 20px; border: 2px solid rgba(128,128,128,.35); border-top-color: currentColor; border-radius: 50%; animation: spin .8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  [hidden] { display: none !important; }
  @media (prefers-color-scheme: dark) { body { background: #1e1e1f; color: rgba(255,255,255,.88); } p { color: rgba(255,255,255,.58); }
    pre { background: rgba(255,255,255,.07); } button { background: #0a84ff; } }
</style></head><body>
<h1 id="title"></h1><p id="text"></p><div class="spin" id="spin"></div><pre id="log" hidden></pre><button id="again" hidden></button>
<script>
const ZH = (navigator.language || "").toLowerCase().startsWith("zh");
const T = {
  starting: ["Starting Kakapo", "正在启动 Kakapo"], starting_text: ["A few seconds; up to a minute the first time.", "需要几秒钟；第一次最多一分钟。"],
  failed: ["Kakapo did not start", "Kakapo 未能启动"], failed_text: ["The end of its log:", "下面是日志的末尾："], again: ["Try Again", "重试"],
  stopped: ["Kakapo stopped", "Kakapo 已停止"],
  stopped_text: ["It no longer answers. If it is restarting, this window comes back by itself.", "它不再响应。如果它正在重新启动，这个窗口会自行恢复。"],
  start: ["Start Kakapo", "启动 Kakapo"],
};
const t = k => T[k][ZH ? 1 : 0], $ = id => document.getElementById(id);
$("again").onclick = () => fetch("/retry", {method: "POST"}).then(poll);
async function poll() {
  let s;
  try { s = await (await fetch("/status", {cache: "no-store"})).json(); } catch (e) { return; }  // this program has gone: nothing more to show
  if (s.state === "up") { location.replace(s.url); return; }
  const busy = s.state === "starting";
  $("title").textContent = t(s.state); $("text").textContent = t(s.state + "_text");
  $("spin").hidden = !busy; $("log").hidden = s.state !== "failed"; $("log").textContent = s.log || "";
  $("again").hidden = busy; $("again").textContent = t(s.state === "failed" ? "again" : "start");
}
poll(); setInterval(poll, 700);
</script></body></html>
"""


class Studio:
    """The studio of one install folder: asked at 127.0.0.1 (as launch.sh does), started and stopped with launch.sh."""

    def __init__(self, home, port):
        self.home, self.port = Path(home), int(port)
        self.url = f"http://127.0.0.1:{self.port}/"
        self.owned = False  # started here, so stopped here
        self.launch_id = uuid.uuid4().hex
        self.work = (launch_workspace(self.home) / "work").resolve()

    def info(self):
        """Its /api/info, or None when it does not answer (a slow answer counts as not answering here)."""
        try:
            owner = session(self.work, self.port, self.home)
            return info(self.port, owner[1]) if owner else None
        except (OSError, WorkspaceBusy):
            return None

    def launch(self, command):
        script = self.home / "scripts/launch.sh"
        if not script.exists():
            return 127, f"Kakapo's folder was not found: {self.home}\n(no scripts/launch.sh in it; set KAKAPO_HOME to the install folder)"
        env = {**os.environ, "KAKAPO_PORT": str(self.port), "KAKAPO_NO_BROWSER": "1", "KAKAPO_LAUNCH_ID": self.launch_id}
        try:
            r = subprocess.run(["bash", str(script), command], cwd=self.home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError as ex:
            return 126, f"could not run {script}: {ex}"
        return r.returncode, r.stdout

    def start(self):
        """Start it unless it runs. Returns (ok, what launch.sh printed)."""
        if self.info() is not None:
            return True, ""
        self.owned = True  # from here on a studio may be running because of this program, also when the start is cut short
        code, out = self.launch("start")
        return code == 0, out.strip()

    def stop(self):
        if self.owned:
            self.owned = False
            self.launch("stop")


class Status:
    """How things stand, for the status page: starting, up, failed (with the log) or stopped."""

    def __init__(self, studio):
        self.studio = studio
        self.state, self.log = "starting", ""
        self.started = None  # when the studio that is up started (its /api/info "started")
        self.again = threading.Event()  # Try Again / Start on the status page
        self.lock = threading.Lock()

    def set(self, state, log=""):
        with self.lock:
            self.state, self.log = state, log

    def json(self):
        with self.lock:
            return {"state": self.state, "url": self.studio.url, "log": self.log}


def serve_status(status, port=0):
    """The status page on 127.0.0.1 (port 0: any free one). Returns the server; its address is server.server_address."""

    class Handler(BaseHTTPRequestHandler):
        def send(self, body, kind):
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/status":
                self.send(json.dumps(status.json()), "application/json")
            else:
                self.send(STATUS_PAGE, "text/html")

        def do_POST(self):
            if self.path == "/retry":
                status.again.set()
            self.send("{}", "application/json")

        def log_message(self, *args):  # quiet
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:  # the usual port is taken: any free one
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_studio(status, on_restart=None, on_lost=None, interval=3.0, stop=None):
    """Keep `status` true to the studio until `stop` is set: start it, then watch it. A studio that answers with another
    start time was restarted (on_restart); one that stops answering twice in a row is gone (on_lost), and the status page
    offers to start it again."""
    stop = stop or threading.Event()
    studio = status.studio
    while not stop.is_set():
        status.set("starting")
        ok, out = studio.start()
        if stop.is_set():
            return
        if not ok:
            status.set("failed", "\n".join(out.splitlines()[-30:]))
            wait_for(status.again, stop)
            continue
        info = studio.info() or {}
        status.started = info.get("started")
        status.set("up")
        misses = 0
        while not stop.wait(interval):
            info = studio.info()
            if info is None:
                misses += 1
                if misses >= 2:
                    break
                continue
            misses = 0
            started = info.get("started")
            if started is not None and status.started is not None and started != status.started and on_restart:
                on_restart()
            status.started = started if started is not None else status.started
        if stop.is_set():
            return
        status.set("stopped")
        if on_lost:
            on_lost()
        # back by itself (launch.sh restart, or started by hand), or started from the status page
        while not stop.is_set() and not status.again.is_set() and studio.info() is None:
            stop.wait(interval)
        status.again.clear()


def wait_for(event, stop):
    while not stop.is_set() and not event.wait(0.3):
        pass
    event.clear()


def find_browser(which=shutil.which, exists=os.path.exists, platform=sys.platform, env=None):
    """A Chromium-family browser that has app mode, or None. (Firefox and Safari have no app mode.)"""
    env = os.environ if env is None else env
    if env.get("KAKAPO_BROWSER"):
        return env["KAKAPO_BROWSER"]
    for name in BROWSERS:
        path = which(name)
        if path:
            return path
    if platform == "darwin":
        roots = ["/Applications", os.path.join(env.get("HOME", ""), "Applications")]
        candidates = [os.path.join(r, b) for r in roots for b in MAC_BROWSERS]
    elif platform == "win32":
        roots = [env.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        candidates = [os.path.join(r, b) for r in roots if r for b in WINDOWS_BROWSERS]
    else:
        candidates = []
    return next((c for c in candidates if exists(c)), None)


def browser_command(browser, url, profile):
    """The browser as an app: one window on `url` without tabs or address bar, with its own profile, so the process
    lasts as long as the window (in the user's usual profile it would hand over to the running browser and return)."""
    return [browser, f"--app={url}", f"--user-data-dir={profile}", "--class=Kakapo", "--no-first-run", "--no-default-browser-check",
            f"--window-size={SIZE[0]},{SIZE[1]}"]


def have_webview(platform=sys.platform, has=lambda m: importlib.util.find_spec(m) is not None):
    """pywebview with a GUI toolkit it can use on this system."""
    if not has("webview"):
        return False
    if platform == "darwin":
        return has("AppKit") and has("WebKit")
    if platform == "win32":
        return has("clr")
    return has("gi") or has("qtpy")


def choose_window(want, webview_ok, browser):
    """What `--window` comes to on this computer: the wish if it can be had, else the best there is."""
    order = {"auto": ("webview", "browser", "tab"), "webview": ("webview", "browser", "tab"), "browser": ("browser", "tab"), "tab": ("tab",)}[want]
    have = {"webview": webview_ok, "browser": bool(browser), "tab": True}
    return next(kind for kind in order if have[kind])


def webview_window(status, status_url, geometry_file, closers=None):
    """A native window (pywebview). Returns when it is closed. The window's size and place are kept in geometry_file."""
    import webview

    geo = {}
    try:
        geo = json.loads(Path(geometry_file).read_text())
    except (OSError, ValueError):
        pass
    webview.settings["ALLOW_DOWNLOADS"] = True  # exports and saved banks (a save dialog)
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window("Kakapo", status_url, width=int(geo.get("width", SIZE[0])), height=int(geo.get("height", SIZE[1])),
                                   x=geo.get("x"), y=geo.get("y"), min_size=MIN_SIZE, text_select=True)

    def remember():
        try:
            Path(geometry_file).parent.mkdir(parents=True, exist_ok=True)
            Path(geometry_file).write_text(json.dumps({"width": window.width, "height": window.height, "x": window.x, "y": window.y}))
        except Exception:  # a window that is already gone: the last size stays
            pass

    window.events.closing += remember
    if closers is not None:
        closers.append(lambda: (remember(), window.destroy()))
    stop = threading.Event()

    def watch():  # in a thread of its own, once the window is there
        run_studio(status, stop=stop, on_restart=lambda: window.load_url(status.studio.url), on_lost=lambda: window.load_url(status_url))

    try:
        webview.start(watch, private_mode=False, storage_path=str(Path(geometry_file).parent / "app-webview"))
    finally:
        stop.set()


def browser_window(status, status_url, browser, profile, closers=None):
    """A browser in app mode. Returns when its window is closed."""
    stop = threading.Event()
    threading.Thread(target=run_studio, daemon=True, args=(status,), kwargs={"stop": stop}).start()
    try:
        Path(profile).mkdir(parents=True, exist_ok=True)
        with subprocess.Popen(browser_command(browser, status_url, profile), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as p:
            if closers is not None:
                closers.append(p.terminate)
            p.wait()
    finally:
        stop.set()


def close_on_signals(closers):
    """kill, a closed terminal or logout end the app as closing its window does (the studio is stopped too). A GUI
    toolkit's event loop does not let Python's own signal handlers run, so the signal is picked up through a wake-up
    pipe in a thread, which closes the window; the program then ends the usual way."""
    import socket

    r, w = socket.socketpair()
    w.setblocking(False)
    signal.set_wakeup_fd(w.fileno())
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(sig, lambda *_: None)  # a handler, so the signal is noted (in the pipe) and does not kill outright

    def wait():
        r.recv(1)
        for close in list(closers):
            try:
                close()
            except Exception:  # already gone
                pass

    threading.Thread(target=wait, daemon=True).start()
    return r, w  # kept by the caller: the pipe lives as long as the program


def find_home():
    """The install folder: KAKAPO_HOME, else the folder this code is in (it has scripts/launch.sh), else here."""
    if os.environ.get("KAKAPO_HOME"):
        return Path(os.environ["KAKAPO_HOME"]).expanduser()
    for parent in Path(__file__).resolve().parents:
        if (parent / "scripts/launch.sh").exists():
            return parent
    return Path.cwd()


def windows_preview():
    """Launch the installed host directly, without searching the working folder or invoking Bash."""
    paths = []
    if override := os.environ.get("KAKAPO_DESKTOP_EXE"):
        paths.append(Path(override))
    elif local := os.environ.get("LOCALAPPDATA"):
        paths.extend(Path(local) / "Programs" / name / "Kakapo Preview.exe" for name in ("kakapo-desktop", "Kakapo Preview"))
    for path in paths:
        if path.is_absolute() and path.suffix.lower() == ".exe" and path.is_file():
            try:
                subprocess.Popen([str(path)], cwd=path.parent)
                return 0
            except OSError as exc:
                print(f"Could not open Kakapo Preview. {exc}", file=sys.stderr)
                return 1
    print("Install Kakapo Preview or set KAKAPO_DESKTOP_EXE to its full path. For browser mode, run kakapo studio.", file=sys.stderr)
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo app", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("KAKAPO_PORT") or 8770))
    ap.add_argument("--window", choices=("auto", "webview", "browser", "tab"), default=os.environ.get("KAKAPO_WINDOW") or "auto",
                    help="the kind of window (default: the first this computer has)")
    args = ap.parse_args(argv)

    if sys.platform == "win32":
        return windows_preview()
    home = find_home()
    studio = Studio(home, args.port)
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print(f"No desktop here to open a window on. Start the studio with {home}/scripts/launch.sh start and open it from your own\n"
              f"computer: ssh -L {args.port}:localhost:{args.port} <this machine>, then http://localhost:{args.port} in a browser.")
        return 1
    browser = find_browser()
    kind = choose_window(args.window, have_webview(), browser)
    status = Status(studio)

    if kind == "tab":  # no window to wait for: start, open, leave it running
        ok, out = studio.start()
        if not ok:
            print(out)
            return 1
        studio.owned = False
        webbrowser.open(f"http://localhost:{args.port}")
        print(f"Kakapo is open in your browser at http://localhost:{args.port}. No browser with an app mode (Chrome, Chromium, Edge, Brave)\n"
              f"and no pywebview here, so it is a tab. Stop the studio with: {home}/scripts/launch.sh stop")
        return 0

    server = serve_status(status, args.port + 10000 if args.port + 10000 < 65536 else 0)
    status_url = f"http://127.0.0.1:{server.server_address[1]}/"
    closers = []  # what closes the window that is open
    pipe = close_on_signals(closers)
    try:
        if kind == "webview":
            try:
                webview_window(status, status_url, home / "work/app-window.json", closers)
            except Exception as ex:  # no toolkit after all (pywebview says so only when it starts)
                if status.state == "up" or not browser:
                    raise
                print(f"no native window ({ex}); using {os.path.basename(browser)}")
                closers.clear()
                browser_window(status, status_url, browser, home / "work/app-profile", closers)
        else:
            browser_window(status, status_url, browser, home / "work/app-profile", closers)
    except KeyboardInterrupt:
        pass
    finally:
        signal.set_wakeup_fd(-1)
        del pipe
        server.shutdown()
        studio.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
