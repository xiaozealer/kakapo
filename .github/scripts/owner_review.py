"""Require the repository owner's current approval, independently of contribution rights."""
import json
import os
import runpy
from pathlib import Path

helpers = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/cla_gate.py"))
OWNER_ID = 7194066  # xiaozealer. Account IDs survive login changes.
CONTEXT = "kakapo/owner-review"


def decision(pull, reviews):
    if pull["user"]["id"] == OWNER_ID:
        return "success", "Opened by @xiaozealer"
    # GitHub lists reviews chronologically. A comment is not a new decision.
    latest = None
    for review in reviews:
        if (review.get("user") or {}).get("id") != OWNER_ID:
            continue
        if review["state"] not in ("COMMENTED", "PENDING"):
            latest = review
    if latest and latest["state"] == "APPROVED" and latest["commit_id"] == pull["head"]["sha"]:
        return "success", "Approved by @xiaozealer on this commit"
    return "pending", "Waiting for @xiaozealer to approve this commit"


def targets(api, base, event):
    if "workflow_run" in event:
        # GitHub may omit pull_requests for forks. Use only the live API, never
        # credentials, checkout refs, or artifacts supplied by the signal job.
        run = event["workflow_run"]
        if run["event"] != "pull_request_review":
            return []
        numbers = [int(p["number"]) for p in run.get("pull_requests", [])]
        if numbers:
            return numbers
        return [p["number"] for p in helpers["pages"](api, base + "/pulls")
                if p["base"]["ref"] == "main" and p["user"]["id"] != OWNER_ID]
    return [int(event["number"] if "pull_request" in event else event["inputs"]["number"])]


def check(api, base, number, url):
    path = f"{base}/pulls/{number}"
    pull = api.get(path)
    if pull["state"] != "open" or pull["base"]["ref"] != "main":
        return
    sha = pull["head"]["sha"]

    def post(state, description):
        api.post(f"{base}/statuses/{sha}", dict(state=state, context=CONTEXT, description=description, target_url=url))

    post("pending", "Checking owner review")
    if pull["base"]["repo"]["owner"]["id"] != OWNER_ID:
        raise RuntimeError("Check the owner after a repository transfer")
    reviews = [] if pull["user"]["id"] == OWNER_ID else helpers["pages"](api, path + "/reviews")
    state, text = decision(pull, reviews)
    current = api.get(path)
    if helpers["fingerprint"](current) != helpers["fingerprint"](pull):
        return
    post(state, text)
    print(f"PR {number}: {text}")


if __name__ == "__main__":
    api = helpers["GitHub"](os.environ["GITHUB_API_URL"], os.environ["GH_TOKEN"])
    repo = os.environ["GITHUB_REPOSITORY"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    for number in targets(api, f"/repos/{repo}", event):
        check(api, f"/repos/{repo}", number, f"https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
