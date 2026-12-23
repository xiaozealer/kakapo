# Replay Studio's action menus

Use this check to answer a specific question. If a model returns a valid tool call for the current selection, does Studio offer and stage the action with the same parameters as the editor?

The replay supplies the decision at the `assistant/1` boundary. It never fits a model or contacts a model service. It uses synthetic scripts, test tones, disposable workspaces and the repository's test plugins. The labels are original English and Mandarin requests. No recorded user interactions, rendered private media or model output is needed.

## Run locally

Use a trusted checkout with Python 3.13, Studio's test dependencies, the frontend dependencies from `npm ci` and a Playwright browser. The browser uses the same configuration as the Studio E2E tests. Leave port 18793 available or set `KAKAPO_E2E_PORT` to a free local port. Run these commands from the root.

```sh
runner=scripts/director/registry_examples/run.py
python -m pytest -q scripts/director/registry_examples/test_examples.py
python "$runner" --revision HEAD --browser chrome
```

### Check tool discovery

Use the same requests and card checks with the local function-calling adapter. The scripted provider uses the [assistant benchmark](../../assistant_benchmark/model_server.py) to look up a deferred function by its exact public name. Each call must use a function and arguments offered on that turn. No model weights are loaded.

```sh
python "$runner" --revision HEAD --browser chrome --functions default
python "$runner" --revision HEAD --browser chrome --functions on
python "$runner" --revision HEAD --browser chrome --functions selection
python "$runner" --revision HEAD --browser chrome --functions off
```

`default` uses the release setting. `on` uses ranking, `selection` also includes relevant functions based on editor state, and `off` exposes the whole menu. Compare the `native` counts by language. A first-menu hit means the complete scripted request needed zero lookups. Counts include editor controls and exclude replies. The report also lists operations that appear in a menu without a labeled case. This measures reachability. A real model still needs to pick the right function. Function replay requires a revision with the benchmark and cannot export training records.

The main CI job replays the current checkout's commit in Chrome and runs the exporter guard tests. No examples are persisted by CI.

Replay a trusted local commit with the same frontend lockfile. The runtime, bundled UI, registry audit and test fixtures come from a temporary Git archive. The replay scripts and browser menu capture come from the checkout containing this harness.

## What is checked

- [The 62 families](families.txt) are the old editor-opening rows in the [inventory](../../../docs/ACTION_INVENTORY.md). Each one has requests in both languages and both splits. Every labeled route also appears in both languages and splits. Multiple families can share a route.
- The browser captures control keys from the live editor. The fixture chooses a menu using editor state before examining the expected answer. The job menu uses a simulated active job. Review uses the same seeded issue report as the editor tests. Contexts without a matching interactive fixture exercise the server tools alone.
- For each planned operation the replay calls `/api/actions/list`, `/api/actions/preview` and `/api/assistant`. It checks the schema fingerprint, argument constraints, available operations and resulting card. It verifies local handoffs against the control menu. The checks preserve file grants, confirmations, review and model setup as user actions.
- Shared examples also exercise reversible compound edits and waveform edits. The latter compare actual samples before and after the marked interval. Coverage of other operations ends at the preview or handoff unless a case checks more. Use the [editor tests](../../../frontend/tests) and [backend tests](../../../tests) for actual execution, stale previews and undo.

The results measure integration. They cannot establish model accuracy, the quality of generated audio, or readiness of live plugins. The evaluation requests are held apart by normalized text. Some cases share scenes or projects between splits, so the split does not test generalization to new speakers or manuscripts.

## Keep an optional local copy

Without `--output` the runner prints a manifest and discards all files. To keep the verified examples, supply a **new** output directory outside the repository. Add `--exclude /path/to/earlier.jsonl` once per prior draft to reject duplicate requests. The check only compares normalized prompt hashes and never copies records from those files.

```sh
python "$runner" --revision HEAD --output "$HOME/Studio-replay/HEAD"
```

- `train.jsonl` and `eval.jsonl` contain the two serialized messages and a separate trace. A trace records the commit, schema hash, tool fingerprint, actual stage, editor command and whether a server approval was pending. A false server flag can still require a user decision in the editor.
- `menus.jsonl` contains one copy of each versioned menu, excluding project revisions, filenames and pending requests.
- `manifest.json` records the inventory, coverage, split counts and file checksums.

Keep evaluation examples out of training. Review both provenance and target schemas before using any examples for a future fit.
