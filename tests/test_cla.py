"""The CLA comment and check (.github/scripts/cla.py, .github/workflows/cla.yml) against a stand-in for GitHub's API."""
import re
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
cla = SimpleNamespace(**runpy.run_path(str(ROOT / ".github/scripts/cla.py")))
CLA = (ROOT / "docs/CLA.md").read_text(encoding="utf-8")
SAID, FOR_ORG = cla.statements(CLA)
OWNER = dict(login="xiaozealer", id=cla.OWNER_ID, type="User")
ALICE, BOB = dict(login="alice", id=2, type="User"), dict(login="bob", id=3, type="User")
CLAUDE, DEPENDABOT = dict(login="claude", id=81847, type="User"), dict(login="dependabot[bot]", id=5, type="Bot")
ROBOT = dict(login="github-actions[bot]", id=6, type="Bot")
HEAD = "a" * 40
REPO = "xiaozealer/kakapo"


class FakeGitHub:
    def __init__(self):
        self.pulls, self.files, self.commits, self.comments = {}, {}, {}, {}
        self.statuses, self.next = [], 100

    def open(self, number, user=ALICE, authors=None, files=("src/kakapo/cli.py",), **change):
        authors = [user] if authors is None else authors
        self.files[number] = [{"filename": f} for f in files]
        self.commits[number] = [{"sha": HEAD if i == len(authors) - 1 else f"{i:040}", "author": a if a and "id" in a else None,
                                 "commit": {"author": {"name": (a or {}).get("name", "x")}}} for i, a in enumerate(authors)]
        self.comments[number] = []
        self.pulls[number] = dict(number=number, state="open", user=user, commits=len(authors), changed_files=len(files), head={"sha": HEAD},
                                  base={"ref": "main", "sha": "b" * 40, "repo": {"owner": {"id": cla.OWNER_ID}}}) | change

    def say(self, number, user, body, **change):
        self.next += 1
        self.comments[number].append(dict(id=self.next, user=user, body=body, created_at="t1", updated_at="t1") | change)

    def get(self, path):
        path, _, query = path.partition("?")
        if "page=" in query and "page=1" not in query.split("&"):
            return []
        part = path.removeprefix(f"/repos/{REPO}/").split("/")
        if part == ["pulls"]:
            return [p for p in self.pulls.values() if p["state"] == "open"]
        if part == ["issues"]:
            login = re.search(r"creator=([^&]+)", query)[1]
            return [dict(number=n, user=p["user"], comments=len(self.comments[n]), pull_request={}) | {"pull_request": {"url": "x"}}
                    for n, p in self.pulls.items() if p["user"]["login"] == login]
        number = int(part[1])
        return self.pulls[number] if len(part) == 2 else dict(files=self.files, commits=self.commits, comments=self.comments)[part[2]][number]

    def post(self, path, body):
        if "/statuses/" in path:
            assert path.endswith(HEAD) and body["context"] == "kakapo/cla" and len(body["description"]) <= 140
            self.statuses.append((body["state"], body["description"]))
        else:
            self.say(int(path.split("/")[-2]), ROBOT, body["body"])

    def call(self, method, path, body):
        assert method == "PATCH"
        found, = [c for cs in self.comments.values() for c in cs if c["id"] == int(path.rpartition("/")[2])]
        found.update(body, updated_at="t2")

    def robot(self, number):
        return [c["body"] for c in self.comments[number] if c["user"] is ROBOT]


@pytest.fixture
def api():
    return FakeGitHub()


def check(api, number=7, **more):
    state = cla.check(api, REPO, number, CLA, "https://example.org/run", wait=lambda s: None, **more)
    if state:
        assert api.statuses[0][0] == "pending" and api.statuses[-1][0] == state
    return state


def test_the_bot_asks_once_and_the_reply_passes(api):
    api.open(7)
    assert check(api) == "pending" and check(api) == "pending"
    asked, = api.robot(7)
    assert f"```text\n{SAID}\n```" in asked and "- ⏳ @alice" in asked and "docs/CLA.md" in asked
    api.say(7, ALICE, SAID)
    assert check(api) == "success"
    done, = api.robot(7)  # the same comment, updated
    assert "✅ Everyone has agreed" in done and "⏳" not in done


@pytest.mark.parametrize("user, body, change", [
    (BOB, SAID, {}), (ALICE, "> " + SAID, {}), (ALICE, SAID + " but not really", {}), (ALICE, "I agree", {}),
    (ALICE, SAID, {"updated_at": "t2"}), (ALICE, SAID, {"performed_via_github_app": {"id": 1}}),
    (ALICE, SAID.replace("v2", "v1"), {}), (ALICE, FOR_ORG, {}), (ROBOT, SAID, {}), (None, SAID, {}),
])
def test_what_does_not_count_as_agreeing(api, user, body, change):
    api.open(7)
    api.say(7, user, body, **change)
    assert check(api) == "pending"


@pytest.mark.parametrize("body", [SAID, SAID.lower() + ".", "\n " + SAID.replace(" and ", "  and\n"), FOR_ORG.replace("[organization name]", "Example Audio Ltd.")])
def test_harmless_differences_count(api, body):
    api.open(7)
    api.say(7, ALICE, body)
    assert check(api) == "success"


def test_every_commit_author_has_to_agree(api):
    api.open(7, ALICE, [ALICE, BOB, CLAUDE, DEPENDABOT, OWNER])
    api.say(7, ALICE, SAID)
    assert check(api) == "pending" and "@bob" in api.statuses[-1][1] and "@alice" not in api.statuses[-1][1]
    text, = api.robot(7)
    assert "- ✅ @alice\n- ⏳ @bob" in text and "claude" not in text and "dependabot" not in text
    api.say(7, BOB, SAID)
    assert check(api) == "success"


def test_the_one_who_opens_it_has_to_agree_even_without_a_commit(api):
    api.open(7, ALICE, [CLAUDE])
    assert check(api) == "pending" and "@alice" in api.statuses[-1][1]


def test_an_address_without_an_account_waits_and_cannot_inject_markdown(api):
    api.open(7, ALICE, [{"name": "Eve](https://evil) @everyone <b>"}])
    api.say(7, ALICE, SAID)
    assert check(api) == "pending"
    text, = api.robot(7)
    line, = [x for x in text.splitlines() if "❓" in x]
    assert not re.search(r"[@<>\[\]()]", line) and "```" not in text


@pytest.mark.parametrize("user, authors, files", [
    (OWNER, [OWNER], ["src/kakapo/cli.py"]), (OWNER, [OWNER, CLAUDE], ["src/kakapo/cli.py"]), (DEPENDABOT, [DEPENDABOT], ["pyproject.toml"]),
    (ALICE, [ALICE], ["sdk/README.md", "src/kakapo/ops/trim.json"]),
])
def test_what_passes_without_a_comment(api, user, authors, files):
    api.open(7, user, authors, files)
    assert check(api) == "success" and api.comments[7] == []


def test_a_rename_out_of_studio_is_not_sdk_only(api):
    api.open(7, files=["sdk/new.py"])
    api.files[7][0]["previous_filename"] = "src/kakapo/old.py"
    assert check(api) == "pending"


def test_an_earlier_agreement_is_remembered_for_their_own_pull_requests(api):
    api.open(5, ALICE, state="closed")
    api.say(5, ALICE, SAID)
    api.say(5, BOB, SAID)
    api.open(7)
    assert check(api) == "success" and api.comments[7] == []
    api.open(8, BOB)
    assert check(api, 8) == "pending"
    api.comments[5].pop(0)
    assert check(api) == "pending"


@pytest.mark.parametrize("change", [{"changed_files": 9}, {"commits": 9}, {"commits": 251}, {"head": {"sha": "c" * 40}},
                                    {"base": {"ref": "main", "sha": "b" * 40, "repo": {"owner": {"id": 1}}}}])
def test_what_cannot_be_read_blocks(api, change, monkeypatch):
    api.open(7, **change)
    api.say(7, ALICE, SAID)
    monkeypatch.setattr(FakeGitHub, "post", lambda self, path, body: self.statuses.append((body["state"], body["description"])))
    assert check(api) == "error"


def test_closed_and_other_branches_are_left_alone(api):
    api.open(7, state="closed")
    api.open(8, base={"ref": "feature"})
    assert check(api) is None and check(api, 8) is None and api.statuses == []


def test_a_push_during_the_check_is_not_passed(api):
    api.open(7)
    api.say(7, ALICE, SAID)
    real, reads = api.get, []

    def get(path):
        reads.append(path)
        pull = real(path)
        return dict(pull, head={"sha": "c" * 40}) if path.endswith("/pulls/7") and len(reads) > 1 else pull
    api.get = get
    assert check(api) == "pending"


def test_one_agreement_turns_all_their_open_pull_requests_green(api, monkeypatch):
    for number, user in ((7, ALICE), (8, ALICE), (9, BOB)):
        api.open(number, user)
    api.say(7, ALICE, SAID)
    env = dict(PR_NUMBER="7", COMMENTER_ID="2", GH_TOKEN="t", GITHUB_API_URL="u", GITHUB_SERVER_URL="https://github.com", GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="1")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("EXPECTED_HEAD", raising=False)
    monkeypatch.setitem(cla.helpers, "GitHub", lambda url, token: api)
    assert cla.main() == 0
    assert [s for s, _ in api.statuses] == ["pending", "success"] * 2 and api.comments[9] == []
    monkeypatch.setenv("PR_NUMBER", "7; true")
    assert cla.main() == 1


@pytest.mark.parametrize("broken", ["", CLA.replace("**Version 2", "**Version 3"), CLA.replace("> I have", "I have"), CLA.replace("[organization name]", "them")])
def test_an_unclear_agreement_is_refused(broken):
    with pytest.raises(cla.GitHubError):
        cla.statements(broken)


def test_the_workflow_runs_only_the_default_branch():
    doc = yaml.load((ROOT / ".github/workflows/cla.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert doc["permissions"] == {} and "pull_request" not in doc["on"]
    job, = doc["jobs"].values()
    checkout, run = job["steps"]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert set(checkout["with"]["sparse-checkout"].split()) == {"/.github/scripts/cla.py", "/.github/scripts/github_api.py", "/docs/CLA.md"}
    assert run["run"] == "python3 -I .github/scripts/cla.py" and "secrets." not in str(doc)
