"""Ask for the CLA in a pull request comment and set `kakapo/cla` (.github/workflows/cla.yml; docs/CONTRIBUTION_RIGHTS.md).

This runs from the default branch with a token that can write. It reads the pull request through the GitHub API as data
and never runs anything from it. Every run decides again from the current state, and what it cannot read blocks the merge."""
import os
import re
import runpy
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
helpers = runpy.run_path(str(Path(__file__).resolve().with_name("github_api.py")))
GitHubError, pages = helpers["GitHubError"], helpers["pages"]

OWNER_ID = 7194066  # xiaozealer. Account IDs survive login changes.
CONTEXT = "kakapo/cla"
MARKER = "<!-- kakapo-cla -->"
BOT = "github-actions[bot]"
COMMIT_LIMIT = 250  # the most commits the API lists for a pull request
# Accounts of coding tools, which hold no rights. Apps such as dependabot have the type Bot and need no entry.
TOOLS = {81847, 199161495}  # claude, cursoragent
PLACEHOLDER = "[organization name]"

# The Apache-2.0 paths of docs/LICENSING-SCOPE.md. Every other path is Studio's.
SDK_PATHS = re.compile(r"""sdk/.+
    | src/kakapo/plugins/[^/]+/_vs_worker\.py
    | src/kakapo/runtime/manifest_rules\.py
    | src/kakapo/ops/[^/]+\.json
    | src/kakapo/tts/degree\.py""", re.VERBOSE)


def squash(text):
    return " ".join((text or "").split())


def plain(text, limit=80):
    """A name someone typed into a commit, safe inside a comment or a log line."""
    return "".join(c for c in squash(text) if c.isalnum() or c in " .-_'")[:limit].strip() or "no name"


def statements(text):
    """The two sentences of docs/CLA.md, so that the agreement is the only copy of them."""
    version = re.search(r"^\*\*Version (\d+\.\d+)\b", text, re.MULTILINE)
    said = [squash(s) for s in re.findall(r"^> (I have read and agree to .+)$", text, re.MULTILINE)]
    if not version or len(said) != 2 or PLACEHOLDER in said[0] or said[1].count(PLACEHOLDER) != 1 \
            or any(f" v{version[1]}" not in s for s in said):
        raise GitHubError("docs/CLA.md does not have one version and its two sentences")
    return said


def agrees(comment, said):
    """Whether a comment is its author's own, unedited agreement. Quoting the sentence is not agreeing."""
    if (comment.get("user") or {}).get("type") != "User" or comment.get("performed_via_github_app"):
        return False
    if not comment.get("created_at") or comment["created_at"] != comment.get("updated_at"):
        return False
    body = squash(comment.get("body")).rstrip(".").casefold()
    mine, (before, after) = said[0].casefold(), said[1].casefold().split(PLACEHOLDER)
    if body == mine:
        return True
    name = body[len(before):len(body) - len(after)].strip()
    return body.startswith(before) and body.endswith(after) and 2 <= len(name) <= 200 and not re.search(r"[\[\]<>]", name)


def contributors(pull, commits):
    """The accounts that have to agree, by id, and the names of commit authors without an account."""
    people, unknown = {}, set()
    for user, typed in [(pull["user"], {})] + [(c.get("author"), c["commit"].get("author") or {}) for c in commits]:
        if not (user or {}).get("id"):
            unknown.add(plain(typed.get("name")))
        elif user["id"] != OWNER_ID and user["id"] not in TOOLS and user.get("type") != "Bot":
            people[user["id"]] = user["login"]
    return people, sorted(unknown)


def agreed_before(api, base, user, login, number, said):
    """Whether this person agreed to the same version on an earlier pull request of their own."""
    for issue in pages(api, f"{base}/issues?creator={login}&state=all&sort=created&direction=asc"):
        if issue.get("pull_request") and issue["number"] != number and issue["user"]["id"] == user and issue["comments"]:
            if any(c["user"]["id"] == user and agrees(c, said) for c in pages(api, f"{base}/issues/{issue['number']}/comments") if c.get("user")):
                return True
    return False


def message(people, agreed, unknown, said, link):
    if len(agreed) == len(people) and not unknown:
        return f"{MARKER}\n✅ Everyone has agreed to the [contributor agreement]({link}). Thank you!"
    lines = [MARKER, f"Thank you for your contribution! Before it can be merged, please read the [contributor agreement (CLA)]({link}). "
             "You keep your copyright, and it also lets the maintainer offer Kakapo under other licenses, including paid ones."]
    if len(agreed) < len(people):
        lines += ["**To agree, post a new comment with exactly this text:**", f"```text\n{said[0]}\n```",
                  f"If an employer or another organization holds the rights, use this instead:\n\n```text\n{said[1]}\n```"]
    lines.append("\n".join([f"- {'✅' if user in agreed else '⏳'} @{login}" for user, login in people.items()]
                           + [f"- ❓ {name}: this commit's email address belongs to no GitHub account. Add it to yours, then push or comment again." for name in unknown]))
    lines.append("<sub>You only need to do this once for each version of the agreement.</sub>")
    return "\n\n".join(lines)


def decide(api, base, pull, said):
    """(state, description, people, agreed, unknown) for one pull request."""
    path = f"{base}/pulls/{pull['number']}"
    files = pages(api, path + "/files")
    if not files or len(files) != pull["changed_files"]:
        raise GitHubError(f"read {len(files)} of {pull['changed_files']} changed files")
    if pull["commits"] > COMMIT_LIMIT:
        raise GitHubError(f"more than {COMMIT_LIMIT} commits; squash or split the pull request")
    commits = pages(api, path + "/commits")
    if len(commits) != pull["commits"] or pull["head"]["sha"] not in {c["sha"] for c in commits}:
        raise GitHubError("the commit list does not match the pull request")
    # A rename counts under both of its names.
    if all(SDK_PATHS.fullmatch(name) for f in files for name in (f["filename"], f.get("previous_filename")) if name):
        return "success", "SDK only: Apache-2.0, no CLA needed", {}, set(), []
    people, unknown = contributors(pull, commits)
    if not people and not unknown:
        return "success", "The maintainer's own work", people, set(), unknown
    here = {c["user"]["id"] for c in pages(api, f"{base}/issues/{pull['number']}/comments") if c.get("user") and agrees(c, said)}
    agreed = {user for user, login in people.items() if user in here or agreed_before(api, base, user, login, pull["number"], said)}
    if len(agreed) == len(people) and not unknown:
        return "success", "Everyone has agreed to the CLA", people, agreed, unknown
    waiting = ["@" + login for user, login in people.items() if user not in agreed] + unknown
    return "pending", "Waiting for agreement to the CLA: " + ", ".join(waiting), people, agreed, unknown


def check(api, repo, number, text, run_url, expected="", server="https://github.com", wait=time.sleep):
    """Set the status of one pull request and keep its comment current. The state, or None when there is nothing to do."""
    base = f"/repos/{repo}"
    path = f"{base}/pulls/{number}"
    pull = api.get(path)
    for _ in range(3):  # just after a push the API may still answer with the previous commit
        if not expected or pull["head"]["sha"] == expected:
            break
        wait(3)
        pull = api.get(path)
    if pull["state"] != "open" or pull["base"]["ref"] != "main":
        return None

    def post(state, description):
        api.post(f"{base}/statuses/{pull['head']['sha']}", dict(state=state, context=CONTEXT, description=description[:140], target_url=run_url))

    post("pending", "Checking who has agreed to the CLA")
    try:
        if pull["base"]["repo"]["owner"]["id"] != OWNER_ID:
            raise GitHubError("check the owner after a repository transfer")
        said = statements(text)
        state, description, people, agreed, unknown = decide(api, base, pull, said)
        current = api.get(path)
        if helpers["fingerprint"](current) != helpers["fingerprint"](pull):
            post("pending", "The pull request changed during the check")
            return "pending"
        # The comment comes first: a contributor who cannot see what to do must not be left with a bare status.
        comments = pages(api, f"{base}/issues/{number}/comments")
        mine = next((c for c in comments if (c.get("user") or {}).get("login") == BOT and (c.get("body") or "").startswith(MARKER)), None)
        body = message(people, agreed, unknown, said, f"{server}/{repo}/blob/main/docs/CLA.md")
        if mine and mine["body"] != body:
            api.call("PATCH", f"{base}/issues/comments/{mine['id']}", {"body": body})
        elif not mine and state != "success":
            api.post(f"{base}/issues/{number}/comments", {"body": body})
    except Exception as e:  # also an answer of an unexpected shape
        reason = str(e) if isinstance(e, GitHubError) else type(e).__name__
        state, description = "error", f"Could not check: {reason}"
    post(state, description)
    print(f"PR {number}: {state}: {description}")
    return state


def main():
    env = os.environ
    number, server, repo = env["PR_NUMBER"], env["GITHUB_SERVER_URL"], env["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[1-9]\d{0,9}", number):
        print("PR_NUMBER is not a pull request number")
        return 1
    api = helpers["GitHub"](env["GITHUB_API_URL"], env["GH_TOKEN"])
    text = (ROOT / "docs/CLA.md").read_text(encoding="utf-8")
    run_url = f"{server}/{repo}/actions/runs/{env['GITHUB_RUN_ID']}"
    states = [check(api, repo, int(number), text, run_url, env.get("EXPECTED_HEAD", ""), server)]
    # One agreement covers every open pull request of that person.
    if commenter := env.get("COMMENTER_ID"):
        for other in pages(api, f"/repos/{repo}/pulls?state=open"):
            if other["user"]["id"] == int(commenter) != OWNER_ID and other["number"] != int(number):
                states.append(check(api, repo, other["number"], text, run_url, server=server))
    return 1 if "error" in states else 0


if __name__ == "__main__":
    sys.exit(main())
