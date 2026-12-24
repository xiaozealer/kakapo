"""Offline fixtures for the manual release gate. No GitHub credentials or network required."""

import runpy
from pathlib import Path

import pytest

check = runpy.run_path(str(Path(__file__).resolve().parents[1] / ".github/scripts/release_guard.py"))["check"]
SHA = "a" * 40
TAG = "v0.4.0-rc.1"
RUNS = f"actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={SHA}&per_page=1"
JOBS = "actions/runs/9/attempts/2/jobs?per_page=100"


def replies():
    run = dict(id=9, head_sha=SHA, head_branch="main", event="push", run_attempt=2, status="completed", conclusion="success")
    jobs = [{"name": name, "conclusion": "success"} for name in ("plugins", "test", "mac-install", "windows-launcher")]
    return {
        "branches/main": {"protected": True, "commit": {"sha": SHA}},
        f"git/ref/tags/{TAG}": {"object": {"type": "commit", "sha": SHA}},
        RUNS: {"workflow_runs": [run]},
        JOBS: {"total_count": len(jobs), "jobs": jobs},
    }


@pytest.mark.parametrize("annotated", [True, False])
def test_release_on_current_green_commit(annotated):
    data = replies()
    if annotated:
        data["git/tags/" + "b" * 40] = data[f"git/ref/tags/{TAG}"]
        data[f"git/ref/tags/{TAG}"] = {"object": {"type": "tag", "sha": "b" * 40}}
    check(SHA, TAG, data.__getitem__)


@pytest.mark.parametrize("tag", ["", "main", "v1.2", "v1.2.3/path", "v1.2.3\n", "v1.2.3 --latest", "v1.2.3;echo"])
def test_reject_invalid_tag_before_calling_github(tag):
    with pytest.raises(SystemExit, match="Invalid version"):
        check(SHA, tag, lambda _: pytest.fail("unexpected API request"))


@pytest.mark.parametrize(("key", "value"), [
    ("head_sha", "b" * 40), ("head_branch", "topic"), ("event", "pull_request"),
    ("status", "in_progress"), ("conclusion", "failure"), ("conclusion", "cancelled"),
])
def test_untrusted_or_failed_run(key, value):
    data = replies()
    data[RUNS]["workflow_runs"][0][key] = value
    with pytest.raises(SystemExit):
        check(SHA, TAG, data.__getitem__)


@pytest.mark.parametrize("state", ["workflow off main", "unprotected", "tag off main", "missing ci", "incomplete", "missing job", "skipped"])
def test_fail_closed(state):
    data = replies()
    if state == "workflow off main":
        data["branches/main"]["commit"]["sha"] = "b" * 40
        data[f"compare/{SHA}...{'b' * 40}"] = {"status": "diverged"}
    elif state == "unprotected":
        data["branches/main"]["protected"] = False
    elif state == "tag off main":
        data[f"git/ref/tags/{TAG}"]["object"]["sha"] = "c" * 40
        data[f"compare/{'c' * 40}...{SHA}"] = {"status": "behind"}
    elif state == "missing ci":
        data[RUNS]["workflow_runs"] = []
    elif state == "incomplete":
        data[JOBS]["total_count"] += 1
    elif state == "missing job":
        data[JOBS]["jobs"][0]["name"] = "other"
    else:
        data[JOBS]["jobs"][0]["conclusion"] = "skipped"
    with pytest.raises(SystemExit):
        check(SHA, TAG, data.__getitem__)


@pytest.mark.parametrize("release_id", ["", "77"])
def test_builds_exact_green_tag_after_main_moves(release_id):
    data = replies()
    data["branches/main"]["commit"]["sha"] = "c" * 40
    data[f"compare/{SHA}...{'c' * 40}"] = {"status": "ahead", "merge_base_commit": {"sha": SHA}}
    data["releases/77"] = {"tag_name": TAG, "draft": False}
    assert check("c" * 40, TAG, data.__getitem__, release_id=release_id) == SHA
    data[RUNS]["workflow_runs"][0]["conclusion"] = "failure"
    with pytest.raises(SystemExit):
        check("c" * 40, TAG, data.__getitem__, release_id=release_id)


@pytest.mark.parametrize("changes", [{"draft": True}, {"tag_name": "v1.0.0"}, {"immutable": True}])
def test_refuse_other_or_unwritable_release(changes):
    data = replies()
    data["releases/77"] = {"tag_name": TAG, "draft": False, **changes}
    with pytest.raises(SystemExit):
        check(SHA, TAG, data.__getitem__, release_id="77")


def test_wait_until_ci_completes(monkeypatch):
    data = replies()
    run = data[RUNS]["workflow_runs"][0]
    run["status"] = "in_progress"
    monkeypatch.setattr("time.sleep", lambda seconds: run.update(status="completed"))
    assert check(SHA, TAG, data.__getitem__, wait=True) == SHA


def test_main_advances_while_waiting_for_a_runner():
    data = replies()
    tip, workflow = "d" * 40, "b" * 40
    data["branches/main"]["commit"]["sha"] = tip
    for commit in (SHA, workflow):
        data[f"compare/{commit}...{tip}"] = {"status": "ahead", "merge_base_commit": {"sha": commit}}
    assert check(workflow, TAG, data.__getitem__) == SHA
    data[f"compare/{SHA}...{tip}"]["merge_base_commit"]["sha"] = workflow
    with pytest.raises(SystemExit):
        check(workflow, TAG, data.__getitem__)
