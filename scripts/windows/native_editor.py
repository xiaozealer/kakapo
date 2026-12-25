"""Set up and test the audio editor on native Windows, without WSL2. An experiment (docs/design/DESKTOP.md): it installs
no model, no CUDA package and no code sandbox, and changes nothing outside the folder it is given.

Run it from a copy of the source with uv 0.13.10, in PowerShell:

    uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py setup --into C:/KakapoNative
    uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py smoke --into C:/KakapoNative --report smoke.json

setup   <into>/.venv from requirements/windows-editor-py313.txt (every download is checked against its hash) and this
        source. The new environment is made and tested beside the one in use, then takes its place. If anything fails or
        is interrupted, the earlier one stays or is put back.
smoke   starts the Studio from it in a new temporary workspace and works through a project, then stops it. Exit
        status 0 only when every check passed.

Kakapo is started as  <into>/.venv/Scripts/python.exe -X utf8 -m kakapo ...  with PYTHONUTF8=1 for what it starts.
The same commands work on an Apple silicon Mac, with its own list of packages, to test this file; that says nothing about Windows."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import wave
import zipfile
from pathlib import Path
from urllib.parse import quote

WINDOWS = os.name == "nt"
PYTHON = "3.13.18"
SOURCE = Path(__file__).resolve().parents[2]
LOCK = "windows-editor-py313.txt" if WINDOWS else "macos-editor-py313.txt"
MADE_BY = "kakapo scripts/windows/native_editor.py"
HASHED = WINDOWS  # the Mac list has no hashes
MARK = "kakapo-editor.json"  # in the environment: who made it, from what, and whether it passed its checks
PROBE = "from kakapo.studio import server; import imageio_ffmpeg, numpy, soundfile; print(server.__file__)"
SAMPLE = SOURCE / "docs/media/last-train.vsproj"


def env_python(env) -> Path:
    return Path(env) / ("Scripts/python.exe" if WINDOWS else "bin/python")


def set_apart(site, folder):
    """Move Kakapo's own packages from site-packages to a folder of their own, which a .pth file there names. A model's
    worker is given the folder Kakapo is in (config.child_env): with the editor's packages in it, they would be used in
    place of the versions the model is locked to."""
    folder.mkdir()
    for name in ("kakapo", "kakapo_plugin", "vs_conformance"):
        shutil.move(site / name, folder / name)
    (site / "kakapo.pth").write_text(os.path.relpath(folder, site) + "\n", encoding="utf-8")


# ---------------- setup
class SetupError(RuntimeError):
    pass


def state(env) -> str:
    """"" (nothing there), "ready", "unfinished" (made here, not checked in place) or "foreign" (made by something else)."""
    env = Path(env)
    if not os.path.lexists(env):
        return ""
    if os.path.islink(env) or os.path.isjunction(env):
        return "foreign"
    try:
        mark = json.loads((env / MARK).read_text(encoding="utf-8"))
        return {True: "ready", False: "unfinished"}[mark["ready"]] if mark["made_by"] == MADE_BY else "foreign"
    except (OSError, ValueError, KeyError, TypeError):
        return "foreign"


def write_mark(env, **what):
    tmp = Path(env) / (MARK + ".tmp")
    tmp.write_text(json.dumps(dict(made_by=MADE_BY, **what), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, Path(env) / MARK)


@contextlib.contextmanager
def one_at_a_time(root):
    """Held by the open file, so a setup that was killed leaves nothing to clean up."""
    with open(Path(root) / ".kakapo-setup.lock", "a+b") as f:
        try:
            if WINDOWS:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as ex:
            raise SetupError("Setup is already running for this folder.") from ex
        yield


def discard(env):
    """Delete an environment made here. Its mark goes last: a deletion that is cut short can still be finished."""
    env = Path(env)
    for item in list(env.iterdir()):
        if item.name != MARK:
            shutil.rmtree(item) if item.is_dir() and not item.is_symlink() and not item.is_junction() else item.unlink()
    (env / MARK).unlink(missing_ok=True)
    env.rmdir()


def recover(now, staged, old):
    """Finish or undo what an interrupted setup left. Nothing is touched when any of the three was not made here."""
    for env in (now, staged, old):
        if state(env) == "foreign":
            raise SetupError(f"{env} was not made by this script. Nothing was changed. Move it away, or choose another folder with --into.")
    if state(now) == "unfinished":  # switched, never checked in place
        discard(now)
    if not os.path.lexists(now) and state(old) == "ready":
        os.rename(old, now)
    for left in (staged, old):
        if os.path.lexists(left):
            discard(left)


def switch(now, staged, old, check):
    """Put `staged` in the place of `now`. check() tests it there. On any failure the earlier environment is back."""
    had = os.path.lexists(now)
    if had:
        try:
            os.rename(now, old)
        except OSError as ex:  # Windows: a program in it is running
            raise SetupError(f"{now} is in use. Close Kakapo and run setup again. The installed version was kept.") from ex
    try:
        os.rename(staged, now)
        check()
    except BaseException:
        if os.path.lexists(now):
            discard(now)
        if had:
            os.rename(old, now)
        raise
    if had:
        with contextlib.suppress(OSError):  # what is left keeps its mark and is removed by the next setup
            discard(old)


def copy_source(source, built):
    copy = Path(built) / "source"  # a build writes beside what it builds, and would also pick up what an older one left
    copy.mkdir()
    # A checkout can also be a workspace with private files in its root.
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "docs/LICENSING-SCOPE.md"):
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(source) / name, copy / name)
    for name in ("src", "sdk"):
        shutil.copytree(Path(source) / name, copy / name, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "build"))
    return copy


def setup(into, uv, source=SOURCE, run=subprocess.run):
    into = Path(into).absolute()
    into.mkdir(parents=True, exist_ok=True)
    now, staged, old = into / ".venv", into / ".venv-new", into / ".venv-old"
    pins = Path(source) / "requirements" / LOCK
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")}
    env.update(UV_NO_CONFIG="1", UV_NO_PROGRESS="1", PYTHONUTF8="1")
    env["UV_PYTHON_INSTALL_DIR"] = str(into / ".python")  # its own Python: nothing else can update or remove it

    def do(*argv, **kw):
        done = run([str(a) for a in argv], env=env, cwd=into, **kw)
        if done.returncode:
            raise SetupError(f"This step failed (exit status {done.returncode}): {' '.join(map(str, argv))}")
        return done

    def probe(folder):
        said = do(env_python(folder), "-X", "utf8", "-I", "-B", "-c", PROBE, stdout=subprocess.PIPE, text=True, encoding="utf-8").stdout
        if not Path(said.strip().splitlines()[-1]).resolve().is_relative_to(Path(folder).resolve()):
            raise SetupError("The environment does not run its own copy of Kakapo.")

    with one_at_a_time(into):
        recover(now, staged, old)
        print("Preparing Python", flush=True)
        staged.mkdir()
        write_mark(staged, ready=False)  # first: whatever stops this setup, the next one knows the folder is its own
        do(uv, "venv", "--managed-python", "--python", PYTHON, "--relocatable", "--allow-existing", staged)
        if state(staged) != "unfinished":
            raise SetupError(f"{staged} lost its mark.")
        with tempfile.TemporaryDirectory(dir=into, prefix=".build-") as built:
            print("Installing audio tools", flush=True)
            do(uv, "pip", "install", "--python", env_python(staged), "--no-deps", *(["--require-hashes"] if HASHED else []),
               "--only-binary", ":all:", "-r", pins)
            copy = copy_source(source, built)
            do(uv, "build", "--wheel", "--managed-python", "--python", PYTHON, "--out-dir", built, copy)
            wheel, = Path(built).glob("kakapo-*.whl")
            do(uv, "pip", "install", "--python", env_python(staged), "--no-deps", wheel)
            set_apart(staged / ("Lib/site-packages" if WINDOWS else "lib/python3.13/site-packages"), staged / "app")
            what = dict(python=PYTHON, lock=LOCK, lock_sha256=hashlib.sha256(pins.read_bytes()).hexdigest(),
                        wheel=wheel.name, wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
        print("Checking installation", flush=True)
        do(uv, "pip", "check", "--python", env_python(staged))
        probe(staged)
        switch(now, staged, old, lambda: (probe(now), write_mark(now, ready=True, **what)))
    print(f"Ready: {env_python(now)}", flush=True)
    return env_python(now)


# ---------------- smoke
class Studio:
    """A Studio started from the environment, and requests to it."""

    def __init__(self, python, workspace, log):
        self.python, self.workspace, self.log, self.process = Path(python), Path(workspace), log, None
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]

    def start(self, timeout=120):
        env = {k: v for k, v in os.environ.items() if not k.startswith("KAKAPO_") and k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
        # nothing is downloaded, and the models this computer already has are neither used nor touched
        env.update(KAKAPO_WORKSPACE=str(self.workspace), PYTHONUTF8="1", HF_HUB_OFFLINE="1", HF_HOME=str(self.workspace / "no-models"))
        if WINDOWS:
            # Exercise the bundled FFmpeg even on CI runners with a system copy.
            system = Path(os.environ["SystemRoot"])
            env["PATH"] = os.pathsep.join((str(system / "System32"), str(system)))
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        self.process = subprocess.Popen([str(self.python), "-X", "utf8", "-m", "kakapo", "studio", "--port", str(self.port)],
                                        cwd=self.workspace, env=env, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, **kw)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.process.poll() is not None:
                raise AssertionError(f"the Studio ended while starting (exit status {self.process.returncode})")
            with contextlib.suppress(OSError, http.client.HTTPException, AssertionError):
                return self.json("GET", "/api/health")
            time.sleep(0.25)
        raise AssertionError(f"the Studio did not answer in {timeout} s")

    def request(self, method, path, body=None, headers=None, expect=(200,)):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            c.request(method, path, body, headers or {})
            r = c.getresponse()
            data = r.read()
        finally:
            c.close()
        assert r.status in expect, f"{method} {path} answered {r.status}: {data[:300].decode('utf-8', 'replace')}"
        return r, data

    def json(self, method, path, value=None, **kw):
        body = None if value is None else json.dumps(value)
        return json.loads(self.request(method, path, body, {"Content-Type": "application/json"}, **kw)[1])

    def upload(self, path, name, data):
        mark = uuid.uuid4().hex
        head = f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
        body = head.encode() + data + f"\r\n--{mark}--\r\n".encode()
        return json.loads(self.request("POST", path, body, {"Content-Type": f"multipart/form-data; boundary={mark}"})[1])

    def stop(self, timeout=30):
        """As Ctrl-C does. Returns the exit status."""
        self.process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
        return self.process.wait(timeout)

    def kill(self):
        """As a crash or a power cut: no chance to finish anything."""
        if self.process is None or self.process.poll() is not None:
            return
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"], capture_output=True)
        else:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(30)

    def left_running(self) -> list:
        """Processes of this Studio that are still there."""
        if not WINDOWS:
            try:
                os.killpg(self.process.pid, 0)
                return [self.process.pid]
            except ProcessLookupError:
                return []
        ask = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.ProcessId -ne $PID -and "
               "$_.CommandLine.Contains($env:SMOKE_PORT) } | ForEach-Object { $_.ProcessId }")
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ask], capture_output=True, text=True, check=True,
                             env={**os.environ, "SMOKE_PORT": f"--port {self.port}"}).stdout
        return [int(x) for x in out.split()]


IN_PLACE = r"""
import json, os, subprocess, sys, tempfile
from pathlib import Path
from kakapo import config, models, portable
from kakapo.runtime import manifest_rules, registry, sandbox
from kakapo.studio.conversation import skills
out = dict(skills=len(skills.bundled()),  # the chat reads these before every answer
           platform=manifest_rules.current_platform(), utf8=sys.flags.utf8_mode, version=sys.version.split()[0],
           sandbox=sandbox.available()[0], memory=portable.memory_bytes(), models=[m["id"] for m in models.entries()],
           builds=sorted(v.id for v in registry.load(platform=manifest_rules.current_platform()).plugins()
                         if v.variant and v.variant.backend != "remote" and not registry.experimental(v.variant)))
with tempfile.TemporaryDirectory() as d:
    d = Path(d).resolve()
    (d / "outside").mkdir(); (d / "plugin").mkdir(); (d / "outside/secret").write_text("x")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(d / "plugin/data"), str(d / "outside")], check=True, capture_output=True)
    else:
        os.symlink(d / "outside", d / "plugin/data")
    out["leaving"] = manifest_rules.links_leaving(d / "plugin")
    try:
        os.symlink(d / "outside/secret", d / "link")
        try:
            portable.open_regular(d / "link").close(); out["link"] = "opened"
        except OSError:
            out["link"] = "refused"
    except OSError:
        out["link"] = "not tested: this account cannot make symbolic links"
print("RESULT " + json.dumps(out))
"""


def silent_fixture(seconds=1.0, rate=48000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(bytes(2 * int(seconds * rate)))
    return out.getvalue()


VERIFIED = {"hexgrad.kokoro-82m"}  # the local models tested on Windows: every other one offered there is marked experimental


def smoke(python, report=None, keep=False) -> int:
    python = Path(python).absolute()
    rows, seen = [], {}
    root = Path(tempfile.mkdtemp(prefix="kakapo smoke 夜航 ")).resolve()
    workspace = root / "My Workspace 工作区"
    workspace.mkdir()
    log = open(root / "studio.log", "wb")  # noqa: SIM115 - closed below
    studio = Studio(python, workspace, log)

    def check(name, action):
        """One row of the report. A failed step does not hide the later ones."""
        begin = time.monotonic()
        try:
            note, ok = action() or "", True
        except Exception as ex:
            note, ok = f"{type(ex).__name__}: {ex}", False
        rows.append(dict(check=name, ok=ok, seconds=round(time.monotonic() - begin, 1), note=str(note)))
        print(f"{'pass' if ok else 'FAIL'}  {name}{'  (' + str(note) + ')' if note else ''}", flush=True)
        return ok

    def interpreter():
        env = {**os.environ, "KAKAPO_WORKSPACE": str(workspace), "HF_HOME": str(root / "none"), "PYTHONUTF8": "1"}
        for k in ("PYTHONPATH", "PYTHONHOME", "KAKAPO_BACKEND", "KAKAPO_PREVIEW_BUILDS"):
            env.pop(k, None)
        r = subprocess.run([str(python), "-X", "utf8", "-c", IN_PLACE], cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0, r.stderr[-1500:]
        seen.update(json.loads(next(x for x in r.stdout.splitlines() if x.startswith("RESULT "))[7:]))
        assert seen["utf8"] == 1 and seen["version"] == PYTHON and seen["memory"] > 0 and seen["skills"] > 0, seen
        return f"{seen['platform']}, Python {seen['version']}"

    def limits():
        assert seen["leaving"] == ["data"], "a link out of a plugin folder was not found"
        assert seen["link"] != "opened", "a link was opened as a recording"
        if WINDOWS:
            assert not seen["sandbox"], "model-written code must stay off: Windows has no verified sandbox"
            assert set(seen["builds"]) == VERIFIED, f"builds not marked experimental: {seen['builds']}"
            return f"symbolic link: {seen['link']}"
        return "the Windows limits were not checked on this system"

    def catalogue():
        rows_ = studio.json("GET", "/api/plugins")["plugins"]
        builds = {p["id"] for p in rows_ if p.get("variant") and p["variant"]["backend"] != "remote" and not p["variant"]["experimental"]}
        studio.json("GET", "/api/setup")
        assert not WINDOWS or builds == VERIFIED, f"builds not marked experimental: {builds}"
        return f"tested builds: {', '.join(sorted(builds)) or 'none'}"

    def project():
        return studio.json("GET", f"/api/projects/{seen['project']}")

    def open_sample():
        p = studio.upload("/api/projects/open-archive", "夜航 sample.vsproj", SAMPLE.read_bytes())
        seen["project"], seen["takes"] = p["id"], {k: c["takes"] for k, c in p["clips"].items()}
        assert seen["takes"], "the sample has no clips"
        return f"{len(p['clips'])} clips"

    def take():
        return next(t for takes in seen["takes"].values() for t in takes)

    def edit_while_playing():
        """The player keeps a recording open while the project is edited, saved, exported and read again."""
        c = http.client.HTTPConnection("127.0.0.1", studio.port, timeout=60)
        c.request("GET", f"/api/artifacts/{take()}/audio")
        r = c.getresponse()
        assert r.status == 200, r.status
        first = r.read(4096)
        cid = next(iter(seen["takes"]))
        studio.json("PATCH", f"/api/projects/{seen['project']}/clips/{cid}", {"gain_db": -3.0, "start_s": 1.25})
        clip = project()["clips"][cid]
        assert (clip["gain_db"], clip["start_s"]) == (-3.0, 1.25), clip
        whole = first + r.read()
        c.close()
        seen["edited"], seen["whole"] = cid, whole
        assert hashlib.sha256(whole).hexdigest() == take(), "the recording served is not the one stored"

    def ranges():
        r, part = studio.request("GET", f"/api/artifacts/{take()}/audio", headers={"Range": "bytes=100-1099"}, expect=(206,))
        assert part == seen["whole"][100:1100], "wrong bytes"
        return r.getheader("Content-Range")

    def import_audio():
        before = set(project()["clips"])
        studio.upload(f"/api/projects/{seen['project']}/import", "录音 one.wav", silent_fixture())
        new = set(project()["clips"]) - before
        assert len(new) == 1, new
        seen["takes"] = {k: c["takes"] for k, c in project()["clips"].items()}

    def planted():
        """Files that came with a workspace are never run, whatever they are called."""
        for folder in (workspace, workspace / "work/bin"):
            folder.mkdir(parents=True, exist_ok=True)
            for name in ("ffmpeg.exe", "ffmpeg.bat", "uv.exe"):
                (folder / name).write_bytes(b"not a program")
        return "the exports below fail if one is used"

    def export(kind):
        def run():
            made = studio.json("POST", f"/api/projects/{seen['project']}/export", {"format": kind})
            path = workspace / made["path"]
            data = path.read_bytes()
            assert studio.request("GET", quote("/" + made["url"].split("?")[0].strip("/")) + "?" + made["url"].split("?", 1)[1])[1] == data
            if kind == "wav":
                with wave.open(io.BytesIO(data)) as w:
                    seconds = w.getnframes() / w.getframerate()
                    assert any(w.readframes(w.getnframes())), "the export is silent"
                assert abs(seconds - made["duration_s"]) < 0.05, (seconds, made["duration_s"])
            else:
                assert len(data) > 1000 and (data[:3] == b"ID3" or data[0] == 0xFF), data[:8]
                seen["mp3"] = path
            return path.name
        return run

    def export_in_use():
        """Another program has the MP3 open: Windows then refuses to delete it, and that must be said, not half done."""
        entry = next(i for p in studio.json("GET", "/api/exports")["projects"] for i in p["items"] if Path(i["file"]) == seen["mp3"])
        url = "/api/exports/" + entry["id"]
        with open(seen["mp3"], "rb") as held:
            r, _ = studio.request("DELETE", url, expect=(409,) if WINDOWS else (200,))
            assert held.read(3)
        if WINDOWS:
            assert seen["mp3"].is_file(), "refused, but the file is gone"
            assert any(i["id"] == entry["id"] for p in studio.json("GET", "/api/exports")["projects"] for i in p["items"]), "refused, but forgotten"
            studio.request("DELETE", url)
        assert not seen["mp3"].exists()
        return f"answered {r.status} while open"

    def archive():
        data = studio.request("GET", f"/api/projects/{seen['project']}/archive")[1]
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert z.testzip() is None
        again = studio.upload("/api/projects/open-archive", "again.vsproj", data)
        assert again["id"] != seen["project"]
        assert {k: c["takes"] for k, c in again["clips"].items()} == seen["takes"], "the recordings differ"
        assert again["clips"][seen["edited"]]["gain_db"] == -3.0

    def survives():
        clip = project()["clips"][seen["edited"]]
        assert (clip["gain_db"], clip["start_s"]) == (-3.0, 1.25), clip
        assert hashlib.sha256(studio.request("GET", f"/api/artifacts/{take()}/audio")[1]).hexdigest() == take()

    def crash():
        studio.kill()
        assert not studio.left_running(), studio.left_running()
        studio.start()
        survives()

    def stop():
        code = studio.stop()
        with socket.socket() as s:
            assert s.connect_ex(("127.0.0.1", studio.port)) != 0, "the port still answers"
        left = studio.left_running()
        assert not left, f"still running: {left}"
        return f"exit status {code}"

    def restart():
        studio.start()
        survives()
        studio.stop()
        assert not studio.left_running()

    try:
        check("The interpreter runs Kakapo", interpreter)
        check("Links, code and unverified models are refused", limits)
        check("Programs are planted in the workspace", planted)
        if check("The Studio starts in a folder with spaces and Chinese characters", studio.start):
            check("The page opens", lambda: studio.request("GET", "/") and None)
            check("Nothing unverified is offered", catalogue)
            if check("The sample project opens", open_sample):
                check("Editing and saving work while a recording plays", edit_while_playing)
                check("Playback can start in the middle", ranges)
                check("Audio is imported", import_audio)
                check("WAV export", export("wav"))
                check("MP3 export", export("mp3"))
                check("An export in use is not half deleted", export_in_use)
                check("A project is saved to a file and opened again", archive)
                check("Work survives the Studio being killed", crash)
            if check("The Studio stops and leaves nothing running", stop):
                check("Work is there after a restart", restart)
    finally:
        studio.kill()
        log.close()
    passed = all(r["ok"] for r in rows)
    if passed and not keep:
        def clean():
            shutil.rmtree(root)  # on Windows this fails while anything still has a file open
        passed = check("No file is left open", clean)
    else:
        print(f"Kept: {root}", flush=True)
    if report:
        what = dict(passed=passed, native_windows=WINDOWS, platform=seen.get("platform"), python=seen.get("version"),
                    system=sys.getwindowsversion().build if WINDOWS else sys.platform, checks=rows)
        Path(report).write_text(json.dumps(what, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{sum(r['ok'] for r in rows)} of {len(rows)} checks passed" + ("" if WINDOWS else ". This was not Windows."), flush=True)
    return 0 if passed else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup")
    p.add_argument("--into", required=True, help="the installation folder; .venv is made in it")
    p.add_argument("--uv", default=os.environ.get("UV") or shutil.which("uv"))
    p = sub.add_parser("smoke")
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--into", help="the folder given to setup")
    where.add_argument("--python", help="or an environment's interpreter")
    p.add_argument("--report", help="a JSON file for the results")
    p.add_argument("--keep", action="store_true", help="keep the temporary workspace")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if a.cmd == "smoke":
        return smoke(a.python or env_python(Path(a.into) / ".venv"), a.report, a.keep)
    if not a.uv:
        print("uv was not found. Install uv 0.13.10 or name it with --uv.", file=sys.stderr)
        return 1
    try:
        setup(a.into, a.uv)
    except SetupError as ex:
        print(ex, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
