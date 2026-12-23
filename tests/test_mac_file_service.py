"""Run the real native Finder entry points and playback on synthetic selections, without installing an app or touching Finder."""
import contextlib
import hashlib
import hmac
import importlib.util
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.test_launch import free_port
from tests.test_mac_app import ROOT, have_swiftc
from tests.test_projects_api import wav_bytes

PREFIX = "/api/assistant/files/"
LAUNCH = r"""#!/bin/bash
set -eu
case "$1" in
  native)
    test "$KAKAPO_PARENT_PID" -gt 1 && test "${#KAKAPO_FILES_TOKEN}" = 64
    trap 'touch stopped; exit 0' TERM
    umask 077
    printf '%s' "$KAKAPO_FILES_TOKEN" > fixture-key
    printf 'Kakapo-files-v1:%s' "$KAKAPO_FILES_TOKEN" | /usr/bin/shasum -a 256 | /usr/bin/cut -d ' ' -f 1 >proof
    while kill -0 "$KAKAPO_PARENT_PID" 2>/dev/null; do sleep .1; done ;;
  *) exit 1 ;;
esac
"""


def fixture(home, failures, heard):
    before, after = wav_bytes(3, freq=440), wav_bytes(3, freq=331)
    files = ["Take 1.wav", "客人.m4a", "Notes.mp3"]
    for name in [*files, "Clip.mov"]:
        (home / name).write_bytes(before)
    items = [dict(id=f"x{index}", name=name, ext="wav", state="ready", review=["Peak −3 dB"],
                  original=f"{PREFIX}a/{index}/before.wav", preview=f"{PREFIX}a/{index}/after.wav") for index, name in enumerate(files)]
    items[1].update(state="failed", preview=None, detail="One file failed to decode.")
    proof_file = home / "proof"
    discarded = set()
    challenges = set()
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, data, media="application/json", status=200, location=None):
            if not isinstance(data, bytes):
                data = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(data)

        def serve(self):
            token = self.headers.get("X-Kakapo-Files", "")
            proof = proof_file.read_text().strip() if proof_file.exists() else ""
            wrong = (home / "untrusted").exists()
            try:
                if self.path == PREFIX + "auth/proof":
                    assert self.command == "GET" and not token and not self.headers.get("Content-Length")
                    value = self.headers.get("X-Kakapo-Challenge")
                    assert value and len(value) == 64 and value not in challenges
                    challenges.add(value)
                    if (home / "hold").exists():
                        (home / "verifying").touch()
                        for _ in range(300):
                            if not (home / "hold").exists():
                                break
                            time.sleep(.01)
                    if wrong:
                        # A server replaying a previously correct signature and the full public info.
                        return self.answer(dict(proof=replies[-1] if replies else "bad"))
                    key = (home / "fixture-key").read_bytes() if (home / "fixture-key").exists() else b""
                    digest = hmac.digest(key, b"Kakapo-files-v2:" + value.encode(), "sha256").hex()
                    replies.append(digest)
                    return self.answer(dict(proof=digest))
                assert not self.headers.get("X-Kakapo-Challenge")
                if not self.path.startswith(PREFIX):
                    assert not token, "capability in an ordinary browser request"
                    if self.path == "/api/info":
                        return self.answer(dict(started=123, filesProof=proof))
                    if self.path == "/":
                        assert not wrong, "the browser navigated to an unverified Studio"
                        return self.answer(b"<script>addEventListener('studio:openProject', e => window.receivedProject = e.detail.project)</script>", "text/html")
                    assert self.path != "/redirect-target", "an authenticated redirect was followed"
                    return self.answer({}, status=404)
                assert not wrong, "native action sent without launch proof"
                assert not any(self.headers.get(k) for k in ("Origin", "Referer", "Sec-Fetch-Mode", "Cookie"))
                assert hashlib.sha256(("Kakapo-files-v1:" + token).encode()).hexdigest() == proof, "bad capability"
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                route = self.path.removeprefix(PREFIX)
                if route.endswith(".wav"):
                    heard.append(route)
                    return self.answer(after if "after" in route else before, "audio/wav")
                if self.command == "DELETE":
                    discarded.add(route)
                    if discarded == {"a", "b"}:
                        (home / "discarded").touch()
                    return self.answer({})
                if route == "preview":
                    if "previous" in body:
                        assert body["previous"] == "a" and "paths" not in body
                        if body["message"] == "Translate these files":
                            return self.answer({"detail": "Try matching loudness instead."}, status=400)
                        return self.answer(dict(id="b", state="working", items=items))
                    if len(body["paths"]) == 1:
                        if body["message"] == "Normalize":
                            return self.answer(dict(id="expired", state="working", items=[dict(id="old", name="Clip.mov", state="queued")]))
                        return self.answer({}, status=307, location="/redirect-target")
                    assert [Path(s).name for s in body["paths"]] == files
                    return self.answer(dict(id="a", state="working", items=items))
                if route == "expired":
                    return self.answer(dict(detail="Preview expired."), status=404)
                if route == "b/cancel":
                    return self.answer(dict(id="b", state="cancelled", items=items))
                if route == "a/cancel":
                    return self.answer(dict(detail="Lost cancellation acknowledgement."), status=503)
                if route == "a/retry":
                    assert body == {"items": ["x1"]}
                    items[1].update(state="ready", detail=None, preview=PREFIX + "a/1/after.wav")
                elif route == "a/save":
                    assert body["directory_device"] == home.stat().st_dev and body["directory_inode"] == home.stat().st_ino
                    if "path" in body:
                        if Path(body["path"]).name == "Lost.wav":
                            assert body["items"] == ["x1"] and not items[1].get("saved")
                            items[1].update(state="saved", saved=body["path"])
                            return self.answer({}, status=503)
                        assert Path(body["path"]).name == "New.wav" and body["items"] == ["x1"]
                        items[1].update(state="saved", saved=body["path"])
                    else:
                        assert Path(body["directory"]).resolve() == home.resolve() and body["items"] == ["x0", "x1", "x2"]
                        for item in items:
                            item.update(state="saved", saved=str(home / f"{item['id']}.wav"))
                elif route == "a/open":
                    if body == {"items": ["x0"]}:
                        items[0].update(state="opened", project="p-cancelled")
                        return self.answer(dict(id="a", state="working", items=items))
                    assert body == {"items": ["x1"]}
                    items[1].update(state="opened", project="p'1")
                    return self.answer(dict(id="a", state="working", items=items))
                else:
                    assert route == "a" and self.command == "GET"
                self.answer(dict(id="a", state="ready", items=items))
            except Exception as ex:
                failures.append(str(ex))
                self.answer({}, status=400)

        do_GET = do_POST = do_DELETE = serve

    return Handler


@unittest.skipUnless(have_swiftc(), "needs the Xcode command-line tools (swiftc)")
class MacFileTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("KAKAPO_INTERACTIVE_TESTS") == "1",
                         "opens real Finder editor windows, opt in with KAKAPO_INTERACTIVE_TESTS=1")
    def test_finder_editor(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            home = Path(tmp).resolve()
            (home / "scripts").mkdir()
            (home / "scripts/launch.sh").write_text(LAUNCH)
            binary = home / "NativeFileTest"
            subprocess.run(["xcrun", "--sdk", "macosx", "swiftc", "-D", "APPTEST", "-D", "FILES_TEST", "-swift-version", "5",
                            "-target", f"{platform.machine()}-apple-macos12.0", "-o", str(binary),
                            *(str(ROOT / f"scripts/mac/{name}.swift") for name in ["Kakapo", "FileEditor", "FileService"]),
                            str(ROOT / "tests/mac_file_service.swift")], timeout=120, check=True)
            failures, heard = [], []
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), fixture(home, failures, heard)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            env = dict(os.environ, KAKAPO_HOME=str(home), KAKAPO_PORT=str(server.server_port), APPTEST_DIR=str(home),
                       APPTEST_BACKGROUND="1", CFFIXED_USER_HOME=str(home), KAKAPO_FILES_TOKEN="ignore-inherited-token")
            (home / "untrusted").touch()
            refused = subprocess.run([str(binary)], env=dict(env, APPTEST_MISMATCH="1"), text=True, timeout=30, capture_output=True)
            self.assertEqual(failures, [])
            self.assertEqual(refused.returncode, 0, refused.stdout + refused.stderr)
            self.assertIn("refused", refused.stdout)
            self.assertEqual(heard, [])
            self.assertTrue((home / "stopped").exists(), "an unauthenticated launch must be stopped")
            (home / "stopped").unlink()
            (home / "untrusted").unlink()
            result = subprocess.run([str(binary)], env=env, text=True, timeout=60, capture_output=True)
            self.assertEqual(failures, [])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("ok", result.stdout)
            self.assertEqual(heard, ["a/0/before.wav", "a/0/after.wav"])
            self.assertTrue((home / "stopped").exists(), "the owned Studio was stopped")
            if shutil.which("ffmpeg") and all(importlib.util.find_spec(m) for m in ("fastapi", "uvicorn")):
                self.exercise_native_script(home, binary, env)

    def exercise_native_script(self, home, binary, env):
        """Run the foreground launcher through a release-style wrapper against the actual file API."""
        from kakapo.project.store import ProjectStore

        shutil.copy(ROOT / "scripts/launch.sh", home / "scripts/run.sh")
        (home / "scripts/launch.sh").write_text('#!/bin/bash\nexec "$PWD/scripts/run.sh" "$@"\n')
        shutil.copy(ROOT / "tests/mac_file_server.py", home / "server.py")
        scripts = home / ".venv/bin"
        scripts.mkdir(parents=True)
        python = scripts / "python"
        python.write_text(f'#!/bin/bash\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        server = scripts / "kakapo"
        server.write_text('#!/bin/bash\nexec .venv/bin/python server.py "$@"\n')
        server.chmod(0o755)
        source = home / "Take 1.wav"
        original = source.read_bytes()
        search = os.pathsep.join(str(ROOT / subdir) for subdir in ("src", ".", "sdk", "sdk/conformance"))
        env.update(KAKAPO_PORT=str(free_port()), APPTEST_FILE_API="1", PYTHONPATH=search)
        result = subprocess.run([str(binary)], env=env, text=True, timeout=60, capture_output=True)
        log = home / "work/studio.log"
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + (log.read_text() if log.exists() else ""))
        self.assertTrue((home / "shutdown").exists(), "server completed its lifespan cleanup")
        self.assertFalse((home / "work/studio.pid").exists(), "native shutdown removed the owned PID")
        self.assertEqual(source.read_bytes(), original)
        self.assertNotEqual((home / "Saved.wav").read_bytes(), original)
        project, = ProjectStore(home / "workspace").list()
        self.assertIn("dispatched " + project.id, result.stdout)
        clip, = project.clips.values()
        self.assertEqual(len(clip.takes), 2)
