# The contribution rights check

Every pull request into `main` needs the check `license/cla`. [CLA Assistant](https://github.com/cla-assistant/cla-assistant),
a free service run by SAP, sets it. The terms are in the [Studio CLA](CLA.md) and the [license map](LICENSING-SCOPE.md).

## For contributors

1. Open your pull request. CLA Assistant comments with a link if you have not agreed yet.
2. Follow the link, sign in with GitHub, read the agreement and agree. The check turns green on all your open pull requests.
3. Name coauthors, employers with rights and outside sources in the pull request.

You agree once for each version of the agreement. If the check stays yellow, use the **recheck** link in the comment.
If the comment says a commit author is not a GitHub user, add that commit's email address to your GitHub account.

## For the maintainer

The check proves that the GitHub account behind each commit agreed to the current text. Before merging, look for what it cannot see:

- **Coauthors** named only in a `Co-authored-by` line. People can agree at <https://cla-assistant.io/xiaozealer/kakapo>.
  Coding tools hold no rights and need nothing.
- **Employers** with rights in the work. Their representative has to accept for the organization.
- **Copied material**, which needs its own license and notice.
- **Commits whose author has no GitHub account.** CLA Assistant then checks the committer instead.

SDK-only and trivial changes need no CLA, but CLA Assistant asks for one anyway. Agreeing does no harm, because the
agreement excludes SDK material. If someone prefers not to, confirm the scope and merge past the check as the owner.

The signatures are stored by CLA Assistant. Export them from its dashboard from time to time and keep the file private.

### Setup

1. Create a public gist with [`CLA.md`](CLA.md) as `CLA.md` and the form below as `metadata`.
2. Install the [CLA Assistant GitHub App](https://github.com/apps/cla-assistant) for this repository only.
3. On <https://cla-assistant.io>, link the repository to the gist and put `xiaozealer` on the allowlist.
4. Recheck the repository's pull requests once from the CLA Assistant dashboard. Linking alone does not reach the ones already open.
5. In the `main` ruleset, require `license/cla` from CLA Assistant, as in [`main.json`](../.github/rulesets/main.json).

```json
{
  "capacity": {
    "title": "I accept",
    "type": {"enum": ["On my own behalf", "As an authorized representative of an organization"]},
    "required": true
  },
  "organization": {
    "title": "Organization, if you represent one",
    "type": "string"
  }
}
```

Any edit to the gist is a new version, and everyone has to agree again. Change [`CLA.md`](CLA.md) and its version number
first, then copy it to the gist.

If CLA Assistant is down, the check stays yellow and the merge waits. Nothing in this repository can set it.
