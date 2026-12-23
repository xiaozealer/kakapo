"""Validate the tag and the actual CI run for the protected main tip before drafting."""

import json
import os
import re
import subprocess


def api(path):
    data = subprocess.check_output(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"])
    return json.loads(data)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check(sha, tag, get=api):
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid commit")
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?", tag), "Invalid version tag")
    tip = get("branches/main")
    require(tip["protected"] is True and tip["commit"]["sha"] == sha, "Select the current protected main commit")
    ref = get(f"git/ref/tags/{tag}")["object"]
    if ref["type"] == "tag":
        ref = get(f"git/tags/{ref['sha']}")["object"]
    require(ref["type"] == "commit" and ref["sha"] == sha, "Existing tag must point to the selected main commit")

    runs = get(f"actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={sha}&per_page=1")["workflow_runs"]
    require(len(runs) == 1, "No CI push run for this main commit")
    run = runs[0]
    require(run["head_sha"] == sha and run["head_branch"] == "main" and run["event"] == "push"
            and run["status"] == "completed" and run["conclusion"] == "success", "Wait for a successful main CI run")
    jobs = get(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "Incomplete CI job list")
    found = {job["name"] for job in jobs["jobs"] if job["conclusion"] == "success"}
    # The CLA status applies to pull requests. It is not a main push job.
    required = {"test", "plugins", "mac-install", "windows-launcher"}
    require(required <= found, "Run all CI jobs successfully before drafting a release")


if __name__ == "__main__":
    check(os.environ["GITHUB_SHA"], os.environ["TAG"])
