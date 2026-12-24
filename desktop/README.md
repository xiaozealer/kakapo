# Kakapo desktop preview

This is a development build for Linux and Windows. It runs the same Studio as the Python package, with a separate Electron window and a private connection. The preview installer contains the shell. **Prepare the Python editor separately** using the same source revision. Public installers and the Swift app are unchanged.

## Prepare a test installation

Use a trusted source checkout and an empty test workspace. Keep existing Studio instances closed if they use that workspace. The installation folder contains executable code. Choose a folder you trust, even if you only intend to open a project. This preview does not migrate data from older releases.

**Linux and WSL2** — From the checkout on the Linux filesystem, use uv and Python 3.13. A fresh environment with the editor extras is sufficient for the test. Optional inference workers can be installed separately.

```sh
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -e '.[studio,books,desktop]'
mkdir -p "$HOME/Kakapo-Preview-Workspace"
```

For an existing development environment, run only the install command. On Windows the WSL2 option requires a running WSL2 installation with localhost forwarding. Install Electron on Windows and Python inside the chosen distribution. Enter the distribution name, Linux user and canonical absolute Linux paths without trailing slashes. Use the checkout as the installation and the test directory as the workspace. Do not use a mounted Windows drive. The launcher will never enable WSL, change the default distribution or terminate a distribution.

**Native Windows experiment** — Use an x64 Windows checkout with uv 0.13.10. In PowerShell, run these from the repository root. Use a new, dedicated installation directory.

```powershell
$install = Join-Path $env:LOCALAPPDATA 'Kakapo-Native-Preview'
uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py setup --into $install
uv run --no-project --managed-python --python 3.13.18 scripts/windows/native_editor.py smoke --into $install --report smoke.json
```

Open the installed Kakapo Preview from the Start menu or with `kakapo app`. For an unpacked build, set `KAKAPO_DESKTOP_EXE` to the full path of the preview executable. Select Native Windows in the preview and choose that installation. Create a separate local workspace, then import exported copies of projects. Keep the live WSL library separate. Native Windows GPU workers, model-written programs and the native external file bridge are outside this experiment.

## Build and run

Use Node 24 with npm. From the desktop directory, run `npm ci` and `npm start`. Select the installation and workspace in the setup window. The previous selection is displayed after a successful launch. Opening it requires a click. To use phone or external MCP access, close this window before starting the ordinary server.

The main process starts the selected interpreter, checks the protocol, package version and resolved workspace, and pins the certificate returned on the private control pipe. A new session and secret are used each time. The old browser profile stays separate. Export a legacy browser draft in the updated original browser window, then import the JSON into a new chapter in the desktop editor. Recovery drafts include text and speaker choices. The normal project and chapter files retain the complete edits.

## Verify

- Run `npm test` for adapter and network policy checks. Set `KAKAPO_TEST_INSTALLATION` to the absolute **host-local** installation folder to include the real two-process launch race, credentials and restart checks.
- Run `npm run smoke` for a hidden Electron window, real Python session and disposable workspace. It checks the editor, API, media byte ranges, recording worklet, saved settings and a chapter edit followed immediately by close. It never opens a microphone. The source build defaults to the repository's .venv.
- Run `npm run package -- --win nsis --x64` or `npm run package -- --linux AppImage --x64`. The output is under `dist/`. No publication is performed. For an unpacked app, pass `--dir` and run its executable with `--smoke-test` and the installation variable above.
- [Desktop preview checks](../.github/workflows/desktop-preview.yml) is a manual, read-only workflow for Windows and Linux. It runs the native Windows project checks and the unpacked shell on both systems. WSL2 forwarding, OS microphone permissions, signed installers, GPU inference, interrupted upgrades and the other [release checks](../docs/design/DESKTOP.md#release-checks) still need target hardware.

The packaged Mac build is only a test harness. Keep using the Swift DMG on macOS.
