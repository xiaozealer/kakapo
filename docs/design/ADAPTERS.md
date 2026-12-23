# Model adapters on runtimes

Proposed 2026-12-18. This extends [RUNTIMES.md](RUNTIMES.md) for speech. A compatible model should work
with the runtime's defaults. A bundled model can supply an **adapter** to change just the parts it needs.
We started with mlx-audio and two models, Drama 3 and VoxCPM2; Breeze TTS 2 was the third (2026-12-19). The
interface stays private: see [What three models used](#what-three-models-used).

## The problem

Our two main speech models, VoxCPM2 (`openbmb.voxcpm2`) and Drama 3 (`fishaudio.drama3`), are full plugins.
On a Mac, both use the same library as the bundled `kakapo.mlx-audio` runtime. Its `families.toml` already
lists both families (`voxcpm2`, `fish_drama3`). Adding either as a data-only model today would lose the
studio-specific behavior in the first five rows below.

| Code | VoxCPM2 | Drama 3 |
|---|---|---|
| Lowering: a line's direction → the model's prompt (`lowering.py`, pure) | 183 lines | 156 lines |
| Text rules: pieces, runaway test, cues kept with their words (`*_text.py`) | 68 | 107 |
| Calling the model: load, speak, release (`*_mlx.py`) | 73 | 100 |
| Batch decoding, lines sharing the decode steps (`drama3_batch.py`) | – | 213 |
| design_voice/1 (in `worker.py`) | yes | – |
| **Worker** (`worker.py`): protocol, takes, retry and pick a take, paths | 231 | 230 |
| **The shim** (`_vs_worker.py`), a byte-identical copy in every plugin | 1,143 | 1,143 |

Both workers convert clip URIs to paths, generate takes, keep the first acceptable take or the shortest,
and publish the audio. This is the work to share. The shim already has a single source in
`sdk/kakapo_plugin/_vs_worker.py`. `scripts/sync_shim.py` maintains the copies and `tests/test_shim_copies.py` checks them.

On Mac, both plugins use the shared `voxcpm` environment with **mlx-audio 0.6.5**. The runtime pins **0.6.10**.
Changing the library and moving the workers separately lets us tell which change affected a recording.

## Where the shared code runs

The studio uses the `speak/1` contract for every speech model. Inside the worker, a shared speech
module runs the take loop. It calls the selected runtime's functions, substituting an adapter function only
where the model supplies one.

| Owner | Responsibility |
|---|---|
| Model manifest | Variants, weights, voice modes, controls, operations, presets, output rate and batch limits |
| Studio | Model selection, voice assignment, direction, settings and request caching |
| Shared speech module | Paths, take and batch scheduling, retries, selection, validation, progress, reporting and file cleanup |
| Runtime | Environment, library loading, default lowering and decoding, audio conversion and device memory |
| Optional adapter | Overrides for one model, such as prompt construction, decoding, piece retries or quality checks |

The private module, `_vs_speech.py`, lives once, in the mlx-audio runtime's folder. If a second runtime ever uses
it, it moves to `sdk/kakapo_plugin/` with synchronized copies and the shim's copy checks, not before. The
module imports neither MLX nor PyTorch. It calls the runtime to release device memory and uses the shim for protocol and file handling.
Each loaded model keeps its own process. Models can share a locked environment. An adapter adds no dependencies.

### What changes when switching models

The **manifest is the capability source** for the UI, Director, speech service and worker. The UI offers the
selected model's controls, the Director requests supported directions and the speech service filters the request
against the same declarations. A cloning model gets reference clips within its limits. A preset-only narrator
gets a listed voice assigned to each character. Switching preserves the project's direction and existing audio.
New requests use the selected model's cache identity.

A model added from Hugging Face stays data only. The runtime supplies all defaults, including how to turn a
supported control into library arguments. A bundled adapter can improve that translation. It cannot advertise
a new control or operation by defining a Python function. Adding a model should require no model-id branches
in the UI, Director, speech service or shared module.

## Choose the worker per variant

For bundled speech plugins, let a `[[variant]]` name its runtime and family, with an optional adapter. This is
the one form we aim for. The `[model]` table stays readable for data-only folders that already exist, and Add can
later write the per-variant form instead, so there is one way to say "a runtime runs this". These excerpts omit
unchanged metadata, weights and controls.

```toml
# plugins/fishaudio.drama3/plugin.toml
[plugin]
id = "fishaudio.drama3"

[[variant]]
name = "mlx-4bit"
backend = "mlx"
platforms = ["darwin-arm64"]
runtime = "kakapo.mlx-audio"
family = "fish_drama3"
adapter = "adapter.py"
memory_gb = 27

[[op]]
contract = "speak/1"
sample_rate = 44100
batch = {max = 8, coupled = true}
```

VoxCPM2 keeps one id, one set of presets and both operations. Its NVIDIA build uses OpenBMB's PyTorch package.

```toml
# plugins/openbmb.voxcpm2/plugin.toml
[plugin]
id = "openbmb.voxcpm2"

[[variant]]
name = "mlx-bf16"
backend = "mlx"
platforms = ["darwin-arm64"]
runtime = "kakapo.mlx-audio"
family = "voxcpm2"
adapter = "adapter.py"

[[variant]]
name = "cuda"
backend = "cuda"
platforms = ["linux-x86_64"]
env = "voxcpm"
entry = "worker.py"
```

- Validate each variant in `runtime/manifest_rules.py`. An adapter requires a runtime.
  Reject a variant that declares both a runtime and a local entry or environment. Reject a per-variant runtime
  alongside `[model]`. A missing runtime build affects only that variant. The explicit CUDA worker stays usable
  independently.
- Resolve the code folder, entry, lock and arguments per variant in `runtime/registry.py`. Today `_with_runtime`
  sets one code folder for the whole plugin. Setup, worker launch and restart checks must follow the selected
  variant. Watch both the runtime and model folders for edits when both supply code.
- Only the registry can authorize an adapter, and only for a bundled variant. Resolve the file inside its plugin
  folder and reject paths that escape it. Pass the validated path explicitly to the runtime worker.
  Never discover code by scanning a folder or reading a field from `model.json`. Search and Add never emit adapter declarations.
- Read bundled model facts from the selected variant and its operations in the model's `plugin.toml` under
  `--model`. Data-only models keep the `model.json` path. In particular, the shim normally looks for batch limits
  beside the worker class. Use the **model's** limits here or Drama 3 will silently receive chunks of one.

## Private speech interface

The shared module defines three types used only inside the worker. The host protocol and existing reports stay
the same.

```python
from dataclasses import dataclass
from typing import Literal

@dataclass(frozen=True)
class SpeechRequest:
    text: str                         # words to evaluate, apart from model-specific cues
    params: dict[str, object]         # inputs for the selected decoder, excluding the seed
    seeds: tuple[int, ...]            # ordered, at least one

@dataclass(frozen=True)
class TakeResult:
    path: str                         # temporary WAV allocated by the worker
    seconds: float
    piece_retries: int = 0

@dataclass(frozen=True)
class Assessment:
    action: Literal["accept", "retry"]
    reason: str = ""                  # required with "retry", e.g. "runaway"
```

### Override only what differs

Every adapter hook is optional. Resolve the functions once when loading the model. A runtime implementing the
interface must supply a working loader, lowering function and single-take decoder for its supported families.

| Hook or declaration | Default when absent |
|---|---|
| `load_model(folder) -> model` | Runtime loads the family with its library. |
| `lower(item, settings, *, ref_dur=None) -> (SpeechRequest, report)` | Runtime translates the supported fields and seed into its decoder's inputs. |
| `speak(model, request, seed, out, progress) -> TakeResult` | Runtime generates one attempt at the supplied seed into the assigned temporary WAV. |
| `speak_together(model, requests, seeds, outs, batch, progress) -> list[TakeResult]` | Call the resolved `speak` individually. |
| `assess(request, result) -> Assessment` | Accept valid audio. |
| `DEFAULTS` | Empty mapping. Load and run settings override defaults in that order. |
| `LOAD_SETTINGS` | No additional fixed settings in the load report used for audio cache keys. |
| `RETRY_OFFSETS` | Empty tuple. No additional whole-take attempts. |
| `OPS` | No additional operation handlers. |

For example, a bundled model that needs a particular instruction prefix can delegate everything else to the
runtime's exported default lowering function. The following example assumes the decoder takes `instruct`.

```python
from dataclasses import replace
from runtime_speech import default_lower

def lower(item, settings, *, ref_dur=None):
    request, report = default_lower(item, settings, ref_dur=ref_dur)
    instruction = request.params.get("instruct")
    if instruction:
        params = {**request.params, "instruct": f"Delivery: {instruction}"}
        request = replace(request, params=params)
    return request, report
```

A model that only needs a length guard can supply just `assess`. Its existing `runaway` predicate stays local.

```python
from _vs_speech import Assessment
from model_text import runaway

def assess(request, result):
    if runaway(result.seconds, request.text):
        return Assessment("retry", reason="runaway")
    return Assessment("accept")
```

Validate hook signatures and combinations at load. A custom loader must return a model compatible with the
resolved decoder. Custom lowering must produce inputs that decoder accepts. Check those inputs on the first
request and fail clearly on a mismatch. A batch hook needs a manifest batch limit above one and a working
single-item path for retries. Require a handler for every declared operation and reject undeclared `OPS` entries.
Exercise these combinations with stand-ins before moving a model.

### How the shared module runs a line

1. **Prepare.** Normalize reference and exemplar paths and pass the first clip's duration in seconds as
   `ref_dur`, or `None` if unknown. This keeps lowering pure and preserves VoxCPM2's continuation rule. Lower
   each valid item once. Execute from `request.seeds`. Mirror them into reports that expose `native.seeds`.
   A report field must never control generation.
2. **Generate.** Run every requested take. Batch only single-take items when `speak_together` is present.
   Respect the manifest limit and run option. Keep input order, handle a lone remainder separately and require
   one result per assigned output in order. On an ordinary batch failure discard partial files and run that
   group individually. Cancellation and out-of-memory errors stop the run without fallback.
3. **Validate and assess.** Apply the same checks to single and batched results. Verify the assigned WAV is
   readable, has frames and agrees with the reported duration. Invalid files cannot be accepted. Call
   `assess` on valid results. A model may inspect the audio for silence or use its own quality signal.
   Offer silence trimming as a helper where the model needs it. Preserve intentional pauses by default.
4. **Retry.** `accept` finishes this take. `retry` keeps the attempt as a possible fallback and runs that line
   alone with the next offset added to the original take seed. Stop when offsets run out. Never rerun successful
   batch neighbours. A model that must refuse a result outright raises its failure, as workers do today.
5. **Select.** Keep the first accepted take in request order. If none passed, `speak/1` keeps the shortest
   valid attempt marked `retry` with `reason = "runaway"`. Include initial attempts even when there are no
   retry offsets. Other reasons, such as silence or truncation, never qualify for selection by duration. If
   no attempt qualifies, fail the line with the assessment reason and publish nothing.
6. **Finish.** Preserve the control report and flags. Record selection, batching and retries in the model's
   existing report format. Convert to the declared rate if needed, publish atomically and return audio facts.
   On every exit remove temporary files and invoke the runtime's cleanup function.

### How the models use it

Drama 3 and VoxCPM2 use `seed + 7919 * k` for take `k`, starting at zero. Both preserve the chosen index and
`retried_runaway` flag. Breeze TTS 2 makes one take per item.

- **Drama 3** implements coupled batch decoding and marks initially batched lines. Its assessment requests
  a retry when speech runs long. With `RETRY_OFFSETS = (104729, 209458)`, the shared module retries just that
  line up to twice and keeps the shortest attempt if all run long.
- **VoxCPM2** splits long text inside `speak`, retries runaway pieces with offsets 1000 and 2000, joins the
  pieces and returns the retry count. Its whole-line assessment can mark a runaway for selection, with no
  whole-take offsets. Its `design_voice/1` handler takes `(model, item, settings, out, progress)` and returns
  `(TakeResult, report, flags)`. A design that still runs on after piece retries fails with `reason = "runaway"`,
  as today, and the shared module cleans up without publishing audio.
- **Breeze TTS 2** clones from the voice's first clip and its words and designs voices (`design_voice/1`). Its
  `speak` refuses a take that runs on (raises `LineFailed` with `reason = "runaway"`): with one take and nothing
  to choose instead, the line fails, as it did in its own worker. It has no `assess` and no `DEFAULTS`: its controls
  (cfg, temperature, top_k) have no fixed default (cfg depends on whether there is an instruction), so the run's
  options pass through as they are and the item's `direction.x` overrides them.

## How to prove the migration

### Test the abstraction

Once a runtime implements the interface, each of these additions should work without changing studio code or
the shared speech module.

| Scenario | Proof |
|---|---|
| A new data-only mlx-audio model | Add it from the picker, generate with the defaults and confirm no adapter is imported. Exercise both cloning and preset voices across fixtures. |
| A bundled MLX model with only `lower` | Check the changed prompt reaches the default decoder and the loader, selection and cleanup paths stay unchanged. |

Run `_vs_speech.py` with a fake runtime in a Python environment without MLX or PyTorch. Have the fake decoder
write small WAV files with the standard library and record the seeds it receives. Exercise lowering, retries,
selection and cleanup on success and failure. Verify that the runtime's release function runs on both paths.

Test an assessment-only adapter with no retry offsets and with retries exhausted. When all attempts run long,
keep the shortest. When a silent attempt is shorter than a runaway, only the runaway qualifies. When every
attempt is silent or truncated, verify that the line fails and no file is published.

Check invalid hook combinations. Switch between a cloning model and a preset narrator in a saved project.
Check that the UI, Director and worker agree on controls, that existing audio remains playable and that new
requests use the selected model's cache identity.

### Preserve the two existing voices

Use stand-in models for deterministic checks and real MLX runs for listening, timing and memory. Capture expected
results with the original plugins before replacing either worker.

| Check | Passing result |
|---|---|
| Lowering | Same native inputs, ordered seeds, controls and flags. Cover URI paths, exemplar clips and reference durations at and around VoxCPM2's 3 s and 15 s boundaries. |
| Selection and retries | Same retry seeds, chosen take and flags, including all takes running long, a single runaway in a batch and a voice design that runs on. |
| Batching | Same groups and order for mixed single- and multi-take lines. Check batch size one, a lone remainder and fallback on an ordinary batch failure. |
| Output | Read the WAV headers and verify 16-bit PCM at 44,100 Hz for Drama 3 and 48,000 Hz for VoxCPM2. Check reported duration against frames. |
| Failure handling | Cancel and simulate out-of-memory during single and batch calls. No fallback, partial files or leaked temporary files. |
| Existing projects | Reopen a saved project with its settings, reuse downloaded weights and confirm finished lines and cached requests still hit without generation. |
| Isolation | Reject an adapter on an installed or picker model and a path outside a bundled folder. Verify unchanged data-only speech and transcription behavior and CUDA worker selection. |

Keep plugin ids, versions, variant names, weights entries and effective settings stable during the migration.
Compare both `books.line_key` and `runtime.executor.request_key` on saved fixtures. The latter also includes
the plugin version, variant and weights identity. A matching plugin id alone cannot guarantee a cache hit.

## Rollout

Merge each step separately. Keep the previous working path until the relevant checks pass.

0. **Record a baseline.** Fix voices, directions, seeds and line order. Include short and long Chinese and English
   lines, whispers, events, cloning and voice design. Save audio, reports, elapsed time per line and peak memory.
   For Drama 3, repeat the exact batch membership and order because neighbouring lines affect the result.
1. **Test mlx-audio 0.6.10 in isolation.** Run the existing MLX workers in a separate environment built from
   the runtime lock. Leave the shared `voxcpm` environment intact for Breeze TTS 2, Nemotron diarization, Qwen ASR
   and other users. Check Drama 3's cache, attention and cue splitting against the new library. Stop if listening,
   speed or peak memory regresses. Save the passing 0.6.10 recordings for comparison during the worker moves.
2. **Add variant resolution and the private speech module.** Extract defaults from the MLX speech worker and
   run the fake runtime test with and without adapter overrides before moving either model. Keep
   `tests/test_runtimes.py` passing unchanged. Check setup paths and launch commands for MLX and CUDA under
   the same plugin id. Leave transcription and music alone.
3. **Move Drama 3 first.** Keep its lowering, text rules and batch decoder. Adapt `drama3_mlx.py` into
   `adapter.py`. Run `tests/test_drama3.py` and `tests/test_drama3_batch.py` through the runtime and compare
   real recordings. Retire its worker and shim copy once the checks pass.
4. **Move VoxCPM2 on MLX.** Exercise voice design, continuation and piece retries. Keep its CUDA entry, shim and
   PyTorch implementation. Verify both backends still expose the same operations under one id.
5. **Try a third bundled speech model.** Evaluate Breeze TTS 2 on MLX if its dependencies fit. Document the
   internal interface and review which hooks all three actually need before deciding whether to publish an SDK,
   accept external adapters or provide a template.

## What three models used

Reviewed 2026-12-19, after step 5. Every model runs in the runtime's lock environment; real recordings through the
runtime match each model's old worker byte for byte (`work/baselines/adapters/README.md`).

| Hook or declaration | Drama 3 | VoxCPM2 | Breeze TTS 2 |
|---|---|---|---|
| `load_model` | own: caps MLX's cache at 1 GB, fits its cue splitting | own: mlx-audio's `load` | own: mlx-audio's `load_model` |
| `lower` | own | own | own (clone only; `direction.x`) |
| `speak` | own | own: pieces, piece retries | own: refuses a runaway |
| `speak_together` | own (batch up to 8) | – | – |
| `assess` | runaway → retry | runaway → selection only | – |
| `DEFAULTS` | yes | yes (steps, cfg) | – |
| `LOAD_SETTINGS` | – | – | fixed sampling parameters for cache compatibility |
| `RETRY_OFFSETS` | 104729, 209458 | – | – |
| `OPS` | – | `design_voice/1` | `design_voice/1` |

What this says:

- **Every model replaced the core three: loading, lowering and one take.** None used the runtime's defaults for
  them; those serve the data-only models (`model.json`) that need no code. A bundled model's adapter is therefore
  most of a worker less the protocol: what it gains is the shared take loop, selection, batch fallback, publishing,
  progress and clean-up, and one environment instead of a named one. Two of the loaders may equal the runtime's
  default; not changed, as it is not measured.
- **The rest is used once each.** `speak_together` and `RETRY_OFFSETS` are Drama 3's; `assess` without offsets is
  VoxCPM2's; refusing inside `speak` is Breeze's. Each worked as designed, with no change to `_vs_speech.py` for the
  third model.
- **`OPS` is the same shape twice.** Both designers build a request from a description and make one take with their
  own `speak`. If a third operation appears, it can follow the same `(TakeResult, report, flags)` form.
- **A memory cap belongs in the runtime's default loader.** Drama 3's loader caps MLX's cache; without it the same
  weights peaked 6 GB higher (step 2). VoxCPM2 and Breeze peak where their old workers did, so nothing changes for
  them, but a data-only model gets no cap today.

Decision for now: keep the interface private. All three adapters are bundled and reviewed with the code; an external
adapter would run plugin code inside the runtime's worker, which the registry refuses (adapters are for bundled
variants only). Neither an SDK nor a template is needed until a model from outside the repository asks for one.

Out of scope until a model needs them: scoring takes against each other, a PyTorch runtime using the shared
module, streaming, automatic family batching, preset layering, a common interface for other media, and shared
transcription or similarity checks.

## Trade-offs

This does not make the code much smaller. Drama 3's and Breeze TTS 2's workers and shim copies go (about 1,370 and
1,300 lines). VoxCPM2 keeps both for its CUDA build. Against that come the shared speech module, per-variant resolution in the registry and
manifest rules, hook validation and their tests, a few hundred lines in all. The gain is where the code sits, not
how much of it there is.

The next speech model can reuse take selection, batch recovery, progress reporting and cleanup while keeping
its own direction and decoding rules. A change to that shared code can affect every participating model, which makes
the comparison recordings and failure tests worth keeping. The registry gains per-variant worker resolution,
and VoxCPM2 still needs its CUDA worker. The shared `voxcpm` environment remains for Qwen3-ASR and Nemotron
diarization on a Mac, and for VoxCPM2's CUDA build.

## Local language runtimes

Model Library uses the same runtime choices during Hugging Face inspection and local loading.
The AI agent, director and reviewer retain their own model selections. Conversation state,
tool permissions and the decision to execute a proposed function remain in Kakapo.

| Runtime | How a folder qualifies | Where inference runs |
|---|---|---|
| MLX-LM | The installed loader recognizes the architecture | Studio's serialized MLX thread, or a separate worker when a managed version is chosen |
| MLX-VLM | The configuration matches a reviewed layout in [chat-runtimes.toml](../../src/kakapo/runtime/locks/chat-runtimes.toml) | A separate worker with the selected version or [stable packages](../../src/kakapo/runtime/locks/chat-mlx-vlm.txt) |
| Transformers | A supported causal language model on the PyTorch backend | Studio's existing PyTorch path. The managed Transformers build currently serves plugin workers. |

On Apple silicon, MLX-LM is the first choice when compatible. If several runtimes qualify,
the download screen offers a choice. The server checks the requested runtime against the
pinned revision and saves it in the model folder's `.voice-source.json`. Older downloads
marked `mlx` resolve automatically. A changed selection invalidates the loaded model.

The first verified MLX-VLM layout is OpenBMB's 4-bit MiniCPM5 MoE. MLX-VLM loads the
weights and produces logits. MLX-LM handles sampling, templates and function parsing.
The worker reuses the schema constraints and visible-text filters. It occupies the same
memory slot as other local language models and stops when Studio switches that slot.
The worker supports text. Audio review still needs a compatible audio encoder.

### Extending coverage

A new compatible checkpoint can reuse a family rule. To qualify another MLX-VLM family,
verify the checkpoint format, tokenizer, cache and text logits against the pinned package,
then add its configuration requirements and tests. Test unstructured text, constrained
JSON, tool calls, cancellation and unload with real weights. A new inference library needs
its own trusted loader, dependency lock and worker integration. Model repositories cannot
select an executable or supply Python code.

Setup runs on explicit download, **Set up** in Model Library, or [Settings › Runtimes](RUNTIME_MANAGER.md).
Settings can install versions side by side, validate them, pin models and roll back. If no local model
is ready, the UI reports the narrower check. Compatible builds share environments by lock digest.
Managed environments live outside the repository. Studio reuses compatible installations in `work/envs`.
Changing a runtime preserves model weights. Search and inference never install packages.
