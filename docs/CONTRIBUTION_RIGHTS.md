# The contribution rights check

Every pull request into `main` needs the check `kakapo/cla`. It passes once the person who opened the pull request and every
commit author have agreed to the [Studio CLA](CLA.md). The [license map](LICENSING-SCOPE.md) says what that agreement covers.

## For contributors

1. Open your pull request. If you have not agreed yet, a bot comments with a sentence to post.
2. Read the [CLA](CLA.md), then post that sentence as a new comment. The check turns green on all your open pull requests.
3. Name coauthors, employers with rights and outside sources in the pull request.

You agree once for each version of the agreement. Do not edit or delete your comment, because it is the record. If you
did, post a new one. If the bot says a commit's email address belongs to no GitHub account, add that address to yours.

## For the maintainer

There is nothing to do for an ordinary pull request. Before merging, look for what the check cannot see:

- **Coauthors** named only in a `Co-authored-by` line. Ask them to post the sentence on the pull request.
  Coding tools hold no rights and need nothing.
- **Employers** with rights in the work. Their representative has to agree for the organization.
- **Copied material**, which needs its own license and notice.

These pass by themselves: your own work, changes only to files the license map puts under Apache-2.0, apps such as
dependabot, and commits by the coding tools listed in [`cla.py`](../.github/scripts/cla.py). For a trivial fix by someone who prefers
not to agree, merge past the check as the owner.

To check again, run **Actions → cla → Run workflow** on main with the pull request's number. Any comment also starts a check.

A new agreement version needs a new number in [`CLA.md`](CLA.md), in its heading and in both sentences. Everyone is then asked again.

## How it stays safe

The workflow runs [`cla.py`](../.github/scripts/cla.py) from `main`, also for pull requests from forks, and never downloads or runs
their code. Its token can read the repository, comment on pull requests and set statuses. What it cannot read blocks the merge.
An agreement counts only if it is the exact sentence, unedited, from that person's own account. On later pull requests it is found again
on the earlier ones they opened. If the repository moves to another account, the check blocks everything until `cla.py` names the new owner.
