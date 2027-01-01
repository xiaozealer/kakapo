import http.server
import json
import runpy
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"
gate = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/owner_review.py")))
github = SimpleNamespace(**gate.helpers)
OWNER = 7194066
OTHER = 42
HEAD = "a" * 40
PULL = {"user": {"id": OTHER}, "head": {"sha": HEAD}}


def review(user=OWNER, state="APPROVED", sha=HEAD):
    return {"user": {"id": user}, "state": state, "commit_id": sha}


@pytest.mark.parametrize("reviews", [
    [], [review(OTHER)], [review(sha="b" * 40)], [review(state="COMMENTED")],
    [review(), review(state="DISMISSED")], [review(), review(state="CHANGES_REQUESTED")],
    [review(state="CHANGES_REQUESTED"), review(OTHER)], [dict(review(), user=None)],
])
def test_requires_current_owner_approval(reviews):
    assert gate.decision(PULL, reviews)[0] == "pending"


def test_only_owner_authorship_skips_review():
    assert gate.decision(dict(PULL, user={"id": OWNER}), [])[0] == "success"
    assert gate.decision(PULL, [review(), review(state="COMMENTED")])[0] == "success"
    assert gate.decision(PULL, [review(state="CHANGES_REQUESTED"), review()])[0] == "success"


def test_review_signal_has_no_privileges():
    def workflow(name):
        return yaml.load((ROOT / "workflows" / name).read_text(), Loader=yaml.BaseLoader)
    assert (ROOT / "CODEOWNERS").read_text().strip() == "* @xiaozealer"
    signal = workflow("review-signal.yml")
    assert signal["permissions"] == {} and set(signal["on"]) == {"pull_request_review"}
    trusted = workflow("owner-review.yml")
    assert trusted["on"]["workflow_run"]["workflows"] == [signal["name"]]
    assert trusted["jobs"]["owner-review"]["steps"][0]["with"]["ref"] == "main"
    assert "pull_request" not in trusted["on"] and "pull_request_review" not in trusted["on"]


def test_missing_fork_metadata_uses_live_pulls():
    event = {"workflow_run": {"event": "pull_request_review", "pull_requests": []}}
    api = SimpleNamespace(get=lambda path: [dict(PULL, number=5, base={"ref": "main"})])
    assert gate.targets(api, "/repos/a/b", event) == [5]
    assert gate.targets(api, "/repos/a/b", {"inputs": {"number": "6"}}) == [6]


def test_gate_posts_on_exact_commit_and_rechecks_the_head():
    pull = dict(PULL, state="open", changed_files=1, commits=1,
                base={"repo": {"owner": {"id": OWNER}}, "ref": "main", "sha": "b" * 40})
    sent = []
    api = SimpleNamespace(post=lambda path, status: sent.append((path, status)))
    for next_pull in (pull, dict(pull, head={"sha": "c" * 40})):
        replies = iter([pull, [review()], next_pull])
        api.get = lambda path: next(replies)  # noqa: B023
        sent.clear()
        gate.check(api, "/repos/a/b", 1, "https://example.org/check")
        assert [s["state"] for _, s in sent] == (["pending", "success"] if next_pull == pull else ["pending"])
        assert all(p == f"/repos/a/b/statuses/{HEAD}" and s["context"] == "kakapo/owner-review" for p, s in sent)


def test_the_job_checks_out_every_script_it_runs():
    step = yaml.load((ROOT / "workflows/owner-review.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]["owner-review"]["steps"][0]
    assert set(step["with"]["sparse-checkout"].split()) == {"/.github/scripts/owner_review.py", "/.github/scripts/github_api.py"}


def test_all_pages_are_read():
    items = list(range(250))

    def get(path):
        page = int(path.rpartition("=")[2])
        return items[(page - 1) * 100:page * 100]
    assert github.pages(SimpleNamespace(get=get), "/things") == items
    with pytest.raises(github.GitHubError):
        github.pages(SimpleNamespace(get=lambda path: {"message": "no"}), "/things")


@pytest.mark.parametrize("answers, calls", [([502, 200], 2), ([301], 1), ([404], 1)])
def test_the_client_retries_outages_and_never_forwards_its_token(answers, calls, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    seen, left = [], list(answers)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            data = json.dumps({"ok": True}).encode()
            self.send_response(left.pop(0) if left else 200)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        client = github.GitHub(f"http://127.0.0.1:{web.server_port}", "test-token")
        if answers[-1] == 200:
            assert client.get("/start") == {"ok": True}
        else:
            with pytest.raises(github.GitHubError) as error:
                client.get("/start")
            assert "test-token" not in str(error.value)
        web.shutdown()
    assert seen == ["/start"] * calls
