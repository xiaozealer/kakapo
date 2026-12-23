# Runtimes as plugins

Use Settings › Runtimes to manage versions of MLX-LM, MLX-VLM, MLX Audio and Transformers.
The [runtime manager](RUNTIME_MANAGER.md) uses each provider's locks and worker for plugin models.

Status: step 1 built on 2026-12-10 (mlx-audio is the bundled runtime `kakapo.mlx-audio`; models added from
Hugging Face are data only). mlx-audio is at 0.6.10 with its own environment and finds transcription models too. A second runtime,
transformers (PyTorch, on CUDA or a Mac's GPU), runs the models with PyTorch weights for transcription, speech and
music; a third, diffusers, in the same environment, runs the music and sound-effect pipelines (ACE-Step, Stable Audio,
AudioLDM2). A fourth, audio.cpp (a C++ program, its release downloaded as the runtime's own weights), lists the GGUF
models it knows for speech, singing, voice conversion, transcription, music and sound effects. Two more are for
transcription: transcribe.cpp (its GGUF models listed from its own catalog and loaded through its Python bindings, on a
Mac's GPU or through Vulkan on the NVIDIA build) and faster-whisper (Whisper in CTranslate2's format, searched, on the
NVIDIA build only; a Mac is told that mlx-audio and transformers run Whisper there). Neither has run a real model yet:
their workers were tested against stand-ins of the libraries. Steps 2 and 3 are not built. docs/PLUGINS.md describes what is built.

## How singing tasks are discovered

A task can reuse a worker contract. The runtime maps its own task names and options to Studio
capabilities. The editor, planner and voice picker need no model identifiers.

- **Sing Lyrics** requires a dedicated singing route. For a `speak/1` entry with `sings = true`,
  Hub installs the shared singing recipe and sets `auto = false`. The recipe names its provider,
  so narration and singing can coexist. A family that also speaks keeps a separate speech entry.
- **Change the Voice** takes an existing performance and a target recording. A runtime exposes
  `convert_voice/1` and writes a take aligned with the source. Its adapter handles pitch units,
  bounds and automatic pitch adjustment. A model without transposition rejects nonzero shifts.

For audio.cpp, regenerate `families.toml` with `scripts/hub_families_audiocpp.py` when adopting
new runtime specs. The generator reads `svc` with `speaker_reference` and the `text_to_singing`
route of `tts`. For older packages without task metadata, it uses task words in package IDs and
falls back to unlabelled builds when none explicitly match. The shipped catalog is a snapshot.
Downloading a GGUF alone does not teach the runtime a new architecture or update Studio's list.

## The problem

A model needs code that knows its architecture, plus that code's packages. Kakapo has two ways to get them today:

- **A plugin** brings a worker, a lock and its weights, for one model. This works for any architecture, but someone
  has to write it.
- **Find a Model** adds a speech model from Hugging Face with no code, because mlx-audio already knows about 40 speech
  families. That knowledge is hard-coded in the studio: `hub.KINDS` (speech only), `hub/families.toml`, and
  `speech_worker.py` plus a lock copied into every model's folder.

So a music model on Hugging Face cannot be added, even when a library could run it, and every speech model added from
there carries its own copy of the same worker.

ComfyUI has the same three layers: a checkpoint of an architecture it knows is only a file; its core is a library of
architectures; a new architecture needs a custom node, installed into one shared environment. Our gap is the middle
layer, which is fixed in the studio instead of being something a plugin can bring.

## The proposal: three kinds of plugin folder

| Folder | Brings | Runs code? | Example |
|---|---|---|---|
| **Plugin** (as today) | worker, lock, weights, ops | yes | VoxCPM2, ACE-Step 1.5 |
| **Runtime** (new) | worker, lock, the kinds it serves, how to search Hugging Face, how to recognise a repo, its families | yes | mlx-audio |
| **Model** (new, thin) | which runtime and family, weights at a commit, ops, licence | no: data only | Kokoro-82M, Orpheus 3B |

A runtime is a plugin with a `[runtime]` table:

```toml
# plugins/kakapo.mlx-audio/plugin.toml
[plugin]
id = "kakapo.mlx-audio"
[[variant]]
lock = "locks/mlx.txt"
entry = "worker.py"            # today's speech_worker.py, moved here

[runtime]
families = "families.toml"     # today's hub/families.toml, moved here

[[runtime.search]]             # one per kind of work (registry.TASKS)
task = "speech"
pipeline_tag = "text-to-speech"
library = "mlx"
contract = "speak/1"

[runtime.match]                # how a repo is recognised: read, never run
config = ["model_type", "architectures"]
name = true                    # else the repo's name, as mlx-audio itself does
weights = ["*.safetensors"]
```

A model added from Hugging Face is then only this, with no worker and no lock:

```toml
# work/plugins/hf.mlx-community-kokoro-82m-bf16/plugin.toml
[plugin]
id = "hf.mlx-community-kokoro-82m-bf16"
[model]
runtime = "kakapo.mlx-audio"
family = "kokoro"
[[model.weights]]
repo = "mlx-community/Kokoro-82M-bf16"
revision = "<commit read when added>"
[[op]]
contract = "speak/1"           # with its presets, as today
[licence]
weights = "apache-2.0"
verified = false
```

## What changes

1. **Search asks the runtimes.** The model picker searches with every installed runtime's `[[runtime.search]]` for
   that kind, and judges each repo with that runtime's `[runtime.match]` and families. `GET /api/plugins` `findable`
   becomes the union of their kinds. A kind whose runtime is bundled but not set up says so, with Set Up.
2. **Judging stays safe.** Matching is declarative (TOML read by the studio), so searching never runs a runtime's code.
3. **Adding a model runs nothing new.** It is a data-only folder, so no "a plugin's worker is a program" warning is
   needed. Set-up is the weights download, plus the runtime's set-up if that has not happened yet.
4. **One environment per runtime.** A family that needs more packages (Kokoro: misaki, spaCy's English model) gets an
   extras lock kept by the runtime, shared by every model of that family, instead of a lock per model.
5. **The worker is started with the model.** The registry starts the runtime's worker with the model's folder
   (repo, family, weights path), one process per model as today. The worker protocol does not change.
6. **The studio loses its special case.** `hub.KINDS`, `hub/families.toml` and `speech_worker.py` move into the
   bundled mlx-audio runtime. `kakapo/hub` keeps only what every runtime shares: asking Hugging Face, licence
   facts, and writing a model's folder.

## What it buys

- A music or sound-effect library that loads many checkpoints becomes one runtime plugin, and every fine-tune of
  those checkpoints on Hugging Face becomes downloadable from the picker.
- Speech-to-text, voice conversion and others follow the same way, each needing only a runtime.
- New architectures still come as ordinary plugins, each in its own environment. That is stricter than ComfyUI's single
  shared environment, so two models cannot break each other's packages.

## Steps

1. **mlx-audio becomes the first runtime** (bundled). Thin model folders; `hf.*` folders made before keep working as
   ordinary plugins, and `plugins get --replace` rewrites one as a thin model. Nothing the user sees changes.
2. **A second runtime proves the shape**, for music or sound effects: a library that loads many checkpoints of one
   architecture, so the picker finds them on Hugging Face.
3. **The SDK and conformance kit learn the `[runtime]` and `[model]` tables**, with a template for a runtime.

A model of a runtime starts as "not tried with the studio"; `plugins verify` (VERIFY.md) passing on one model of a
family marks that family tried here.

## Open questions

- Which library should the second runtime be? It should load many checkpoints of one architecture and run on Apple
  silicon.
- Should adapters (a LoRA on a model already here) be a fourth folder kind later, or a field of `[model]`?
