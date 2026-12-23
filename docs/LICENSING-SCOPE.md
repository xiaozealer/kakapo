# Kakapo license map

Copyright 2026 Zile Xiao. The Studio and SDK have separate licenses. A distribution that includes
both must preserve the applicable terms for each component.

| Component | License |
| --- | --- |
| Kakapo Studio, including the editor, host, CLI, orchestration, desktop and mobile clients, build scripts and original documentation unless identified below | [GNU AGPL version 3 only](../LICENSE) (`AGPL-3.0-only`) |
| `sdk/` including the shim, conformance kit, protocol schemas, examples and templates | [Apache License 2.0](../sdk/LICENSE) (`Apache-2.0`) |
| Copies of the SDK shim `_vs_worker.py`, shared `src/kakapo/runtime/manifest_rules.py`, `src/kakapo/ops/*.json` and `src/kakapo/tts/degree.py` | Apache-2.0 |
| SDK starter files emitted by `plugins new`, generated Hub plugin manifest templates and Kakapo-authored plugin code samples in `docs/PLUGINS.md` and `docs/design/CONTRACTS.md` | Apache-2.0. The generator implementation itself is part of Studio. |
| Bundled plugin workers | See each `plugin.toml` under `src/kakapo/plugins/` for `plugin.code_licence` and applicable notices. The SDK shim keeps its own terms. Both bundled Director workers are part of Studio. Imported Studio code retains its Studio license. |
| Optional IndexTTS integration | Studio supplies the host descriptor and setup instructions. The [worker](OPTIONAL-WORKERS.md) and weights are obtained separately under their own terms. |
| Third-party material | Original terms and attributions in [NOTICE](../NOTICE), local license files and the web bundle’s `licenses.txt` |

## Using and distributing Studio

You may run Studio commercially under the AGPL. If you distribute covered binaries, provide the
corresponding source under the conditions in section 6. For a modified version supporting remote
interaction, prominently offer all users interacting with it over a network free access to that
version’s corresponding source as described in section 13. Include the relevant build and installation
scripts. A link to an unrelated upstream revision does not supply your changes.

## Writing plugins

Use the standalone SDK and documented worker protocol to develop an independent plugin. Keep the
Apache license and notices with copied SDK files, mark modifications and state your plugin’s own
terms. Copying Studio source, importing Studio internals or forming a combined work requires a
separate review. Running a worker in another process alone does not settle that question.

## Other rights

Kakapo claims no rights in your original projects, scripts or audio just because you use the app.
Exports containing software or third-party material retain the applicable terms for that material.
Studio’s software license does not, by itself, license model weights, training data, recordings,
voices or generated media. Check each model’s terms. No trademark permission or endorsement
is granted by this license map. Descriptive references to Kakapo are welcome.

The contributor agreement concerns submissions to Studio. Running, modifying or redistributing
the public software under its licenses requires no contributor agreement.
