# Runtime manager

Built 2026-12-19. Users update the third-party libraries that run local models (MLX-LM, MLX-VLM, MLX Audio,
Transformers) without waiting for a Studio release. Their code never enters Git: the repository holds the
catalogue, the reviewed locks, the integration and the tests. Each installed version lives in its own environment
outside the repository.

**Scope.** All four are managed by the same manager, page and API: install, validate, activate, pin, roll back,
remove. MLX-LM and MLX-VLM are the chat runtimes (AI agent, Director, Reviewer); MLX Audio and Transformers are plugin
runtimes, which run the speech, transcription and music models of their provider plugins (see "Plugin runtimes").

## Pieces

```mermaid
flowchart LR
  UI["Settings › Runtimes<br/>(Runtimes.vue)"] -->|/api/runtimes/*| API[runtimes_api.py<br/>one job: progress, cancel, retry]
  API --> M[runtime_manager.py]
  M -->|releases, commits, tree listing| S[runtime_sources.py<br/>pypi.org, api.github.com only]
  M -->|uv pip compile / venv / install<br/>--default-index PyPI --no-config| E[(runtimes_dir/envs/py313-&lt;lock digest&gt;)]
  M -->|python -I runtime_probe.py| E
  M -->|state.json| ST[(runtimes_dir/state.json)]
  CR[chat_runtimes.py] -->|binding, pins, checked support| M
  RP[runtime_plugins.py] -->|build, binding, pins| M
  SU[setup.py] --> RP
  PO[pool.py] --> RP
  PO -->|selected interpreter| PW[Provider worker]
  LB[llm_builtin.py] --> CR
  LB -->|managed MLX-LM or MLX-VLM| W[chat_worker.py in that environment<br/>chat/1, tool_chat/1, listen/1]
  W --> CL[chat_listen.py<br/>adapter or the library's audio input]
```

| File | Role |
|---|---|
| [`runtime/locks/runtimes.toml`](../../src/kakapo/runtime/locks/runtimes.toml) | The allowlist: package, module, GitHub repository, platforms (chat runtimes; a plugin runtime is managed where its provider has a tested build), what uses it, stable locks, whether Studio may manage it here |
| [`runtime/runtime_sources.py`](../../src/kakapo/runtime/runtime_sources.py) | Reads PyPI release JSON and GitHub commits and tree listings. HTTPS to two hosts, redirects checked, size capped, nothing run |
| [`runtime/runtime_manager.py`](../../src/kakapo/runtime/runtime_manager.py) | Lock policy, install, verify, check models, activate with validation, pin, roll back, remove, offers, fallback, the view |
| [`runtime/runtime_probe.py`](../../src/kakapo/runtime/runtime_probe.py) | Runs inside an environment with `-I`: version, commit, imports, packages, and for each model config whether the library can build the architecture and the quantization |
| [`studio/runtimes_api.py`](../../src/kakapo/studio/runtimes_api.py) | HTTP endpoints and the single job |
| [`runtime/chat_listen.py`](../../src/kakapo/runtime/chat_listen.py) | The audio Reviewer in a worker: the clip and questions it accepts, and the route it listens through (see The audio Reviewer) |
| [`frontend/.../Runtimes.vue`](../../frontend/src/features/models/Runtimes.vue), [`runtimeManager.ts`](../../frontend/src/features/models/runtimeManager.ts) | The localized section (English and Chinese) |

Environments live in `config.runtimes_dir()`: `KAKAPO_RUNTIMES`, else `~/Library/Application Support/Kakapo/runtimes`
on a Mac and `$XDG_DATA_HOME/kakapo/runtimes` elsewhere. Every workspace shares them. Tests set the variable to a
disposable folder, and `tests/conftest.py` points it at a folder that does not exist.

## Versions and channels

| Channel | What is installed | Verified by |
|---|---|---|
| Legacy (`app`) | An existing in-process runtime | Only when a catalog explicitly allows it. No current Mac runtime requires this. |
| Stable (default) | A lock in `runtime/locks/` reviewed with Studio | Exact pins and full commits (the existing `chat-mlx-vlm.txt`) |
| Latest (opt-in) | A final release from PyPI, resolved with the runtime's own requirements into a hashed lock | The lock's hashes for the package must include a digest PyPI publishes for that release; uv checks every hash on install |
| Experimental (opt-in) | One commit of the catalogued repository, given as 40 hex characters | GitHub must confirm the commit belongs to that repository; the lock must pin exactly it |

Every lock, bundled or resolved, passes `parse_lock` before uv sees it: exact `name==version` lines (with hashes and
markers), or `name @ git+https://github.com/<that package's catalogued repository>.git@<40 hex>`. Anything else (another
URL, an index option, a path, `-e`, `-r`, a range, a branch or a short commit) is refused. uv runs with
`--default-index https://pypi.org/simple --no-config`, and the index variables a user's environment may set are removed.
Package names and repositories come from the catalogue, never from a request. A model repository can never name a runtime,
an executable or code: configs with `model_file` or `auto_map` are refused before any library sees them.

Versions with the same build and lock share one environment. MLX-LM and MLX-VLM share their stable environment.
The key includes the Python version and a digest of the lock. For provider plugins the digest also includes the
backend and variant so identical requirements cannot cause a CPU build to be reused as a CUDA build.

## The page (Settings › Runtimes)

The page groups runtimes under **Installed** and **Available**. Each installed runtime has a visible
**Uninstall** action. Selecting a runtime name reveals version details, dependencies and any advanced actions.
The server recommends the first stable install, activating an existing installation, or a validated upgrade.
A global **Check for updates** reads release metadata for installed libraries and programs in parallel.
An individual failure leaves other results visible. Unverified Python releases remain opt-in under Advanced.
For shared executables such as audio.cpp, Studio checks stable GitHub release tags. Installation always uses
the platform-specific URL and file digest in the trusted runtime manifest. New upstream tags need a verified
manifest before Studio can install them. Specialized audio workers use Studio's lock files.

**Uninstall** confirms the affected models and removes all installed versions of that runtime. The server
rechecks the version set, retires idle consumers, blocks busy workers, and clears selections and pins. Shared
environments survive while another runtime needs them. The detached record prevents a shared environment from
making an uninstalled runtime reappear on refresh. A subsequent install can reuse it.
The per-version **Remove** action in Advanced still applies only to eligible inactive versions.

## Flows

**Install** (Settings › Runtimes, or **Set up** / downloading a model that needs MLX-LM or MLX-VLM): resolve the lock, check
the policy, `uv venv` and `uv pip install --no-deps -r lock` into a staging folder, write `.ready`, rename into place,
probe (module imports at the expected version or commit, the worker's own imports succeed), record. Then every local chat
model is checked against the new version. Installing never changes what models use.

**Activate** ("Use this version", or "Install and use"): probe again; check the models that would follow the runtime
(not those pinned elsewhere). If a model a role uses (Director, Reviewer, AI agent) cannot be loaded, refuse and say to pin
it first. Then load the smallest model a role uses (else the smallest compatible one) in an isolated worker on the
candidate and ask twice. The JSON-constrained answer must be an object whose `ok` is the boolean `true` (`{}` or
`{"ok": false}` fail). The tool request must come back as calls to `report_status` only, each with the requested status
`ready` (no call, an unknown function, or empty or other arguments fail). "Not applicable" is recorded only when the
worker says explicitly that the model's chat template has no tool support; inference is required either way. Only then
switch; the chat model loaded now unloads and loads again on its next use. On any failure the active version is unchanged
and the failure is shown on that version.

**Pin**: keep one model on one installed version. A pin runs that model on the version, so it is a job validated like an
activation: architecture and quantization, then the same two questions on that model, unless the version already passed
on that model (its activation or an earlier pin). A failed or cancelled check leaves the pins as they were; a version
whose activation failed cannot be pinned without passing on the pinned model. Studio's own version needs no check. Pins
win over the active version; a model whose pinned version is removed or damaged follows the active one again. Unpinning
is immediate.

**Roll back**: return to the most recent earlier active version that is still installed (validated again only if it
never passed; otherwise its earlier result is kept).

**Remove**: only a version that is not active, not pinned, not Studio's own, not running a model, and that this manager
made. Its environment is deleted when no other version uses it.

**What the page says.** Every action reports what it did, in English or Chinese. Install says the version is
installed and nothing switched. A switch (or **Install and use**) says the runtime now uses that version and either
that it answered a test on a named local model first, or that only its environment was checked because no local model
uses the runtime yet. Rollback says which version it returned to. **Check model compatibility** checks architecture
and quantization without loading weights. The activation test result stays separate. A plugin runtime change
refreshes both Speech and Model library even if the user switches panels during setup.
A finished job's banner is cleared as soon as a later change is made, so a result is never shown about a
version that has since been removed or replaced.

**Check for updates**: says what it found ("2 releases and 3 commits not installed", or nothing new) and opens the
channel that lists them (Latest for releases, Experimental for commits). Latest is upstream: PyPI's releases, which can
be older than the version in use when Studio bundles a newer development build; such a release is labelled "older
than … in use". The check is the only flow that reads a source without installing: the newest releases (pre-releases and
yanked releases left out) and the newest commits. Every request, and every redirect it follows, must be HTTPS on the
default port to `pypi.org` or `api.github.com`, without credentials in the URL; answers are capped at 8 MiB.

**Model setup**: when Find a Model cannot add a model because no active version knows its architecture,
`/api/runtimes/offers` lists installed versions that can (each checked in its own environment), else the newest upstream
release whose tree defines that architecture (read from GitHub's listing; it is validated after install like any other).
The row says which and opens Runtimes; nothing is installed. MLX-VLM is offered only for the reviewed families of
`chat-runtimes.toml`. Quantization is part of the check (the probe quantizes a small array in the model's mode). The
config comes from a download, so `group_size` (an integer from 1 to 1024), `bits` (1 to 16) and `mode` (a short name) are
checked before anything is allocated; other values are reported as unsupported.

**Inference** uses the selected worker in its environment. Before the first download, the catalog identifies
MLX-LM architectures from stable release metadata. An active loader can add or reject support through a probe.
Each worker checks the real model configuration before loading it. Search and inference never install packages.

## Preserved

- Without a selection, Studio can reuse a verified environment from an earlier installation. New installations
  use isolated chat workers. A failed or cancelled activation leaves a new candidate inactive.
- **Explicit model setup** (Set up, or downloading a model that needs MLX-LM or MLX-VLM) is the one place that activates on
  its own: the user asked for that runtime, so after installing its stable version it activates it when the runtime has
  no version to run, with the same validation (on any local model that would use it). If that fails or is cancelled,
  set-up reports it and the version stays installed and inactive.
- **The Reviewer keeps listening.** Listening is never turned off by a switch. The listening path in Studio's process
  (its verified audio adapter) is unchanged; a model on a managed version listens there only after that version's
  listening check passed on it (see The audio Reviewer). An activation, rollback, pin or unpin that would move the model
  the Reviewer listens with to a version where it could not listen is refused, changing nothing, with a localized
  explanation and a **Keep it where it listens** button (a pin to the version it listens on now), after which the switch
  goes ahead for every other model. The model is found by capability on the Reviewer's folder, never by name; a
  text-only Reviewer is not restricted. The Runtimes list marks that model and offers only moves that keep it listening.
- An environment an earlier Studio made from a bundled lock (`work/envs/chat-mlx-vlm-py313-<digest>`) is adopted as that
  stable version where it is, shown as "Set up by an earlier Studio", and kept until the user explicitly uninstalls it.
- Model roles, approvals, the app environment, model folders, settings and offline use are untouched. Installed versions
  list, activate, pin and roll back without a network.
- No model-specific code: compatibility is the library's own check of a config, plus the reviewed family rules that
  already existed.

## The audio Reviewer

The Reviewer listens to a take by asking its model a few lettered questions about the clip and reading the score of
each answer letter (`reviewer/listener.py`). Where the model runs decides how:

| Where the model runs | How it listens | Decided by |
|---|---|---|
| Legacy process with MLX-LM available | Studio's verified audio adapter, as before (`llm_builtin.listen`, `moss_audio`) | The checkpoint's verified export tag |
| A managed version's worker | `listen/1` in `chat_worker.py` (`chat_listen.py`): the same adapter with the text model the worker loaded, or else the environment's own multimodal library (MLX-VLM) when its implementation of the config's `model_type` builds the checkpoint's audio tower: the library's chat template, processor and model turn the clip into features and answer | Capability: the export tag, or `audio_config` in config.json plus a loaded audio tower and audio features from the library's processor |
| Anything else | Not at all: the worker answers `unsupported`, Studio raises `Unavailable`, and the review reports listening missing (`audio_reviewer_unavailable`) instead of guessing | |

There is no decoder of Studio's own for any model, and no model name is checked anywhere. Studio writes the clip (mono
float32 at 16 kHz, 0.32 to 30 s) to a private temporary file the worker validates again and the client removes; at most
six questions, each with two to eight distinct letters; the scores come back whole and finite or the request fails. The
request has a deadline, and stopping the review cancels the worker's request (checked before loading and between
questions). The library route loads the library's copy of the model only for that request and releases it afterwards.

**Capability validation.** When the model the Reviewer listens with (or a Reviewer whose checkpoint declares audio input)
would move to a managed version, the activation or pin job starts that version's worker on the model and asks one
lettered question about a synthetic one-second voiced clip (`default_hear`): a check that the route works and the scores
come back whole, never a judgement of quality. The result is stored per version and model (`listening` in the version's
record: passed, unsupported or failed) and shown with the version's validation. Studio retries failures.
The other results expire if the weights, tokenizer or audio encoder change in the same folder.

- passed: the switch goes ahead and the Reviewer listens on that version (`llm.can_listen` reads `runtime_manager.listens`);
- If the managed worker cannot listen and Studio has a verified audio adapter, Studio handles the audio request
  with its bundled runtime. The selected runtime continues to handle chat. Cancellation and deadlines never
  trigger a second request. If neither route preserves the current listening capability, Studio refuses the switch.
- for a Reviewer that does not listen yet: the switch goes ahead on its text validation, and listening starts only once
  a check has passed.

An unpin answers at once without loading anything, so it requires a passed check or the bundled adapter.
Otherwise the page offers a pin there, which checks. A worker that does not start falls back to Studio's
process for text, where listening needs the adapter again, so a fallback never claims to listen. An environment built
without MLX-VLM (a Latest MLX-LM resolved from MLX-LM alone) answers unsupported for a library-native model.

## Plugin runtimes (MLX Audio, Transformers)

The catalogue names each one's provider plugin (`plugin = "kakapo.mlx-audio"`, `"kakapo.transformers"`).
Studio's own in-process transformers is not this runtime and is not listed as a version of it.

- **Builds.** A stable version is a variant lock of the provider, read where it is (`locks/mlx.txt`; `locks/cpu.txt` or
  `locks/cuda.txt`), never copied. `plugin_builds()` keeps the variants that run here: this platform, this Python, a
  backend the computer has (`host_backends()`: MLX on Apple silicon; CUDA only with an NVIDIA GPU or
  `KAKAPO_BACKEND=cuda`, since not every Linux computer has one; else the CPU), best first. A build is part of the
  identity: `stable-5.27.0-cpu`, `latest-5.30.0-cuda`. A saved install of another build (a state from a Mac on a CUDA
  machine, or back) is ignored. The manager and `runtime_plugins` both use `plugin_builds()`.
  A Mac's Transformers build is called `cpu` and can use Apple's GPU through MPS. The backend identifies the
  installed packages. A worker reports the device it actually used. If a CUDA worker reports loading a model
  on CPU, validation rejects the switch and keeps the current version.
- **Latest and Experimental** resolve the library with its worker's dependencies: the build's lock input
  (`locks/<variant>.in`, `-r` followed inside the plugin) without the library's own line, whose extras are kept
  (`mlx-audio[tts,stt]==X`). PyPI only, hashed, like every lock.
- **Verification** imports the worker's modules in the candidate (`imports` in the catalogue: `torch` and
  `transformers.pipelines`; `mlx_audio.tts` and `mlx_audio.stt`): the worker's handshake alone imports none of them, and
  what imports can differ from what is installed.
- **Validation** starts the provider's worker on the candidate (`runtime_plugins.validate`): on a local model whose
  weights are here (the smallest), else a protocol check without a model. Nothing is downloaded. The result is
  `inference: "model loaded"` (with the model) or `"worker checked"`, `tools: "not applicable"`; the page words it as the
  worker's check, never as a chat test. Pins validate the same way on that model. No architecture probe, model offers,
  tool call or listening rule applies: those are chat-only.
- **Model setup and rollback.** A compatible model uses its pinned version, the shared selection, or an existing
  environment built from the provider's stable lock. When none exists, explicit model setup installs and validates
  Stable through the manager. The first rollback clears the shared selection. Subsequent rollbacks use the
  previous compatible installation. Family and converter locks with extra dependencies remain isolated.
- **Running workers.** The manager blocks removal while a worker is using the environment. The worker pool includes
  the interpreter path in the worker identity and its settings cache. After a switch the next request uses the new
  interpreter, allowing an in-flight request to finish.

## Upstream text modules

The [setup script](../../src/kakapo/runtime/text_modules.py) downloads text code and licences at pinned
commits into each MLX worker's environment. It checks each file's SHA-256, checks the assembled module and
publishes it only after validation. An intact installation can be reused offline. A missing or damaged module
requires setup again. Inference never downloads code.

| Environment | Module | Source |
|---|---|---|
| edit | `vs_dots_text` | `studio-dots-ai/dots.tts` at `4cf7d6b`, unchanged edit instructions |
| speech | `vs_index_text` | `index-tts/index-tts` at `d9e41aa`, front end with just the two CJK functions from `common.py` |

The Dots distribution excludes Python 3.13. The complete IndexTTS utilities import PyTorch.
Keeping these text dependencies separate lets the MLX workers use the upstream implementations on Python 3.13.

## Verification

```bash
python -m pytest tests/test_runtime_manager.py tests/test_runtime_listening.py tests/test_runtime_plugins.py tests/test_chat_runtimes.py tests/test_chat_hub.py tests/test_bundled_locks.py
```

```bash
cd frontend && npx vitest run && npx vue-tsc --noEmit && npm run build
```

`tests/test_runtime_manager.py` covers source restrictions (hosts, lock lines, digests, commits, pre-releases), install for
each channel, failed and cancelled installs at each step and their retry, verification, shared environments, activation
with inference and tool validation, failed validation, refusal to strand a model a role uses, pins, rollback, removal
rules, adoption of an earlier environment, offline reuse, compatibility (architecture and quantization) and offers,
fallback at inference without reinstalling, the worker's runtime choice, the probe in an isolated interpreter, and the
HTTP job with progress, cancel and retry. Regressions from review: the activation check rejects `{}`, a non-boolean or
false `ok`, an empty `tool_calls`, a `report_status` call with empty or wrong arguments, and an `unsupported` that is not
the worker's explicit `true`, and the previous version stays active; a pin cannot bypass a failed validation (directly,
through the API job, or after cancelling); the probe rejects an oversized or non-integer `group_size` or `bits` without
allocating; and redirects to plain HTTP, other hosts, other ports or URLs with credentials are refused before they are
followed. Second review: a ready managed record with no selection (or with a failed validation) is neither active nor
bound; installing (Stable or Latest) never activates; a failed or cancelled first activation, rollback or pin cannot
promote it; model setup activates only after validation and reports a failure or cancel; Studio's own and an earlier
Studio's environments stay defaults; and activation, rollback, pin and unpin keep the Reviewer listening (found by
capability): a version whose listening check passed takes it, one that answers unsupported or fails (or, for an unpin,
was never checked) is refused with the version to keep, through the manager and through the API job with its code, a
cancelled check changes nothing, and other models move freely. `tests/test_runtime_listening.py` covers the worker's
`listen/1`: the clip and questions it accepts, the route by capability (export tag, `audio_config` with MLX-VLM present,
neither), the library route through stand-ins of MLX-VLM's public functions (audio prompt, audio features, letter
scores, unsupported without an audio tower or features), cancellation between questions, the client's private clip
file, its deadline and cancel, the routing in `llm_builtin.listen` (worker, unsupported, Studio's process unchanged),
`llm.can_listen` on a managed version, and the capability check. UI feedback: job results carry the version's label; rollback reports the version it returned to; a
switch with no local model reports only the environment check; check, probe, remove and unpin clear a finished job; and
the page's wording (both languages), version ordering (dev and pre-releases, local builds) and update summaries are
tested in `frontend/tests/runtime-manager.test.ts`. The compact view: the recommendation is install when nothing runs,
update only to a strictly newer Stable pin that has not failed and fits the role models, and otherwise check (counting,
never offering, newer upstream releases); the rollback target is listed after a switch;
and the frontend tests the recommendation wording in both languages, the per-channel selector (older releases marked)
and the install request for the single selection. An installed-but-unused Stable pin is recommended as "use" (activate
only, no install calls) and an installed update target is activated, not reinstalled; another installed version is not
recommended; and the summary says "Installed · Not in use" once. Plugin runtimes: their stable versions are the
provider's own locks per build (MLX; CPU on a Mac; CUDA only with a GPU; none on Linux without one), CUDA is assumed
only with an NVIDIA GPU, Latest resolves with the worker's requirements and keeps the library's extras, the worker
validates on a ready model or by protocol alone, a failed check changes nothing, the first switch rolls back to the
plugin default, another computer's build is never offered or run, the plugin's own environment is adopted with its
python and never rebuilt or removed, pins are validated by the worker, a version a worker runs from is kept, a candidate
missing a worker import is refused, and no chat check runs on them; the page words worker validation and the
plugin-default rollback in both languages. All of it runs on stand-ins in disposable folders.

## Limits

- Automated tests use stand-ins for network installs. A separate Mac UI check used a disposable workspace to
  install MLX-LM from PyPI and verified stable builds of MLX-VLM, MLX Audio and Transformers. The Experimental
  MLX-LM install from GitHub, activation with Gemma 4 E4B and rollback are recorded in [VERIFIED.md](../VERIFIED.md).
- Latest keeps the stable lock's versions as preferences only; an upstream release that needs newer MLX gets it, and is
  then judged by validation.
- Director 4B and Gemma 4 E4B processed a synthetic clip in managed workers on Apple silicon.
  The MLX-VLM route holds a second copy of the weights for one review request. Peak memory and accuracy on
  actual recordings remain unmeasured.
- Letter scoring needs each answer letter to be one token in the model's tokenizer; a tokenizer that splits them
  answers unsupported.
- CUDA selection and fallback tests use simulated hardware. Before shipping NVIDIA support, verify the Linux
  x86-64 driver and GPU, install Transformers from its CUDA lock, confirm the worker reports CUDA, run inference,
  then exercise pinning and rollback on the same machine.
- The Mac check loaded synthetic Whisper weights with MLX Audio 0.6.10 and ran a synthetic transcription model
  with Transformers 5.27.0 on MPS. These fixtures check integration and do not measure transcription quality.
- Upstream offers read one path per runtime (`architectures` in the catalogue); an architecture that upstream renames
  through a remapping table is found only once installed and checked.
