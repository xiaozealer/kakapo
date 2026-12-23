"""The contribution rights gate (scripts/cla_gate.py, .github/workflows/cla.yml) against a stand-in for GitHub's API."""
import copy
import http.server
import json
import os
import re
import runpy
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
gate = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/cla_gate.py")))
CLA = (ROOT / "docs/CLA.md").read_text(encoding="utf-8")
AGREED = gate.read_agreement(CLA)
WORKFLOW = (ROOT / ".github/workflows/cla.yml").read_text(encoding="utf-8")

REPO = "founder/kakapo"
OWNER = dict(login="founder", id=1, type="User")
ALICE = dict(login="alice", id=2, type="User")
BOB = dict(login="bob", id=3, type="User")
BOT = dict(login="dependabot[bot]", id=4, type="Bot")
WEB = dict(login="web-flow", id=gate.WEB_FLOW, type="User")
HEAD, OLD = "a" * 40, "b" * 40
STUDIO, SDK = "src/kakapo/cli.py", "sdk/README.md"


def link(number, comment):
    return f"https://github.com/{REPO}/pull/{number}#issuecomment-{comment}"


class FakeGitHub:
    """One pull request (number 7, by alice, from a fork) and the comments of the repository."""

    def __init__(self, author=ALICE, files=(STUDIO,)):
        fork = dict(id=100 if author is OWNER else 200)
        self.repository = dict(id=100, owner=OWNER, default_branch="main")
        self.pull = dict(state="open", user=author, body="", created_at="2027-01-10T00:00:00Z",
                         head=dict(sha=HEAD, repo=fork), base=dict(ref="main", sha="c" * 40, repo=dict(id=100)))
        self.files = [dict(filename=f) for f in files]
        self.commits = []
        self.commit(author)
        self.comments = {}
        self.statuses = []
        self.broken = None  # a part of a path whose reading fails
        self.on_get = lambda path: None

    def commit(self, author, message="A change", committer=None, email=None):
        typed = dict(name=(author or {}).get("login", "Someone"), email=email or f"{(author or {}).get('login', 'x')}@example.org")
        committer = committer or author
        self.commits.append(dict(sha=HEAD, author=author, committer=committer, commit=dict(author=typed, committer=typed, message=message)))

    def comment(self, user, body, number=7, at="2027-01-11T00:00:00Z", **more):
        key = len(self.comments) + 1
        self.comments[key] = dict(id=key, user=user, body=body, created_at=at, updated_at=at, performed_via_github_app=None, number=number,
                                  html_url=link(number, key), issue_url=f"https://api.github.com/repos/{REPO}/issues/{number}") | more
        return link(number, key)

    def get(self, path):
        self.on_get(path)
        if self.broken and self.broken in path:
            raise gate.GateError("HTTP 502")
        path, _, query = path.removeprefix(f"/repos/{REPO}").partition("?")
        page = int(dict(q.split("=") for q in query.split("&"))["page"]) if query else 1
        part = slice((page - 1) * 100, page * 100)
        if path == "":
            return self.repository
        if path == "/pulls/7":
            return copy.deepcopy(dict(changed_files=len(self.files), commits=len(self.commits)) | self.pull)
        if path == "/pulls/7/files":
            return self.files[part]
        if path == "/pulls/7/commits":
            return self.commits[part]
        if path == "/issues/7/comments":
            return [c for c in self.comments.values() if c["number"] == 7][part]
        if m := re.fullmatch(r"/issues/comments/(\d+)", path):
            if int(m[1]) in self.comments:
                return self.comments[int(m[1])]
        raise gate.Missing(path)

    def post(self, path, body):
        assert path == f"/repos/{REPO}/statuses/{self.pull['head']['sha']}" or path.endswith(HEAD)
        assert body["context"] == "kakapo/cla" and len(body["description"]) <= 140 and "\n" not in body["description"]
        self.statuses.append(body["state"])

    def run(self, **more):
        self.statuses.clear()
        result = gate.run(self, REPO, 7, CLA, "https://github.com/run", wait=lambda s: None, **more)
        if result:
            assert self.statuses == ["pending", result.state]  # an earlier success is withdrawn before anything is read
        return result

    def verify(self, *lines, sha=HEAD, at="2027-01-12T00:00:00Z", user=OWNER, **more):
        return self.comment(user, "\r\n".join([f"/cla verify {sha}", *lines]), at=at, **more)


def signed():
    """A pull request that alice accepted for and the owner verified."""
    api = FakeGitHub()
    url = api.comment(ALICE, AGREED.individual)
    api.verify(f"- @alice: {url}")
    return api


# --- the agreement and the license map ---

def test_statements_come_from_the_agreement():
    assert AGREED.version == "2.0"
    assert AGREED.accepted_as(AGREED.individual) == ""
    assert AGREED.accepted_as("> " + AGREED.individual + "\r\n") is None
    assert AGREED.accepted_as(AGREED.organization.replace("[organization name]", "Acme  Ltd.")) == "Acme Ltd."
    for no in ("", None, "I agree", AGREED.individual + " But not for sale.", AGREED.organization, AGREED.individual.replace("v2.0", "v1.0"),
               AGREED.organization.replace("[organization name]", "[Acme]")):
        assert AGREED.accepted_as(no) is None, no


@pytest.mark.parametrize("broken", ["", CLA.replace("Version 2.0", "Version 3.0"), CLA.replace("> I agree", "I agree", 1),
                                    CLA + "\n> I agree to the Kakapo Studio Contributor License Agreement v2.0 twice\n"])
def test_an_unclear_agreement_blocks_everything(broken):
    api = signed()
    assert gate.run(api, REPO, 7, broken, "").state == "error" and api.statuses == ["pending", "error"]


def test_sdk_paths_follow_the_license_map():
    tracked = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True)
    if tracked.returncode or not tracked.stdout:
        pytest.skip("not a Git checkout")
    studio, sdk = gate.studio_paths([dict(filename=f) for f in tracked.stdout.splitlines()])
    scope = (ROOT / "docs/LICENSING-SCOPE.md").read_text(encoding="utf-8")
    for named in ("`sdk/`", "`_vs_worker.py`", "`src/kakapo/runtime/manifest_rules.py`", "`src/kakapo/ops/*.json`", "`src/kakapo/tts/degree.py`"):
        assert named in scope
    assert not [f for f in studio if f.startswith("sdk/") or f.endswith("/_vs_worker.py")]
    for path in sdk:
        assert path.startswith("sdk/") or path.endswith(("/_vs_worker.py", "/runtime/manifest_rules.py", "/tts/degree.py")) or re.fullmatch(r"src/kakapo/ops/\w+\.json", path)
    assert {"docs/PLUGINS.md", "docs/CLA.md", "scripts/cla_gate.py", ".github/workflows/cla.yml", "src/kakapo/ops/bindings.py",
            "src/kakapo/plugins/kakapo.director-2b/worker.py"} <= set(studio)


# --- what passes ---

def test_owner_work_passes_by_itself():
    api = FakeGitHub(OWNER)
    api.commit(OWNER, committer=WEB)  # Update branch, or an edit on the website
    api.commit(OWNER, message="Mine\n\nCo-authored-by: Me <1+founder@users.noreply.github.com>")
    assert api.run().state == "success"


@pytest.mark.parametrize("change", [
    lambda api: api.pull["head"].update(repo=dict(id=200)),
    lambda api: api.pull["head"].update(repo=None),
    lambda api: api.commit(ALICE),
    lambda api: api.commit(OWNER, committer=ALICE),
    lambda api: api.commit(None),
    lambda api: api.commit(OWNER, message="x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"),
    lambda api: api.commit(OWNER, message="x\n\nco-authored-by: nobody"),
    lambda api: api.commit(OWNER, message="x\n\nCo-developed-by: B <2+alice@users.noreply.github.com>"),
    lambda api: api.commit(OWNER, message="x\n\nOn-behalf-of: @acme <legal@acme.example>")])
def test_owner_work_with_anyone_or_anywhere_else_does_not(change):
    api = FakeGitHub(OWNER)
    change(api)
    assert api.run().state == "pending"


def test_owner_can_account_for_a_tool_and_a_coauthor():
    api = FakeGitHub(OWNER)
    api.commit(OWNER, message="x\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    key = gate.git_person("", "noreply@anthropic.com").key
    assert key in "\n".join(api.run().notes)
    api.verify(f"- {key}: not-a-rights-holder: a tool I used", "Note: checked by hand")
    assert api.run().state == "success"


def test_sdk_changes_pass_for_anyone():
    api = FakeGitHub(files=(SDK, "src/kakapo/ops/speak_1.json", "src/kakapo/plugins/openbmb.voxcpm2/_vs_worker.py"))
    api.commit(BOB)
    assert api.run().state == "success"


@pytest.mark.parametrize("files", [
    [dict(filename=SDK), dict(filename=STUDIO)],  # mixed
    [dict(filename="sdk/moved.py", previous_filename=STUDIO)],  # Studio code keeps its license when it moves
    [dict(filename="src/kakapo/moved.py", previous_filename=SDK)],
    [dict(filename="sdk")], [dict(filename="docs/PLUGINS.md")], [dict(filename="src/kakapo/ops/bindings.py")],
    [dict(filename="src/kakapo/tts/degree.pyx")], [dict(filename="src/kakapo/ops/speak_1.json/x.py")], [dict(filename="my/sdk/x.py")],
    [dict(filename="src/kakapo/_vs_worker.py")], [dict(filename=".github/workflows/ci.yml")]])
def test_everything_else_waits(files):
    api = FakeGitHub()
    api.files = files
    assert api.run().state == "pending"


def test_a_change_without_files_is_not_an_sdk_change():
    assert FakeGitHub(files=()).run().state == "error"


# --- acceptance and verification ---

def test_sign_then_verify_then_push():
    api = FakeGitHub()
    first = api.run()
    assert first.state == "pending" and "@alice" in first.text and AGREED.individual in "\n".join(first.notes)
    url = api.comment(ALICE, AGREED.individual)
    second = api.run()  # signing alone is not enough
    assert second.state == "pending" and "Waiting for the maintainer" in second.text
    suggested = re.search(r"/cla verify .*?(?=\n```)", "\n".join(second.notes), re.DOTALL)[0]
    assert url in suggested
    api.comment(OWNER, suggested, at="2027-01-12T00:00:00Z")  # the summary's text works as it is
    done = api.run()
    assert done.state == "success" and HEAD[:7] in done.text and url in "\n".join(done.notes)
    api.pull["head"]["sha"] = api.commits[-1]["sha"] = OLD
    assert api.run().state == "pending"


def test_the_unfilled_suggestion_does_not_verify():
    api = FakeGitHub()
    suggested = re.search(r"/cla verify .*?(?=\n```)", "\n".join(api.run().notes), re.DOTALL)[0]
    api.comment(OWNER, suggested)
    assert api.run().state == "failure"


@pytest.mark.parametrize("more", [dict(user=ALICE), dict(user=BOB), dict(user=dict(login="founder", id=9, type="User"))])
def test_only_the_owner_verifies(more):
    api = FakeGitHub()
    api.verify(f"- @alice: {api.comment(ALICE, AGREED.individual)}", **more)
    api.comment(more["user"], f"/cla exempt {HEAD} trivial: a typo")
    assert api.run().state == "pending"


@pytest.mark.parametrize("change", [
    dict(updated_at="2027-01-13T00:00:00Z"), dict(performed_via_github_app=dict(slug="agent")), dict(user=BOB), dict(user=BOT), dict(user=None),
    dict(body="I agree"), dict(body=AGREED.individual.replace("v2.0", "v1.0")), dict(created_at="2027-01-12T00:00:01Z", updated_at="2027-01-12T00:00:01Z"),
    dict(html_url=link(7, 1).replace("/pull/", "/issues/")), dict(issue_url=f"https://api.github.com/repos/{REPO}/issues/8")])
def test_an_acceptance_that_does_not_hold(change):
    api = signed()
    assert api.run().state == "success"
    api.comments[1].update(change)
    assert api.run().state == "failure"


def test_a_deleted_acceptance_or_verification():
    api = signed()
    del api.comments[1]
    assert api.run().state == "failure"
    api = signed()
    del api.comments[2]
    assert api.run().state == "pending"


@pytest.mark.parametrize("change", [dict(updated_at="2027-01-13T00:00:00Z"), dict(performed_via_github_app=dict(slug="agent"))])
def test_a_verification_edited_or_posted_by_an_app(change):
    api = signed()
    api.comments[2].update(change)
    assert api.run().state == "failure"


@pytest.mark.parametrize("line", ["", "- @bob: {url}", "- @alice {url}", "- @alice: yes", "- @alice: https://github.com/other/repo/pull/7#issuecomment-1",
                                  "- @alice: {url} and more", "- @alice: {url}\nlooks good", "- @alice: not-a-rights-holder: said so"])
def test_an_incomplete_verification(line):
    api = FakeGitHub()
    api.verify(line.format(url=api.comment(ALICE, AGREED.individual)))
    assert api.run().state == "failure"


@pytest.mark.parametrize("sha", [OLD, HEAD[:7], HEAD.upper(), ""])
def test_a_verification_names_the_whole_current_commit(sha):
    api = FakeGitHub()
    api.verify(f"- @alice: {api.comment(ALICE, AGREED.individual)}", sha=sha)
    assert api.run().state in ("pending", "failure")


def test_the_last_decision_counts():
    api = signed()
    api.comment(OWNER, "/cla recheck", at="2027-01-13T00:00:00Z")
    api.comment(OWNER, "Thanks! /cla verify is above", at="2027-01-13T00:00:00Z")
    assert api.run().state == "success"
    api.comment(OWNER, "/cla revoke", at="2027-01-14T00:00:00Z")
    assert api.run().state == "failure" and "withdrew" in api.run().text
    api.verify("- @alice: " + link(7, 1), at="2027-01-15T00:00:00Z")
    assert api.run().state == "success"
    api.comment(OWNER, "/cla verfy", at="2027-01-16T00:00:00Z")
    assert api.run().state == "failure"


def test_every_coauthor_needs_a_line():
    api = FakeGitHub()
    api.commit(ALICE, message="x\n\nCo-authored-by: Bob <3+bob@users.noreply.github.com>\nCo-authored-by: Carol <carol@example.org>")
    alice, bob = api.comment(ALICE, AGREED.individual), api.comment(BOB, AGREED.individual)
    carol = gate.git_person("", "CAROL@example.org").key
    api.verify(f"- @alice: {alice}", f"- @bob: {bob}")
    assert api.run().state == "failure" and carol in api.run().text
    api.verify(f"- @alice: {alice}", f"- @bob: {alice}", f"- {carol}: {bob}", at="2027-01-13T00:00:00Z")
    assert api.run().state == "failure"  # alice cannot accept for bob
    api.verify(f"- @alice: {alice}", f"- @bob: {bob}", f"- {carol}: {bob}", at="2027-01-14T00:00:00Z")
    assert api.run().state == "success"  # the owner found that carol's address is bob's


def test_an_organization_and_its_representative():
    api = FakeGitHub()
    api.commit(ALICE, message="x\n\nOn-behalf-of: @acme <legal@acme.example>")
    own = api.comment(ALICE, AGREED.individual)
    firm = api.comment(BOB, AGREED.organization.replace("[organization name]", "Acme: Audio Ltd"))
    api.verify(f"- @alice: {firm}", f"- on-behalf-of:acme: {firm}", f"- org:Acme: Audio Ltd: {firm}")
    done = api.run()
    assert done.state == "success" and "for `Acme: Audio Ltd`" in "\n".join(done.notes)
    for at, line in (("13", f"- on-behalf-of:acme: {own}"), ("14", f"- on-behalf-of:acme: {firm}\n- org:Other: {firm}"), ("15", f"- on-behalf-of:acme: {firm}\n- org:Acme: Audio Ltd: {own}")):
        api.verify(f"- @alice: {firm}", line, at=f"2027-01-{at}T00:00:00Z")
        assert api.run().state == "failure", line


def test_an_earlier_acceptance():
    api = FakeGitHub()
    earlier = api.comment(ALICE, AGREED.individual, number=5, at="2027-01-01T00:00:00Z")
    api.pull["body"] = f"Accepted in {earlier}"
    assert earlier in "\n".join(api.run().notes) and "Waiting for the maintainer" in api.run().text
    api.verify(f"- @alice: {earlier}")
    assert api.run().state == "success"
    api.comments[1].update(created_at="2027-01-10T12:00:00Z", updated_at="2027-01-10T12:00:00Z")  # after this pull request was opened
    assert api.run().state == "failure"


def test_an_earlier_acceptance_covers_only_what_that_person_submits():
    api = FakeGitHub()
    api.commit(BOB)
    alice = api.comment(ALICE, AGREED.individual)
    bob = api.comment(BOB, AGREED.individual, number=5, at="2027-01-01T00:00:00Z")
    api.verify(f"- @alice: {alice}", f"- @bob: {bob}")
    assert api.run().state == "failure"
    api.verify(f"- @alice: {alice}", f"- @bob: {api.comment(BOB, AGREED.individual)}", at="2027-01-13T00:00:00Z")
    assert api.run().state == "success"


@pytest.mark.parametrize("body, state", [
    ("/cla exempt {head} trivial: a typo", "success"), ("/cla exempt {head} sdk: only the samples in docs/PLUGINS.md", "success"),
    ("/cla exempt {head} separate-license: an MIT worker", "success"), ("/cla exempt {old} trivial: a typo", "pending"),
    ("/cla exempt {head} trivial: REASON", "failure"),
    ("/cla exempt {head} trivial:", "failure"), ("/cla exempt {head} because: I say so", "failure"), ("/cla exempt", "failure"),
    ("/cla exempt {head} trivial: a typo\nand a feature", "failure")])
def test_exemptions(body, state):
    api = FakeGitHub(BOT)
    api.comment(OWNER, body.format(head=HEAD, old=OLD))
    assert api.run().state == state


# --- reading everything, or nothing ---

@pytest.mark.parametrize("part", ["/files", "/commits", "/issues/7/comments", "/issues/comments/1"])
def test_an_unreadable_part_blocks(part):
    api = signed()
    api.broken = part
    assert api.run().state == "error"


@pytest.mark.parametrize("change", [
    lambda api: api.pull.update(changed_files=2), lambda api: api.pull.update(commits=2), lambda api: api.pull.update(commits=251),
    lambda api: api.commits[0].update(sha=OLD), lambda api: api.pull.update(user=None), lambda api: api.files.append({}),
    lambda api: api.repository.update(owner=OWNER | dict(type="Organization")),
    lambda api: api.commit(ALICE, message="Co-authored-by: a <9+alice@users.noreply.github.com>")])
def test_a_state_that_does_not_add_up_blocks(change):
    api = signed()
    change(api)
    assert api.run().state == "error"


def test_all_pages_are_read():
    api = FakeGitHub(files=[f"sdk/{i}.py" for i in range(200)])
    assert api.run().state == "success"
    api.files.append(dict(filename=STUDIO))
    assert api.run().state == "pending"
    for _ in range(150):
        api.comment(BOB, "hello")
    api.verify(f"- @alice: {api.comment(ALICE, AGREED.individual)}")
    assert api.run().state == "success"


def test_more_commits_than_github_lists():
    api = signed()
    for _ in range(gate.COMMIT_LIMIT):
        api.commit(ALICE)
    assert api.run().state == "error" and "250 commits" in api.run().text


def test_only_the_default_branch():
    api = signed()
    api.pull["base"]["ref"] = "next"
    assert api.run().state == "pending"


def test_a_push_during_the_check_is_not_passed():
    api = signed()
    api.on_get = lambda path: path.endswith("/comments/1") and api.pull["head"].update(sha=OLD)
    assert api.run().state == "pending"


def test_a_closed_pull_request_keeps_its_status():
    api = signed()
    api.pull["state"] = "closed"
    assert api.run() is None and api.statuses == []


def test_a_late_answer_about_the_previous_commit_is_asked_again():
    api = signed()
    api.pull["head"]["sha"], asked = OLD, []

    def arrive(path):
        asked.append(path)
        if len(asked) == 3:
            api.pull["head"]["sha"] = HEAD
    api.on_get = arrive
    assert api.run(expected=HEAD).state == "success"


def test_names_from_commits():
    api = FakeGitHub()
    api.commit(ALICE, committer=OWNER, message="x\n\nCo-authored-by: A <2+old-name@users.noreply.github.com>\nCo-authored-by: A <alice@example.org>\n"
               "Co-authored-by: B <bob@users.noreply.github.com>\nCo-authored-by: Bo`b\u202e|<b> <b@example.org>")
    found, owner_named = gate.people(api.get(f"/repos/{REPO}/pulls/7"), api.commits, OWNER)
    assert [p.key for p in found] == ["@alice", gate.git_person("", "b@example.org").key, "@bob"] and owner_named
    assert "`" not in found[1].label and "\u202e" not in found[1].label
    assert any("Anyone can type that name" in n for n in api.run().notes)


def test_an_organization_name_with_a_colon_can_be_covered():
    api = FakeGitHub(OWNER)
    api.commit(OWNER, message="x\n\nOn-behalf-of: A: not-a-rights-holder: fine <a@example.org>")
    line = re.search(r"- on-behalf-of:.*", "\n".join(api.run().notes))[0]
    api.verify(line)
    assert api.run().state == "failure"
    api.verify(line.replace("ACCEPTANCE COMMENT LINK", "not-a-rights-holder: a test name"), at="2027-01-13T00:00:00Z")
    assert api.run().state == "success"


def test_many_names_and_dead_links_need_few_requests():
    api, asked = FakeGitHub(), []
    api.commit(ALICE, message="\n".join(f"Co-authored-by: x <x{i}@users.noreply.github.com>" for i in range(500)))
    api.pull["body"] = " ".join(link(5, 1000 + i) for i in range(500))
    api.on_get = asked.append
    assert api.run().state == "pending" and len(asked) < 40


def test_a_hostile_commit_message_is_read_quickly():
    api = FakeGitHub()
    api.commit(ALICE, message="\n" * 50_000 + "co-authored-by:" + " " * 50_000 + "x" + "<" * 50_000 + "\n" + "co-authored-by: a <b" * 5_000)
    code = "import runpy,sys,json; m=runpy.run_path(sys.argv[1]); print(len(m['people'](*json.load(sys.stdin))[0]))"
    done = subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts/cla_gate.py")], text=True, capture_output=True, timeout=20,
                          input=json.dumps([api.pull, api.commits, OWNER]))
    assert done.returncode == 0, done.stderr


# --- the program and the workflow ---

@pytest.fixture
def server():
    """The stand-in behind HTTP. `fail` holds status codes to answer with first."""
    api, seen, fail = signed(), [], []

    class Handler(http.server.BaseHTTPRequestHandler):
        def answer(self, code, body=None, **headers):
            data = json.dumps(body).encode()
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen.append((self.path, self.headers["Authorization"]))
            if fail:
                return self.answer(fail.pop(0), Location="/elsewhere")
            try:
                self.answer(200, api.get(self.path))
            except gate.Missing:
                self.answer(404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            api.post(self.path, body)
            self.answer(201, body)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield SimpleNamespace(api=api, seen=seen, fail=fail, url=f"http://127.0.0.1:{web.server_port}")
        web.shutdown()


def program(server, tmp_path, number="7"):
    env = dict(GH_TOKEN="test-token", PR_NUMBER=number, EXPECTED_HEAD=HEAD, GITHUB_API_URL=server.url, GITHUB_SERVER_URL="https://github.com",
               GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="1", GITHUB_STEP_SUMMARY=str(tmp_path / "summary.md"), NO_PROXY="*")
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH")}
    return subprocess.run([sys.executable, "-I", str(ROOT / "scripts/cla_gate.py")], env=keep | env, capture_output=True, text=True, timeout=60)


def test_the_program_posts_the_status(server, tmp_path):
    server.fail.append(502)  # tried again
    done = program(server, tmp_path)
    assert done.returncode == 0 and done.stdout.startswith("kakapo/cla: success"), done.stderr + done.stdout
    assert server.api.statuses == ["pending", "success"]
    assert (tmp_path / "summary.md").read_text(encoding="utf-8").startswith("## kakapo/cla: success")
    assert "test-token" not in done.stdout + done.stderr


def test_the_program_does_not_follow_a_redirect_with_its_token(server, tmp_path):
    server.fail.append(301)
    assert program(server, tmp_path).returncode == 1
    assert server.api.statuses == [] and len(server.seen) == 1


def test_an_error_fails_the_run_and_a_wait_does_not(server, tmp_path):
    del server.api.comments[2]
    assert program(server, tmp_path).returncode == 0 and server.api.statuses[-1] == "pending"
    server.api.pull["changed_files"] = 5
    assert program(server, tmp_path).returncode == 1 and server.api.statuses[-1] == "error"
    assert program(server, tmp_path, "7; true").returncode == 1


def test_the_workflow_runs_only_the_default_branch():
    lines = [line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(lines)
    assert re.findall(r"^\s+ref: (.+)$", text, re.MULTILINE) == ["${{ github.event.repository.default_branch }}"]
    assert len(re.findall(r"\buses:", text)) == 1 and "persist-credentials: false" in text and "secrets." not in text
    assert re.findall(r"^\s+run: (.+)$", text, re.MULTILINE) == ["python3 -I scripts/cla_gate.py"]
    assert "pull_request:" not in text and "pull_request_target:" in text and "cancel-in-progress: false" in text
    assert re.search(r"^permissions: \{\}$", text, re.MULTILINE)
    assert re.findall(r"^\s+([a-z-]+): (read|write)$", text, re.MULTILINE) == [("contents", "read"), ("issues", "read"), ("pull-requests", "read"), ("statuses", "write")]


def test_workflows_share_no_name_with_the_status_and_pin_their_actions():
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(name:\s*)?['\"]?kakapo/cla['\"]?:?\s*$", text, re.MULTILINE), path
        for used in re.findall(r"\buses:\s*(\S+)", text):
            assert re.fullmatch(r"actions/[a-z-]+@[0-9a-f]{40}", used), f"{path.name}: {used}"


def test_owner_must_replace_the_example_reason():
    api = FakeGitHub(OWNER)
    api.commit(ALICE)
    api.verify("- @alice: not-a-rights-holder: REASON")
    assert api.run().state == "failure"


def test_quoting_the_agreement_does_not_count_as_acceptance():
    api = FakeGitHub()
    url = api.comment(ALICE, "> " + AGREED.individual)
    api.verify(f"- @alice: {url}")
    assert api.run().state == "failure"
