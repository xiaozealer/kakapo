import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"
gate = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/owner_review.py")))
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
