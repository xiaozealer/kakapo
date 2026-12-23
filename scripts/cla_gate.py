#!/usr/bin/env python3
"""Decide the `kakapo/cla` commit status of a pull request (.github/workflows/cla.yml; docs/CONTRIBUTION_RIGHTS.md).

This runs from the default branch with a token that can write commit statuses. It reads the pull request through the
GitHub API as data. It never checks out or runs anything from it. It uses only the standard library.

Every run starts from nothing: it marks the head commit pending, reads the current state, and decides again. Whatever
it cannot read or does not recognise blocks the merge. A person decides who holds rights; this checks that the
repository owner did so for this exact commit, and that each acceptance they point to is real."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CONTEXT = "kakapo/cla"
WEB_FLOW = 19864447  # GitHub's own committer for commits made on the website
COMMIT_LIMIT = 250  # the most commits the API lists for a pull request

# The Apache-2.0 paths of docs/LICENSING-SCOPE.md. SDK samples inside Studio documents are not listed: the owner exempts
# those by hand. Every other path is Studio's.
SDK_PATHS = re.compile(r"""sdk/.+
    | src/kakapo/plugins/[^/]+/_vs_worker\.py
    | src/kakapo/runtime/manifest_rules\.py
    | src/kakapo/ops/[^/]+\.json
    | src/kakapo/tts/degree\.py""", re.VERBOSE)

TRAILERS = ("co-authored-by", "co-developed-by", "on-behalf-of")
NOREPLY = re.compile(r"(?:(\d+)\+)?([a-z0-9-]+(?:\[bot\])?)@users\.noreply\.github\.com", re.IGNORECASE)
VERIFY = re.compile(r"/cla verify ([0-9a-f]{40})")
EXEMPT = re.compile(r"/cla exempt ([0-9a-f]{40}) (trivial|sdk|separate-license): (\S.{2,})")
COVER = re.compile(r"- (@\S+|git:[0-9a-f]{12}|org:.+?|on-behalf-of:.+?): (https://\S+|not-a-rights-holder: \S.{2,})")
PLACEHOLDER = "[organization name]"


class GateError(Exception):
    """The state could not be read completely. The merge stays blocked."""


class Missing(GateError):
    """The API has no such object."""


class Refused(Exception):
    """The owner's decision cannot be used as it stands."""


@dataclass
class Result:
    state: str  # success, pending (someone has to act), failure (a decision that does not hold), error
    text: str  # the status description, one line
    notes: list[str] = field(default_factory=list)  # Markdown for the run's summary


@dataclass
class Person:
    # @login; git:<digest> for an address GitHub knows no account for; org:<name>, which the owner adds; or
    # on-behalf-of:<name> from a commit, whose organization may accept under its full name
    key: str
    label: str = ""
    id: int | None = None


@dataclass(frozen=True)
class Agreement:
    version: str
    individual: str
    organization: str

    def accepted_as(self, body: str) -> str | None:
        """Return an empty string for individuals, the organization name for representatives, or None."""
        said = squash(body)  # Quoting a statement is different from making it.
        if said == self.individual:
            return ""
        before, after = self.organization.split(PLACEHOLDER)
        if said.startswith(before) and said.endswith(after) and len(said) > len(before) + len(after):
            name = said[len(before):-len(after)].strip()
            if 2 <= len(name) <= 200 and not re.search(r"[\[\]<>]", name) and name.casefold() != "organization name":
                return name
        return None


def squash(text: str) -> str:
    return " ".join((text or "").split())


def plain(text: str, limit: int = 120) -> str:
    """Someone else's text, safe on one line of a log, a table or a code block."""
    return "".join(c for c in squash(str(text)) if c.isprintable() and c not in "`<>|")[:limit]


def read_agreement(text: str) -> Agreement:
    """The version and the two statements of docs/CLA.md, so that the agreement itself is the only copy of them."""
    version = re.search(r"^\*\*Version (\d+\.\d+)\b", text, re.MULTILINE)
    said = [squash(s) for s in re.findall(r"^> (I agree to the Kakapo Studio Contributor License Agreement .+)$", text, re.MULTILINE)]
    mine = [s for s in said if PLACEHOLDER not in s]
    theirs = [s for s in said if s.count(PLACEHOLDER) == 1]
    if not version or len(said) != 2 or len(mine) != 1 or len(theirs) != 1 or any(f" v{version[1]} " not in s for s in said):
        raise GateError("docs/CLA.md does not have one version and its two acceptance statements")
    return Agreement(version[1], mine[0], theirs[0])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect would take the token along
        return None


class GitHub:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token
        self.open = urllib.request.build_opener(NoRedirect).open

    def call(self, method: str, path: str, body=None):
        request = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json", "User-Agent": "kakapo-cla-gate"})
        for attempt in range(4):
            try:
                with self.open(request, timeout=20) as answer:
                    return json.load(answer)
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    raise Missing(f"{method} {path}: HTTP {e.code}") from None
                if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise GateError(f"{method} {path}: HTTP {e.code}") from None
            except (OSError, ValueError) as e:
                if attempt == 3:
                    raise GateError(f"{method} {path}: {type(e).__name__}") from None
            time.sleep(2 ** attempt)

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, body):
        return self.call("POST", path, body)


def pages(api, path: str) -> list:
    found = []
    for page in range(1, 51):
        part = api.get(f"{path}?per_page=100&page={page}")
        if not isinstance(part, list):
            raise GateError(f"{path}: not a list")
        found += part
        if len(part) < 100:
            return found
    raise GateError(f"{path}: too long to read")


def studio_paths(files: list) -> tuple[list[str], list[str]]:
    """The Studio and the SDK paths of a change. A rename counts under both of its names."""
    paths = sorted({name for f in files for name in (f["filename"], f.get("previous_filename")) if name})
    return [p for p in paths if not SDK_PATHS.fullmatch(p)], [p for p in paths if SDK_PATHS.fullmatch(p)]


def git_person(name: str, email: str) -> Person:
    digest = hashlib.sha256((email or name or "").strip().casefold().encode()).hexdigest()[:12]
    return Person("git:" + digest, plain(name) or "no name")


def trailers(message: str):
    """(kind, name, email) of each line of a commit message that names another party."""
    for line in message.splitlines():
        kind, colon, value = line.strip().partition(":")
        if colon and kind.strip().casefold() in TRAILERS:
            name, opened, email = value.strip().removesuffix(">").rpartition("<")
            yield kind.strip().casefold(), *((name.strip(), email.strip()) if opened else (value.strip(), ""))


def people(pull: dict, commits: list, owner: dict) -> tuple[list[Person], bool]:
    """Everyone the pull request names, the owner left out, and whether any commit names the owner. Commit metadata is
    whatever its author typed, so it can only add people to account for. It never shows that someone agreed."""
    found: dict[str, Person] = {}
    owner_named = False

    def add(person: Person):
        nonlocal owner_named
        if person.id == owner["id"]:
            owner_named = True
            return
        if person.id is not None and any(p.id == person.id for p in found.values()):
            return  # the same account, perhaps under an earlier name
        known = found.setdefault(person.key.casefold(), person)
        if person.id is not None and known.id != person.id:
            raise GateError(f"{plain(person.key, 40)} stands for two accounts")

    def account(user: dict) -> Person:
        return Person("@" + user["login"], id=user["id"])

    if not (pull.get("user") or {}).get("id"):
        raise GateError("the pull request's author has no account")
    if pull["user"]["id"] != owner["id"]:
        add(account(pull["user"]))
    accounts = {}  # the accounts GitHub itself gives for the addresses in these commits
    for c in commits:
        for role in ("author", "committer"):
            user, typed = c.get(role) or {}, c["commit"].get(role) or {}
            if user.get("id"):
                if typed.get("email"):
                    accounts[typed["email"].casefold()] = account(user)
                if role == "author" or user["id"] != WEB_FLOW:
                    add(account(user))
            else:
                add(git_person(typed.get("name", ""), typed.get("email", "")))
    replies = []
    for c in commits:
        for kind, name, email in trailers(c["commit"].get("message") or ""):
            if kind == "on-behalf-of":
                add(Person("on-behalf-of:" + (squash(plain(name.replace(":", " "), 80).lstrip("@")) or "unnamed")))  # a colon ends a name in a verification
            elif email.casefold() in accounts:
                add(accounts[email.casefold()])
            elif reply := NOREPLY.fullmatch(email):
                replies.append((reply[1], reply[2]))
            else:
                add(git_person(name, email))
    for number, login in sorted(replies, key=lambda r: not r[0]):  # the ones with an account's number first
        if number:
            add(Person("@" + login, id=int(number)))
        elif login.casefold() == owner["login"].casefold():
            owner_named = True
        else:
            add(Person("@" + login))
    return list(found.values()), owner_named


def untouched(comment: dict) -> str | None:
    """Why a comment is not the plain, unedited word of the person whose name is on it."""
    if (comment.get("user") or {}).get("type") != "User":
        return "was not posted by a person's account"
    if comment.get("performed_via_github_app"):
        return "was posted through an app"
    if not comment.get("created_at") or comment["created_at"] != comment.get("updated_at"):
        return "was edited; post a new comment instead"
    return None


class Gate:
    def __init__(self, api, repo: str, number: int, agreement: Agreement, server: str = "https://github.com"):
        self.api, self.repo, self.number, self.agreement = api, repo, number, agreement
        self.seen: dict[str, dict | None] = {}  # comments read so far, by id; None for one that is gone
        self.link = re.compile(re.escape(f"{server}/{repo}/pull/") + r"(\d+)#issuecomment-(\d+)", re.IGNORECASE)

    def evaluate(self, pull: dict) -> Result:
        base = f"/repos/{self.repo}"
        repository = self.api.get(base)
        owner = repository["owner"]
        if owner.get("type") != "User":
            raise GateError("the repository belongs to an organization; name its CLA maintainer in scripts/cla_gate.py first")
        if pull["base"]["repo"]["id"] != repository["id"] or pull["base"]["ref"] != repository["default_branch"]:
            return Result("pending", f"Only pull requests into {repository['default_branch']} can pass")
        files = pages(self.api, f"{base}/pulls/{self.number}/files")
        if not files or len(files) != pull["changed_files"]:
            raise GateError(f"read {len(files)} of {pull['changed_files']} changed files; split the pull request if it is very large")
        if pull["commits"] > COMMIT_LIMIT:
            raise GateError(f"more than {COMMIT_LIMIT} commits; squash or split the pull request")
        commits = pages(self.api, f"{base}/pulls/{self.number}/commits")
        head = pull["head"]["sha"]
        if len(commits) != pull["commits"] or head not in {c["sha"] for c in commits}:
            raise GateError("the commit list does not match the pull request")
        studio, sdk = studio_paths(files)
        if not studio:
            return Result("success", "SDK only: Apache-2.0, no CLA needed", self.show_paths(studio, sdk))

        named, owner_named = people(pull, commits, owner)
        by_owner = pull["user"]["id"] == owner["id"]
        same_repo = (pull["head"].get("repo") or {}).get("id") == repository["id"]
        if by_owner and same_repo and not named:
            return Result("success", "The maintainer's own work", self.show_paths(studio, sdk))

        comments = pages(self.api, f"{base}/issues/{self.number}/comments")
        notes = self.show_paths(studio, sdk)
        if owner_named and not by_owner:
            notes.append("**Check:** some commits name the repository owner. Anyone can type that name into a commit.")
        decision = self.latest_decision(comments, owner)
        try:
            if decision:
                done = self.apply(decision, pull, named, by_owner)
                if done:
                    done.notes = notes + done.notes
                    return done
        except Refused as e:
            return Result("failure", str(e), notes + self.guide(pull, comments, named)[1])
        waiting, guide = self.guide(pull, comments, named)
        if waiting:
            text = "Needs a CLA acceptance or the maintainer's decision: " + ", ".join(waiting)
        elif decision:
            text = f"The maintainer's last decision is for another commit; {head[:7]} needs a new one"
        else:
            text = f"Waiting for the maintainer to verify the rights in {head[:7]}"
        return Result("pending", text, notes + guide)

    def show_paths(self, studio: list[str], sdk: list[str]) -> list[str]:
        notes = []
        for title, paths in (("Studio (AGPL-3.0-only, CLA)", studio), ("SDK (Apache-2.0, no CLA)", sdk)):
            if paths:
                more = f"\n- and {len(paths) - 30} more" if len(paths) > 30 else ""
                notes.append(f"**{title}: {len(paths)}**\n\n" + "\n".join(f"- `{plain(p, 200)}`" for p in paths[:30]) + more)
        return notes

    def latest_decision(self, comments: list, owner: dict) -> dict | None:
        mine = [c for c in comments if (c.get("user") or {}).get("id") == owner["id"]
                and re.match(r"/cla(?!\s+recheck\b)(\s|$)", (c.get("body") or "").strip())]
        return max(mine, key=lambda c: (c["created_at"], c["id"]), default=None)

    def apply(self, comment: dict, pull: dict, named: list[Person], by_owner: bool) -> Result | None:
        """The owner's last decision applied to this head. None when it is about another commit."""
        if why := untouched(comment):
            raise Refused(f"The maintainer's last /cla comment {why}")
        lines = [line.strip() for line in comment["body"].strip().splitlines() if line.strip()]
        head = pull["head"]["sha"]
        if lines == ["/cla revoke"]:
            raise Refused("The maintainer withdrew the last decision")
        if (exempt := EXEMPT.fullmatch(lines[0])) and len(lines) == 1:
            if exempt[1] != head:
                return None
            if exempt[3].casefold() == "reason":
                raise Refused("Replace the example reason with a specific explanation")
            return Result("success", f"Exempt ({exempt[2]}) for {head[:7]}", [f"Exempted as **{exempt[2]}**: {plain(exempt[3], 400)}\n\n{comment['html_url']}"])
        verify = VERIFY.fullmatch(lines[0])
        if not verify:
            raise Refused("The maintainer's last /cla comment is not a command this gate knows")
        if verify[1] != head:
            return None

        covered: dict[str, list[str]] = {}
        for line in lines[1:]:
            if line.casefold().startswith("note:"):
                continue
            cover = COVER.fullmatch(line)
            if not cover:
                raise Refused(f"Cannot read this line of the verification: {plain(line, 60)}")
            covered.setdefault(squash(cover[1]).casefold(), []).append(cover[2])
        known = {p.key.casefold(): p for p in named}
        if absent := [p.key for key, p in known.items() if key not in covered]:
            raise Refused("The verification leaves out " + ", ".join(plain(k, 40) for k in absent))
        record, accepted = [], 0
        for key, evidence in covered.items():
            person = known.get(key) or Person(key)
            for item in evidence:
                if item.casefold() == "not-a-rights-holder: reason":
                    raise Refused("Explain why the named party holds no rights in this submission")
                if item.startswith("not-a-rights-holder: "):
                    record.append(f"- `{plain(person.key)}`: {plain(item, 300)}")
                    continue
                capacity = self.check_acceptance(item, person, pull, comment)
                accepted += 1
                record.append(f"- `{plain(person.key)}`: CLA v{self.agreement.version}, {capacity}, {item}")
        if not accepted and not by_owner:
            raise Refused("The verification names no acceptance; use /cla exempt if none is needed")
        return Result("success", f"CLA v{self.agreement.version} verified for {head[:7]}", ["**Verified**\n\n" + "\n".join(record) + f"\n\n{comment['html_url']}"])

    def check_acceptance(self, url: str, person: Person, pull: dict, decision: dict | None) -> str:
        """The capacity in which an acceptance covers a person, or Refused with the reason it does not."""
        link = self.link.fullmatch(url)
        if not link:
            raise Refused(f"Not a pull request comment of this repository: {plain(url, 60)}")
        where, name = int(link[1]), f"The acceptance for {plain(person.key, 40)}"
        if link[2] not in self.seen:
            try:
                self.seen[link[2]] = self.api.get(f"/repos/{self.repo}/issues/comments/{link[2]}")
            except Missing:
                self.seen[link[2]] = None
        comment = self.seen[link[2]]
        if comment is None:
            raise Refused(f"{name} no longer exists")
        if not self.link.fullmatch(comment["html_url"]) or not comment["issue_url"].casefold().endswith(f"/repos/{self.repo}/issues/{where}".casefold()):
            raise Refused(f"{name} is not on pull request {where}")
        if why := untouched(comment):
            raise Refused(f"{name} {why}")
        organization = self.agreement.accepted_as(comment["body"])
        if organization is None:
            raise Refused(f"{name} is not the exact statement of CLA v{self.agreement.version}")
        if decision and comment["created_at"] > decision["created_at"]:
            raise Refused(f"{name} is newer than the verification")
        user = comment["user"]
        if person.key.casefold().startswith("org:") and squash(organization).casefold() != squash(person.key[4:]).casefold():
            raise Refused(f"{name} does not name that organization")
        if person.key.casefold().startswith("on-behalf-of:") and not organization:
            raise Refused(f"{name} is not an organization's acceptance")
        same = user["id"] == person.id if person.id is not None else user["login"].casefold() == person.key[1:].casefold()
        if person.key.startswith("@") and not organization and not same:
            raise Refused(f"{name} was posted by someone else on their own behalf")
        if where != self.number:
            # The agreement reaches the pull request it was accepted in and later ones the same party submits.
            if comment["created_at"] >= pull["created_at"]:
                raise Refused(f"{name} is on another pull request and newer than this one; accept here")
            if not organization and user["id"] != pull["user"]["id"]:
                raise Refused(f"{name} covers that person's own pull requests; they need to accept here")
        return f"for `{plain(organization)}`" if organization else "individual"

    def guide(self, pull: dict, comments: list, named: list[Person]) -> tuple[list[str], list[str]]:
        """Who still has to accept, and a verification for the owner to check and post. Suggested links are ones that
        would hold: comments here, and links to earlier ones that the author gave."""
        texts = [pull.get("body") or ""] + [c.get("body") or "" for c in comments if (c.get("user") or {}).get("id") == pull["user"]["id"]]
        links = [c["html_url"] for c in comments if self.agreement.accepted_as(c.get("body")) is not None]
        links += [m[0] for text in texts for m in self.link.finditer(text)]
        links = list(dict.fromkeys(links))[:20]
        waiting, lines = [], []
        for person in named:
            found = None
            for url in links if person.key.startswith("@") else ():
                try:
                    # Whether an organization's acceptance covers someone is for the owner to find out.
                    if self.check_acceptance(url, person, pull, None) == "individual":
                        found = url
                        break
                except Refused:
                    continue
            if not found:
                waiting.append(plain(person.key, 40))
            lines.append(f"- {plain(person.key)}: {found or 'ACCEPTANCE COMMENT LINK'}")
        names = [f"- `{plain(p.key)}`: `{p.label}`" for p in named if p.key.startswith("git:")]
        sha = pull["head"]["sha"]
        notes = [
            "**To accept:** each rights holder posts one of these as a separate comment on the pull request. Read "
            f"docs/CLA.md on the default branch first.\n\n```text\n{self.agreement.individual}\n```\n\n```text\n{self.agreement.organization}\n```",
            "**For the maintainer:** check authors, coauthors, employers and sources, then post one of these. Add a line "
            "`- org:NAME: LINK` for each organization that holds rights. Replace a link with `not-a-rights-holder: REASON` "
            "for a tool or someone who wrote nothing.\n\n"
            f"```text\n/cla verify {sha}\n" + "\n".join(lines) + f"\n```\n\n```text\n/cla exempt {sha} trivial: REASON\n```"]
        if names:
            notes.append("**Commit addresses with no GitHub account**\n\n" + "\n".join(names))
        return waiting, notes


def fingerprint(pull: dict) -> tuple:
    return (pull["state"], pull["head"]["sha"], pull["base"]["ref"], pull["base"]["sha"], pull["commits"], pull["changed_files"], (pull.get("user") or {}).get("id"))


def run(api, repo: str, number: int, agreement_text: str, run_url: str, expected: str = "", server: str = "https://github.com", wait=time.sleep) -> Result | None:
    """Post the status of one pull request. None when it is closed, whose status is left as it is."""
    path = f"/repos/{repo}/pulls/{number}"
    pull = api.get(path)
    for _ in range(3):  # just after a push the API may still answer with the previous commit
        if not expected or pull["head"]["sha"] == expected:
            break
        wait(3)
        pull = api.get(path)
    if pull["state"] != "open":
        return None
    head = pull["head"]["sha"]

    def post(state: str, text: str):
        api.post(f"/repos/{repo}/statuses/{head}", dict(state=state, context=CONTEXT, description=plain(text, 140), target_url=run_url))

    post("pending", "Checking contribution rights")
    try:
        result = Gate(api, repo, number, read_agreement(agreement_text), server).evaluate(pull)
        if fingerprint(api.get(path)) != fingerprint(pull):
            result = Result("pending", "The pull request changed during the check; comment /cla recheck")
    except GateError as e:
        result = Result("error", f"Could not check: {e}")
    except Exception as e:  # an answer of an unexpected shape
        result = Result("error", f"Could not check: {type(e).__name__}")
    post(result.state, result.text)
    return result


def main() -> int:
    env = os.environ
    if not re.fullmatch(r"[1-9]\d{0,9}", env.get("PR_NUMBER", "")):
        print("kakapo/cla: PR_NUMBER is not a pull request number")
        return 1
    server, repo = env["GITHUB_SERVER_URL"], env["GITHUB_REPOSITORY"]
    text = (Path(__file__).resolve().parents[1] / "docs" / "CLA.md").read_text(encoding="utf-8")
    try:
        result = run(GitHub(env["GITHUB_API_URL"], env["GH_TOKEN"]), repo, int(env["PR_NUMBER"]), text,
                     f"{server}/{repo}/actions/runs/{env['GITHUB_RUN_ID']}", env.get("EXPECTED_HEAD", ""), server)
    except GateError as e:
        print("kakapo/cla: " + plain(e, 300))
        return 1
    if result is None:
        print("kakapo/cla: the pull request is closed")
        return 0
    print(f"kakapo/cla: {result.state}: {plain(result.text, 300)}")
    if summary := env.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n\n".join([f"## {CONTEXT}: {result.state}", plain(result.text, 300), *result.notes]) + "\n")
    return 1 if result.state == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
