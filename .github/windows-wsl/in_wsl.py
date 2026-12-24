"""Inside WSL2: clone, install and use the chooser on a real terminal, as a user would. No model is downloaded."""
import json
import os
import pty
import re
import select
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
APP = HOME / "Kakapo"
OUT = Path("out").resolve()
PICK, LICENCE = "or press Enter to skip: ", "Type yes or no: "
failed = []


def check(what, ok):
    print(("ok    " if ok else "FAIL  ") + what, flush=True)
    if not ok:
        failed.append(what)


def terminal(command, answers, env=None, cwd=APP, limit=1500):
    """Run it on a terminal of its own. answers: (prompt, text or a function of the output so far), in order."""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvpe(command[0], command, {**os.environ, **(env or {})})
    said, seen, left, end = "", 0, list(answers), time.time() + limit
    while time.time() < end:
        if not select.select([fd], [], [], 5)[0]:
            continue
        try:
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        said += data.decode(errors="replace")
        sys.stdout.write(data.decode(errors="replace"))
        sys.stdout.flush()
        if left and left[0][0] in said[seen:]:
            seen = len(said)
            answer = left.pop(0)[1]
            os.write(fd, ((answer(said) if callable(answer) else answer) + "\n").encode())
    else:
        os.kill(pid, 9)
        failed.append(f"{command} took too long")
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return code, said, left


def number(name):
    return lambda said: re.findall(rf"(\d+)\. {re.escape(name)}", said)[-1]


def kakapo(*args):
    return [str(APP / ".venv/bin/kakapo"), *args]


def saved():
    file = APP / "studio/custom/settings.json"
    return json.loads(file.read_text()).get("speech") if file.exists() else None


subprocess.run(["git", "clone", "-q", f"https://github.com/{os.environ['REPO']}.git", str(APP)], check=True)
subprocess.run(["git", "checkout", "-q", os.environ["SHA"]], cwd=APP, check=True)

started = time.time()
code, said, left = terminal(["bash", "scripts/install.sh"], [(PICK, number("VoxCPM2")), (LICENCE, "no"), (PICK, "")])
(OUT / "install.log").write_text(said, encoding="utf-8")
print(f"\n--- installed in {round(time.time() - started)} s")
check("the installer finishes", code == 0)
check("every question was asked", not left)
check("it sees the GPU", "NVIDIA GPU: Stand-in GPU, 24576 MiB" in said and "Stand-in GPU: 24 GB of graphics memory, about 23 GB" in said)
check("VoxCPM2 should fit in 24 GB", re.search(r"VoxCPM2.*?\[Should fit\]", said, re.S))
check("the server says its memory depends on it", "[Depends on server]" in said)
check("a refused licence downloads nothing", "Not accepted. Nothing was downloaded." in said and saved() is None)
check("Windows' Start menu", "Open Kakapo from the Windows Start menu" in said and "That did not work" not in said)

Path("/etc/stand-in-gpu").write_text("4096\n")
code, said, _ = terminal(kakapo("models", "choose"), [(PICK, "")], limit=120)
check("VoxCPM2 exceeds a 4 GB card", code == 0 and "[Exceeds memory budget]" in said)
Path("/etc/stand-in-gpu").write_text("24576\n")
code, said, _ = terminal(kakapo("models", "choose"), [("跳过", "")], {"LANG": "zh_CN.UTF-8", "LC_ALL": ""}, limit=120)
check("the chooser in Chinese", code == 0 and "应该放得下" in said and "Should fit" not in said)

r = subprocess.run(kakapo("models", "choose"), cwd=APP, stdin=subprocess.DEVNULL, capture_output=True, text=True, start_new_session=True, timeout=120)
print(r.stdout[-500:], r.stderr[-500:])
check("without a terminal it asks nothing and downloads nothing", r.returncode == 0 and saved() is None)

code, said, _ = terminal(["bash", "scripts/install.sh"], [], {"KAKAPO_MODELS": "none", "KAKAPO_APP": "none"}, limit=600)
check("KAKAPO_MODELS=none asks nothing", code == 0 and PICK not in said)
check("and is not taken for a folder", not (APP / "none").exists() and not (HOME / "none").exists())

subprocess.run([str(HOME / ".local/bin/uv"), "pip", "install", "-q", "--python", ".venv/bin/python", "pytest==9.2.0"], cwd=APP, check=True)
r = subprocess.run([".venv/bin/python", "-m", "pytest", "-q", "tests/test_narrators.py", "tests/test_narrator_selection.py"], cwd=APP,
                   env={**os.environ, "PYTHONPATH": "src:."}, timeout=600)
check("the chooser's own tests", r.returncode == 0)

print("\nfailed:", failed or "nothing")
sys.exit(bool(failed))
