# Contributing to Kakapo

Thank you for looking. Bug reports, fixes, documentation and plugins for new models are all welcome.

Substantive Studio contributions require the [Studio CLA](../docs/CLA.md). You keep your copyright
and allow the maintainer to offer other editions under commercial terms. SDK-only contributions
use Apache-2.0 without a CLA. See [Contribution terms](#contribution-terms) below.

## Review before merge

Pull requests opened by anyone other than @xiaozealer require that account’s GitHub **Approve** review
on the latest commit. New commits require a fresh approval. The owner’s own pull requests skip this
review only. CI applies to everyone, including the owner.

The required `kakapo/owner-review` check reads GitHub reviews from the protected branch. If a review
event is delayed, the maintainer can run **Actions → Owner review → Run workflow** on main with the PR number.

## A new model is a plugin

A model does not have to live in this repository. A plugin is a folder with a manifest (`plugin.toml`) and a worker
program that the studio starts in the model's own Python environment. Independent SDK workers communicate over standard input and output. Start from
`sdk/template`, follow [docs/PLUGINS.md](../docs/PLUGINS.md), and run the conformance kit until it passes. A plugin can
be published in your own repository and added to a studio with `kakapo plugins add`.

A plugin proposed for this repository also needs:

- the licence of the plugin's code (`LICENSE`) and the licence text of the model's weights (`MODEL_LICENSE`);
- the licence facts in the manifest, with the page they were read from ([docs/LICENSING.md](../docs/LICENSING.md)).
  Leave `verified = false`: a maintainer sets it after reading the licence;
- a runtime that owns the dependencies. A data-only model names its runtime and family. A new worker can use an existing environment or pin its runtime packages in `locks/`.

## Set up

```bash
# Run from the root of this checkout.
uv venv && uv pip install -e ".[studio,books,dev]"
# On Linux the CPU wheels keep the test environment independent of CUDA.
uv pip install --torch-backend=cpu torch==2.8.0 torchaudio==2.8.0
```

You also need `ffmpeg` and `poppler` (Homebrew or apt). No model, GPU or audio is needed for the tests: the speech and
editing engines are tested against stand-in workers that follow the same protocol. More in
[docs/USAGE.md, Development](../docs/USAGE.md#development).

## Before you open a pull request

```bash
.venv/bin/ruff check src tests sdk
.venv/bin/python scripts/test.py      # the tests, one file per core at once (or: .venv/bin/pytest -q, one at a time)
```

- **Tests.** A change in behaviour comes with a test. Use the stand-in workers and the test app the existing tests
  build; a test must not need a model or the network.
- **The page.** Keep English and Chinese in sync. Shared editor strings live in
  `src/kakapo/studio/editor/messages.html` and Vue strings in `frontend/src/locales/messages.ts`.
  See [the frontend guide](../frontend/README.md) for builds and browser tests. Extend the screen that is there.
  Discuss new layouts in an issue first.
- **Claims.** For each new performance or quality claim, record the model, hardware, method and limitations in
  [docs/VERIFIED.md](../docs/VERIFIED.md). Attribute results from other sources separately.
- **Docs.** A new command, setting or file in the workspace is described in [docs/USAGE.md](../docs/USAGE.md).
- **Python.** The code runs on Python 3.13, on macOS with Apple silicon and on Linux with an NVIDIA GPU. The main test suite runs
  on Ubuntu with the CUDA backend. The Mac job checks installation and listening. On a Mac, use
  `KAKAPO_BACKEND=cuda pytest -q` to select the Ubuntu backend.
- **Commits.** One sentence that says what is true after the change, as `git log` shows.

## Protect private material

Keep personal audio, transcripts, books, voice banks, generated outputs, weights and keys out of commits.
Use synthetic fixtures in tests. The two reviewed `last-train*.vsproj` examples contain only tones and noise
synthesized for this project. Discuss any new embedded media with a maintainer before submitting it.

## Contribution terms

Identify authors, coauthors, employers that hold rights and third-party sources, licenses and notices.
Use the [license map](../docs/LICENSING-SCOPE.md) to identify the affected components.

- **Studio** · Submit original Studio changes under [AGPL-3.0-only](../LICENSE). For substantive code,
  tests, documentation or other original work, each rights holder must accept the [Studio CLA](../docs/CLA.md#acceptance)
  before merge. CLA Assistant comments on your pull request with a link. Sign in with GitHub there and agree once.
  A checkbox or Git sign-off alone does not establish acceptance.
- **SDK** · By intentionally submitting SDK material for inclusion, you contribute it under
  [Apache-2.0](../sdk/LICENSE). This covers the shared manifest rules, shim copies and SDK starter
  material. No Studio CLA applies to that material.
- **Mixed changes** · Identify the Studio and SDK portions separately. Split them into separate pull
  requests where practical. The Studio CLA applies only to the Studio portion.
- **Other contributions** · Bug reports, suggestions, trivial spelling or formatting fixes and independent
  plugins need no CLA. Separately licensed plugin workers keep their declared terms. Submit changes to
  IndexTTS separately under its own terms. See [NOTICE](../NOTICE).

The required check `license/cla` turns green once every commit author has agreed. It stays green after later pushes
unless a new author appears. It cannot tell SDK-only or trivial changes apart, so it asks there too. Tell the maintainer
if you would rather not sign for one of those. The maintainer checks scope, coauthors and sources during review.
[The contribution rights check](../docs/CONTRIBUTION_RIGHTS.md) explains what the check covers and how it is set up.
Hold the merge if rights or scope remain unclear. Send private authorization documents only through an agreed private channel.

## Security

Use the private reporting process in [SECURITY.md](SECURITY.md) for security problems.

## Building release installers

Choose a commit on protected `main` that passed push CI. An administrator creates
a protected tag such as `v1.2.3`, `v1.2.3-preview` or `v1.2.3-preview.2`.
Check the commit and spelling before creating the tag. Tags are public and permanent.

The tag sets the version for all four installers. For example, `v1.2.3-preview.2`
uses `1.2.3` for the Python and desktop packages and keeps the full tag for updates.
GitHub applies the version during packaging. Leave the version fields in the source
tree alone. A source checkout still uses its development version.

- **Private review** — Run **Actions → Build release installers** on `main` with
  the existing tag and a blank release ID. The workflow creates a draft and starts
  the four packages in parallel. Wait for the whole run to pass before publishing.
  Check all four downloads. Leave `kakapo-build.sig` in the draft while editing the notes.
- **Publish the draft** — Mark preview tags as prereleases. GitHub checks the
  signed record against the release ID, repository, tag, commit and all four downloads.
  When they match, it keeps the exact files you tested, signs the [update feeds](../docs/design/DESKTOP_UPDATES.md)
  using the final release notes and keeps the signature for future checks.
- **Create a release directly on GitHub** — The workflow builds all four packages
  from the tagged revision. It also does this if a draft has missing or changed
  files or lacks a valid signature. The release is visible during the build.
- **Force a rebuild** — Run **Build release installers** on `main` with the tag
  and the published release’s numeric ID. Leave **Reuse a verified draft** unchecked.
  Existing update feeds are withdrawn before rebuilding. Use a new tag to reach
  users who already have the current version.

If GitHub reports a Mac runner shortage before the first step, **Retry Mac jobs**
can retry that job and its dependents up to three times. This covers pushes to
`main`, same-repository pull requests and protected release builds. A failed
test or manual cancellation requires attention. Use **Re-run failed jobs** on
the original run to keep the successful packages and the existing draft.
**Re-run all jobs** rebuilds an existing draft. The workflow stops if a tag
matches multiple releases. Resolve duplicate drafts before trying again.
If a rebuild dispatched by GitHub receives no automatic retry, run **Retry Mac jobs**
on `main` with the failed run ID. The same checks and retry limit apply.
