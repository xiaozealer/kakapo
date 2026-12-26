# Kakapo desktop preview

The Windows x64 installer and the Linux x86-64 `.deb` and AppImage include a private copy of Python 3.13.18 and the Studio editor. On first launch, keep **Built-in editor** selected and click **Open Studio**. Kakapo creates a workspace under the app's user data directory. You can choose an existing local folder instead. No Python setup, WSL2 or model download is needed to edit and export audio.

AI models and their workers are separate. Kokoro 82M runs on native Windows and Linux, with or without an NVIDIA GPU. Other models that can run on native Windows are listed and marked **Experimental** until they are fully tested there. `KAKAPO_PREVIEW_BUILDS=0`, set before the app starts, hides them. If you rely on a model installed in WSL2, keep using your previous launcher for that workflow.

The Windows installer and the `.deb` are on [GitHub Releases](https://github.com/xiaozealer/kakapo/releases), marked experimental. They are not signed. The other public downloads and the Swift app are unchanged.

**On Ubuntu or Debian, use the `.deb`.** Ubuntu 24.04 blocks Chromium's sandbox unless an installed package grants permission, and an AppImage cannot. There the AppImage warns that the sandbox is off and offers to quit or continue without it. The `.deb` also installs `libgomp1` and `libvulkan1`, which local models need. With the AppImage, install them yourself.

## Bring a project over from WSL2

The Windows preview runs Studio directly on Windows. It leaves your existing WSL2 installation and library in place. If a previous preview saved a WSL2 selection, the packaged app defaults to **Built-in editor** and a separate local workspace.

1. Open the project in your previous Studio and choose **Save Project File…**. Select **Every take** when offered and save the `.vsproj` file somewhere Windows can read.
2. Open the preview with a local Windows workspace. Choose **New Project** → **Open Project File…** and select the exported file.
3. Check the tracks and play back the imported copy. Keep the original library separate. The archive carries project audio and edits, so you can test playback without downloading models.

## Updates

The installed Windows app and the `.deb` can update themselves from **Help → Check for Updates…**, the start window or Studio's settings. Kakapo looks for a new version once a day, which contacts GitHub. You can turn that off, and preview versions are only offered if you include them. Nothing is downloaded or installed until you choose it. Kakapo restarts only when Studio has saved and nothing is running. Linux asks for your password.

Each update must be signed with the key built into the app you already have, and is checked again just before it is installed. Windows installers downloaded in a browser are still unsigned by a Windows publisher certificate.

After an update, **Go back to** the version before it is in the same menu and on the start window. Your projects stay as they are, so changes made in the newer version may not open correctly. If Kakapo does not start at all, install a version from [GitHub Releases](https://github.com/xiaozealer/kakapo/releases). Version 0.5.5 and earlier, and the AppImage, are also updated from there.

For release builds, set `KAKAPO_UPDATE_PUBLIC_KEY` to the raw 32-byte Ed25519 public key in base64 and `KAKAPO_UPDATE_TAG` to the release tag. The tag is needed because every preview of a version has the same app version. Without a key, the build has no updater. Installed copies look for `kakapo-update.json` and the exact names in [manifest.ts](src/main/manifest.ts), so renaming the release files breaks their updates. Downloads and settings are kept in `Updates` under the app's user data directory.

## Optional custom installation for development

Use a trusted source checkout and an empty test workspace. Keep existing Studio instances closed if they use that workspace. The installation folder contains executable code. Choose a folder you trust, even if you only intend to open a project. This preview does not migrate data from older releases.

**Linux** — From the checkout on the Linux filesystem, use uv and Python 3.13. A fresh environment with the editor extras is sufficient for the test. Optional inference workers can be installed separately.

```sh
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -e '.[studio,books,desktop]'
mkdir -p "$HOME/Kakapo-Preview-Workspace"
```

For an existing development environment, run only the install command. Select **Custom installation** in the packaged preview. Use the checkout as the installation and the test directory as the workspace.

**Windows** — Use an x64 Windows checkout with uv 0.13.10. In PowerShell, run these from the repository root. Use a new, dedicated installation directory.

```powershell
$install = Join-Path $env:LOCALAPPDATA 'Kakapo-Native-Preview'
uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py setup --into $install
uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py smoke --into $install --report smoke.json
```

Open the installed Kakapo Preview from the Start menu or with `kakapo app`. For an unpacked build, set `KAKAPO_DESKTOP_EXE` to the full path of the preview executable. Select **Custom installation** in the preview and choose that installation. Create a separate local workspace, then import exported copies of projects. The native Windows preview does not run model-written programs or enable the external file bridge.

## Build and run

Use Node 24 with npm. For packaging, install uv 0.13.10 on the build machine. From the desktop directory, run `npm ci` and `npm start`. Select the installation and workspace in the setup window. The previous selection is displayed after a successful launch. Opening it requires a click. To use phone or external MCP access, close this window before starting the ordinary server.

The main process starts the selected interpreter, checks the protocol, package version and resolved workspace, and pins the certificate returned on the private control pipe. A new session and secret are used each time. The old browser profile stays separate. Export a legacy browser draft in the updated original browser window, then import the JSON into a new chapter in the desktop editor. Recovery drafts include text and speaker choices. The normal project and chapter files retain the complete edits.

## Verify

- Run `npm test` for adapter and network policy checks. Set `KAKAPO_TEST_INSTALLATION` to the absolute **host-local** installation folder to include the real two-process launch race, credentials and restart checks.
- `npm test` also covers update signatures, version order, downloads, going back and the Linux install script with a stand-in for `apt-get`. The [desktop preview workflow](../.github/workflows/desktop-preview.yml) also builds two versions on disposable Windows and Ubuntu runners. It serves signed packages from a local test fixture, upgrades and rolls back with NSIS or APT, and checks that the installed app records both changes. The Linux job uses the runner’s sudo access. Check the graphical polkit prompt and cancellation separately on a desktop.
- Run `npm run smoke` for a hidden Electron window, real Python session and disposable workspace. It checks the editor, API, media byte ranges, recording worklet, saved settings and a chapter edit followed immediately by close. It never opens a microphone. The source build defaults to the repository's .venv.
- Build on the target machine with `npm run package -- --win nsis --x64` on Windows or `npm run package -- --linux --x64` on Linux, which makes the `.deb` and the AppImage. The packaging hook stages standalone CPython, checks the wheel hashes and installed dependencies, and imports the editor after removing the build directory. Output stays under `dist/`. For an unpacked app, pass `--dir`. Run the packaged executable with `--smoke-test` to exercise the default setup form in a temporary workspace. Set `KAKAPO_TEST_RESOURCES` to the packaged resources directory for the integration tests.
- [Desktop preview checks](../.github/workflows/desktop-preview.yml) runs on pushes to `feature/desktop-preview` and supports manual dispatch once on the default branch. It installs the Windows package and extracts the Linux AppImage, opens the installed `.deb` with the sandbox on under Ubuntu 22.04 and 24.04, tests project editing, export, recovery and first launch, and publishes nothing. OS microphone permissions, signed installers, GPU inference, interrupted upgrades and the other [release checks](../docs/design/DESKTOP.md#release-checks) still need target hardware.

To save UI screenshots locally, set `KAKAPO_SMOKE_SCREENSHOTS` to an absolute output directory and run the packaged executable with `--smoke-test` from the repository root. It opens the bundled editor in a temporary workspace, skips any narrator download and imports `docs/media/last-train.vsproj`. The captures include the test workspace path. Normal launches do not capture anything.

On an Apple silicon Mac, [vm_testing/vm.sh](../vm_testing/vm.sh) tests the installed `.deb` on Ubuntu 24.04 and the unpacked x64 app on Windows 11. It copies working edits to Git-tracked files into disposable local VMs. Stage new source files first to include them. Both tests require the editor to confirm a save. GitHub Actions also tests the Windows installer.

If a fresh Windows VM stalls at disk selection, check the setup screen with `limactl screenshot kakapo-windows-clean -o setup.png`. Lima can look for storage drivers on the wrong drive when Windows assigns the two installation discs different letters. In Windows Setup, choose **Load driver** and browse the VirtIO disc for the Arm64 storage driver. This affects VM creation only.

The packaged Mac build is only a test harness. Keep using the Swift DMG on macOS.
