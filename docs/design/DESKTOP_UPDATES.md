# Desktop updates

Use **Settings → General → Check for updates…**. The equivalent menu is **Kakapo** on macOS and **Help** on Windows and Linux. Checks contact GitHub after launch and at most once a day following a successful check. You can disable daily checks and separately opt into previews. You choose when to download and restart. Once you approve a Mac update, Sparkle may finish installing it the next time you quit. Leave the app open and try again when work finishes if it asks you to wait. Save open edits, finish recording and generation, clear unsent assistant messages and close other dialogs or file editors.

The first update from 0.5.5 or earlier requires a manual install. The controls appear only in desktop builds with an embedded verification key. Browser sessions, source installs, AppImage and unpacked Electron builds retain their existing upgrade procedure.

## Installation and recovery

- **Mac DMG** — Sparkle checks the feed, bundle identifier and disk image. Use a copy in Applications. Kakapo keeps one previous app under `~/Library/Application Support/Kakapo/Backups/Kakapo.app.bak`. To recover, quit Kakapo, copy the backup outside that folder, rename the copy to `Kakapo.app` and move it back to Applications. The editor and AI runtimes are versioned separately. The new app can set up the same runtime choice and reuse cached downloads.
- **Windows x64 NSIS** — The installer replaces the previous installation and launches the new app. Windows may still warn about a missing publisher certificate.
- **Linux x86-64 DEB** — The system prompts for authorization through polkit. APT installs a verified copy and Kakapo reopens. If authorization fails, retry or use the package manager.
- On Windows and Linux, **Go Back** in Help or on the start screen selects the previous version after an in-app upgrade. This requires its signed release metadata to remain available. See the [desktop guide](../../desktop/README.md).
- The update replaces application files. Projects, recordings, settings and model directories stay in the workspace. Restoring an older app cannot undo changes to projects. Back up important work before trying previews.

## Release setup

The official release workflow reads a single Ed25519 key pair. Create it once on a trusted maintainer machine and keep a secure offline backup. For example, run this in a private directory outside the checkout with Node 24. The command refuses to overwrite a file and prints only the public value.

```sh
node --input-type=module <<'JS'
import { generateKeyPairSync } from 'node:crypto'
import { writeFileSync } from 'node:fs'
const { publicKey, privateKey } = generateKeyPairSync('ed25519')
writeFileSync('kakapo-update.pem', privateKey.export({format: 'pem', type: 'pkcs8'}), {flag: 'wx', mode: 0o600})
console.log(Buffer.from(publicKey.export({format: 'jwk'}).x, 'base64url').toString('base64'))
JS
```

1. Store the PEM including its header and footer as the `KAKAPO_UPDATE_PRIVATE_KEY` secret in the protected GitHub **release** environment. Limit access to trusted release workflows on protected main.
2. Set repository Actions variable `KAKAPO_UPDATE_PUBLIC_KEY` to the printed base64 value. The variable is public and pins the key in all three builds. Keep the same key across releases. Replacing it directly breaks the trust chain for users on the old key.
3. The [release tag](../../.github/CONTRIBUTING.md#building-release-installers) sets the package version at build time. Use `vX.Y.Z` for stable or `vX.Y.Z-preview` / `vX.Y.Z-preview.N` for prereleases, where N starts at 1. Keep the GitHub prerelease flag consistent with the tag. Set release notes before publication.
4. The [release workflow](../../.github/workflows/release.yml) builds drafts without advertising them. Publishing triggers the existing rebuild. During replacement the old feeds are withdrawn. After the jobs upload the installers, an isolated signing step on protected main checks their digests against GitHub and downloads the DMG. It attaches `kakapo-appcast.xml` and `kakapo-update.json` only after verification. A failed build or missing private key prevents this step from publishing new feeds. Fix the failure and rerun the published rebuild. Use a new version to reach users already on a tag.
5. Check that both feeds are present and test a device on the preceding release. The GitHub listing locates candidates. Sparkle verifies the signed XML and DMG. Electron verifies the signed manifest and the chosen installer’s size and SHA-256 digest. [Apple signing and notarization](MAC_SIGNING.md) happen before upload, independently of update signing.

## Testing

Run `npm ci --prefix desktop`, then `node --test desktop/test/updates.test.mjs tests/update_signing.test.mjs` with Node 24. Mac CI additionally runs Sparkle’s own verifier and builds a test DMG with a throwaway public key. The signing tests generate ephemeral keys and use synthetic payloads.

Before rolling out, test an upgrade between two signed versions on each target OS. Keep a project and a local model in the workspace, try to restart during a job and after a failed save, then confirm the idle upgrade reopens the same workspace. Test cancellation, offline retry, an interrupted download and recovery to the previous app. Test Windows publisher prompts and Linux polkit cancellation on the target systems.
