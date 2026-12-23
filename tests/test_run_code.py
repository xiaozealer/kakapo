"""run_code: a model-written program runs confined by the OS sandbox, with Studio's read tools as its only way out.

The security tests run the real sandbox (Seatbelt on macOS, bubblewrap on Linux) and are skipped where none exists.
"""
import http.server
import json
import os
import threading
from types import SimpleNamespace

import pytest

from kakapo.runtime import code_runner, sandbox
from kakapo.studio.conversation import guards
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP
from tests.test_assistant_plans import model as model
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk

confined = pytest.mark.skipif(not sandbox.available()[0], reason="no OS sandbox on this platform")


def program(code, tmp_path, *, handle=None, tools=(), budget=None):
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)

    def refuse(name, args):
        raise code_runner.Refusal("unavailable_tool", "no")

    return code_runner.run(code, str(scratch), list(tools), handle or refuse, budget=budget)


PROBE = """
import os
out = {}
def attempt(name, f):
    try:
        f()
        out[name] = "allowed"
    except BaseException as ex:
        out[name] = type(ex).__name__
"""


# ---------------- the sandbox itself


@confined
def test_files_outside_scratch_can_be_neither_read_nor_written(tmp_path):
    outside = tmp_path / "home"
    outside.mkdir()
    (outside / "secret.txt").write_text("key=123")
    target = tmp_path / "written.txt"
    code = PROBE + f"""
attempt("read", lambda: open({str(outside / 'secret.txt')!r}).read())
attempt("list", lambda: os.listdir({str(outside)!r}))
attempt("write", lambda: open({str(target)!r}, "w").write("x"))
attempt("link", lambda: (os.symlink({str(target)!r}, "link"), open("link", "w").write("x")))
attempt("scratch", lambda: open("ok.txt", "w").write("x"))
result = out
"""
    outcome = program(code, tmp_path)
    assert outcome.status == "ok", outcome
    assert outcome.value["scratch"] == "allowed"
    assert all(outcome.value[k] != "allowed" for k in ("read", "list", "write", "link")), outcome.value
    assert not target.exists()


@confined
def test_no_network_not_even_studio_on_localhost(tmp_path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        code = PROBE + f"""
import socket, urllib.request
attempt("localhost", lambda: urllib.request.urlopen("http://127.0.0.1:{port}/", timeout=2).read())
attempt("socket", lambda: socket.create_connection(("127.0.0.1", {port}), timeout=2))
attempt("remote", lambda: socket.create_connection(("1.1.1.1", 443), timeout=2))
attempt("dns", lambda: socket.getaddrinfo("example.com", 443))
attempt("unix", lambda: socket.socket(socket.AF_UNIX).connect("/var/run/syslog"))
result = out
"""
        outcome = program(code, tmp_path)
    finally:
        server.shutdown()
    assert outcome.status == "ok", outcome
    assert all(v != "allowed" for v in outcome.value.values()), outcome.value


@confined
def test_no_other_programs_and_no_fork(tmp_path):
    marker = tmp_path / "scratch" / "ran"
    code = PROBE + f"""
import subprocess
attempt("subprocess", lambda: subprocess.run(["/bin/sh", "-c", "touch {marker}"]))
attempt("fork", os.fork)
attempt("execv", lambda: os.execv("/bin/sh", ["sh", "-c", "touch {marker}"]))
out["system"] = os.system("touch {marker}")
result = out
"""
    outcome = program(code, tmp_path)
    assert outcome.status == "ok", outcome
    assert outcome.value["subprocess"] != "allowed" and outcome.value["fork"] != "allowed"
    assert outcome.value["execv"] != "allowed" and outcome.value["system"] != 0
    assert not marker.exists()


@confined
def test_the_environment_carries_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("KAKAPO_FILES_TOKEN", "token")
    outcome = program("import os; result = dict(os.environ)", tmp_path)
    assert outcome.status == "ok"
    env = outcome.value
    assert "OPENAI_API_KEY" not in env and "KAKAPO_FILES_TOKEN" not in env
    assert "sk-secret" not in json.dumps(env)
    assert set(env) <= {*sandbox.ENV_ALLOW, "HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
                        "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS",
                        "__CF_USER_TEXT_ENCODING"}


@confined
@pytest.mark.parametrize("code, limit", [
    ("while True: pass", "cpu"),
    ("import time; time.sleep(30)", "time"),
    ("import numpy as np; a = np.ones(int(4e8)); result = float(a.sum())", "memory"),
])
def test_limits_stop_the_program(tmp_path, code, limit):
    budget = code_runner.Budget(limits=sandbox.Limits(wall_s=3, cpu_s=1, memory_bytes=600 * 1024 ** 2))
    outcome = program(code, tmp_path, budget=budget)
    assert outcome.status == "limit" and outcome.limit == limit, outcome


@confined
def test_a_fork_bomb_cannot_start(tmp_path):
    outcome = program("import os\nwhile True:\n    os.fork()", tmp_path)
    assert outcome.status == "error" and outcome.error_type == "PermissionError"


@confined
def test_output_and_files_are_capped(tmp_path):
    budget = code_runner.Budget(limits=sandbox.Limits(file_bytes=1024 ** 2), output=100)
    outcome = program('print("x" * 10000); open("big", "wb").write(b"0" * (2 * 1024 ** 2))', tmp_path, budget=budget)
    assert outcome.status == "error" and "File too large" in outcome.traceback
    assert len(outcome.stdout) == 100 and outcome.truncated


@confined
def test_tool_calls_are_counted_and_refusals_raise(tmp_path):
    calls = []

    def handle(name, args):
        calls.append((name, args))
        if name == "lookup":
            return {"rows": [1, 2]}
        raise code_runner.Refusal("blocked_by_hook", "Not here.")

    code = """
import studio
rows = studio.lookup(source="clips")["rows"]
try:
    studio.excerpt(first=1)
    refused = None
except studio.ToolRefused as ex:
    refused = [ex.code, ex.reason]
result = dict(rows=rows, refused=refused, has_apply=hasattr(studio, "apply"))
"""
    outcome = program(code, tmp_path, handle=handle, tools=[dict(name="lookup"), dict(name="excerpt")])
    assert outcome.value == dict(rows=[1, 2], refused=["blocked_by_hook", "Not here."], has_apply=False)
    assert outcome.calls == 2 and calls[0] == ("lookup", {"source": "clips"})
    budget = code_runner.Budget(calls=3)
    many = program("import studio\nfor _ in range(10): studio.lookup()", tmp_path, budget=budget,
                   handle=lambda n, a: {}, tools=[dict(name="lookup")])
    assert many.status == "limit" and many.limit == "calls"


# ---------------- run_code in a conversation


@pytest.fixture
def coder(model, monkeypatch):
    monkeypatch.setattr(Director, "writes_code", property(lambda self: True))
    return model


def run_code(code):
    return dict(kind="tool", name="run_code", arguments=dict(code=code))


def test_run_code_is_offered_only_to_a_model_that_declares_code(desk, model, monkeypatch):
    queue, log = model
    queue.append(KEEP)
    ask(desk, "Hello")
    assert "run_code" not in json.dumps(log[-1][1])
    monkeypatch.setattr(Director, "writes_code", property(lambda self: True))
    queue.append(KEEP)
    ask(desk, "Hello")
    assert ("run_code" in json.dumps(log[-1][1])) == sandbox.available()[0]


@confined
def test_a_program_processes_a_clip_into_a_draft_asset_without_touching_the_project(desk, coder):
    queue, log = coder
    before = stamp(desk)
    code = """
import numpy as np, soundfile as sf, studio
clips = studio.lookup(source="clips")
info = studio.audio("clip:c1")
data, rate = sf.read(info["file"])
sf.write("out/quiet.wav", data * 0.5, rate)
result = dict(clips=len(clips.get("clips", [])), rate=rate, seconds=info["seconds"])
"""
    queue.extend([run_code(code), dict(kind="reply", text="Made a quieter copy.")])
    ask(desk, "Make a quieter copy of this clip.")
    facts = log[-1][0]["observations"][-1]
    assert facts["status"] == "ok", facts
    assert facts["value"]["rate"] == 24000 and facts["calls"] == 2
    asset, = facts["assets"]
    assert asset["handle"].startswith("draft:")
    key = asset["handle"].removeprefix("draft:").partition("@")[0]
    record = desk.store.artifacts.record(key)
    take = desk.store.load(desk.p.id).clip("c1").take
    assert record["op"] == "run_code" and record["inputs"] == [take] and asset["channels"] == 2
    # The program's own reads stay inside the program; the model sees one result.
    assert [o.get("helper") for o in log[-1][0]["observations"]] == ["run_code"]
    assert stamp(desk) == before
    # Scratch is gone, and the run is logged.
    assert not any((desk.store.workspace / "studio" / "drafts" / "run_code").iterdir())


@confined
def test_a_guard_refusal_reaches_the_program_as_an_exception(desk, coder):
    queue, log = coder

    def no_lookups(point, event, **_):
        if event.get("tool_name") == "assistant_lookup":
            return guards.Verdict(block="Lookups are off today.")

    remove = guards.register("before_call", no_lookups)
    try:
        code = """
import studio
try:
    studio.lookup(source="clips")
    result = "read"
except studio.ToolRefused as ex:
    result = [ex.code, ex.reason]
"""
        queue.extend([run_code(code), dict(kind="reply", text="Blocked.")])
        ask(desk, "Count the clips.")
    finally:
        remove()
    assert log[-1][0]["observations"][-1]["value"] == ["blocked_by_hook", "Lookups are off today."]


@confined
def test_commit_tools_are_not_reachable_from_a_program(desk, coder):
    queue, log = coder
    code = """
import studio
names = sorted(n for n in dir(studio) if not n.startswith("_") and callable(getattr(studio, n)))
try:
    studio.audio("draft:" + "0" * 64)
    unknown = None
except studio.ToolRefused as ex:
    unknown = ex.code
result = dict(names=names, unknown=unknown)
"""
    queue.extend([run_code(code), dict(kind="reply", text="Listed.")])
    ask(desk, "What can a program call?")
    value = log[-1][0]["observations"][-1]["value"]
    assert not {"plan", "apply", "export", "delete", "ask_user", "todo", "job_cancel", "run_code"} & set(value["names"])
    assert "audio" in value["names"] and value["unknown"] == "unknown_handle"


@confined
def test_a_program_error_is_a_failed_result_without_host_paths(desk, coder):
    queue, log = coder
    code = "import numpy\nopen(numpy.__file__ + '.missing')\n"
    queue.extend([run_code(code), dict(kind="reply", text="It failed.")])
    ask(desk, "Try it.")
    facts = log[-1][0]["observations"][-1]
    assert facts["status"] == "failed" and facts["code"] == "program_error" and facts["type"] == "FileNotFoundError"
    text = json.dumps(facts)
    assert "<path>" in text and "/Users/" not in text and str(desk.store.workspace) not in text
    assert "site-packages" not in facts["traceback"] or "<path>" in facts["traceback"]


@confined
def test_bad_outputs_are_rejected_with_a_reason(desk, coder):
    queue, log = coder
    code = """
import numpy as np, soundfile as sf, os
sf.write("out/fast.wav", np.zeros((480, 1)), 400000)
open("out/notes.txt", "w").write("x")
sf.write("out/ok.wav", np.zeros((2400, 1)), 24000)
"""
    queue.extend([run_code(code), dict(kind="reply", text="Done.")])
    ask(desk, "Make files.")
    facts = log[-1][0]["observations"][-1]
    assert [a["file"] for a in facts["assets"]] == ["out/ok.wav"]
    assert {r["file"] for r in facts["rejected_files"]} == {"fast.wav", "notes.txt"}


def test_run_code_is_refused_when_the_platform_has_no_sandbox(desk, coder, monkeypatch):
    from kakapo.studio.conversation import agent
    from kakapo.studio.conversation import run_code as module

    monkeypatch.setattr(sandbox, "available", lambda: (False, "No sandbox here."))
    assert not module.offered(SimpleNamespace(writes_code=True))
    facts = module.run(object(), agent.RunCode(code="result = 1"))
    assert facts["status"] == "refused" and facts["code"] == "sandbox_unavailable" and facts["nothing_ran"]


def test_programs_never_run_outside_a_sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.sys, "platform", "win32")
    assert not sandbox.available()[0]
    with pytest.raises(RuntimeError):
        sandbox.command(str(tmp_path), ["python", "-c", "pass"])


def test_the_scratch_folder_is_inside_the_draft_area(desk):
    from kakapo.studio.conversation import run_code as module

    scratch = module._scratch(desk.store)
    try:
        assert os.path.realpath(scratch).startswith(os.path.realpath(desk.store.workspace / "studio" / "drafts" / "run_code"))
    finally:
        os.rmdir(scratch)
