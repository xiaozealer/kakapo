<!-- One sentence that says what is true after this change. -->

## What changes

## How it was checked

<!-- Tests added or changed; what you saw on the real page; what was measured. Say what was NOT checked. -->

- [ ] `ruff check src tests sdk` and `pytest -q` pass
- [ ] Every new string a person can see has English and Chinese entries in `editor/messages.html` or `frontend/src/locales/messages.ts`
- [ ] Docs changed where a command, setting, file or claim changed (`docs/USAGE.md`, `docs/VERIFIED.md`)
- [ ] No private audio, transcripts, voice banks, weights or keys are added

## Contribution rights

<!-- Identify Studio, SDK, mixed, or separately licensed changes. List authors, coauthors and third-party sources and terms. -->

For substantive Studio work, link each rights holder’s existing acceptance or use the statement in
`docs/CLA.md` on the target branch in a separate comment. SDK-only changes use Apache-2.0 without a CLA.
For mixed changes, identify which files belong to each component. Keep authorization documents private.
For outside Studio contributions, `kakapo/cla` waits for the maintainer to verify the final commit. See `docs/CONTRIBUTION_RIGHTS.md`.

- Components: <!-- Studio, SDK, mixed or separately licensed -->
- Authors and coauthors: <!-- every person, with their GitHub name -->
- Employers or organizations with rights: <!-- names, or none -->
- Third-party sources and licenses: <!-- or none -->
- Earlier CLA acceptance: <!-- link to the comment, or none -->
