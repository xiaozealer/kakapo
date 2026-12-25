"""Run by tests/test_native_windows.py in a process of its own: the editor on a system without Unix.

On Windows it changes nothing. Elsewhere it first takes away what native Windows does not have, so that a new use of
fcntl, a process group or O_NOFOLLOW is found on every computer. It is not Windows: file locking, rename rules,
links, code pages and process control are tested on Windows itself by scripts/windows/native_editor.py."""
import asyncio  # noqa: F401 - the standard library chooses its own platform when it is imported: before the change below
import importlib
import json
import os
import platform
import shutil
import signal
import subprocess  # noqa: F401
import sys
import sysconfig
import zoneinfo  # noqa: F401
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf
from starlette.testclient import TestClient

MODULES = {"fcntl", "resource", "pwd", "grp", "termios", "tty", "pty", "syslog", "posix_spawn"}
OS = ("killpg getpgid setsid getuid geteuid getgid getegid fork sysconf statvfs O_NOFOLLOW O_NONBLOCK O_DIRECTORY O_CLOEXEC "
      "mkfifo uname getloadavg fpathconf pathconf chown lchown sched_getaffinity").split()
SIGNALS = "SIGKILL SIGHUP SIGALRM SIGXCPU SIGUSR1 SIGUSR2 SIGPIPE SIGCHLD setitimer alarm pause".split()


class Missing:
    def find_spec(self, name, path=None, target=None):
        if name in MODULES:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)


def become_windows():
    if os.name == "nt":
        return
    import uvicorn  # noqa: F401 - as asyncio
    for name in MODULES:
        sys.modules.pop(name, None)
    sys.meta_path.insert(0, Missing())
    for module, names in ((os, OS), (signal, SIGNALS)):
        for name in names:
            if hasattr(module, name):
                delattr(module, name)
    os.supports_dir_fd.clear()
    shutil._use_fd_functions = False
    shutil._winapi = SimpleNamespace(NeedCurrentDirectoryForExePath=lambda _: False)
    sf._sys = SimpleNamespace(**{k: getattr(sys, k) for k in dir(sys)})  # its library is still this computer's build
    sys.platform = "win32"
    platform.machine = lambda: "AMD64"
    sysconfig.get_platform = lambda: "win-amd64"
    from kakapo import portable
    portable.WINDOWS = True
    portable.memory_bytes = lambda: 16 * 2 ** 30


def main(workspace):
    become_windows()
    os.environ["KAKAPO_FILES_TOKEN"] = "a" * 64  # a host that asks for native file editing
    from kakapo import config, models
    from kakapo.runtime import manifest_rules, sandbox

    # an NVIDIA card is present: having one must not turn the Linux builds into Windows ones
    with mock.patch.object(config, "nvidia_gpus", return_value=({"name": "RTX", "vram_gb": 24.0, "driver": "1"},)):
        root = config.enter_workspace()
        for name in ("runtime.runtime_manager", "runtime.weights", "studio.voice_jobs", "studio.conversation.history_ops",
                     "studio.conversation.run_code", "studio.conversation.skills"):
            importlib.import_module("kakapo." + name)
        from kakapo.studio.conversation import skills
        server = importlib.import_module("kakapo.studio.server")
        app = server.create_app(server.build_engine())
        out = dict(platform=manifest_rules.current_platform(), entries=[m["id"] for m in models.entries()],
                   sandbox=sandbox.available(), files=hasattr(app.state, "files"), token="KAKAPO_FILES_TOKEN" in os.environ,
                   skills=len(skills.bundled()))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
            def ask(method, url, **kw):
                r = client.request(method, url, **kw)
                assert r.status_code == 200, (method, url, r.status_code, r.text[:500])
                return r
            out["page"] = "Kakapo" in ask("GET", "/").text
            out["plugins"] = {p["id"]: p["variant"]["backend"] for p in ask("GET", "/api/plugins").json()["plugins"] if p["variant"]}
            out["disk"] = ask("GET", "/api/plugins/disk").json()["exact"]
            ask("GET", "/api/setup")
            ask("GET", "/api/info")
            wav = Path(root) / "source 录音.wav"
            sf.write(wav, np.zeros((4800, 1), "float32"), 48000)
            pid = ask("POST", "/api/projects", json={"name": "夜航"}).json()["id"]
            with open(wav, "rb") as f:
                ask("POST", f"/api/projects/{pid}/import", files={"file": (wav.name, f)})
            out["clips"] = len(ask("GET", f"/api/projects/{pid}").json()["clips"])
            ask("POST", f"/api/projects/{pid}/export", json={"format": "wav"})
            pack = ask("GET", f"/api/projects/{pid}/archive").content
            out["reopened"] = ask("POST", "/api/projects/open-archive", files={"file": ("夜航.vsproj", pack)}).json()["name"]
    print("RESULT " + json.dumps(out))


if __name__ == "__main__":
    main(sys.argv[1])
