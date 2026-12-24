"""Validate the protected main build, tag and exact push CI run before packaging."""

import json
import os
import re
import subprocess
import sys
import time


def api(path):
    data = subprocess.check_output(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"])
    return json.loads(data)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check(sha, tag, get=api, *, release_id="", wait=False):
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid commit")
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?", tag), "Invalid version tag")
    tip = get("branches/main")
    require(tip["protected"] is True, "Select protected main")
    ref = get(f"git/ref/tags/{tag}")["object"]
    if ref["type"] == "tag":
        ref = get(f"git/tags/{ref['sha']}")["object"]
    require(ref["type"] == "commit" and re.fullmatch(r"[0-9a-f]{40}", ref["sha"]), "Expected a tagged commit")
    if release_id:
        # A draft may be published after main moves. Only build a commit that passed
        # push CI on main, and only for this specific published release.
        require(re.fullmatch(r"[1-9][0-9]*", release_id), "Invalid release ID")
        release = get(f"releases/{release_id}")
        require(release["tag_name"] == tag and release["draft"] is False, "Published release does not match tag")
        require(not release.get("immutable"), "Release assets are immutable")
    # A merge can land while a release waits for a runner. Both the trusted
    # workflow revision and the immutable build tag must remain on main.
    main = tip["commit"]["sha"]
    for commit in {sha, ref["sha"]} - {main}:
        comparison = get(f"compare/{commit}...{main}")
        require(comparison["status"] == "ahead" and comparison["merge_base_commit"]["sha"] == commit,
                "Expected an ancestor of protected main")
    sha = ref["sha"]

    path = f"actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={sha}&per_page=1"
    deadline = time.monotonic() + (3600 if wait else 0)
    while True:
        runs = get(path)["workflow_runs"]
        if (runs and runs[0]["status"] == "completed") or time.monotonic() >= deadline:
            break
        print(f"Waiting for push CI on {sha}", flush=True)
        time.sleep(30)
    require(len(runs) == 1, "No CI push run for this main commit")
    run = runs[0]
    require(run["head_sha"] == sha and run["head_branch"] == "main" and run["event"] == "push"
            and run["status"] == "completed" and run["conclusion"] == "success", "Wait for a successful main CI run")
    jobs = get(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "Incomplete CI job list")
    found = {job["name"] for job in jobs["jobs"] if job["conclusion"] == "success"}
    required = {"test", "plugins", "mac-install", "windows-launcher"}
    require(required <= found, "Run all CI jobs successfully before drafting a release")
    return sha


if __name__ == "__main__":
    build = check(os.environ["GITHUB_SHA"], os.environ["TAG"], release_id=os.environ["RELEASE_ID"],
                  wait="--wait" in sys.argv)
    require(build == os.environ.get("BUILD_SHA", build), "Tag changed since verification")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"sha={build}", file=output)
