# Contracts of the framework

Kakapo-authored plugin code examples in this guide use Apache-2.0. See the [license map](../LICENSING-SCOPE.md).

*The reference for the worker protocol, the operations, the manifest, projects, plans and intents, as the code
implements them. A plugin author starts with [docs/PLUGINS.md](../PLUGINS.md); this file is the detail behind it. The
code cites its sections ("CONTRACTS.md section 9.3"), so a change to a contract changes this file in the same commit.*

## 1. Worker protocol v1

Newline-delimited JSON. The worker reads requests on stdin and writes replies on its original stdout; everything else
it prints goes to stderr. One JSON object per line, UTF-8, no pretty printing. The worker exits when stdin closes.

Which protocol a worker speaks is known before it starts: a plugin's manifest says `protocol = 1`. A manifest that says
`protocol = 0` is *legacy*, for older plugins only (no bundled plugin is one now, and the studio's own steps and
chapter lines ask protocol 1 plugins only): its worker is driven as before protocol 1 (it loads at start, prints
`{"progress":…}` lines and then `{"ready": true, …}`). The host never guesses from output. `WorkerClient` therefore
takes `protocol=0` (legacy) or `protocol=1`.

Every v1 message carries `"v": 1`. Requests have an integer `id`; the reply repeats it. Notifications have no `id`.

```jsonc
// host -> worker                                   // worker -> host
{"v":1,"id":1,"method":"describe"}                  {"v":1,"id":1,"result":{"protocols":[1],"plugin":"openbmb.voxcpm2@1.0.0",
                                                      "variant":"mlx-bf16","ops":["speak/1"],"loaded":false,
                                                      "shim":2}}     // shim: optional, the SDK shim's SHIM_VERSION
{"v":1,"id":2,"method":"load","params":{            {"v":1,"method":"progress","params":{"id":2,"frac":0.4,"stage":"loading the model"}}
   "weights":{"main":"/abs/path"},                  {"v":1,"id":2,"result":{"load_s":11.2,"memory":{"live_mb":4900,"peak_mb":5200},
   "cache":"/abs/dir","tmp":"/abs/dir",                "settings":{"steps":10}}}
   "options":{}}}
{"v":1,"id":7,"method":"run","params":{             {"v":1,"method":"progress","params":{"id":7,"frac":0.5,"stage":"speaking","item":0}}
   "op":"speak/1","options":{},"items":[…]}}        {"v":1,"id":7,"result":{"secs":3.4,"memory":{"live_mb":4900,"peak_mb":7480},
                                                      "items":[{"ok":true,…},{"ok":false,"error":{"code":"failed","message":"…"}}]}}
{"v":1,"method":"cancel","params":{"id":7}}         {"v":1,"id":7,"error":{"code":"cancelled","message":"stopped"}}
{"v":1,"id":9,"method":"shutdown"}                  {"v":1,"id":9,"result":{}}      // then the worker exits
```

- `describe` must answer without loading the model. `run` before `load` answers `error.code = "invalid"`.
- `cancel` is a notification. The run it names must still answer, with `error.code = "cancelled"`. A worker therefore
  reads stdin on a thread while it works. Cancelling an id that is not running is ignored.
- Errors: `{"v":1,"id":n,"error":{"code":…,"message":…,"data":{}}}` with `code` one of `cancelled`, `out_of_memory`,
  `invalid`, `unsupported`, `failed`. `message` is one plain sentence a user can read.
- One `run` at a time per worker. `items` are done in order; a failed item does not fail the run.
- **Stage progress** (optional, shim 5). Call `report_units(progress, done, total, unit, stage)` at actual work
  boundaries. This adds `"work":{"completed":3,"total":15,"unit":"chunks"}` to the notification. The host uses
  the count for this stage only. The legacy `frac` preserves protocol compatibility. Use `progress(None, stage)`
  when the total is unknown and `progress()` for cancellation checks. The Studio view distinguishes measured work
  from labelled, expiring timing estimates and stages of unknown length. Timing history stores hashed keys and
  elapsed seconds for successful requests locally. It needs at least three consistent samples for a new estimate.
- **Streamed output** (optional, both ways): a `progress` notification may carry `"text"`, visible output the item adds
  as it is generated (a delta, in order, with the run's current `frac` and the item's index). A worker sends it only
  when the run asked for it (chat/1's `prose`), and a host that does not read `text` sees ordinary progress. The final
  result is unchanged and is the authority: the host keeps the streamed text only when it equals the answer.
  The SDK shim sends it with `progress(text=...)` (shim 4).
- **Cancel** stops the item under way as soon as the runtime can, not only between items: the host sends it while the
  worker is answering when the user presses Stop. The answer `cancelled` carries the items finished before it in
  `error.data.items`. The Director stops at its next token (the cancel is the stop signal its token loop checks).
- File references are `file://` URIs or absolute paths; the worker accepts both. The host names every output path.

**The code worker** ([`runtime/code_worker.py`](../../src/kakapo/runtime/code_worker.py)) uses the same framing
for the assistant's `run_code` tool, with its own methods: the host sends one `run` (`code`, `tools`, `scratch`,
`output`, `rlimits`) with id 0; the worker sends `call` requests (`tool`, `args`) that the host answers with a
`result` or an `error`, then answers id 0 with the program's value and captured output, or an error carrying the
exception type and a traceback of the program's own frames. It always runs inside the OS sandbox
([`runtime/sandbox.py`](../../src/kakapo/runtime/sandbox.py)); the host treats every line it sends as untrusted.

## 2. Operation `speak/1`

```jsonc
// one item of run.params.items
{"key":"a41f…",                       // the request key; echoed back
 "text":"…","lang":"zh",              // BCP-47 primary tag
 "seed":1234,
 "voice":{"refs":[{"audio":"/abs/ref.wav","text":"what the clip says"}]},   // 1..n clips, the first is the main one
 "direction":{                        // every field optional
   "style_text":"tired, almost a whisper",
   "mood":{"primary":"sad","intensity":0.6,"secondary":null,"mix":0.0},
   "exemplar":{"audio":"/abs/clip.wav","text":"…"},     // a clip whose manner to follow
   "events":[{"kind":"sigh","at":"start"}],            // at: start | end | a character offset
   "strength":0.8,                                      // 0..1, how strongly the direction is applied
   "takes":1,
   "x":{"vendor.plugin":{}}},                           // escape hatch, namespaced by plugin id
 "out":"/abs/out.wav"}

// its result
{"ok":true,"key":"a41f…",
 "audio":{"uri":"/abs/out.wav","sample_rate":48000,"channels":1,"dur":2.31},
 "lowering":{"applied":["style_text","strength"],
             "approximated":{"events":"sigh spoken as a pause"},
             "dropped":["mood.secondary"],
             "native":{"instruct":"(tired, almost a whisper)"}},   // what the model was actually given
 "flags":[]}                          // e.g. "split_long_line", "retried_runaway"
```

A control the plugin does not support is listed under `dropped`, never an error. Mood names: `neutral happy sad
angry fear surprise disgust calm` (a plugin maps or drops others).

## 3. Operation `separate/1`

```jsonc
{"key":"…","audio":"/abs/in.wav","stems":["speech","music"],
 "out":{"speech":"/abs/speech.wav","music":"/abs/music.wav"}}
// result
{"ok":true,"key":"…","stems":{"speech":{"uri":"…","sample_rate":44100,"channels":2,"dur":61.2},
                               "music":{"uri":"…","sample_rate":44100,"channels":2,"dur":61.2}}}
```

Stems keep the input's length exactly, so they stay aligned. A plugin declares the stems it makes in its `[[op]]`
`stems`, in order: ids matching `^[a-z][a-z0-9_]{0,31}$`, unique, at most 16 (`vocals`, `drums`, `bass`, `guitar`,
`piano`, `other`, `speech`, `music`, ...). One that declares none makes `speech`, `music` and `other` (the stems before
they were declared). An item asks for some of its stems; the result has exactly those, one file each at the path asked,
or the item fails and the host keeps nothing of it.

## 4. Manifest `plugin.toml`

The keys the registry validates; those marked "default" may be left out (the
rules and their defaults are one file, `runtime/manifest_rules.py`, copied into the kit; the full table is
`docs/PLUGINS.md` section 1). `[variant_defaults]` holds keys every `[[variant]]` inherits and may give again (a
variant's own `weights` list replaces the inherited one); the smallest accepted manifest is
`tests/test_manifest_rules.py` `SMALLEST`.

```toml
[plugin]
id = "openbmb.voxcpm2"        # publisher.name, lowercase, [a-z0-9.-]
name = "VoxCPM2"
version = "1.0.0"
protocol = 1                   # default 1
code_licence = "Apache-2.0"

[about]
en = "One sentence on what it is good for."
zh = "一句话说明它擅长什么。"

[licence]                      # of the weights and of what they make
weights = "Apache-2.0"
commercial_use = "yes"         # yes | conditional | no
outputs = "unrestricted"       # unrestricted | non-commercial | conditional | attribution
# verified                     # default false: set by the registry maintainer, never by the plugin
# files = ["LICENSE.md"]       # optional, instead of MODEL_LICENSE: the licence files of the weights' Hugging Face repo, read from there

[[variant]]
name = "mlx-bf16"              # default: the backend
backend = "mlx"                # mlx | cuda | cpu | remote: the studio it runs in (mlx: the Mac's, whether the worker uses MLX or PyTorch on the Apple GPU)
platforms = ["darwin-arm64"]   # default by backend: mlx darwin-arm64, cuda linux-x86_64 and windows-x86_64, cpu and remote any
python = "3.11"
lock = "locks/mlx-py313.txt"    # default locks/<name>.txt when it (or a .in, or requirements.in) is there; none: no packages
# no_deps = ["pkg==1.2.3"]     # optional: installed after the lock, each without its dependencies (name==version only)
entry = "worker.py"            # default worker.py; started as: <env python> <plugin folder>/<entry>
memory_gb = 7.5                # peak, corrected at run time by what the worker reports
[[variant.weights]]
name = "main"                  # default main
source = "huggingface"
repo = "mlx-community/VoxCPM2-bf16"
size_mb = 4800
# gated = true                 # optional: Hugging Face serves the repo only to an account that agreed to its terms there
# Weights published as plain files instead: source = "url" and one [[variant.weights.files]] per file, each with
# path (inside the weights folder), url (https://; http:// only to localhost), sha256 (64 hex digits), size_mb and
# optionally unpack = "zip". Set-up fetches, checks and notes each one (runtime/files.py); ready = every file there as
# it was checked. A file or folder already at its path with no note is hashed once and, when it matches, is ready
# (noted, or remembered for the process when the folder is read-only). With unpack, sha256 is the TREE HASH of the
# unpacked content, not of the archive: one sha256 fed, per file in order of its relative POSIX path (sorted by UTF-8
# bytes), path (UTF-8) NUL size (decimal ASCII) NUL bytes; folders, times and modes do not count; __pycache__/,
# *.pyc, .DS_Store, ._* and .<name>.sha256 notes are left out; symlinks count as their target.
# `python -m kakapo.runtime.files --tree-hash <folder>` / `--file-hash <file>` compute them.
# size_mb of the entry defaults to the files' sum. store = "torch_hub" (the studio's own models only)
# keeps them in PyTorch's hub cache instead of <models>/plugins/<id>/<name>/.

[[op]]
contract = "speak/1"
languages = ["zh", "en"]
sample_rate = 48000
batch = 1
[op.voice]
modes = ["clone"]              # clone | design | preset
refs = {min = 1, max = 1, needs_text = false}
[op.direction]                 # each control: native | emulated | none (default: a control left out is none)
style_text = "native"
mood = "emulated"
exemplar = "native"
events = "none"
strength = "emulated"
takes = "native"
```

Plugins are found in `src/kakapo/plugins/<id>/` (bundled; read and started by path, never imported) and in
`<workspace>/work/plugins/<id>/` (installed by `kakapo plugins add`).

## 5. Projects, tracks, clips, artifacts

No book words (`book`, `chapter`, `line`, `narrator`, `character`) in these types or in `project/`, `runtime/`,
`ops/`, `services/`.

On disk, under the workspace:

```
studio/projects/<project id>/project.json     the project, its tracks and its clips; "schema": 1
studio/artifacts/<aa>/<key>.<ext>             audio, named by the SHA-256 of its bytes (first two hex chars as folder)
studio/artifacts/<aa>/<key>.json              its record
```

```jsonc
// project.json
{"schema":1,"id":"p-3f9a","name":"Interview clean-up","kind":"general",      // kind: general | audiobook | …
 "sample_rate":44100,"channels":2,"policy":"personal",
 "created":"2026-12-05T10:00:00Z","updated":"2026-12-05T10:05:00Z",
 "reference":null,                                       // or {"artifact":"<key>","kind":"video","name":"clip.mp4","duration_s":43.71}
 "tracks":[{"id":"t1","name":"Speech","kind":"dialogue",  // kind: dialogue | music | effects | reference
            "layout":"anchored",                          // anchored | flow
            "gain_db":0.0,"mute":false,"solo":false,
            "clips":["c1"]}],
 "clips":{"c1":{"id":"c1","track":"t1","kind":"audio","name":"speech stem",
                "payload":{},                             // what a clip of this kind carries
                "placement":{"start_s":0.0},              // anchored; flow uses {"after":"c0","gap_s":0.45}
                "trim":{"start_s":0.0,"end_s":null},      // null means through the end of the take
                                                          // optional fade_in_s and fade_out_s in seconds
                "gain_db":0.0,
                "pan":-0.25,                              // optional stereo position, -1 left, 0 center (default), +1 right
                "takes":["<artifact key>"],"chosen":0,
                "checks":{},"status":"ok"}}}              // status: ok | stale | failed | pending

// artifact record
{"key":"<sha256>","ext":"wav","sample_rate":44100,"channels":2,"dur":61.2,"bytes":10793644,
 "origin":"imported",                                    // imported | made | legacy
 "op":null,"plugin":null,"variant":null,"weights":null,  // filled when origin = made
 "request_key":null,"args":{},"inputs":[],               // inputs: artifact keys this was made from
 "lowering":null,"licence":{"outputs":"unrestricted","commercial_use":"yes"},
 "made":"2026-12-05T10:01:00Z","secs":null,"name":"interview.wav"}
```

A video reference can exist without an audio clip. Its optional `duration_s` covers picture time from the first displayed frame. Frame times are presentation timestamps relative to that origin. Keep the selection on this clock even when processing a subsection. The editor can show picture beyond the audio. MP4 export trims or pads the mix to the picture. A clip's optional fades use the same raised cosine in live playback and export.

[Sound for picture](../SOUND_FOR_PICTURE.md) adds a `video_sheet` to each generated effects track. A sheet has schema `cues/1`, the picture artifact and the cues assigned to that track. Each cue stores its stable ID, timing, origin, sound description, any evidence and the IDs of its clips. The matching clips carry `video_cue`. A cue may span multiple clips when a provider generates only short takes. The picture and source clips remain separate. Frame-sharing grants are temporary and never enter the archive.


Placement and keeping, beyond the fields above:

- **Anchors.** An `anchored` clip's placement may be `{"start_s", "anchor": "<clip id>", "offset_s"}`: it starts
  `offset_s` after its anchor's start (clamped to 0 and the longest project), and `start_s` is kept as the same time
  for a reader that knows no anchors. A project whose extra names an `anchor_track` has every clip of its `anchored`
  tracks anchored on each save, under the last clip of that track to start at or before it (else the first): an anchor
  already set is kept while its clip is there; a clip moved by hand (a placement of `start_s` alone) or whose anchor is
  gone is anchored again where it is.
- **Placeholders.** A clip whose `status` is not `ok` may carry `extra.placeholder_s`: the length it is drawn and timed
  over until it has its take (a `flow` track's clips after it start where they will).
- **Flow gaps** are whole samples at the project's `sample_rate` (`int(sr × gap_s) / sr`), as a join of the takes has
  them.
- **Locked and hidden tracks.** A track's extra `locked` (a sentence) refuses every change to it or its clips with that
  sentence (4xx); `hidden: true` leaves it out of `GET /api/projects/{id}` unless `?all=1`. The studio keeps a chapter's
  lines this way: the page shows them locked in the Projects view and not at all on the chapter's strip.

### HTTP API (served by the studio, JSON unless noted)

| Method and path | Body | Returns |
|---|---|---|
| `GET /api/projects` | | `[{id, name, kind, updated, duration_s}]` |
| `POST /api/projects` | `{name, kind?}` | the project |
| `GET /api/projects/{id}?all=1` | | the project; each clip gains `dur_s` and `start_s` (resolved for `flow` and anchors too); plus `duration_s`. A `hidden` track and its clips are left out unless `all=1` |
| `PATCH /api/projects/{id}` | `{name?, sample_rate?, channels?}` | the project |
| `DELETE /api/projects/{id}` | | `{ok: true}` |
| `POST /api/projects/{id}/tracks` | `{name, kind, layout?}` | the track |
| `PATCH /api/projects/{id}/tracks/{tid}` | `{name?, gain_db?, mute?, solo?, index?}` | Enabling mute clears solo and vice versa. Mute wins if both are requested. `index` moves it to that place among the tracks (from 0) |
| `DELETE /api/projects/{id}/tracks/{tid}` | | `{ok: true}` |
| `POST /api/projects/{id}/import` | multipart: `file`, `track?` (id), `start_s?` | `{clip, artifact}`; a new track is made when none is named; a video file becomes the project's `reference` |
| `PATCH /api/projects/{id}/clips/{cid}` | `{name?, track?, start_s?, gain_db?, pan?, trim?, chosen?}` | the clip. Stereo multiplies left and right by √(1−pan) and √(1+pan). Mono ignores pan. |
| `DELETE /api/projects/{id}/clips/{cid}` | | `{ok: true}` |
| `POST /api/projects/{id}/export` | `{format: "wav"\|"mp3", channels?: 1\|2}` | `{url, path, duration_s}` |
| `POST /api/projects/{id}/audio/move` | `{revision, clips: [id, ...], track, start_s?}` | Move to an unlocked anchored track. A null track creates an adjacent one with the source settings. Omit start_s to keep placement. |
| `POST /api/projects/{id}/audio/unstack` | `{revision, clips: [id]}` | Separate recordings on the clip’s track without rendering. Keep non-overlapping split sections together. |
| `POST /api/projects/{id}/audio/clip-mute` | `{revision, clips: [id, ...], mute}` | Mute clips independently of tracks, preserving timing. Temporary isolated listening is local to the player. |
| `POST /api/projects/{id}/audio/clip-gain` | `{revision, clips: [id, ...], gain_db}` | Set the clip level from −60 to +24 dB and return an undo token. |
| `POST /api/projects/{id}/audio/split` | `{revision, clips: [id], at}` in timeline seconds | selected right clip, undo token and new revision |
| `POST /api/projects/{id}/audio/merge` | `{revision, clips: [id, ...]}` on one unlocked anchored track | selected joined clip, undo token and new revision |
| `POST /api/projects/{id}/audio/remove-take` | `{revision, clips: [id], take}` with the recording key | Detaches one take from this clip only. If active, choose the previous playable take, then the next. Keep the final take. Returns the clip, revision and undo token. |
| `POST /api/projects/{id}/audio/solo-stems` | `{revision, clips: [id]}` with an original or separated clip | Isolates its stems on independent tracks. Returns the selection, revision and undo token. |
| `POST /api/projects/{id}/audio/undo` | `{revision, token}` from the edit in this session | original selected clip. Stale revisions return 409. Read `edit_revision` from the project with `?all=1`. |
| `POST /api/projects/{id}/run` | `{plan: [{op, plugin?, args, clip?}]}` | `{job}`; progress as for other jobs |
| `GET /api/artifacts/{key}` | | the record |
| `GET /api/artifacts/{key}/audio` | | the audio file (range requests honoured) |
| `GET /api/artifacts/{key}/peaks?n=800` | | `{peaks: [[min, max], …], dur}` for drawing a waveform |

Errors are `{"detail": "one plain sentence"}` with a 4xx status, as the rest of the studio's API does.

## 6. Capabilities (page and director)

`GET /api/capabilities` → what the model in use for each operation can do, built from its manifest:

```jsonc
{"speak":{"plugin":"openbmb.voxcpm2","name":"VoxCPM2","about":{"en":"…","zh":"…"},"memory_gb":7.5,
          "languages":["zh","en"],"voice":{"modes":["clone"],"refs":{"min":1,"max":1}},
          "direction":{"style_text":"native","mood":"emulated","exemplar":"native","events":"none",
                       "strength":"emulated","takes":"native"},
          "events":[],"options":{},"licence":{"commercial_use":"yes","outputs":"unrestricted"},
          "auto":true,"reason":{"en":"Fits in memory and is already installed.","zh":"…"}},
 "separate":{…}}
```

### 6.1 The chapter's speech model, by facts

The speech model of a chapter is any speak/1 plugin that narrates: protocol 1, a variant for this machine, a speak/1 op
whose `[op.voice] modes` include `clone` and whose `auto` is not false, and set up here (`services/speak.py`
`narrates`, `choices`). `GET /api/models` lists them under `speech.options` (`{id, label, available}`); the id is the
plugin's `[catalogue] speech` when it has one (the studio's own: `1.5`, `2.0`, `2.5`, `voxcpm2`, `drama3`), else its
plugin id. `POST /api/model {"speech": id}` chooses one.

`GET /api/info` gains `facts`, read from the chosen model's manifest; the page and the server decide by these, never by
the model's name:

```jsonc
{"plugin":"openbmb.voxcpm2","name":"VoxCPM2",
 "words":true,            // [op.direction] style_text != none: directed in words (director mode "words")
 "takes":true,            // takes != none: a take number per line
 "sounds":["laughing","sigh","Uhm"],  // [op.direction.events] vocab (those of director.SOUND_TAGS), when events != none
 "sound_labels":{},       // [op.direction.events] labels
 "mix":false,             // mood == native: a second mood mixed in
 "delivery":false,        // exemplar != none and not words: a delivery clip per line (director mode "clips")
 "speed":false,"pitch":false,"hold":false,   // "speed", "target", "hold" in [op.x]
 "volume":true,
 "refs":1,                // [op.voice] refs.max
 "batch":null,            // [op.options] batch: {default, choices} from its default and enum
 "memory_gb":8,           // the variant's figure
 "notes":{"mood":{"en":"…","zh":"…"}}}       // [op.notes]
```

`controls`, `sounds`, `sound_labels`, `batch`, `batch_default` and `batches` of `/api/info` are drawn from the same
facts. A line is made only by the speech plugin's worker: when it cannot start the line fails with `"<name> could not
start here: choose another speech model under Models"`.

## 7. Where the plugin kit and the host agree

- **Every `[[op]]` key is known.** A key outside `runtime/manifest.py OP_KEYS` is a manifest problem; the kit's
  `read_manifest` holds the same list. New keys: `auto` (default true; false means `select.choose` never picks the op
  unless it is named), `notes` (`{key = {en, zh}}`, sentences for the page), `labels` inside `[op.direction.events]`,
  and for music/1 `controls` (`[op.controls]`, each `native | emulated | none`) and for separate/1 `stems`.

- **Out of memory** ends the whole run with `error.code = "out_of_memory"` and `error.data = {"retryable": true, "items": [results so far]}`.
  A cancelled run carries the items it finished the same way.
- **A cancel for a run that is queued but not started** counts: that run answers `cancelled`.
- **Item results may arrive early**: a `progress` notification may carry `"item": n, "result": {…}` when item n finishes. The final
  result still lists every item.
- **A direction control the result does not mention** counts as `dropped`.
- **Batches are the worker's affair**: the host sends a run's items as it always did; a worker with `run_items` gets
  them from the shim in chunks of the op's manifest `batch`, and each item still answers on its own (result or error,
  `item finished` progress with its index). Nothing on the wire changes. The shim is written once,
  `sdk/kakapo_plugin/_vs_worker.py`; `scripts/sync_shim.py` makes the 18 copies and a test checks them.
- **Several takes**: the worker writes the best one to `out` and reports `lowering.native.takes` and `lowering.native.chosen`.
- A plugin author starts with `kakapo plugins new <id> --op <contract>` (or from `sdk/template/`), uses the shim
  `sdk/kakapo_plugin/_vs_worker.py` (copied into the plugin folder, standard library only) and checks the plugin with
  `kakapo plugins check <folder> --run` (or `PYTHONPATH=sdk/conformance python -m vs_conformance <plugin folder>`).
  The guide is `docs/PLUGINS.md`.

## 8. More operations

Every item carries `key` (echoed back) and every output path is named by the host, as in `speak/1`. A result that makes audio
describes it as `{"uri", "sample_rate", "channels", "dur"}`. Each operation that takes direction-like input reports `lowering`.

```jsonc
// enhance/1: clean a recording (noise, room). The output keeps the input's length exactly.
{"key":"…","audio":"/abs/in.wav","out":"/abs/out.wav"}
{"ok":true,"key":"…","audio":{…}}

// transcribe/1: words with times. lang null = detect. speakers true = label who speaks.
{"key":"…","audio":"/abs/in.wav","lang":null,"words":true,"speakers":false}
{"ok":true,"key":"…","lang":"en",
 "segments":[{"id":"s1","start":0.00,"end":2.40,"text":"…","speaker":null,
              "words":[{"start":0.00,"end":0.31,"text":"Hello"}]}]}

// edit_speech/1: change a recording's words, or how they are said, in the same voice. text is exactly what the audio
// says; each edit names a span of it by character offsets [start, end) (insert and pause: start = end). Kinds: emotion
// (type and level 1-3, or desc in words), pitch (semitones), rate (factor), replace (text), insert (text), pause, delete.
// said is what the new audio says; lowering (optional) what the model was given, as for speak/1. The model edits at
// most 40 s at once. edits may be empty: the run's options then carry the model's instruction written by hand
// (instructions) or ask only for a clean-up of the whole recording (enhance), and the item is the recording and its
// words to apply them to; with neither, there is nothing to do and the item fails as invalid.
{"key":"…","audio":"/abs/in.wav","text":"The street is quiet.","edits":[{"kind":"replace","start":14,"end":19,"text":"busy"}],
 "seed":7,"out":"/abs/out.wav"}
{"ok":true,"key":"…","audio":{…},"said":"The street is busy."}

// translate/1: text to text, segment by segment, so times can be carried over. dur_s is the time the spoken result should fit.
{"key":"…","from":"en","to":"zh","context":"an interview about bread",
 "segments":[{"id":"s1","text":"…","dur_s":2.4}]}
{"ok":true,"key":"…","segments":[{"id":"s1","text":"…"}]}

// convert_voice/1: the same performance in another voice (speech or singing). The output keeps the input's length exactly.
{"key":"…","audio":"/abs/in.wav","voice":{"refs":[{"audio":"/abs/ref.wav","text":null}]},"pitch_shift":0,"out":"/abs/out.wav"}
{"ok":true,"key":"…","audio":{…},"lowering":{…}}

// music/1: music from a description, with or without sung words.
{"key":"…","prompt":"slow piano, rain outside","lyrics":null,"dur_s":30.0,"seed":7,"out":"/abs/out.wav"}
{"ok":true,"key":"…","audio":{…},"lowering":{"applied":["prompt","dur_s"],"approximated":{},"dropped":["lyrics"],"native":{}}}

// sfx/1: a sound effect from a description.
{"key":"…","prompt":"a wooden door closes","dur_s":2.0,"seed":7,"out":"/abs/out.wav"}
{"ok":true,"key":"…","audio":{…}}

// emotion/1: how strongly each mood is heard in a clip of speech. One number per label the manifest lists; about 1 in all.
{"key":"…","audio":"/abs/clip.wav"}
{"ok":true,"key":"…","scores":{"neutral":0.62,"happy":0.05,"sad":0.21,"angry":0.12}}

// diarize/1: who speaks when. Turns may overlap. A label means something within this recording only.
{"key":"…","audio":"/abs/in.wav","max_speakers":null}
{"ok":true,"key":"…","turns":[{"start":0.00,"end":4.12,"speaker":"0"},{"start":3.80,"end":9.50,"speaker":"1"}],"speakers":["1","0"]}

// chat/1: one message in, the answer out as text. With a schema the answer is JSON that fits it. No sampling.
{"key":"…","prompt":"…","schema":{"type":"object","properties":{"speaker":{"type":"string"}},"required":["speaker"]},"max_tokens":800}
{"ok":true,"key":"…","text":"{\"speaker\": \"Anna\"}","usage":{"prompt_tokens":212,"completion_tokens":9}}
// optional "prose":"answer" in a chat/1 item: the answer's top-level string field a person reads. A worker that can
// sends that field's decoded text as it is written ({"method":"progress","params":{"id":7,"frac":0,"item":0,"text":"Try a"}});
// one that cannot ignores it. Never the JSON around it, a prompt or reasoning.
```

These three read and write no audio files of their own, so the host names no `out`. What each manifest adds under `[[op]]`:
`emotion/1` lists `labels` (the keys of `scores`, in the model's order) and `max_s` (a longer clip is scored on its first
`max_s` seconds and flagged `truncated`); `diarize/1` gives `max_speakers` (the most it can tell apart) and `overlap`
(whether two turns can overlap); `chat/1` gives `json_schema`: `constrained` (the answer cannot leave the schema),
`prompted` (it is asked to follow it; the host checks) or `none`. The studio's own models of these three, and its timed
transcription and music removal, are asked only through their plugins' workers (`services/steps.py`; the chat model
when it is a bundled Director folder: `docs/PLUGINS.md`, "The studio's own steps"). So are the line check's recogniser,
voiceprints, quality scores and voice design, by the four contracts below; no model of any of them runs in the host.

### The judge's text, voiceprints, quality scores and voice design

```jsonc
// transcribe/1, untimed: the words only, as the model wrote them. Both fields were added within version 1 (below).
{"key":"…","audio":"/abs/take.wav","lang":"zh","times":false}
{"ok":true,"key":"…","lang":"zh","segments":[],"text":"早上很安静，我沿着小路慢慢走到村口。","flags":["untimed"]}

// embed_speaker/1: one voiceprint of one speaker. start/end pick a part of the recording (default all of it).
{"key":"…","audio":"/abs/chapter.wav","start":12.40,"end":15.95}
{"ok":true,"key":"…","vector":[0.0132,-0.0871,0.1544],"dim":3,"normalised":true}

// score_quality/1: how well a recording of speech sounds, on the manifest's scale.
{"key":"…","audio":"/abs/clip.wav"}
{"ok":true,"key":"…","score":3.42}

// design_voice/1: one take of a new voice from a description of it. One item, one take; nothing is heard or chosen.
{"key":"…","description":"A man in his fifties, low and slightly husky, unhurried.","text":"The morning was quiet.","lang":"en",
 "seed":7,"direction":{"style_text":"calm, neutral delivery"},"out":"/abs/anchor.wav"}
{"ok":true,"key":"…","audio":{"uri":"/abs/anchor.wav","sample_rate":24000,"channels":1,"dur":5.82},
 "lowering":{"applied":[],"approximated":{"style_text":"added to the description"},"dropped":[],"native":{}}}
```

**`transcribe/1`, untimed and in the model's own words.** Within a version a contract only grows: a new field is
optional, and an item or result without it means what it always did (additive changes only within a major version). So these are two optional fields of `transcribe/1`, not a `transcribe/2`: every worker written so far
stays valid, and the host needs no second contract to ask either kind of model. `times: false` in an item says only the
words are wanted. A worker whose `[[op]]` says `untimed = true` may then skip timing (an aligner) and answer `segments`
as `[]` with the flag `untimed`; it must give `text`. A worker that does not know `times` answers with times, which is
still a right answer, only slower. `text` in a result is the model's own whole text: its words, spacing, punctuation
and case as the model wrote them, before anything cut it into segments (joined segments lose a mark inside a word,
"3.5"). A worker may undo its tokeniser's own marks (spaces between Chinese characters) but adds no punctuation and
corrects nothing. `own_text = true` in the `[[op]]` promises `text` in every answer, timed or not.

**`embed_speaker/1`.** The host compares voiceprints (one voice against its own clips, a take against the voice it should
be, speakers across recordings), so a vector is only ever compared with vectors of the same embedding space. Its
`[[op]]` must give `dim` (the vector's length) and `space` (one word naming the space, compared exactly: two plugins of
one model with the same weights may share it, anything else may not), and may give `sample_rate` (the rate the model
works at; the worker reads any WAV and resamples it itself) and `max_s` (a longer part is heard on its first `max_s`
seconds and flagged `truncated`). The result says whether the vector is `normalised` (unit length: a dot product is the
cosine); the host never assumes it. A part too short for the model, or with no sound in it, fails that item with code
`invalid` and `error.data.reason` `too_short` or `silent`: a vector is never made up. How short is too short for a
*stable* voiceprint (the audiobook's sentences under 0.6 s) is the host's choice, made before it asks.

**`score_quality/1`.** One number per recording. Its `[[op]]` must give `scale = {lowest, highest, better}` (`better` is
`higher` or `lower`) and `measure` (one word naming what the number measures, as `space` does: the host keeps its limits,
such as the floor below which a take is broken, per measure, and never compares scores of two measures), and may give
`sample_rate` and `max_s` as `embed_speaker/1` does. A part with nothing to score fails as in `embed_speaker/1`.

**`design_voice/1`.** A take of a new voice from words about it. `description` is who speaks (gender, age, pitch,
timbre, pace), never a mood; `direction.style_text` is how this take is said. A model with one input for both gets them
joined and says so in `lowering`; a control the result does not mention counts as dropped, as in `speak/1`. One item is
one take: several takes are several items with other seeds, and the same item and seed give the same voice where the
model allows, so a description can be revised without re-rolling the voice. The worker only makes the take. It does not
hear it, score it or pick among takes: the host does that with `transcribe/1` (`times: false`), `score_quality/1` and
`embed_speaker/1`, through whichever plugins it trusts as judges. Clips of the new voice in other words and moods are
`speak/1` in clone mode from the take, by this plugin when it also serves `speak/1` or by any other. A take that runs on
far past its words is not written; the item fails with code `failed` and `error.data.reason = "runaway"`. The `[[op]]`
gives `languages` and `sample_rate`.

A manifest declares each with `[[op]] contract = "<name>/1"` and `languages` where language matters. `[op.direction]` is used by
`speak/1` and `design_voice/1` (`style_text` only) alone; `music/1` lists what it honours under `[op.controls]` (`lyrics`, `dur_s`: `native | emulated | none`).

### What a clip of each kind carries (`payload`)

```jsonc
{"kind":"audio",  "payload":{}}                                           // a recording or a stem
{"kind":"speech", "payload":{"text":"…","lang":"zh","voice":{"refs":["<artifact key>"]},"direction":{},
                             "source":{"clip":"c1","segment":"s1"}}}      // source: what it was dubbed from, when it was
{"kind":"music",  "payload":{"prompt":"…","lyrics":null}}
{"kind":"effect", "payload":{"prompt":"…"}}
```

A transcript is kept on the clip it describes, under `checks.transcript = {"lang", "segments", "by": "<plugin id>"}`.

## 9. Plans, jobs and intents

### 9.1 Plan steps

`POST /api/projects/{id}/run` takes `{"plan": [step, …]}`; a step is `{"op", "plugin"?, "clip"?, "args"}`. Steps run in order.
`plugin` pins a model; without it the model is chosen automatically and the reason is kept.

**References.** Wherever a step expects a clip id (`clip`, `args.clips`), it may instead point at what an earlier step of the same
plan made: `{"step": 0}` (every clip that step touched, in order), `{"step": 0, "pick": "speech"}` (for `separate/1`, the clip of that
stem) or `{"step": 0, "pick": 2}` (the third). References are resolved when the step starts. A reference to a step that failed or made
nothing fails the step with one plain sentence; later steps that do not depend on it still run.

What each operation's step takes and what it leaves on the timeline:

| Operation | The step | On the timeline |
|---|---|---|
| `separate/1` | `clip`, `args.stems` (default `speech`, `music`), `args.original?` (`keep` by default or `mute`), `args.solo?` (boolean, default false) | Each source and stem gets its own track and aligned clip, e.g. `Music · melody`. Rerunning adds takes by source ID and stem. Muting preserves other clips by moving a shared original to a dedicated track. Solo replaces existing solos with the requested outputs. |
| `enhance/1` | `clip` | a new take on that clip, chosen |
| `transcribe/1` | `clip`, `args.lang?`, `args.speakers?` | no audio; the clip gains `checks.transcript` (section 8) |
| `edit_speech/1` | `clip` (its words known: `payload.said` of the take in use, `payload.text`, or a transcript), and `args.words` (what it should say: one replace, insert or delete of whole words is worked out), `args.how?` (how all of it is said, in words) or `args.edits` (as in section 8, offsets into the words; `args.text?`: the words they were made on, refused if the clip says something else now) | a new take on that clip, chosen; `payload.said[<take>]` keeps what it says, so the next edit starts from it |
| `translate/1` | `clip` (it must have a transcript), `args.to`, `args.voice?` | a new `dialogue` track named `<source track> (<to>)` with one `speech` clip per segment at the segment's start, `status: "pending"`, no take yet; payload `text`, `lang`, `source`, `fit_s` (the segment's length) and `voice.refs` (given by `args.voice`, otherwise one artifact cut from the source clip over that segment, so the dub keeps the speaker's voice) |
| `speak/1` | `clip` or `args.clips` (speech clips: text, language, voice and direction come from each payload), or `args.text` and the rest for a new clip | a take on each clip, chosen, `status: "ok"`; `checks.overrun_s` when the take is longer than `payload.fit_s` |
| `convert_voice/1` | `clip`, `args.voice.refs`, `args.pitch_shift?` | a new take on that clip, chosen |
| `music/1` | `args.prompt`, `args.lyrics?`, `args.dur_s`, `args.start_s?`, `args.track?` | a new `music` clip on the named or a new `music` track |
| `sfx/1` | `args.prompt`, `args.dur_s`, `args.start_s?`, `args.track?` | a new `effect` clip on the named or a new `effects` track |

Voice references in `args` are artifact keys, clip ids (the clip's chosen take, trimmed as the clip is) or absolute paths.

### 9.2 Jobs

`POST …/run` answers `{"job": "<id>"}`. `GET /api/jobs/{id}` and `POST /api/jobs/{id}/cancel` answer:

```jsonc
{"id":"…","project":"p-3f9a","state":"queued|running|done|failed|cancelled","error":null,
 "created":1796460000.0,"started":…,"finished":…,          // epoch seconds
 "frac":0.4,"current":1,                                    // overall progress, the running step's index
 "steps":[{"index":0,"op":"separate/1","state":"waiting|running|done|failed|cancelled",
           "plugin":{"id":"…","name":"…","version":"…","variant":"…"},"reason":{"en":"…","zh":"…"},
           "frac":1.0,"stage":"…","cache_hit":false,"items":1,"failed_items":0,
           "clips":["c4","c5"],"artifacts":["<key>",…],"error":null,"secs":3.2}]}
```

A job is `failed` when any step failed. A step that was answered from what was made before has `cache_hit: true` and ran no model.

### 9.3 Intents: what the user asks for, in their words

An intent is a named thing to do (`Remove the music`, `Dub into another language`) that expands into a plan. Intents are data:
one TOML file per group under `src/kakapo/recipes/`, so a new product is a new file. The page never builds plans itself.

| Method and path | Body | Returns |
|---|---|---|
| `GET /api/intents?project=<id>&clip=<cid>` | | the intents that apply (`clip` optional), each as below |
| `POST /api/projects/{id}/intents/{intent}/plan` | `{clip?, params, track?}` | `{plan, preview, runnable}`; nothing runs |

```jsonc
// one intent
{"id":"dub","group":"translate",                         // group: improve | add | translate
 "title":{"en":"Dub into Another Language…","zh":"…"},"about":{"en":"…","zh":"…"},
 "needs":"clip","kinds":["audio","speech"],              // needs: clip | none; kinds: the clip kinds it applies to
 "params":[{"name":"to","label":{"en":"Language","zh":"语言"},"type":"lang","default":"zh"}],
                                                         // type: text | longtext | lang | number | voice | choice (with "choices")
                                                         // value: what a text field starts with, when the recipe asks for a
                                                         // prefill: prefill = "words" is what the clip says now
 "available":true,"missing":null,                        // missing: {"en","zh"} naming the operation that has no model set up
 "plugin":null}                                          // {"id","name"} for an intent a plugin brought (below), else null

// the answer of …/plan
{"plan":[{"op":"separate/1","clip":"c1","args":{"stems":["speech","music"]}}, …],
 "preview":[{"what":{"en":"Split the speech from the music","zh":"…"},"op":"separate/1",
             "model":{"id":"…","name":"…"},"why":{"en":"…","zh":"…"},"missing":null}],
 "runnable":true}
```

A plugin brings intents of its own as files of the same format in its folder's `recipes/` (`recipes.of_plugin`). Such an
intent's id is `<plugin id>:<id>`; its steps for the operations the plugin does carry `plugin = <its id>`, so that plugin runs
them; it is listed for every plugin that loaded, with `available` false and the sentence of what is still needed (set it up,
accept its licence) until the plugin is set up. It may name no other plugin, at least one of its steps must be the plugin's
own, its title may not repeat one of the studio's, and a plugin brings at most 12. Adding a plugin whose `recipes/` is not
right is refused; one that goes wrong later brings none and leaves the rest as they were.

The first intents: `remove-music` (separate), `clean-up` (enhance), `transcribe`, `dub` (separate, transcribe the speech, translate,
speak every new clip), `change-voice` (convert_voice), `add-speech` (speak), `add-music` (music), `add-effect` (sfx).

### 9.4 Other routes

| Method and path | Body | Returns |
|---|---|---|
| `PATCH /api/projects/{id}` | also `{policy?, attest?, withdraw?}` | the project |
| `GET /api/projects/{id}/licence` | | `{report, summary}` (see `runtime/policy.py`) |
| `PATCH /api/artifacts/{key}/rights` | `{basis: "mine"\|"licensed"\|"consent"\|"unknown", note?}` | the rights object |
| `POST /api/projects/{id}/export` | | 409 `{detail, findings, report}` when the policy refuses; otherwise also `licence`, `licence_path` |
| `POST /api/books/{book}/chapters/{n}/open` | | `{project}`: the chapter's own project (its lines are its locked, hidden Narration track; read it with `?all=1`); 409 when the chapter has no lines yet. The page's **Open in Timeline** |
| `GET /api/books/000000000000`, `GET …/chapters/{n}`, `PUT …/lines`, `POST …/open`, `POST …/export` | `PUT`: also `{text?}`; export: `{title?}` (an older page's; the chapter's own name is used) | Chapters of your own (`books.OWN`): chapters of a built-in book made on first read with one empty chapter, never listed by `GET /api/books`, `books.ids()` or `/api/exports`' books. Each chapter has `title` and `named`: not named, `title` is its first words (`Shelf.own_name`: the first sentence when short, else whole words up to 24 characters), set again on each `PUT` with `text`, which then answers `chapter` too. `text` is its source text as typed; its Narration's lock names Your own chapter; Open in Timeline names its project as the chapter is called. Its export is moved into `studio/exports/` (`library.keep`, kind `chapter`) under its `title` and returns `{url, name, project}`. `PATCH`/`DELETE` on the book, merge and book jobs answer 400 "Your own chapter is not a book." |
| `POST /api/books/000000000000/chapters` | | the book (as `GET /api/books/{id}`) and `added`: the new, empty chapter's number, after the others. Numbers are never given again (`book.json`'s `next`) |
| `PATCH /api/books/000000000000/chapters/{n}` | `{title}` | the book; `title` becomes its name (`named: true`, at most 120 characters), `""` gives it its first words back |
| `DELETE /api/books/000000000000/chapters/{n}` | | the book; the chapter's text, lines and project (its Music and Sounds) are deleted, exports kept; the last one deleted, an empty one takes its place. For a book's chapters these three answer 400 "Only chapters of your own are added, renamed or deleted one by one."; 404 for no such chapter |
| `GET /api/books`, `GET /api/books/{id}` | | each book also gives `updated`: when its `book.json` or a chapter's saved state last changed (seconds). The sidebar's one Projects list puts books, My Chapters and projects in that order, the one changed last first |
| `POST /api/books/{book}/chapters/{n}/extras/follow` | `{starts?: {clip id: start_s}}` | `{moved, project}`: how many Music and Sounds clips start elsewhere than in `starts` (the page's), after the chapter's lines are read |
| `POST /api/books/{book}/chapters/{n}/project` | `{name?}` | `{project, clips, skipped}`: a copy of the chapter as a project (kept for older pages; the page opens the chapter itself) |
| `POST /api/own/project` | `{lines, mode?: "own"\|"sample", name?}` | `{project, clips, skipped}` |
| `GET /api/projects/{id}/archive?takes=all\|chosen` | | the project as one `.vsproj` file (a download) |
| `POST /api/projects/open-archive` | multipart `file` | the project it was opened as (a new one) |
| `POST /api/projects/{id}/duplicate` | `{name?}` | the copy |
