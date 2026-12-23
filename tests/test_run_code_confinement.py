"""run_code review fixes: the host never follows a path the program controls, faults never stall or escape a turn,
handles interoperate with the general tools, and a program's reads never become the reply card.

Tests marked `confined` run the real OS sandbox and are skipped where none exists.
"""
import json
import os
import time

import pytest

from kakapo.runtime import code_runner, sandbox
from kakapo.studio.conversation import handles
from kakapo.studio.conversation import run_code as run_code_module
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes
from tests.test_run_code import coder as coder
from tests.test_run_code import confined, program, run_code

DONE = dict(kind="reply", text="Done.")


def last(log):
    return log[-1][0]["observations"][-1]


def handle(desk, kind, ident):
    return handles.make(kind, ident, handles.project_revision(desk.store.load(desk.p.id)))


@confined
def test_planted_links_never_redirect_the_hosts_input_writes(desk, coder, tmp_path):
    queue, log = coder
    victim = tmp_path / "victim"
    victim.mkdir()
    code = f"""
import os, soundfile as sf, studio
out = {{}}
def attempt(name, f):
    try:
        f()
        out[name] = "allowed"
    except Exception as ex:
        out[name] = type(ex).__name__
# Where inputs used to be written, and where they are now: links to a host folder and file.
os.symlink({str(victim)!r}, "in")
attempt("parent", lambda: os.symlink({str(victim / "x.wav")!r}, "../in/clip_c1_1.wav"))
attempt("write_inputs", lambda: open("../in/planted.wav", "wb").write(b"x"))
info = studio.audio("clip:c1")
data, rate = sf.read(info["file"])
attempt("overwrite_input", lambda: open(info["file"], "wb").write(b"x"))
out.update(file=info["file"], frames=len(data))
result = out
"""
    queue.extend([run_code(code), DONE])
    ask(desk, "Read this clip in a program.")
    facts = last(log)
    assert facts["status"] == "ok", facts
    value = facts["value"]
    assert value["frames"] > 0 and value["file"].startswith("../in/")
    assert all(value[k] != "allowed" for k in ("parent", "write_inputs", "overwrite_input")), value
    assert not any(victim.iterdir())


def test_inputs_refuse_a_planted_file(desk, studio, tmp_path):
    """The host's own write is O_EXCL|O_NOFOLLOW: a link already at the name is refused, never followed."""
    target = tmp_path / "host.txt"
    target.write_text("keep")
    inputs = tmp_path / "in"
    inputs.mkdir()
    chat = _chat(desk, studio)
    bridge = run_code_module._Bridge(chat, str(tmp_path / "work"), str(inputs))
    os.symlink(target, inputs / "clip_c1_1.wav")
    with pytest.raises(FileExistsError):
        bridge.audio({"handle": "clip:c1"})
    assert target.read_text() == "keep"


@confined
def test_links_and_hardlinks_in_out_never_become_assets(desk, coder, tmp_path):
    queue, log = coder
    host = tmp_path / "host.wav"
    host.write_bytes(wav_bytes(1, sr=24000, ch=1, freq=300, amp=.1))
    folder = tmp_path / "hostdir"
    folder.mkdir()
    (folder / "inside.wav").write_bytes(wav_bytes(1, sr=24000, ch=1, freq=300, amp=.1))
    code = f"""
import os
out = {{}}
def attempt(name, f):
    try:
        f()
        out[name] = "allowed"
    except Exception as ex:
        out[name] = type(ex).__name__
attempt("symlink", lambda: os.symlink({str(host)!r}, "out/link.wav"))
attempt("hardlink", lambda: os.link({str(host)!r}, "out/hard.wav"))
os.mkdir("elsewhere")
attempt("dir", lambda: os.symlink({str(folder)!r}, "elsewhere/out"))
result = out
"""
    queue.extend([run_code(code), DONE])
    ask(desk, "Make some audio.")
    facts = last(log)
    assert facts["status"] == "ok", facts
    assert facts["value"]["hardlink"] != "allowed"
    assert not facts["assets"]
    assert {r["file"] for r in facts["rejected_files"]} == {"link.wav"}


def test_collect_reads_only_plain_single_link_files(desk, tmp_path):
    """Checked on the host directly, since the sandbox already refuses to make these links."""
    scratch, host = tmp_path / "work", tmp_path / "host"
    (scratch / "out").mkdir(parents=True)
    host.mkdir()
    outside = tmp_path / "outside.wav"
    outside.write_bytes(wav_bytes(1, sr=24000, ch=1, freq=300, amp=.1))
    os.link(outside, scratch / "out" / "hard.wav")
    os.symlink(outside, scratch / "out" / "soft.wav")
    os.mkfifo(scratch / "out" / "pipe.wav")
    (scratch / "out" / "good.wav").write_bytes(wav_bytes(1, sr=24000, ch=1, freq=300, amp=.1))
    assets, rejected = run_code_module._collect(str(scratch), desk.store, [], str(host))
    assert [a["file"] for a in assets] == ["out/good.wav"]
    assert {r["file"] for r in rejected} == {"hard.wav", "soft.wav", "pipe.wav"}

    linked = tmp_path / "linked"
    linked.mkdir()
    os.symlink(scratch / "out", linked / "out")
    assert run_code_module._collect(str(linked), desk.store, [], str(host)) == ([], [])


@confined
def test_the_host_stops_a_program_that_fills_the_disk(tmp_path):
    budget = code_runner.Budget(limits=sandbox.Limits(wall_s=20, disk_bytes=8 * 1024 ** 2))
    code = """
import os
for i in range(64):
    with open(f"f{i}", "wb") as f:
        f.write(os.urandom(1024 ** 2))
import time; time.sleep(5)
"""
    outcome = program(code, tmp_path, budget=budget)
    assert outcome.status == "limit" and outcome.limit == "disk", outcome


@confined
def test_a_tool_call_that_raises_is_a_refusal_not_a_stall(tmp_path):
    def handle(name, args):
        raise KeyError("/Users/someone/secret/path")

    code = """
import studio
try:
    studio.lookup()
    result = "ran"
except studio.ToolRefused as ex:
    result = [ex.code, ex.reason]
"""
    budget = code_runner.Budget(limits=sandbox.Limits(wall_s=8))
    started = time.monotonic()
    outcome = program(code, tmp_path, handle=handle, tools=[dict(name="lookup")], budget=budget)
    assert outcome.status == "ok", outcome
    assert outcome.value[0] == "failed" and "secret" not in json.dumps(outcome.value)
    assert time.monotonic() - started < 6


@confined
def test_a_forged_deep_message_ends_the_program_at_once(tmp_path):
    code = """
import os
line = b'{"v": 1, "id": 7, "method": "call", "params": {"tool": "lookup", "args": {"a": ' + b"[" * 200000 \\
    + b"]" * 200000 + b"}}}\\n"
for fd in range(3, 32):
    try:
        os.write(fd, line)
    except OSError:
        pass
import time; time.sleep(30)
"""
    budget = code_runner.Budget(limits=sandbox.Limits(wall_s=20))
    started = time.monotonic()
    outcome = program(code, tmp_path, tools=[dict(name="lookup")], budget=budget)
    assert outcome.status == "protocol"
    assert time.monotonic() - started < 10


def test_nesting_is_capped_without_recursion():
    deep = []
    for _ in range(100000):
        deep = [deep]
    assert not code_runner._depth(deep)
    assert code_runner._depth({"a": [[1]]})
    outcome = code_runner._final({"result": {"value": {"a": deep}}}, 100)
    assert outcome.value["truncated"]


@confined
def test_a_nested_read_that_raises_reaches_the_program_as_a_refusal(desk, coder, monkeypatch):
    queue, log = coder
    from kakapo.studio.conversation.dialogue import Dialogue

    def broken(self, query):
        raise KeyError("/Users/someone/private")

    monkeypatch.setattr(Dialogue, "nested", broken)
    code = """
import studio
try:
    studio.lookup(source="clips")
    result = "read"
except studio.ToolRefused as ex:
    result = [ex.code, ex.reason]
"""
    queue.extend([run_code(code), DONE])
    started = time.monotonic()
    ask(desk, "Count the clips.")
    facts = last(log)
    assert facts["status"] == "ok" and facts["value"] == ["failed", "This read failed. Nothing changed."], facts
    assert "private" not in json.dumps(facts)
    assert time.monotonic() - started < 20


@confined
def test_a_host_fault_is_a_failed_result(desk, coder, monkeypatch):
    queue, log = coder

    def broken(*args, **kwargs):
        raise KeyError("/Users/someone/private")

    monkeypatch.setattr(run_code_module, "_collect", broken)
    queue.extend([run_code("result = 1"), DONE])
    ask(desk, "Run it.")
    facts = last(log)
    assert facts["status"] == "failed" and facts["code"] == "worker_error", facts
    assert "private" not in json.dumps(facts)


@confined
def test_handles_from_reads_open_in_a_program_and_its_audio_can_be_placed(desk, coder):
    queue, log = coder
    clip, take = handle(desk, "clip", "c1"), handle(desk, "asset", "c1.1")
    # Reading audio is a read: a handle from an earlier revision reads the clip as it is now, with a note.
    older, gone = handles.make("clip", "c1", "0" * 8), handles.make("clip", "c99", "0" * 8)
    code = f"""
import numpy as np, soundfile as sf, studio
a, b, c = studio.audio({clip!r}), studio.audio({take!r}), studio.audio({older!r})
try:
    studio.audio({gone!r})
    gone = None
except studio.ToolRefused as ex:
    gone = ex.code
data, rate = sf.read(a["file"])
sf.write("out/quiet.wav", data * 0.5, rate)
result = dict(same=a["seconds"] == b["seconds"] == c["seconds"], noted="note" in c and "note" not in a, gone=gone)
"""
    queue.extend([run_code(code), DONE])
    ask(desk, "Make a quieter copy of this clip.")
    facts = last(log)
    assert facts["status"] == "ok", facts
    assert facts["value"] == dict(same=True, noted=True, gone="unknown_handle")
    made, = facts["assets"]
    parsed = handles.parse(made["handle"], ("draft",))

    # A second program can read the draft audio by its handle.
    queue.extend([run_code(f"import studio\nresult = studio.audio({made['handle']!r})['seconds']"), DONE])
    ask(desk, "How long is it?")
    assert last(log)["value"] == made["seconds"]

    # place adds the draft audio to an anchored track as a new clip, behind one approval.
    before = stamp(desk)
    queue.extend([dict(kind="tool", name="plan", arguments=dict(steps=[dict(
        op="place", handle=made["handle"], start_s=6.0, track=handle(desk, "track", "t3"))])), DONE])
    card = ask(desk, "Put it on the room tone track at six seconds.", clip=None)
    assert card.get("token"), card
    assert stamp(desk) == before
    from tests.test_conversation import act

    act(desk, card)
    p = desk.store.load(desk.p.id)
    added = [c for c in p.clips.values() if c.take == parsed.id]
    assert len(added) == 1 and added[0].track == "t3" and added[0].placement["start_s"] == 6.0


def test_place_refuses_draft_audio_that_a_program_did_not_make(desk, studio):
    from kakapo.project.model import ProjectError
    from kakapo.studio.conversation import primitives
    from kakapo.studio.conversation.preview import Edit
    from kakapo.studio.conversation.timeline_ops import _Draft

    chat = _chat(desk, studio)
    edit = Edit(studio, chat.project, chat.t)
    take = chat.project.clip("c1").take
    rev = handles.project_revision(chat.project)
    for bad in (handles.draft(take), handles.make("draft", take, "0" * 8)):
        with pytest.raises(ProjectError):
            primitives.stage(edit, _Draft(edit), chat, dict(op="place", handle=bad, start_s=1.0,
                                                           track=handles.make("track", "t3", rev)), title="Place")


def _chat(desk, studio, **ctx):
    from types import SimpleNamespace

    p = desk.store.load(desk.p.id)
    return SimpleNamespace(t=lambda en, zh: en, ctx=dict(project=p.id, clip="c1", lang="en", **ctx), project=p,
                           studio=studio, loop=None, hook_event=lambda **fields: dict(fields))


@confined
def test_a_programs_reads_never_become_the_reply_card(desk, coder):
    queue, log = coder
    code = f"""
import studio
result = studio.read(handle={handle(desk, "clip", "c1")!r})
"""
    queue.extend([run_code(code), dict(kind="reply", text="It is the interview.")])
    reply = ask(desk, "What is this clip?")
    assert last(log)["status"] == "ok", last(log)
    assert not reply.get("details") and reply.get("action") != "read", reply


def test_results_carry_no_host_paths_however_nested(tmp_path):
    base = str(tmp_path / "p-1")
    scratch = base + "/work"
    value = {"a": [{"b": f"{scratch}/out/x.wav"}, f"{base}/in/c.wav", "/Users/me/secret"],
             f"{scratch}/key": 1}
    redacted = run_code_module._value(value, scratch, base)
    text = json.dumps(redacted)
    assert str(tmp_path) not in text and "/Users/me" not in text and "out/x.wav" in text


def test_the_interpreter_must_resolve_to_an_absolute_path(monkeypatch, tmp_path):
    import shutil
    import sys

    monkeypatch.setenv("KAKAPO_CODE_PYTHON", os.path.basename(sys.executable))
    monkeypatch.setenv("PATH", os.path.dirname(sys.executable))
    assert sandbox.interpreter() == shutil.which(os.path.basename(sys.executable))
    monkeypatch.setenv("KAKAPO_CODE_PYTHON", "no-such-python-here")
    with pytest.raises(RuntimeError):
        sandbox.interpreter()
    with pytest.raises(RuntimeError):
        sandbox._roots("python3")


def test_linux_workers_cannot_start_processes(monkeypatch):
    monkeypatch.setattr(sandbox.sys, "platform", "linux")
    assert sandbox.rlimits(sandbox.Limits())["RLIMIT_NPROC"] == sandbox.Limits().processes
