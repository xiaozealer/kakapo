# Capability discovery

Studio uses the same report for the model library, the assistant and the timeline. The schema is
`kakapo.capabilities/1` in `runtime/discovery.py`. Reports combine the existing registry, runtime family rules,
structured model metadata and local observations. Listing a model never starts a worker or downloads weights.

## Adding a model

A user can select an existing model in Models or add a compatible repository through the Hub. The runtime integration
reads the relevant metadata. For example, the Demucs integration reads the source list from a small JSON file at the
same revision as its weights. Studio records those names in the generated plugin. Local chat folders supply their
architecture and context window through their configuration. A user does not need to write a manifest for either path.

The runtime author still defines how to recognize compatible families and interpret their files. Unknown architectures
need a compatible loader. Studio never runs repository code to guess what a model can do.

| Call | What it reads | Runs anything? |
|---|---|---|
| `inspect(plugin)`, `reports(reg, op=)` | manifest, runtime family, the observation cache | no |
| `from_hub(facts)` | `hub.inspect` / `hub.search` metadata (config.json, families, listed stems) | no |
| `chat_folder(folder)` | the folder's config and the managed runtime's isolated probe results | no |
| `supports(report, op, needs)` | the report (`stem:<id>`, `lang:<code>`, `voice:<mode>`, a control) | no |
| `validate(plugin)` | starts the set-up worker in its own environment and asks `describe` | worker only; never downloads, refuses a model not set up |
| `record_settings`, `record_run` | what a loaded model reported, what a checked run made (the executor calls them) | no |

## What the installed runtime knows

When Runtime Manager installs or activates MLX Audio or Transformers, it checks for a matching local snapshot.
It runs a missing probe in that version's Python environment with offline mode enabled. The probe reads installed
package metadata and source without loading model weights or importing model implementations from the Hub.

- MLX Audio supplies family names, aliases and a configuration resolver. Studio examines the installed generation
  methods for parameters its worker can pass, and checks for missing imports. Older versions can supply family
  folders and alias tables even when the registry is absent.
- Transformers supplies audio mappings for CTC, speech sequence-to-sequence, waveform and spectrogram models.
  The worker can use new compatible CTC families. Other families may require prompt handling, a processor or
  another pipeline before Studio can offer them.
- Chat previews reuse the active loader's cached architecture and quantization check. Generation and tool use
  still require evidence from a real reply. Output tracks still come from a separator's own declared sources.

Browsing uses the active version's snapshot. Pasting a specific public repository can also read up to 1 MiB of
configuration at its exact revision. An explicit MLX Audio inspection asks the installed resolver once per distinct
configuration, without rescanning the family list. For example, a Parakeet configuration with a
`fluid_speech` object can resolve to Fluid Speech. Reports identify the runtime version and mark support as expected.

Studio retains curated rules for dependency locks, file layouts, conversion, presets and other worker constraints.
If the probe fails or no snapshot is available, Studio uses the bundled catalog. A snapshot is specific to the
environment, installed package metadata, platform, probe and worker rules. Changing the active version changes
the available families. Removal invalidates that version's snapshot. Existing installations can be checked under
**Settings → Runtimes → Advanced → Refresh model support**. Reading Settings never runs a probe.

## Chat installation and verification

When a user installs a Hub chat model, Studio fetches its configuration, tokenizer and template at the selected
revision first. The selected runtime checks those files offline in a separate process before the weight download.
It uses installed configuration classes and allows lossless integer-to-float conversion where the field type requires
it. The loader applies the same conversion in a temporary directory. The original files stay unchanged.

For tokenizers with a response template, Studio renders and parses synthetic replies and, where declared, a
synthetic tool proposal. In native MLX chat the tokenizer reads the full prompt prefix and generated token IDs.
Only public text streams to the editor. A failed parse discards the proposal. Older tokenizers keep their MLX
state machine. A synthetic pass never verifies generation or tool use.

The first usable reply records generation for that checkpoint and runtime. Tool evidence requires a complete
proposal matching the offered functions and their argument schemas. **My models → Test model** requests one
short local generation with a dummy tool. It never invokes a tool or changes role assignments. Testing a different
model can replace the model currently in memory. Installation never initiates this request.

## Optional local metadata suggestions

For an unfamiliar model, **Inspect with local AI** calls `POST /api/hub/suggest` with the repository ID. Studio
reads bounded excerpts of public, ungated `config.json` and `README.md` files from a single Hugging Face revision.
The local agent may load on demand. It has no tools for this request. Studio accepts only literal values found
in the excerpts for architecture, languages, output tracks, sample rate and context length. Each suggestion shows
its source file. Mentioning a word in a model card does not prove that a feature works.

Suggestions are cached separately under `work/metadata-advice` by repository revision, local model identity,
runtime identity, platform and schema. They never change a manifest, enable a download, choose a runtime, or
count as evidence for automatic model selection. Missing evidence leaves the capability unknown.

## Model defaults

`GET /api/model-options` derives controls from each local plugin's operation and variant or the chat
runtime and tokenizer template. A bounded syntax inspection recognises literal lists, tuples and dictionary
keys for reasoning levels without rendering the template. When a local chat architecture is missing from the
catalog, the first load can ask the installed managed loader for a compatibility verdict. The library and
settings views never start that probe.

Read scalar recommendations from the primary checkpoint's `config.json`, nested generation settings and
`generation_config.json`, in increasing precedence. A supported template default can supply reasoning
effort. Reject unknown fields, out-of-range values and ambiguous auxiliary checkpoints. Explicitly disabled
sampling suppresses sampling recommendations. Keep preferences, project overrides and presets separate.

`POST /api/model-options/suggest` takes a model and operation. Studio resolves the repository, revision and
allowed controls from the registry. Only on request, a local agent can extract literal values from one
passage of a public, ungated README. Results remain advisory. Neither source can add a control.

A successful reply or plugin run records the names of settings used for that operation under the existing
discovery identity. This evidence verifies use of a control, never the quality of a recommended value.
Opening settings and inspecting metadata alone provide no such evidence.

## What the evidence means

| State | Meaning |
|---|---|
| Verified | The host checked a successful run or the existing model verification passed for this identity. |
| Expected | A declaration, structured configuration, family rule or loaded model reports the capability. |
| Unknown | The available information does not answer the question. |
| Unsupported | The runtime, platform or declaration rules it out. |

Setup reuses its existing worker handshake. A worker may echo a manifest, so a successful handshake records
`checks.worker` as `checked` and leaves the operation expected. A failed check can be transient.

A chat loader probe can confirm an architecture. A nonempty reply confirms generation. An actual tool call confirms
tool use. For separation, the host checks the exact requested files and their durations before recording which stems
were made. A subset verifies only that subset. Other operations can verify successful execution while more specific
attributes such as every supported language remain expected.

When facts conflict, runtime observations take precedence over structured configuration, then family rules, then
contract defaults. Legacy separators without stem declarations keep their original speech and music behavior.
A new Hub repository with missing output metadata has unknown stems.

## Cache and use

Studio keeps observations in `<workspace>/work/capabilities.json`. The key covers the schema, platform, model
identity and revision, variant, backend and runtime build. Local chat identity includes file signatures. A changed
key invalidates prior results. The cache contains no prompts, generated replies or recordings.

- `GET /api/discovery?op=` lists reports. `GET /api/discovery/{id}` returns a single report.
- `POST /api/discovery/{id}/check` checks an installed local plugin worker without installing or loading the model.
- Models can be filtered by track name. **Separate into Tracks…** offers the selected model's outputs.
- The assistant uses the same reports in `search_models` and `inspect_model`. Both named and automatic separation
  choices use the loaded model's reported stems when available. Existing project and licence restrictions still apply.
