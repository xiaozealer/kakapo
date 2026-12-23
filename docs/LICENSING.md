# Licensing of plugins

*Engineering notes, not legal advice. They describe what the studio records about a model's terms and how it acts on
that record. Whether a particular use is allowed is a question for the licence text itself and, where it matters,
for a lawyer.*

See the [license map](LICENSING-SCOPE.md) for the AGPL-3.0-only Studio and Apache-2.0 SDK. This file is about the models it
runs, each of which comes as a plugin: a folder with a `plugin.toml` (bundled ones in `src/kakapo/plugins/`,
installed ones in `<workspace>/work/plugins/`).

## A plugin has three licences

A model is not one thing with one licence. A plugin's manifest keeps three apart:

| What | Where in `plugin.toml` | Example |
|---|---|---|
| **The plugin's code**: the worker that talks to the studio and drives the model | `[plugin] code_licence` | `Apache-2.0` |
| **The weights**: the model files downloaded from the maker (or converted from theirs) | `[licence] weights`, `url` | `Fish Audio Community License` |
| **The outputs**: the audio the model makes | `[licence] commercial_use`, `outputs` | `no`, `non-commercial` |

They can differ. A plugin's code can be Apache-2.0 while the weights it loads are under a community licence that
limits who may serve them, and some licences reach what the model makes: Breeze TTS 2's licence covers "weights and
what they make", so audio from it is for research and non-commercial use only, whatever licence the plugin's code
has.

No weights are ever part of a plugin or of the studio's package. They are downloaded from the maker's repository (or
converted on your machine from it), under the maker's licence. The studio shows the licence (its name and link in
the Models sheet, and its text where the plugin has it) but never asks you to accept it: as with other local model
tools, such as ComfyUI, using a model is under its licence whether or not a button was pressed. The one agreement is
the maker's own, when the weights' Hugging Face repo is gated: you agree on the repo's page, and the studio says so
and links it before the download (`gated = true` in `[[variant.weights]]`).

The facts in `[licence]`:

- `commercial_use`: `yes`, `conditional` (allowed under a condition, such as a revenue or user cap) or `no`.
- `outputs`: `unrestricted`, `non-commercial`, `conditional` or `attribution` (the outputs must credit the model).
- `hosted_service`: whether a third party may run the model as a service for others: `yes`, `conditional` or `no`.
  Left out, it counts as no.
- `train_on_outputs`: whether the outputs may be used to train or improve other models (IndexTTS 2's licence says no).
- `acceptance`: no longer used. Older manifests that have it still load; the studio reads past it.
- `verified`: set by whoever maintains the registry after reading the licence, never by the plugin's author. An
  installed plugin that says `verified = true` is treated as unverified.

These are facts about the licence written down for a program to act on, not legal conclusions. Licences change, and
a manifest can be wrong.

## What each policy allows

A policy is a filter over those facts. The studio uses it when it chooses a model for you
(`runtime/select.py`), and later also when it loads a model and when it exports.

| Policy | Allows | For |
|---|---|---|
| `personal` | Any model you have installed. Accepting a licence happens when you install, as today. | Your own listening, study and experiments. |
| `commercial-safe` | Models whose weights may be used commercially (`commercial_use = yes`) and whose outputs are `unrestricted`, verified by the registry. A model with a `conditional` licence is allowed only after you have attested that you meet the condition (for example, revenue under the cap). Unverified models count as non-commercial. | Audio you will sell or publish. |
| `hosted` | What `commercial-safe` allows, and only models that may be served to others (`hosted_service = yes`; `conditional` only after you attest). | Running the studio as a service for other people. |

Today every bundled manifest says `verified = false`, because no one has yet done the reading that `verified`
stands for. Under `commercial-safe` and `hosted` the studio therefore chooses no model until that is done.

## What the studio checks, and when

*Engineering rules about recorded licence facts, not legal advice.* The code is `src/kakapo/runtime/policy.py`.

Each project has one of the three policies above (`PATCH /api/projects/{id}` with `policy`). The studio checks the
chosen take of every clip, and everything that take was made from, following each artifact's `inputs` all the way
back. So a line cloned from a voice that Breeze TTS 2 designed is caught, even though VoxCPM2 spoke the line. Three
kinds of fact are checked:

- **The model that made it.** The same rule the studio uses when it chooses a model, so it never chooses a model and
  then refuses what that model made. A `conditional` licence passes once you have attested that you meet its
  condition (`PATCH /api/projects/{id}` with `attest: ["<plugin id>"]`); the project keeps the attestation with its
  date. An unverified licence cannot be attested away.
- **Whose recording it is.** Anything you import is somebody's recording. Its record carries `rights`: `mine`,
  `licensed`, `consent` or `unknown` (the default), with a note and the time you said so
  (`PATCH /api/artifacts/{key}/rights`). Under `commercial-safe` and `hosted`, a clip that is, or was made from, a
  recording of unknown rights is refused. Audio from before the studio kept records counts as unknown.
- **On what basis a voice is used.** A voice of the bank made from someone's recording (an upload, a speaker found in a
  conversation, a bank built from an audiobook, a loaded bank file) keeps the same `rights` object per voice, in the
  bank's `bank_meta.json` (`POST /api/voice/rights`). A clip spoken in a bank voice whose basis is not stated (its
  payload's `voice.name`, else its take's `args.voice`) gives the finding `voice-rights-unknown` under
  `commercial-safe` and `hosted`, with a next step to state it; the summary lists the voices used. A designed voice has
  no basis to state (for lines a book made with it, Breeze TTS 2's licence is not traced yet). The voices are read from
  the bank in use.

A project file from somewhere else (`.vsproj`) cannot vouch for itself. Its records are kept as received: a model a
received record names can only count against the take (if that model's licence fails, the finding stands), never for
it, so under `commercial-safe` and `hosted` each received take is of unknown rights until you state them here. This
holds for your own file opened on another computer too. Audio this studio already holds keeps its own records.

When:

- **Any time**: `GET /api/projects/{id}/licence` gives the report (every problem, per clip) and the summary (which
  models made what, and what the result may be used for under each policy).
- **On export**: the check runs first. If anything fails, nothing is written and the answer is a refusal that names
  the clip, the model and the rule, with what you can do: make the clip again with a model the setting allows, set
  the project to `personal`, attest to a named condition, or say whose recording it is. For example:

  > This project cannot be exported under the commercial-safe setting: clip intro (made by Breeze TTS 2) may not be
  > used that way.
  >
  > Clip intro was made from designed voice.wav, which Breeze TTS 2 made. Breeze TTS 2's licence does not allow
  > commercial use.

  If everything passes, the export is written as before, with the summary beside it as `<file>.licence.json`
  (for example `Ad read 2026-12-05.wav.licence.json`). A `personal` project is never refused; it gets the summary too.

## What a policy does not settle

- **Audio made from other audio.** A voice designed with Breeze TTS 2 is kept as clips, and another model then speaks
  a whole book from those clips. Whether the book inherits Breeze's non-commercial terms is a legal question. The
  conservative engineering default the studio applies is that it does: a piece of audio inherits the output
  restrictions of everything it was made from.
- **The voices themselves.** A voice cloned from someone's recording carries that person's rights, which no model
  licence says anything about. A voice of unknown origin should be treated as not cleared for commercial use.
- **Enforcement.** On your own computer a policy is a safe default and a record, not a lock: anyone can edit a
  manifest. It helps you avoid mistakes; it does not make a use lawful.

## What leaves this computer

Everything the studio does happens on your computer, with one exception you turn on yourself: a plugin whose variant
has `backend = "remote"` sends the text of a step (and, for operations that take audio, the audio) to a service
somewhere else, and receives the result. The bundled one is `generic.http-speech`, a speech service reached over HTTP.

- **When.** Only in a project whose `remote` setting is on (`PATCH /api/projects/{id}` with `{"remote": true}`; every
  project starts with it off, and projects saved before the setting existed read as off), only for a plugin you have
  set up in `<workspace>/work/remote.json`, and only when no model on this computer can do the step and fit in memory.
- **What.** The step's text, its direction words when the service takes them (`instructions`), the preset voice's
  name, and your key, in the request's header. Reference clips are not sent: the bundled plugin cannot clone a voice.
- **How you are told.** The reason the studio gives for its choice says that the text and audio of the step leave this
  computer, and to which host. The record of every clip made that way names the remote variant (`variant: "remote"`)
  and the host (`lowering.native.host`).
- **The key.** `remote.json` holds the name of an environment variable, never the key. The key is handed to the
  plugin's worker in its environment only, and is never written to a project, a clip's record, a log, a job's status or
  an error sentence.

What such audio may be used for is set by the terms of the service you configure, which the studio cannot read. Its
manifest therefore says `conditional`, with that condition named, and `verified = false`: under `commercial-safe` and
`hosted` it is never chosen. Under `personal` it may be, once you have turned remote on for the project.

## The bundled models

From the `[licence]` tables of the bundled plugins (`src/kakapo/plugins/<id>/plugin.toml`); read each licence before relying on this table.

Read `plugin.code_licence` separately from the model terms below. The Studio Director workers use
AGPL-3.0-only. Other bundled adapters declare Apache-2.0 or MIT, and the [optional external IndexTTS implementation](OPTIONAL-WORKERS.md)
uses the bilibili Model Use License. The SDK shim remains Apache-2.0. See [NOTICE](../NOTICE).

| Model | Does | Weights | Commercial use | Outputs |
|---|---|---|---|---|
| VoxCPM2 | speech | Apache-2.0 | yes | unrestricted |
| Fish Audio Drama 3 | speech | Fish Audio Community License | conditional | conditional |
| IndexTTS 2.0 (external) | speech | bilibili Model Use License | conditional | conditional |
| CosyVoice3 0.5B | speech | Apache-2.0 (the card also says "for academic purposes only") | yes | unrestricted |
| Breeze TTS 2 | speech, designed voices | BreezeBlue Research and Non-Commercial License | no | non-commercial |
| dots.tts.edit | editing recorded speech | The [model card](https://huggingface.co/dots-studio/dots.tts.edit) says `other`. The manifest lists Apache-2.0. | unverified | unverified |
| DeepFilterNet 3 | cleaning up a recording | MIT or Apache-2.0, at your option | yes | unrestricted |
| Qwen3.5 4B Translate | translating lines (Dub into Another Language) | Apache-2.0 (on a Mac, LM Studio's 8-bit MLX conversion of it) | yes | unrestricted |
| Mel-Band RoFormer | separating speech from music | MIT | yes | unrestricted |
| Qwen3-ASR 1.7B | transcription | Apache-2.0 | yes | unrestricted |
| Paraformer-zh, CAM++ | transcription, telling voices apart | Apache-2.0 | yes | unrestricted |
| Nemotron 3 Diarization | who speaks when | OpenMDW-1.1 | yes | unrestricted |
| MERaLiON-SER | the mood of speech | MERaLiON Public Licence (MIT terms, with attribution) | yes | unrestricted |
| UTMOS22 | scoring speech quality | MIT | yes | unrestricted (a score) |
| Kakapo Director 0.8B, 2B | splitting and directing text (chat) | Apache-2.0 on both model cards. [Training sources](LICENCE_FACTS.md) need review. | unverified | unverified |
| ACE-Step 1.5 | music | MIT | yes | unrestricted |
| MOSS-SoundEffect 2.0 | sound effects | Apache-2.0 | yes | unrestricted |
| Stable Audio 3 Small-SFX | sound effects | Stability AI Community License (and the Gemma Terms of Use for its text encoder) | conditional | conditional |
| Speech service (HTTP), remote | speech, elsewhere | none here: the terms of the service you configure | conditional | conditional |

Every manifest still says `verified = false`. [LICENCE_FACTS.md](LICENCE_FACTS.md) compares each row with the
publisher's own pages and says what is left to check.

The `conditional` entries, as read on 2026-12-06 ([LICENCE_FACTS.md](LICENCE_FACTS.md)): Drama 3 allows commercial use
under USD 500,000 of annual revenue, with "Built with Fish Audio" shown. For IndexTTS, review the [worker, codec and downstream terms](LICENCE_FACTS.md) independently.
Studio does not mark either model as commercial-safe.

**Music and sound effects (read 2026-12-08).** Of the open models that make music or sound effects, few have weights
whose licence allows commercial use. ACE-Step 1.5 (MIT) makes music and MOSS-SoundEffect 2.0 (Apache-2.0) makes sound
effects; both are bundled with every part of their weights under those licences. Stable Audio 3 Small-SFX is bundled
beside them as a faster sound-effect model for English descriptions, under the Stability AI Community License: free
for commercial use only while annual revenue is under US$1M and after registering with Stability, with "Powered by
Stability AI" shown, and never to train a foundational model on what it makes. Its manifest names those conditions,
so under `commercial-safe` it is used only after you attest to them. MusicGen, AudioGen, TangoFlux, MMAudio and
AudioLDM 2 are non-commercial and are not bundled. What was read, and where, is in
[LICENCE_FACTS.md](LICENCE_FACTS.md).

**Models added from Hugging Face.** A speech model added with Models → **Find a Model…** is someone else's, and nothing
of it is bundled. Its manifest carries the licence tag its Hugging Face page states, read by a program, with
`verified = false` and no conditions: read the model's page before you rely on it.
