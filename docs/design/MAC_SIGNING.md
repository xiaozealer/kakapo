# Signing the Mac download

The GitHub release workflow signs both draft and published Mac installers when the Apple credentials below are present. The Windows and Linux jobs never receive them. Kakapo’s existing update key signs the final download for Sparkle. Apple checks the developer identity and notarization separately.

## One-time setup

1. Join the [Apple Developer Program](https://developer.apple.com/programs/enroll/) or use an existing enrolled team. A free Xcode Personal Team cannot distribute Developer ID apps.
2. Have the Account Holder create a [Developer ID Application certificate](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/) for the Mac app. In Xcode, open **Settings → Accounts → Manage Certificates** for the enrolled team. Choose **Developer ID Application**. If you already have a valid signing identity, use it.
3. In **Keychain Access → My Certificates**, expand the certificate and check that its private key is present. Export the identity as a password-protected `.p12` file outside the checkout. A `.cer` file alone cannot sign builds.
4. Find the ten-character **Team ID** in [Apple Developer membership details](https://developer.apple.com/account/). Generate a dedicated [app-specific password](https://support.apple.com/en-us/102654) for notarization using an Apple Account on that team with two-factor authentication.
5. On a trusted Mac, sign in to GitHub CLI with access to administer the repository’s release environment. From a reviewed checkout of `main`, run the helper below with the path to your export.

```bash
python3 scripts/mac/configure_signing.py "/path/to/Developer ID Application.p12"
```

The helper checks that the [release environment](https://github.com/xiaozealer/kakapo/settings/environments) is restricted to the `main` branch. It prompts for the team ID, email, export password and Apple app-specific password. Enter secrets only in the hidden terminal prompts. Keep your normal Apple Account password, private key, export and signing credentials out of chat, logs and commits. The helper uses standard input for GitHub secrets. It never writes to other environments or changes the existing update key.

| GitHub release environment setting | Kind | Purpose |
| --- | --- | --- |
| `KAKAPO_APPLE_TEAM_ID` | Variable | Selects the certificate team and makes signing mandatory |
| `KAKAPO_MAC_P12_BASE64` | Secret | Base64 of the exported signing identity |
| `KAKAPO_MAC_P12_PASSWORD` | Secret | Unlocks the export |
| `KAKAPO_APPLE_ID` | Secret | Apple Account email for the notary service |
| `KAKAPO_APPLE_APP_PASSWORD` | Secret | Dedicated app-specific password |

The helper writes the team ID first. If setup stops partway through, finish it before running a release. With all five settings absent the workflow warns and preserves the original ad hoc build. With any setting present, missing or invalid configuration blocks the Mac upload. Keep the team ID set during credential rotation.

## Verify before publishing

Use the [private draft procedure](../../.github/CONTRIBUTING.md#building-release-installers) for the next release. A draft keeps the files private on GitHub. The Mac signing step still submits the disk image to Apple for notarization.

The signer runs from protected main after the tagged build finishes. It checks the app identity, release tag and updater key, signs Sparkle’s nested helpers, the app and the disk image with secure timestamps, and waits for Apple to accept the submission. It staples the ticket, validates it, checks Gatekeeper for the image and the app, and recomputes the checksum. The signing identity and notary profile live in a temporary runner keychain that is removed before upload.

Download the draft with Safari on a clean Mac, drag the app into Applications and open it. A first-open confirmation is normal. Stop if macOS cannot verify the developer. Publishing runs a fresh build and signs the update feeds against the final installers. Existing downloads do not change when credentials are configured.

If Apple rejects a submission, use the submission ID printed in the workflow to retrieve the log with your own local notary profile. A long-running submission can continue at Apple after the workflow times out.

```bash
xcrun notarytool log SUBMISSION_ID --keychain-profile kakapo
```

See [Apple’s notarization workflow](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow) and [GitHub’s macOS signing guidance](https://docs.github.com/en/actions/how-tos/deploy/deploy-to-third-party-platforms/sign-xcode-applications).
