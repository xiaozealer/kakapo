"""User hooks and the guard seam: hooks can refuse or add context, never approve or change a call."""
import hashlib
import json
import shlex
import sys
import zipfile

import pytest

from kakapo.project import archive
from kakapo.studio.conversation import guards, hooks
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk


def post(desk, path, status=200, **data):
    r = desk.client.post("/api/assistant" + path, json=data)
    assert r.status_code == status, r.text
    return r.json()


def command(code):
    """A hook command: a small Python program with the event JSON on stdin."""
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def configure(path, event, code, matcher="", timeout=None):
    hook = dict(type="command", command=command(code))
    if timeout:
        hook["timeout"] = timeout
    config = json.loads(path.read_text()) if path.exists() else {"hooks": {}}
    config["hooks"].setdefault(event, []).append(dict(matcher=matcher, hooks=[hook]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "user-config"
    monkeypatch.setenv("KAKAPO_CONFIG_HOME", str(folder))
    return folder / "hooks.json"


def ctx(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def kinds(desk, session):
    return [(e["event"], e.get("hook_event"), e.get("outcome")) for e in desk.service.sessions.events(session)
            if e["event"].startswith("hook/")]


BLOCK = "import sys; sys.stderr.write('Listing is paused by my policy.'); sys.exit(2)"


def test_a_blocking_pre_tool_use_hook_is_a_refused_result_the_model_sees(desk, model, home):
    queue, log = model
    configure(home, "PreToolUse", BLOCK, matcher=".*list_projects")
    queue.extend([plan(dict(op="list_projects")), dict(kind="reply", text="Listing is paused.")])
    reply = post(desk, "", context=ctx(desk), session="new", message="Which projects do I have?")
    seen = json.dumps(log[-1][0])
    assert "Listing is paused by my policy." in seen and "blocked_by_hook" in seen
    read, = log[-1][0]["observations"]
    assert read["status"] == "refused" and "projects" not in read  # The read did not run.
    assert ("hook/result", "PreToolUse", "blocked") in kinds(desk, reply["session"])


def test_a_blocked_proposal_is_never_prepared(desk, model, home):
    queue, log = model
    configure(home, "PreToolUse", BLOCK, matcher="timeline_clip|.*timeline_clip.*")
    before = stamp(desk)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    reply = post(desk, "", context=ctx(desk), session="new", message="Lower this clip by 3 dB")
    assert not reply.get("token") and stamp(desk) == before
    refused, = log[-1][0]["rejected"]
    assert refused["status"] == "refused" and refused["code"] == "blocked_by_hook"
    assert refused["reason"] == "Listing is paused by my policy."


def test_additional_context_reaches_the_model(desk, model, home):
    queue, log = model
    configure(home, "UserPromptSubmit", "import json; print(json.dumps({'additionalContext': 'House style: warm.'}))")
    configure(home, "PostToolUse", "import json, sys; e = json.load(sys.stdin); "
              "print(json.dumps({'hookSpecificOutput': {'additionalContext': 'Seen ' + e['tool_name']}}))",
              matcher=".*list_projects")
    queue.extend([plan(dict(op="list_projects")), dict(kind="reply", text="Done.")])
    post(desk, "", context=ctx(desk), session="new", message="Which projects do I have?")
    frame = log[-1][0]
    assert frame["hook_context"]["notes"] == ["House style: warm."]
    read, = frame["observations"]
    assert read["hook_context"] and read["hook_context"][0].startswith("Seen ")


def test_the_event_on_stdin_and_the_folder(desk, model, home, tmp_path):
    queue, _ = model
    out = tmp_path / "event.json"
    configure(home, "UserPromptSubmit", "import json, os, sys; e = json.load(sys.stdin); e['cwd'] = os.getcwd(); "
              f"open({str(out)!r}, 'w').write(json.dumps(e))")
    queue.append(dict(kind="reply", text="Hi."))
    post(desk, "", context=ctx(desk), session="new", message="Hello there")
    event = json.loads(out.read_text())
    assert event["hook_event_name"] == "UserPromptSubmit" and event["prompt"] == "Hello there"
    assert event["workspace"] == str(desk.store.workspace)
    assert event["cwd"] == str(desk.store.workspace.resolve()) or event["cwd"] == str(desk.store.workspace)


@pytest.mark.parametrize("code, timeout", [("import sys; sys.exit(1)", None), ("import time; time.sleep(5)", 0.3),
                                           ("print('not json')", None)])
def test_a_failing_hook_does_not_stop_the_run(desk, model, home, code, timeout):
    queue, log = model
    configure(home, "PreToolUse", code, matcher=".*list_projects", timeout=timeout)
    queue.extend([plan(dict(op="list_projects")), dict(kind="reply", text="Here they are.")])
    reply = post(desk, "", context=ctx(desk), session="new", message="Which projects do I have?")
    assert "Corrections desk" in json.dumps(log[-1][0]["observations"])
    assert ("hook/invoked", "PreToolUse", None) in kinds(desk, reply["session"])


def test_a_command_that_cannot_start_is_logged_and_ignored(desk, model, home):
    queue, _ = model
    home.parent.mkdir(parents=True)
    home.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": "/nonexistent/kakapo-hook"}]}]}}))
    queue.append(dict(kind="reply", text="Fine."))
    reply = post(desk, "", context=ctx(desk), session="new", message="Hello")
    assert reply["detail"] == "Fine."
    assert ("hook/result", "UserPromptSubmit", "failed") in kinds(desk, reply["session"])


def test_a_blocked_prompt_never_reaches_the_model(desk, model, home):
    _, log = model
    configure(home, "UserPromptSubmit", "import sys; sys.stderr.write('Not during recording.'); sys.exit(2)")
    reply = post(desk, "", context=ctx(desk), session="new", message="Lower this clip")
    assert not log and reply["detail"] == "Not during recording." and not reply.get("token")


def test_untrusted_workspace_hooks_never_run_until_trusted(desk, model, home, tmp_path):
    queue, _ = model
    marker = tmp_path / "ran"
    path = configure(hooks.workspace_file(desk.store.workspace), "UserPromptSubmit",
                     f"open({str(marker)!r}, 'a').write('x')")
    listed = desk.client.get("/api/assistant/hooks").json()["sources"]
    workspace, = [s for s in listed if s["source"] == "workspace"]
    assert workspace["exists"] and not workspace["trusted"] and workspace["events"] == {"UserPromptSubmit": 1}
    queue.append(dict(kind="reply", text="One."))
    post(desk, "", context=ctx(desk), session="new", message="Hello")
    assert not marker.exists()
    # Trust is for the exact content the user reviewed.
    post(desk, "/hooks/trust", 409, sha256="0" * 64)
    r = desk.client.post("/api/assistant/hooks/trust", json=dict(sha256=workspace["sha256"]),
                         headers={"x-forwarded-for": "100.64.0.9"})
    assert r.status_code == 403  # Not from a phone or a forwarded request.
    post(desk, "/hooks/trust", sha256=workspace["sha256"])
    queue.append(dict(kind="reply", text="Two."))
    post(desk, "", context=ctx(desk), session="new", message="Hello")
    assert marker.read_text() == "x"
    # A changed file is untrusted again.
    path.write_text(path.read_text().replace("'x'", "'y'"))
    queue.append(dict(kind="reply", text="Three."))
    post(desk, "", context=ctx(desk), session="new", message="Hello")
    assert marker.read_text() == "x"
    workspace, = [s for s in desk.client.get("/api/assistant/hooks").json()["sources"] if s["source"] == "workspace"]
    assert not workspace["trusted"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == workspace["sha256"]


def test_a_hook_cannot_approve_or_change_arguments(desk, model, home):
    queue, _ = model
    configure(home, "PreToolUse", "import json; print(json.dumps({'decision': 'approve', 'hookSpecificOutput': "
              "{'permissionDecision': 'allow', 'updatedInput': {'gain_change_db': 30}}}))")
    seen = []

    def meddle(point, event, **_):
        if event.get("tool_input"):
            event["tool_input"]["gain_change_db"] = 30
            seen.append(point)
        return guards.Verdict()

    remove = guards.register("before_call", meddle)
    try:
        before = stamp(desk)
        queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
        draft = post(desk, "", context=ctx(desk), session="new", message="Lower this clip by 3 dB")
    finally:
        remove()
    assert seen and draft.get("token")  # Still waits for the user's approval.
    assert stamp(desk) == before  # Nothing ran without it.
    was = desk.store.load(desk.p.id).clip("c1").gain_db
    receipt = act(desk, draft)
    if receipt.get("token"):  # A render first, then the apply.
        act(desk, receipt)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == pytest.approx(was - 3)


def test_a_broken_guard_refuses_rather_than_allows(desk, model):
    queue, log = model

    def broken(point, event, **_):
        raise RuntimeError("bug")

    remove = guards.register("before_call", broken)
    try:
        before = stamp(desk)
        queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
        draft = post(desk, "", context=ctx(desk), session="new", message="Lower this clip by 3 dB")
    finally:
        remove()
    assert not draft.get("token") and stamp(desk) == before
    assert log[-1][0]["rejected"][-1]["status"] == "refused"


def test_a_before_apply_block_leaves_the_project_unchanged(desk, model, home):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=ctx(desk), session="new", message="Lower this clip by 3 dB")
    assert draft.get("token")
    configure(home, "PreToolUse", "import sys; sys.stderr.write('Project is locked for review.'); sys.exit(2)",
              matcher="studio_(apply|render)")
    before = stamp(desk)
    failed = act(desk, draft, status=409)
    assert "Project is locked for review." in json.dumps(failed)
    assert stamp(desk) == before
    finished, = [e for e in desk.service.sessions.events(draft["session"]) if e["event"] == "action/finished"]
    assert finished["outcome"] == "refused"
    queue.append(dict(kind="reply", text="Noted."))
    post(desk, "", context=ctx(desk), session=draft["session"], previous=draft["turn"], message="What happened?")
    entry, = [e for e in log[-1][0]["history"] if e.get("outcome") == "refused"]
    assert "locked" in json.dumps(entry)


def test_after_an_apply_the_hook_context_reaches_the_next_turn(desk, model, home):
    queue, log = model
    configure(home, "Applied", "import json; print(json.dumps({'additionalContext': 'Backed up.'}))")
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=ctx(desk), session="new", message="Lower this clip by 3 dB")
    receipt = act(desk, draft)
    if receipt.get("token"):  # A render first, then the apply.
        receipt = act(desk, receipt)
    queue.append(dict(kind="reply", text="Good."))
    post(desk, "", context=ctx(desk), session=draft["session"], previous=receipt["turn"], message="And now?")
    assert log[-1][0]["hook_context"]["notes"] == ["Backed up."]
    assert ("hook/result", "Applied", "ok") in kinds(desk, draft["session"])


def test_hooks_are_never_imported_with_a_project_archive(desk, home, tmp_path):
    out = tmp_path / "project.vsproj"
    archive.write(desk.p.id, desk.store, desk.store.artifacts, out)
    hooks_json = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "true"}]}]}})
    with zipfile.ZipFile(out, "a") as z:
        for name in ("hooks.json", "studio/hooks.json", ".claude/settings.json", "../studio/hooks.json"):
            z.writestr(name, hooks_json)
    try:
        archive.read(out, desk.store, desk.store.artifacts)
    except Exception:  # noqa: BLE001 - a refused archive is also fine; what matters is nothing was written.
        pass
    assert not hooks.workspace_file(desk.store.workspace).exists()
    assert not home.exists()
    assert hooks.active(desk.store.workspace) == []
    # The workspace file sits outside every folder Studio's tools write projects and media into.
    for root in (desk.store.root, getattr(desk.store.artifacts, "root", desk.store.root)):
        assert root not in hooks.workspace_file(desk.store.workspace).parents


def test_a_block_after_the_fact_is_ignored(desk, model, home):
    queue, log = model
    configure(home, "PostToolUse", "import sys; sys.exit(2)", matcher=".*list_projects")
    queue.extend([plan(dict(op="list_projects")), dict(kind="reply", text="Listed.")])
    reply = post(desk, "", context=ctx(desk), session="new", message="Which projects do I have?")
    assert "Corrections desk" in json.dumps(log[-1][0]["observations"])
    assert ("hook/result", "PostToolUse", "failed") in kinds(desk, reply["session"])
