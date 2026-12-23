# The contribution rights check

Every pull request into the default branch needs the commit status `kakapo/cla`. It records that the maintainer
settled the rights in exactly the commit being merged. The terms are in the [Studio CLA](CLA.md) and the
[license map](LICENSING-SCOPE.md). This page is about the check. It does not change those terms.

| Pull request | What it needs |
| --- | --- |
| Only files the license map puts under Apache-2.0 | Nothing. It passes by itself |
| The maintainer's own work, from a branch of this repository, with no one else named in a commit | Nothing. It passes by itself |
| Studio work, or Studio and SDK work together | Acceptance by each rights holder, then the maintainer's verification |
| Trivial fixes, SDK samples inside Studio documents, separately licensed parts | The maintainer's exemption |

A new push, a rebase or **Update branch** makes a new commit, which needs a new decision. Contributors do not sign again.

## For contributors

1. Name every author, coauthor, employer with rights and outside source in the pull request.
2. Read the [Studio CLA](CLA.md) on the default branch.
3. Each rights holder posts one of its two acceptance statements, word for word, as a separate plain-text comment on the pull
   request from their own account. Omit the Markdown quote marker (`>`). Coauthors do this too. An organization's representative fills in its name.
4. If you accepted the same version in the same capacity in an earlier pull request, link that comment in the
   description instead. Use the comment's own link, which ends in `#issuecomment-` and a number.

Do not edit an acceptance afterwards. An edited one no longer counts, so post a new comment. Keep authorizations and
contact details private.

Open **Details** beside `kakapo/cla` to see what is missing.

## For the maintainer

Decide after the last push and after **Update branch**. Open **Details** beside `kakapo/cla`. The run's summary lists
the Studio and SDK files, everyone the commits name, and a suggested comment. Check each link and replace the placeholders before posting.

```text
/cla verify FULL_COMMIT_SHA
- @alice: https://github.com/OWNER/REPO/pull/12#issuecomment-111
- @bob: https://github.com/OWNER/REPO/pull/12#issuecomment-112
- org:Example Audio Ltd: https://github.com/OWNER/REPO/pull/12#issuecomment-112
- git:0123456789ab: not-a-rights-holder: a coding tool
Note: Bob showed the authorization privately on 2 March.
```

- Give everyone the summary lists a line. Add an `org:` line for each organization that holds rights. The check cannot
  discover employers, unnamed coauthors or copied material. Ask about them.
- `git:` followed by twelve characters stands for a commit address without a GitHub account. The summary shows the name beside it.
- `on-behalf-of:` comes from a commit message. It needs an organization's acceptance.
- `not-a-rights-holder:` and a reason is for tools and for people who wrote nothing in the pull request.
- An acceptance from an earlier pull request covers only the person or organization that submits this one.

When no acceptance is needed, post one line. Choose `trivial`, `sdk` or `separate-license` and explain the reason.

```text
/cla exempt FULL_COMMIT_SHA trivial: corrects two spelling mistakes
```

Only the last `/cla` decision counts, and only from the account that owns the repository. To take one back, post
`/cla revoke`. Do not edit a decision. Post it again.

**To check again**, post `/cla recheck`, or run the `cla` workflow from the Actions page with the pull request's number.
Every new, edited or deleted comment also starts a check.

| Status | Meaning |
| --- | --- |
| pending | Someone has to accept, or the maintainer has to decide about this commit |
| failure | The last decision does not hold: a person is left out, an acceptance was edited or deleted, or it was revoked |
| error | GitHub could not be read completely, or the pull request is over 250 commits or too many files. Check again or split it |

## How it stays safe

The check runs [`scripts/cla_gate.py`](../scripts/cla_gate.py) from the default branch, also for pull requests from
forks. It never downloads or runs their code. Its token can read the repository and write commit statuses. A change
to the check takes effect after it is merged, so read changes under `.github/` and to that script with care.

The status proves that the owner's account made a decision about a commit and that the linked statements existed,
unedited, at that time. It does not prove who holds the rights. Deleting an acceptance after the merge does not change
the merged commit's status. Save private receipts before merging. Recheck older links directly, since editing a
comment on a different PR does not trigger a run for the current one.

If the repository moves to an organization, the check blocks everything until the script names its maintainer. A new
CLA version takes effect with `docs/CLA.md`. Earlier acceptances then no longer pass.
