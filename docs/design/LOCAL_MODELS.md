# Using models already on disk

Design and rollout notes · Based on [main at af3b37b](https://github.com/xiaozealer/kakapo/tree/af3b37b)

## First implementation

See the [user guide](../MODELS.md#reuse-a-model-you-already-have) for the features available today. The remaining sections describe the target design and future work.

- Supported chat folders use the existing role and path settings after local inspection. Select a chat folder again if it moves.
- Transformers Whisper and VITS Safetensors folders can be registered in place, tested, assigned, rechecked, located and detached. Their paths and file fingerprints live in a machine-local registry. The existing verified copy flow remains available for eligible plugins.
- Managed Hub downloads get file inventory receipts. Shared caches and unverified custom roots are protected. The default workspace retains the legacy uninstall behavior for a single revision in a standard cache layout. An old completion flag alone cannot establish ownership after someone changes their models directory.
- Other audio runtimes, direct GGUF loading, multi-folder models, watched libraries and migration of chat settings to private records remain future work.

## Decision

Start with the files. Someone who downloaded a model should be able to select its folder, see what Kakapo can do with it and try it without duplicating gigabytes or finding its original repository. **Use in place** is the default. Kakapo remembers the location and never owns those files. The existing **Verify and copy** action stays available for eligible checkpoints.

One user action should answer three independent questions.

| Question | What the user sees |
| --- | --- |
| Do I have the right files? | The task, model family, format and any missing files. A partial download gets an exact repair message. |
| Can I run this here? | Compatible runtime, installed status and the same hardware estimate as search. A memory warning is advisory. A missing runtime build gets a specific explanation. |
| What changes on my computer? | Where the original lives, extra weight storage, any separate runtime download and whether a role will change. |

**First milestone** — existing local chat folders plus Transformers Whisper and single-voice VITS Safetensors folders, including complete Hugging Face snapshots. Support compatible fine-tunes by their metadata. Keep the same model eligibility rules on macOS, native Windows and Linux. Select a backend from the runtime's actual capabilities. A platform-specific optimization must never be required when another validated backend works.

## What users would do

1. Open **Models → Add model → Use local files**. Also offer **Already downloaded a model?** in setup and on matching search results. From a role, preselect the intended task without changing it. Keep the existing local-server option.
2. Choose **Select folder**, paste an absolute path, or pick a detected snapshot. Desktop uses the native picker. Browser and CLI paths refer to the computer running Kakapo. Show native paths on Windows and only show WSL paths for a Linux host inside WSL. Never upload the folder through a browser file input.
3. Inspect locally. Group cached snapshots by repository with a revision chooser, size and completeness. Pin the chosen revision. Allow two distinct fine-tunes or revisions side by side. Ask about task or language only if the evidence is ambiguous. Show the family and a useful name even for a folder named after a commit.
4. Review **Use in place** and **Verify and copy** if eligible. Explain that removing an external model only forgets it and that moving it may require locating it again. Show zero additional model bytes separately from runtime, metadata and scratch space. Never offer to move the original.
5. **Add to library** hashes the required inputs with progress and cancellation. If the runtime is missing, save the entry as **Needs runtime**. Offer an explicit install with the size or “Size unknown”. It can wait until the user is online. Never fetch weights to complete a local import.
6. **Test model** runs a small known example in an isolated worker. Play a short line for speech, transcribe a bundled spoken sample for Whisper or use a basic chat round trip. Offer **Use for narration**, **Use for transcription** or a chat role only after success. Failure leaves current assignments intact. A user may just keep the model in the library.

| State | Example message | Action |
| --- | --- | --- |
| Incomplete | Missing model-00002-of-00003.safetensors. Choose the folder containing all three parts. | Choose another folder |
| Runtime missing | The speech files are here. Transformers still needs to be installed. | Install runtime or keep for later |
| Unsupported | This GGUF is a chat model. Kakapo cannot open it directly. | Connect a compatible local server |
| Unavailable | The drive containing this model is disconnected. | Retry or locate folder |
| Changed | The tokenizer changed. Existing audio is safe. | Review and add as a new version |
| In use | Narration uses this model. Existing recordings will stay. | Choose replacement or clear role before detaching |

## Why this design

Kakapo already has two paths in [LocalImport.vue](../../frontend/src/features/models/LocalImport.vue). Chat validates a local folder and can run in place. Audio first asks for a plugin. [local_weights.py](../../src/kakapo/runtime/local_weights.py) limits imports to a single eligible model-owned Hub entry, consults remote metadata and clones or copies verified files into an empty managed destination. Keep those checks intact. In a simulated blank workspace the existing copy feature offered 8 targets on each x86-64 Windows and Linux profile and 12 on Apple Silicon. These counts describe the chooser, not model execution.

- [LM Studio](https://lmstudio.ai/docs/cli/local-models/import) offers a preview and several file handling modes. Borrow the preview and avoid moving files or requiring filesystem links.
- [ComfyUI](https://docs.comfy.org/development/core-concepts/models) supports additional search locations. Add opt-in library folders after single-model import works. No whole-disk scan.
- [Hugging Face cache layout](https://huggingface.co/docs/hub/local-cache) and [cache guide](https://huggingface.co/docs/huggingface_hub/en/guides/manage-cache) explain why a revision directory can be partial and why its files may be links or ordinary Windows files. Reference a particular snapshot, never a moving branch or a blob directory.
- [Ollama](https://docs.ollama.com/import) distinguishes directory and file formats. A file extension alone cannot tell us the task, architecture, supporting files or compatible runtime.

## Fix the existing deletion risk first

**Reproduced in isolation.** In a temporary workspace, point HF_HUB_CACHE at a second temporary directory outside KAKAPO_MODELS. Put a synthetic file in the expected MERaLiON snapshot. The storage inventory marked it external. Calling DELETE /api/plugins/astar.meralion-ser with the in-process test client returned 200 and the file disappeared. A separate synthetic VoxCPM2 case reproduced this through setup.remove(weights_only=True). No real models or live servers were involved.

[plugins_api.py](../../src/kakapo/studio/plugins_api.py) reaches [setup.remove](../../src/kakapo/runtime/setup.py), then [models.remove_cache](../../src/kakapo/models.py). The protection in [model_storage.py](../../src/kakapo/studio/model_storage.py) only covers that interface. Ship a focused fix independently.

- Put one ownership check at the destructive storage boundary, shared by plugin uninstall, model removal, CLI, cleanup and repair. Check the full operation before touching anything. Recheck under the existing locks. Include entire parent directories, links, Windows junctions and shared blob references.
- Require a managed location and a Kakapo installation receipt covering the exact files. A configured root alone proves nothing. Retain legacy installs without proof. Show their location and let users remove the registration. Avoid recursive deletion of folders containing unrelated revisions or files.
- Never register overlapping external and managed ownership. Reuse a proven managed entry, or treat a shared location as read-only and protect all referenced paths from cleanup. Uninstalling a runtime cannot remove an external source. Never promise reclaimed bytes for detaching it.

## Implementation design

### Inspect once and reuse the existing runtime catalog

Audio inspection uses the existing [Hub runtime matcher](../../src/kakapo/hub/__init__.py) and its memory estimate. Chat inspection uses [chat_hub](../../src/kakapo/studio/chat_hub.py). The runtime manifest determines the operation, task, library and available builds. As in [Transformers Auto Classes](https://huggingface.co/docs/transformers/en/model_doc/auto), the configuration identifies the family. A familiar folder name cannot establish compatibility.

[LOCAL_FORMATS](../../src/kakapo/runtime/local_inspect.py) maps each reviewed combination of runtime, operation and family to tensor checks and a reader for its language metadata. Both folder inspection and the search result’s `can_inspect_local` flag use this registry. A positive flag offers inspection only. The actual files must still pass validation. To add a format, qualify the worker for offline use, register its checks and test both routes. The UI needs no family list. If the metadata does not establish a language, ask the user.

Read bounded config, tokenizer and processor metadata, indexes and [Safetensors headers](https://huggingface.co/docs/safetensors/en/metadata_parsing). Limit file count, depth, header sizes and path lengths. Validate every referenced shard, allowed relative path and required sidecar. Reject traversal, broken links, special files, Git LFS pointers and malformed headers. Only permit known cache link chains within approved roots, including the cache's shared blob store. Recheck resolved targets on use. Allow direct snapshot files on Windows. Avoid automatic network-share discovery.

Keep inspection local to the host with the existing local-request guard and desktop origin checks. Do not let a plugin, agent, project file or remote browser grant access to arbitrary paths. Keep raw paths out of project exports, agent context, diagnostics and take records. Store them only in local settings and the user's private machine registry.

### Separate location, content and runtime

| Record | Contents and responsibility |
| --- | --- |
| Source | Random stable ID, host-private path, kind, display name, optional origin claim and approved roots. Scoped to a workspace. External by definition. |
| Content | Versioned digest of sorted logical relative names and SHA-256 for each loadable input, including tokenizer, processor, config and generation settings. Location-independent. Keep stat hints separately. |
| Binding | Model ID, trusted runtime and variant, family, task, and a mapping from weight slot to source ID and content digest. Start with one main slot. |
| Readiness | Availability, runtime status, integrity and last successful test keyed by content and runtime version. Separate provenance from a successful load. |

Generate the small data-only model descriptor and model.json that existing workers expect, inside Kakapo's private state. Reuse the Hub descriptor builder with a host-only external reference instead of fabricating a Hub repository. Resolve this reference only for trusted, audited runtime adapters and a matching registry grant. Reject external path declarations from installed or imported manifests. Never source a program, Python module or installer from model files.

Use a single read resolver for readiness, discovery, settings, setup status and [worker loading](../../src/kakapo/runtime/pool.py). Keep owned paths, downloads, cache adoption, conversion, completion markers and deletion strictly separate. With an external binding, missing files must fail closed. Never fall back to another checkpoint, environment override or repo name. Cache and temporary output go under Kakapo. If conversion becomes necessary later, create a managed derivative and retain the original.

### Proposed local API and lifecycle

| Action | Behavior |
| --- | --- |
| GET /api/models/local | Extend current detected candidates, deduplicate paths, group revisions and expose availability. No worker launch. |
| POST /api/models/local/inspect | User-selected path or cached candidate → short-lived session-bound inspection ID, matches, missing files, hardware estimate, allowed actions. No writes to the source, network calls or model execution. |
| POST /api/models/local/add | Inspection ID and chosen match → revalidate, hash in a cancellable job, persist atomically. Idempotent for the same source and match. Preserve the separate legacy verified-copy API. |
| Test, assign | Reuse worker checks and role APIs. Install runtime only with explicit consent. Commit a role change after a successful test and user choice. |
| Locate, detach | Re-inspect and compare content before changing location. Same bytes preserve ID. Different bytes require a new version. Detaching forgets the registration only, after checking jobs and roles. |

Hash on Add, never during discovery. A large file may take time on an external disk. Show progress and allow cancellation. Do not cache inference under a provisional key. Check file identity, size, timestamps, relevant directory entries and link targets before loading and before committing a result. Rehash after changes or relocation. These hints cannot prove authenticity. Keep publisher verification separate. A changed model invalidates worker reuse, availability probes and generation caches, while existing audio stays playable. Include the content digest and runtime settings in external cache keys. Preserve existing managed keys.

Keep legacy chat folder settings readable and writable for downgrade. Do not rescan, hash or change established choices on upgrade. Use the new record for newly added models. Resolve the local path at the existing chat boundary and update affected local settings atomically on relocation. Never activate a path from a shared workspace without local consent.

### Runtime qualification

Run external models offline from worker startup. Set HF_HUB_OFFLINE and TRANSFORMERS_OFFLINE, enforce local-only loading, require safe tensor deserialization and disable model-provided code. Explicitly select Safetensors even in mixed folders. Block network access in qualification tests and check source writes with read-only fixtures. [Transformers offline guidance](https://huggingface.co/docs/transformers/en/installation) covers the loading controls. Environment variables alone cannot constrain arbitrary plugin code.

| Order | Models | Gate |
| --- | --- | --- |
| First | Existing supported local chat, [Whisper tiny.en](https://huggingface.co/openai/whisper-tiny.en/tree/main), [VITS LJS](https://huggingface.co/kakao-enterprise/vits-ljs/tree/main) | Both audio families use [one Transformers worker](../../src/kakapo/plugins/kakapo.transformers/worker.py). Require a complete processor/tokenizer and Safetensors. VITS uses its own voice. Defer variants needing extra romanization. Validate a fine-tune with no Hub identity. |
| Next | Faster-whisper, VoxCPM2 | Check [faster-whisper's tokenizer dependency](https://github.com/SYSTRAN/faster-whisper#model-conversion) and platform builds. Audit VoxCPM2's different weight layouts, auxiliary checkpoint loader and repo fallback. |
| Then | Single-file audio GGUF, multi-part models, opt-in library directories | Validate architecture, required sidecars and model path for audio.cpp or transcribe.cpp. Keep binaries managed. Bind each model part separately, such as ASR and aligner. Show missing parts. |

The Windows results in [VERIFIED.md](../VERIFIED.md) establish an existing runtime precedent. They do not establish offline success for this proposal. Native GGUF chat, arbitrary Python, generic pickle checkpoints, conversion and automatic folder watching are outside the first milestone.

## Delivery and acceptance

1. **Storage safety PR.** Reproduce both removal cases, fix all removal paths, retain legitimate managed uninstall and add regression tests for legacy installations, shared settings and unrelated files.
2. **Source and matching PR.** Add private records, inspection, host-generated descriptors and read resolution. In parallel, build the picker and review UI against fixture responses and audit each worker. Keep the legacy copy path covered.
3. **End-to-end PR.** Connect library, setup, search, test, role selection, locate and detach. Verify native pickers, paste paths, English and Chinese strings, CLI behavior and downgrade compatibility.

Run the same known Whisper and VITS file digests on Apple Silicon, native Windows x86-64 and Linux x86-64 with preinstalled runtimes and networking denied. Record backend, runtime version, output quality check and any attempted network or file writes. Include CPU and supported GPU paths. Require intelligible non-silent speech and expected transcript for a known spoken sample.

- Add from a read-only external disk and a complete cache snapshot. Test, assign, restart, render, move, locate, detach and uninstall through every route. Compare original contents and file tree throughout. No duplicate weights or writes to the source.
- Exercise missing runtime offline, partial snapshots, shared blob links, invalid shards, renamed folders, Unicode and long Windows paths, unplugged drives, concurrent jobs, cancellation and a crash during registration. No silent network access or role changes.
- Replace a tokenizer, swap a symlink, change a shard during generation and try to relink different bytes. Never reuse a stale take or save a result under the wrong identity. Preserve previous audio.
- Reject path injection from untrusted projects and plugins. Open a project on another machine. Show the required model with a locate action and no disclosed local path.
- Measure inspection latency separately from hashing on a slow disk. Keep the UI responsive. Confirm that a second workspace can reference the same source without taking ownership.

**Validation so far.** On macOS, local VITS speech generation followed by Whisper transcription reproduced the test sentence. Both models were added, tested and removed through the local API. Source file hashes and modification times stayed unchanged. Browser tests cover registration, reload, moving a folder, reconnecting it and detaching it. Windows and Linux runtime selection was checked with simulated platform profiles. Native inference and file dialogs on those systems still need testing.
