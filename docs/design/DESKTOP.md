# Kakapo desktop architecture

**Decision** — Adopt Electron for Windows and Linux. Keep the Swift app on macOS and the existing browser and headless entry points. Ship the first Windows desktop build with the current WSL2 backend. Prove a native Windows editor in parallel and qualify GPU workers separately.

**Status** — A [development preview](../../desktop/README.md) implements the private backend, workspace ownership, save-on-close, recovery and Electron host. The release still uses its existing launchers. Target-OS qualification is pending.

## What a user gets

Open Kakapo from the app menu, see setup progress, then land in the same Studio used on the web. No terminal, browser tab or port to manage. Open an existing project or try the sample before choosing any model. A model that fails to load should leave editing, playback and export available.

The first Windows installer must say **Requires WSL2** before download and identify the selected distribution during setup. Detect missing prerequisites before downloading Python or model packages. Offer instructions and a retry. Never enable Windows features, change the default distribution or move a workspace silently.

## Why this split

- The shared product is the existing Vue/Vite Studio plus its editor scripts, served by FastAPI. Keep one frontend build, one project format and one set of API routes. Reuse the [runtime manager](RUNTIME_MANAGER.md) and [capability discovery](DISCOVERY.md). [ComfyUI Desktop](https://github.com/Comfy-Org/desktop/blob/main/README.md) uses a similar Electron and uv split. [Voicebox](https://github.com/jamiepine/voicebox/blob/main/docs/content/docs/developer/architecture.mdx) demonstrates that a Tauri host can also use a local Python server.
- Electron gives Windows and Linux the same Chromium release for recording, seeking and multi-track playback. This fits the Chrome tests. It costs a larger shell and ongoing Chromium updates. There is no measured speed or inference benefit yet.
- Tauri and direct WebView2 remain credible. WebView2 also uses Chromium on Windows. Tauri adds a second engine on Linux, where recording and playback would need separate WebKitGTK qualification. Reopen that choice if Electron misses the measured resource targets and a smaller host passes the same tests.
- Preserve the [Swift host](../../scripts/mac/Kakapo.swift), Finder integration, file editor and managed Mac runtime. Preserve [pywebview and browser launch](../../src/kakapo/desktop.py) for source installs and recovery. No Mac rewrite or forced desktop dependency for server users.

## Components and ownership

```text
Windows or Linux desktop
  Electron main process   setup, process ownership, dialogs, session policy
    ├─ sandboxed Chromium window    the existing Studio web bundle
    └─ supervised Python process    FastAPI, projects, jobs, model discovery
          └─ isolated workers       selected by capability and verified runtime

Windows initially starts Python inside the selected WSL2 distribution.
Linux starts Python directly. A native Windows launcher can replace WSL2 later.
```

Use TypeScript for the host and preload, electron-vite for those entry points and electron-builder for packaging. Keep Electron dependencies outside the existing web build. The Python package supplies the versioned Studio assets. Do not bundle a second copy of the editor in the shell. A small local startup and repair screen must work even when Python cannot start.

The host owns the window. It may choose an installation, select files, show a save dialog, open an approved external link and request a graceful stop. FastAPI owns editing, playback resources, model selection, agent tools and durable state. No arbitrary shell, path or network API is exposed through preload.

## Delivery sequence

| Stage | Scope | Exit condition |
| --- | --- | --- |
| 1. Backend contract | Separate desktop startup from [the current launcher](../../scripts/launch.sh). Add ownership, readiness, shutdown and recovery tests. Start the native Windows experiment at the same time. | A real backend can be started, verified, stopped and restarted with the correct workspace. A second launch cannot take over an existing server. |
| 2. Desktop preview | One Electron host, Linux and WSL2 launch adapters, setup and recovery. Keep the old paths until packaged tests pass. | The packaged build passes the desktop checks below on Windows 11 and Linux. |
| 3. Native Windows editor | Replace only the launch adapter and runtime packages for opted-in users. | Install, edit, record, export and reopen on a clean Windows machine without WSL, Python, Git, CUDA or developer tools. |
| 4. Native Windows AI | Enable each worker only after its own Windows validation. | A supported local model generates real output on the advertised hardware and survives cancellation and restart. |

The native experiment is deliberately small. Test server startup, one project round trip and one candidate speech worker before building extensive WSL-specific setup UI. If it meets the same release checks early, promote it without changing the frontend. Keep the WSL2 option for users whose models need Linux.

## 1. A single writer per workspace

Implement this before introducing dynamic ports. Today the [shell launcher](../../scripts/launch.sh) checks a port and writes `work/studio.pid`. A second launcher can mistake a free port for an unused workspace.

- Acquire an OS-backed exclusive lock in the actual shared `work/` directory in the **backend**, before any mutable workspace initialization. Resolve the workspace and symlinks first. Two installed release folders can link to the same data. Keep the lock handle open for the server lifetime and out of worker processes. Use a stable lock file, separate from transient PID metadata.
- Apply this to CLI, browser, Swift, Linux, WSL2 and future Windows server entry points. Retain existing per-document locking. Any independent CLI writer must coordinate with the owner or refuse conflicting writes. A PID, an HTTP response or a stale status file alone grants no authority.
- A second desktop launch focuses the existing owned window. An independent owner gets a clear conflict message and options to select another workspace or return to the running Studio. Never adopt or stop a server discovered by probing a port. CLI start, stop, status and restart must respect the same ownership records.
- Older versions ignore the new lock. Before upgrading, require old Studio instances to close and check existing launcher records. Preserve the old profile for draft recovery. Do not start both versions on the same data.

## 2. Supervision and private transport

**Startup.** Spawn a real supervisor module with argument arrays and private stdin/stdout control pipes. Reserve stderr for redacted logs. On Windows, use `wsl.exe` with the chosen distribution, Linux user and verified installation directory. A Windows PID cannot monitor a Linux child. On Linux, launch the same module directly. Use a separate Windows process adapter for native Python later.

1. Establish a per-launch identity via the inherited pipe. The backend takes the workspace lock, binds its own loopback socket on port zero and holds it through startup. Never probe and release a port before binding.
2. Send a versioned ready record over the pipe with the actual endpoint, workspace identity, protocol version, build revision and fresh server certificate fingerprint. Check compatibility and pin that identity before sending a desktop credential. A stale listener, a mismatched revision or failed WSL forwarding must produce a repair screen, never a network-wide bind.
3. Use a fresh isolated [Electron session](https://www.electronjs.org/docs/latest/api/session) per backend lifetime. Serve the existing page and API together over private loopback HTTPS. Trust only the pinned endpoint in that session. Keep ordinary certificate verification everywhere else. No system certificate changes. Have the host [attach a per-launch header](https://www.electronjs.org/docs/latest/api/web-request) only to the exact owned origin, including HTML, assets, API requests, events and audio byte ranges. Recheck redirects and block foreign navigation. Test this transport early in a packaged build.
4. Require the credential on every desktop route and retain [Host and Origin checks](../../src/kakapo/studio/server.py). Keep secrets out of URLs, command lines, page JavaScript, logs and persistent storage. The existing native file proof is separate. Disable Node integration, enable renderer sandboxing and context isolation, validate every IPC sender and allow microphone requests only for the trusted page after user action. Follow the [Electron security checklist](https://www.electronjs.org/docs/latest/tutorial/security).
5. Desktop mode always binds loopback, even if an existing workspace has a phone key. Browser, CLI, MCP and phone clients retain the existing explicit server mode and authentication rules. Explain the mode switch and stop the owner cleanly before switching. Never expose the privileged desktop session to another client.

**Shutdown.** Ask the renderer to flush edits and await backend acknowledgement before closing. Confirm ongoing job cancellation. The supervisor drains writes, stops its owned workers and exits. Pipe closure or a missed heartbeat beyond a grace period triggers cleanup in the guest itself. Recheck ownership after suspend and resume. Never terminate a whole WSL distribution. Native Windows should use [Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) for owned descendants. A user-managed model server must survive Studio exit.

## 3. Files, drafts and upgrades

- Reuse the existing workspace in place. Inspect the old [Windows shortcut](../../scripts/windows/Install-Shortcut.ps1) as data, verify its target and display the distribution, user, folder and project count. Resolve the shared `work` and `studio` links created by [setup](../../scripts/setup/setup.sh). If discovery is ambiguous, let the user locate their previous library before creating an empty one.
- Keep WSL data on its Linux filesystem. Import user-selected files as streams and export via a save dialog with a temporary file and atomic replacement. Do not forward raw host paths as shell commands. For model folders, use an explicitly selected backend-accessible directory or offer a verified copy with a space estimate. Never silently duplicate multi-gigabyte weights.
- [Own chapters](../../src/kakapo/studio/editor/chapters.js) normally live in the workspace. The older `studio.own` fallback and [preferences](../../src/kakapo/studio/editor/state.js) are tied to browser origin. A new port or profile cannot recover them automatically. Provide an export or migration action in the original window, import into a new chapter with confirmation, and retain the original until verified. Never scrape a browser profile.
- Move durable preferences and recovery drafts into per-user workspace storage before changing ports. Flush the 300 ms pending chapter save on close. On failure, keep the window open with retry and export options. Restore the last acknowledged edit after a crash and flag any newer recovery copy.
- Keep native Windows experiments in a separate workspace using exported `.vsproj` copies. Never mount the live WSL workspace as a second writable library. Back up before schema changes and verify restore before offering migration.

## 4. Runtime and release policy

Use uv-managed Python 3.13 and versioned platform locks. Separate the editor from optional workers and weights. Stage, verify, probe and activate an environment before switching to it. An interrupted update must leave the previous installation usable. Keep projects, user models and settings outside all application bundles.

Before replacing shortcuts, start the candidate against a temporary workspace and test its protocol handshake and editor assets. Confirm the selected library identity and project count against the old installation. If the candidate cannot open the library, preserve both installations, explain why and offer to reopen the previous version. Never roll an older application onto data written under an incompatible schema. Restore a backup to a separate folder first.

**Native Windows investigation** — Time-box the first pass to two engineering days. Record the first failing import or real workflow at each step. Package resolution alone is insufficient.

| Area | Required change or proof |
| --- | --- |
| Platform detection | Normalize AMD64 and x86_64 centrally. [Detection](../../src/kakapo/runtime/manifest_rules.py) and [lock generation](../../src/kakapo/runtime/plugins_cli.py) currently disagree. Advertise support only for verified plugin variants. |
| Editor startup | Provide a Windows editor lock and use the selected interpreter directly. [Plugin routes](../../src/kakapo/studio/plugins_api.py) import [share.py](../../src/kakapo/runtime/share.py), which imports Unix-only fcntl. Make disk optimizations optional and verify copy fallback. |
| Files and execution | Replace Unix-only file operations with equivalent Windows protections or disable the affected capability. Keep [model-written code](../../src/kakapo/runtime/sandbox.py) unavailable until supported isolation exists. No unsafe fallback. |
| AI | The Linux lock includes Triton 3.9.0 without a matching Windows x64 wheel in the dependency probe. Resolve each worker separately. Test actual model loading and inference. Report unavailable capabilities with a specific reason. |

**Distribution** — Keep three user-facing installers. Preserve the Mac DMG. Package Windows with NSIS and Linux as an AppImage, validating the installer and first-run experience on the target OS. Build from one verified tag using per-platform runners. Check signatures and digests before replacing any public downloads. Update [asset handling](../../.github/scripts/release_assets.py), the [release workflow](../../.github/workflows/release.yml), tests, download names and installation guides together. Retain the current release until all replacements pass. Use manual application upgrades initially. Defer automatic installation until signed update metadata, compatibility checks and rollback are tested. GitHub rebuilding installers does not update installed apps.

## Release checks

| Test | Pass condition |
| --- | --- |
| Clean install and repair | Windows 11 with WSL2 and Ubuntu x86-64 launch from the app menu. Missing WSL2, no GPU, unavailable network, low disk and interrupted setup give actionable recovery. Installed editor opens offline. |
| Audio | Open Last Train Home, record with permission, seek, mix, edit, save, reopen and export. Check denied microphone access, long playback, range requests and agent event reconnects in the packaged app. Compare dropouts and drift against the existing Chrome path. |
| Data | Upgrade an existing library, recover a legacy draft, close within 300 ms of typing, and test Unicode, spaces, locked output files and a cancelled export. Simulate a failed upgrade, restore a backup and compare project IDs and media checksums. Reinstall without losing projects or weights. |
| Isolation | Race two launches through different aliases, including CLI versus desktop. Only one writer wins. Reject missing credentials, wrong endpoint identity, foreign origins and redirects. A saved phone key cannot expose desktop mode. |
| Lifecycle | Crash the renderer, backend, worker and host separately. Test sleep, resume and a lost WSL control pipe. No orphaned owned workers, duplicated jobs, lost acknowledged edits or shutdown of independent servers. |
| Hardware | For each advertised GPU path, generate one real line, cancel another, restart and reuse the selected model on the target OS. An Ubuntu GPU test alone cannot qualify WSL2 or native Windows. |
| Cost | Compare cold and warm time to editable UI, idle memory across the process tree, installer size, first inference and audio stability against the existing launcher on the same hardware. Investigate regressions before promotion. |

**Remaining work** — Qualify both packaged targets, verify WSL2 forwarding and audio hardware, and add installation discovery, runtime provisioning, independent CLI writer coordination, native Windows process containment and signed upgrades. Keep preview packaging separate from published releases until the checks pass.
