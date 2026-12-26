# Writing a Kakapo plugin

A plugin can give an editor a new sound, a menu command or a different model for an existing job. It is a folder with a manifest and a Python worker.

| I want to | Go to |
| --- | --- |
| Make a plugin that runs in a few commands | [Quick start](#quick-start) |
| Build a complete example with a menu command and an assistant skill | [Podcast Rescue](#podcast-rescue) |
| Find the request and response for my model | [The operations](#the-operations) |
| Start from a working sound generator | [Chimes](COMMUNITY.md#plugin-template) |
| Find something to build | [Project ideas](COMMUNITY.md#what-to-build) |

<details>
<summary>Manifest, testing and protocol reference</summary>

| Write it | Test and install it | Go further |
| --- | --- | --- |
| [1. The manifest](#1-the-manifest-plugintoml) | [4. The conformance kit](#4-the-conformance-kit) | [7. Ship it](#7-ship-it) |
| [2. The worker](#2-the-worker) | [5. The edit loop and installing](#5-the-edit-loop-and-installing) | [8. Remote models](#8-models-that-run-somewhere-else) |
| [3. The lowering report](#3-the-lowering-report) | [Installing a plugin](#installing-a-plugin) | [9. The studio's own steps](#9-the-studios-own-steps) |
| [6. Menu tasks](#6-tasks-your-plugin-adds-optional) | [Sharing disk space](#sharing-disk-space-with-the-other-models) | [The protocol in one screen](#reference-the-protocol-in-one-screen) |

</details>

**What is in the folder**

| File | What you control |
| --- | --- |
| `plugin.toml` | The operations you support, model requirements, backends, controls and licenses. |
| `worker.py` | How a request becomes audio or structured data. Your worker can run a local model, call a [remote service](#8-models-that-run-somewhere-else) or synthesize sound with no model. |
| `recipes/*.toml` | Optional [menu tasks](#6-tasks-your-plugin-adds-optional) that gather parameters and connect operations. |
| `skills/*.md` | Optional [guidance for AI Kakapo](#teach-ai-kakapo) on when and how to use your plugin. |

Studio starts the worker as a separate process and talks to it over stdin and stdout. Independent SDK workers run without importing `kakapo`. Some built-in integrations use Studio internals.

**Workers run with your permissions.** Review code before running a worker.

**Licenses.** The [SDK](../sdk/README.md), shim, starter files and Kakapo-authored plugin code examples in this guide use [Apache-2.0](../sdk/LICENSE). Keep `LICENSE_SDK` and identify changes. Declare the terms for your own code and weights separately. See the [license map](LICENSING-SCOPE.md).

## Quick start

Make a quality scorer. You need an activated Studio environment and a recording of your own, here `clip.wav`.

**1. Create the folder.** It passes the conformance kit as it is, with a stand-in result.

```
kakapo plugins new me.mymodel --op score_quality/1
```

```
me.mymodel/
  plugin.toml     the manifest, short: only what is your model's own (section 1)
  worker.py       load() and run_item(); run_item returns a stand-in result
  README.md       the next steps for the operation you chose
  LICENSE_SDK     Apache-2.0 terms for SDK starter files and the shim
  _vs_worker.py   the SDK shim, which speaks the protocol (`kakapo plugins shim me.mymodel` refreshes it)
```

**2. Fill in the manifest.** Write the values of `plugin.toml` that say "fill in". `check` fails and `add` refuses until then.

**3. Check it.** Run this after each edit.

```
kakapo plugins check me.mymodel --run
```

It ends with "The conformance kit passed." or "...found problems".

**4. Add it and try it.** Add it once. `--link` makes the studio use the folder in place.

```
kakapo plugins add me.mymodel --link --setup
kakapo plugins try me.mymodel clip.wav
```

`plugins try` prints each result in one line, here a score on its scale.

**5. Put your model in.** Replace the stand-in in `worker.py`, then repeat step 3.

| Where | What to write |
| --- | --- |
| `load` | Import heavy libraries and load the weights. Find downloaded weights with `self.weights_dir()`. |
| `run_item` | Map the input to your model. Return the result shown in [your operation's section](#the-operations). |
| `requirements.in` | The packages you need. Then run `kakapo plugins lock me.mymodel`. |
| `[[variant.weights]]` in `plugin.toml` | The weights the studio downloads for you ([section 1](#1-the-manifest-plugintoml)). |

**6. Use it for a studio step.** `kakapo steps` lists who answers each step and why not. Name your plugin to make it answer one ([section 9](#9-the-studios-own-steps)):

```
kakapo steps --set quality=me.mymodel
```

A step also asks your `[[op]]` for facts its numbers depend on. The `quality` step, for example, uses only a plugin with `measure = "utmos22-strong"` ([score_quality/1](#score_quality1)). Your operation's section says what its step needs.

### Choose a different starter

`kakapo plugins new --list` prints the fifteen operations with a line on each. Every one has a scaffold. `plugins new` prints the next steps for the one you choose, and the folder's `README.md` repeats them.

| Option of `plugins new` | What it does |
| --- | --- |
| `--op` | The operation. Repeat it for one worker that serves several. |
| `--backend cpu\|mlx\|cuda` | A backend you build for. Repeat it for each. |
| `--voice clone\|preset` | For `speak/1`: speak from the item's clips (`clone`, the default) or in the plugin's own voices ([speak/1](#speak1)). |
| `--dir` | A folder other than `./<id>`. |

`plugins try` takes a recording for an operation that hears one. For `speak/1`, `sfx/1`, `music/1` and `translate/1` it takes `--text "..."` (`translate/1` also needs `--to`). It runs the plugin you name, whether a step would choose it or not.

### Read the results

`plugins check --run` says which Python it starts the worker with. It exits 1 when the kit found problems or a value still says "fill in". `kakapo plugins list` shows, for each plugin:

| Status | Meaning |
| --- | --- |
| **linked** | `add --link` made `<workspace>/work/plugins/<id>` a link to your folder. A changed `*.py` or `plugin.toml` is used on the worker's next start, with nothing to add again. `plugins remove <id>` takes the link away, never your folder. |
| **ready (environment and weights here)** | Set-up is done: the environment is made from the lock and the weights are downloaded. It does not say the worker works. The kit's word does. |
| **kit passed** / **kit failed** | The last `plugins check --run` on its files as they are now. A run on the folder before it was added counts when `add` added those very files. |
| **kit not run since an edit** | A file changed after the last run. |
| **(not in its environment)** | The kit ran the worker with another Python than the plugin's own, as it does for a folder not yet added. |

`plugins verify` goes further. It runs the set-up model on the studio's own work (an audiobook scene for speech, a round trip for transcription, music and sounds of the length asked) and has the studio's models check it. See [VERIFY.md](design/VERIFY.md).

## Podcast Rescue

A guest recorded beside an air conditioner. Now you have a mix with speech, music and low-frequency rumble. Add a **Podcast Rescue** command that splits the recording and filters the speech alone.

```mermaid
flowchart LR
  A[Mixed recording] --> B[Installed separator]
  B -->|speech| C[Your 80 Hz filter]
  B -->|music| D[Unchanged music track]
  C --> E[Cleaner speech track]
```

| Step | You write | You need |
| --- | --- | --- |
| 1. [Build a filter](#build-a-filter) | `worker.py`, `plugin.toml` | Python 3.13 and a voice recording. No model downloads |
| 2. [Add the menu command](#add-the-menu-command) | `recipes/rescue.toml` | A configured `separate/1` provider that can return `speech` and `music` |
| 3. [Teach AI Kakapo](#teach-ai-kakapo) (optional) | `skills/rescue.md` | Nothing more |
| 4. [Test the result](#test-the-result) | | A short recording |

### Build a filter

With the Kakapo CLI on your path, create a starter in a writable directory. If you used the README command, continue with the folder it created.

```sh
kakapo plugins new me.rescue --op enhance/1 --backend cpu
cd me.rescue
```

The starter reads mono audio and writes it back. Replace just the `run_item` method in `worker.py` with this 80 Hz high-pass filter. Keep the generated `load` method and worker entry point.

```python
    def run_item(self, op, item, options, progress):
        import math

        samples, sr = self.read_audio(item, cut=False)
        alpha = sr / (sr + 2 * math.pi * 80)
        previous = filtered = 0.0
        output = []
        for sample in samples:
            filtered = alpha * (filtered + sample - previous)
            previous = sample
            output.append(filtered)
        return {"audio": self.write_audio(item, output, sr), "flags": []}
```

The filter preserves the sample count required by [`enhance/1`](#enhance1). It attenuates bass, including some low voices. Compare the original and filtered takes before keeping the edit. For broadband noise or echo, replace the filter with a suitable model.

Replace the generated `plugin.toml` with this manifest for the example. Use your own publisher, measured resource needs and terms when distributing a different implementation. Setting `auto = false` keeps this specialized filter out of automatic model selection. Its own task can still request it.

```toml manifest
[plugin]
id = "me.rescue"
name = "Podcast Rescue"
version = "0.1.0"
code_licence = "Apache-2.0"

[about]
en = "Reduce low rumble on spoken audio with an 80 Hz high-pass filter."
zh = "使用 80 Hz 高通滤波器减少语音中的低频隆隆声。"

[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"

[[variant]]
backend = "cpu"
python = "3.13"
memory_gb = 1

[[op]]
contract = "enhance/1"
auto = false
```

### Add the menu command

Create `recipes/rescue.toml` in the plugin folder. The first step asks Studio to select a separator. The second passes only the speech stem to your worker. Step numbering starts at zero. Use the [stem names the separator returns](COMMUNITY.md#change-the-singer). A music separator that only returns `vocals`, `drums`, `bass` and `other` cannot supply this recipe’s `speech` stem.

```toml
group = "improve"

[[intent]]
id = "rescue"
needs = "clip"
kinds = ["audio"]
title = {en = "Podcast Rescue", zh = "播客修复"}
about = {en = "Separate music and reduce rumble in the speech.", zh = "分离音乐，减少语音中的低频噪声。"}

[[intent.step]]
op = "separate/1"
clip = "$clip"
args = {stems = ["speech", "music"], original = "mute"}
what = {en = "Separate speech and music", zh = "分离语音和音乐"}

[[intent.step]]
op = "enhance/1"
clip = {step = 0, pick = "speech"}
what = {en = "Filter the speech track", zh = "过滤语音轨道的低频噪声"}
```

### Teach AI Kakapo

For an optional skill, add `skills = ["skills/rescue.md"]` inside the existing `[plugin]` table, then create `skills/rescue.md` with the following content.

```markdown
---
name: reduce-rumble
description: Help choose between filtering a voice and separating a mixed podcast.
when: A user wants to reduce low rumble in a spoken recording.
---
If music sits under the interview, offer a preview that separates the mix
and filters only the speech. Keep the music at its original level.
For isolated speech, skip separation. Explain that the filter
can thin a deep voice and suggest comparing the new take with the original.
```

The assistant can load this as `me.rescue:reduce-rumble`. A skill supplies advice. It cannot register a new tool, approve an edit or grant access to more audio.

### Which recipes can the assistant call?

AI Kakapo reads installed recipes when it builds the tools for a project. A plugin author declares the task once. Kakapo derives the assistant’s arguments from the same form and checks them against the Studio operations. No separate chat integration or skill is required.

| Try asking AI Kakapo | What to check in the plan |
| --- | --- |
| “Use Nightfall to add eight seconds of rain at 0:12.” | The sound preset, duration and timeline position match the request. |
| “Add a two-second bronze bell with Chimes.” | The plugin’s own worker is selected, even if it opts out of automatic selection. |
| “Use Podcast Rescue on this recording. Keep the music and clean only the speech.” | Select the whole recording first. The plan shows separation and the stem sent to the filter. |

**Design a callable recipe**

- Start with `"$clip"` for an editable selection or generate a new layer. Use `{step = 0}` to process an earlier single output. For multiple tracks, select a declared output by name or zero-based index, such as `{step = 0, pick = "vocals"}` or `{step = 0, pick = 1}`. You can process several tracks independently.
- Use the [Studio operation’s](#the-operations) public arguments. A short list of text choices can narrow a free-text prompt to presets. Keep the default in that list. The assistant can find a tool by its provider and preset names.
- A recipe uses its own local worker for operations it supplies. Other steps use eligible local workers. An explicit recipe can select a worker with `auto = false`. General requests still respect that setting.
- Review the plan before rendering. Studio renders on a private copy. For separation, the assistant mutes only the selected clip and plays the new tracks. Set `original = "mute"` for the same playback in the menu. With explicit `original = "keep"`, the assistant keeps the original audible and adds muted tracks that you can audition separately.
- A recipe that matches a built-in workflow such as dubbing uses its existing consent and review steps. A recipe cannot supply private paths, arbitrary project IDs, hidden scripts or new permissions. Actions without a compatible local preview or a valid selection stay out of chat. Check the plugin’s menu and **Models** for setup requirements.

**Another example** — For an already isolated interview, save `recipes/interview.toml` in the same plugin. This recipe filters the recording and sends the new take to a local transcriber.

```toml
group = "improve"

[[intent]]
id = "interview"
needs = "clip"
kinds = ["audio"]
title = {en = "Filter and Transcribe", zh = "过滤并转写"}
about = {en = "Reduce rumble before transcription.", zh = "先过滤低频噪声，再转写。"}

[[intent.step]]
op = "enhance/1"
clip = "$clip"
what = {en = "Filter the interview", zh = "过滤访谈录音"}

[[intent.step]]
op = "transcribe/1"
clip = {step = 0}
what = {en = "Transcribe the filtered take", zh = "转写过滤后的录音"}
```

Try asking AI Kakapo to “reduce the rumble on this interview, then transcribe the cleaned take.” Studio describes tools with its own operation names. Matching a menu title alone does not guarantee a call. [Assistant recipe tests](../tests/test_recipe_ops.py) show which parameter types, selections and references Studio accepts.

### Test the result

From `me.rescue/`, replace `../voice.wav` with a short recording you can use. The first command checks the manifest and reports assistant compatibility for each menu task. A menu-only task includes the reason it cannot run in chat. This check does not load a model. The next two execute the worker. The last links the working folder into Studio for development.

```sh
kakapo plugins check .
kakapo plugins check . --run
kakapo plugins try . ../voice.wav -o ../filtered
kakapo plugins add . --link --setup
```

Listen to the WAV in `../filtered/`. Compare it with the input at the same volume. `plugins try` exercises only the filter. To test both steps, set up a compatible separator, select a mixed **audio** clip in Studio and choose **Podcast Rescue**. Review the two steps before running. If you only have the filter installed, the task stays unavailable until a compatible separator is ready. To test **Filter and Transcribe**, set up a local transcriber and select an isolated interview clip. To unlink the example, run `kakapo plugins remove me.rescue`.

## The operations

| Operation | What the studio uses it for | A step it can answer | `plugins try` takes |
|---|---|---|---|
| [`speak/1`](#speak1) | a chapter's lines (who may narrate: its section), a plan's speech steps, a designed voice's clips | none (design asks it beside `design_voice/1`) | a text |
| [`design_voice/1`](#design_voice1) | Design a Voice, Make Mood Clips, a book job's design | `design` | no |
| [`edit_speech/1`](#edit_speech1) | a line's Edit, Change the Words…, Edit Word by Word… | the line editor | no |
| [`separate/1`](#separate1) | Remove the Music, Dub, Add Voice, an audiobook's music removal | `separate` | a recording |
| [`transcribe/1`](#transcribe1) | Transcribe…, Dub, audiobook transcripts, Add Voice, the line check | `asr`, `judge` | a recording |
| [`embed_speaker/1`](#embed_speaker1) | voiceprints: Add Voice, a designed voice's checks, every sentence of an audiobook | `voiceprint` | a recording |
| [`score_quality/1`](#score_quality1) | the quality of the voice bank's clips, added voices, raw turns, designed takes | `quality` | a recording |
| [`emotion/1`](#emotion1) | the mood scores of the voice bank and added voices, a designed voice's mood clips | `emotion` | a recording |
| [`diarize/1`](#diarize1) | who speaks when: `kakapo diarize`, `speakers`, the several-speakers upload | `diarize` | a recording |
| [`chat/1`](#chat1) | every text step: casting, directing, the assistant | `chat` | no |
| [`sfx/1`](#sfx1) | Add a Sound Effect…, a chapter's Sounds track | none | a text (the prompt) |
| [`music/1`](#music1) | Add Music…, a chapter's Music track | none | a text (the prompt) |
| [`enhance/1`](#enhance1) | Clean Up a Recording | none | a recording |
| [`convert_voice/1`](#convert_voice1) | Change the Voice… | none | no |
| [`translate/1`](#translate1) | Dub into Another Language… | none | a text (each line a segment) and `--to` |

The conformance kit has requests for every one of them (three that must succeed, one that must fail, a cancel), and
`plugins new` has a scaffold for each. `plugins try` runs the ones marked with what it takes; for the others, the kit's
requests (`plugins check --run`) are the way to see results today. The schema of each operation's item and result is
`sdk/conformance/vs_conformance/schemas/<operation>_1.json`; the kit validates against these files. A step is one of the studio's own jobs that any plugin may answer (section 9); an
operation without a step is chosen per plan step, among the plugins that serve it, by licence, language, memory and
`quality`.

### Keys every `[[op]]` may have

Each operation's section shows its own. These mean the same everywhere:

| Key | Default | What the studio does with it |
|---|---|---|
| `contract` | required | the operation and its version, `"speak/1"` |
| `languages` | any | BCP-47 primary tags: a plan step in another language does not choose it; the kit's requests use the first |
| `sample_rate` | not checked | the rate your files come out at (the kit checks each file against it); for an op that hears, the rate it works at |
| `batch` | 1 | items the shim hands `run_items` at once (`batch = 8`, or `{max = 8, coupled = true}` when a result depends on its neighbours) |
| `auto` | true | false: never chosen by itself, only where a setting or a plan names the plugin |
| `quality` | none | a rank among plugins that fit a plan step: higher is chosen first (after the one the studio's own step of the operation uses: section 9) |
| `[op.options]` | none | the run's options, `name = {default = …}` (with `type`, `minimum`, `maximum`, `enum`, `label = {en, zh}`); `load` gets the defaults |
| `[op.x]` | none | your own per-item controls, sent in `direction.x["<your id>"]` (same shape as an option) |
| `max_chars`, `self_guards` | none | read by nothing today; facts for a reader |

Any other key is a manifest problem: the plugin is listed with it and not used, and the kit says the same. Keep notes
as TOML comments. `[op.direction]` (speak/1, design_voice/1, edit_speech/1) lists controls as `native` (the model has
an input for it), `emulated` (your code turns it into something the model has) or `none` (ignored; the default).

### speak/1

**For**: a chapter's lines, the speech steps of a plan (Add Speech…, Dub), and the clips of a voice designed by the
same plugin.

**Who narrates a chapter.** A speak/1 plugin is offered as a chapter's speech model under Models, beside the studio's
own, when it is protocol 1, has a variant for this computer, does not say `auto = false`, and either has `"clone"` in
`[op.voice] modes` (it speaks from the voice's clips) or speaks in voices of its own and lists them (`modes =
["preset"]` with `presets`); it is used once it is set up. That is the whole rule (`services/speak.py` `narrates()`).

**A model of its own voices** lists them, so each voice of a chapter can be given one:

```toml
[op.voice]
modes = ["preset"]
default_preset = "af_heart"
presets = [
  {id = "af_heart", label = "Heart (American)", gender = "female", lang = "en"},
  {id = "bm_george", label = "George (British)", gender = "male", lang = "en"},
]
```

Each voice of the bank is given one (`tts/base.py` `VoiceBank.presets`): the narrator first, then the others in the
bank's order, the default when it is of the voice's gender (its voice card says) and not yet given, else the next of
its gender not yet given, of the line's language when `lang` says. The user can give another under the voice's clips
(**Speaks as**), kept with the bank for that model. The line's item then carries `voice = {preset = "<id>"}` and no
clip. `gender` (`female`, `male`) and `lang` are optional; `label` is what the page shows (the id when it has none).
`plugins new <id> --op speak/1 --voice preset` makes a plugin of its own voices: `modes = ["preset"]`, a worker that
speaks in its own voice and lists `voice.refs` under `lowering.dropped` when an item brings clips. Add `presets` for it
to narrate. Without `--voice` (or
with `--voice clone`) the scaffold is a cloner, `modes = ["clone"]`. Try either with `kakapo plugins try <id>
--text "Hello there."` (`--ref clip.wav --ref-text "..."` hands a cloner its clip; `-o out.wav` names the file).

```toml op
[[op]]
contract = "speak/1"
languages = ["zh", "en"]
sample_rate = 24000         # your files' rate; the kit checks every file
batch = 1
auto = true                 # false: only where named, and never a chapter's narrator
[op.voice]
modes = ["clone"]           # clone (from the clips sent) | design | designed | preset (its own voices only)
refs = {min = 1, max = 3, needs_text = true}   # clips per line; needs_text: each comes with its words
ref_policy = {mood_matched = true}             # send a clip of the line's mood as the main one, when the voice has one
bank = "none"               # "measured": the bank's measured clips go as direction.x.bank, when [op.x] has bank
[op.direction]
style_text = "native"       # words: how it is said
mood = "emulated"           # a mood, turned into words by your code
exemplar = "none"           # a clip whose manner to follow
strength = "emulated"       # how strongly the direction applies, 0 to 1
takes = "native"            # another take is another seed; none: Regenerate makes the same audio
events = {support = "native", vocab = ["laughing", "sigh"], labels = {laughing = "laughs", sigh = "sighs"}}
conflicts = [["mood", "style_text"]]   # controls not used together
[op.direction.prompting]    # how the director writes words for this model
form = "two to four short phrases, the feeling first"
[op.x]
speed = {type = "number", default = 1.0, minimum = 0.5, maximum = 2.0, label = {en = "Speed", zh = "语速"}}
[op.options]
refs = {type = "integer", default = 3, minimum = 1, maximum = 3, label = {en = "Clips per line", zh = "每句片段数"}}
[op.notes]
style_text = {en = "Short words work best.", zh = "简短的描述效果最好。"}
```

What each fact turns on in the studio:

| In the manifest | In the studio |
|---|---|
| `[op.direction] style_text` not `none` | the line is directed in words: the director writes words for each line, the inspector has a Words box |
| `exemplar` not `none` (and `style_text` `none`) | the line is directed by a delivery clip (the director's clips) |
| `mood = "native"` | the inspector offers "Mixed with" (a second mood) |
| `takes` not `none` | Regenerate asks for another take (another seed) |
| `events` `vocab` | the inspector's Sound menu: those of the studio's sound tags (`director.SOUND_TAGS`) the vocab names, shown as `labels` says |
| `[op.x] speed`, `target`, `hold` | the inspector's Speed, Pitch and Hold inputs |
| `[op.voice] refs.max` above 1 | a "Clips per line" setting under Models (`[op.options] refs` gives its default) |
| `needs_text = true` | a clip without its words is refused for this model, in one sentence |
| `[op.options] batch` with an `enum` | a "Batch" setting under Models for a chapter's lines |
| `memory_gb` of the variant | the figure the studio shows while the model is loaded |
| `[op.notes]` | a sentence `{en, zh}` at that control: `mood`, `style_text` ("What works (measured)"), `refs`, `batch`; `<b>…</b>` is kept |

**Reference clips sent to a preset-only plugin.** The kit's speak/1 requests all carry a reference clip, and a plan may
send one. A plugin whose `modes` has no `"clone"` speaks in its own voice, lists `"voice.refs"` under
`lowering.dropped`, and the item succeeds. Failing the item fails the kit's `golden`, `dropped` and `item_failure`
checks.

An item (every field of `direction` is optional; mood names are `neutral happy sad angry fear surprise disgust calm`,
map or drop others), and what `run_item` returns (the shim adds `ok` and `key`):

```json item speak/1
{"key": "a41f", "text": "It was late.", "lang": "en", "seed": 1234,
 "voice": {"refs": [{"audio": "/abs/ref.wav", "text": "what the clip says"}]},
 "direction": {"style_text": "tired, almost a whisper",
               "mood": {"primary": "sad", "intensity": 0.6, "secondary": null, "mix": 0.0},
               "exemplar": {"audio": "/abs/clip.wav", "text": "a line said this way"},
               "events": [{"kind": "sigh", "at": "start"}],
               "strength": 0.8, "takes": 1, "x": {"me.mymodel": {"speed": 1.1}}},
 "out": "/abs/out.wav"}
```

```json result speak/1
{"audio": {"uri": "/abs/out.wav", "sample_rate": 24000, "channels": 1, "dur": 1.42},
 "lowering": {"applied": ["style_text"], "approximated": {"strength": "the word 'slightly'"},
              "dropped": ["events"], "native": {"instruct": "slightly tired"}},
 "flags": []}
```

The first clip of `voice.refs` is the main one. `lowering` is section 3; the shim lists under `dropped` any control the
result does not mention. Write the file with `self.write_audio(item, samples, sr)` or `with self.output(item) as part:`
(section 2). Flags the studio knows: `split_long_line`, `retried_runaway`.

**Errors**: an item without `key`, `text` (or with empty text), `lang` or `out` answers `invalid` before `run_item` is
called; a control you do not have is never an error (list it under `dropped`).

**Steps**: none of its own. The `design` step asks the same plugin for speak/1 with `"clone"` (`design_voice/1`).
Breeze TTS 2's speak/1 sets `auto = false`: it makes the clips of a voice Breeze designed, and is not a narrator.

### design_voice/1

**For**: Design a Voice, Make Mood Clips and a book job's design: a new voice from a description, then its calm and
mood clips cloned from the first take by the same worker's speak/1. The worker makes takes and nothing more: the
studio hears each take with the `asr` step, scores it with `quality` and compares voiceprints with `voiceprint`, and
chooses.

The starter voices of an empty voice bank (`casting/starter.py`) ask it too, of a speech model set up here rather than
of the `design` step: one take per voice, the pitch its only check. VoxCPM2 serves it for that, with `auto = false`,
so it is used when named and Design a Voice stays Breeze TTS 2's. A speech model that only speaks in voices of its own
(section `speak/1`, `presets`) is asked too, after those that design: it says each voice's sentence in one of its voices of
that sex, and the voice's lines keep it.

```toml op
[[op]]
contract = "design_voice/1"
languages = ["zh", "en"]    # of the description and the words
sample_rate = 24000
batch = 1
[op.direction]
style_text = "emulated"     # how this take is said: joined to the description when the model has one input for both
[op.x]
temperature = {type = "number", default = 0.9, minimum = 0.1, maximum = 1.5, label = {en = "Temperature", zh = "温度"}}
```

```json item design_voice/1
{"key": "d1", "description": "A calm, warm voice of a woman in her forties.", "text": "Hello, and welcome.",
 "lang": "en", "seed": 7, "direction": {"style_text": "calm, neutral delivery"}, "out": "/abs/take.wav"}
```

```json result design_voice/1
{"audio": {"uri": "/abs/take.wav", "sample_rate": 24000, "channels": 1, "dur": 2.1},
 "lowering": {"applied": [], "approximated": {"style_text": "joined to the description"}, "dropped": [], "native": {}},
 "flags": []}
```

One item is one take; for several the studio sends several items with other seeds. The same item and seed should give
the same voice, so a description can be revised without re-rolling it.

**Errors**: a take that runs on far past its words is not written: `failed` with `data = {"reason": "runaway"}`. An item
without `key`, `description`, `text`, `lang` or `out` answers `invalid` before `run_item`.

**Step**: `design`, when the plugin also serves speak/1 with `"clone"` in `[op.voice] modes` (that speak/1 may say
`auto = false`). The bundled default is Breeze TTS 2 (a Mac only). When no plugin can design here, the design fails
with the step's sentence; there is no other worker.

### edit_speech/1

**For**: a line's **Edit** in a chapter (the line editor), and a project's Change the Words… and Edit Word by Word….
`text` is exactly what the recording says; each edit names a span of it by character offsets.

```toml op
[[op]]
contract = "edit_speech/1"
languages = ["zh", "en"]
sample_rate = 24000
batch = 1
[op.direction]
style_text = "native"       # the note: how the new words are said
mood = "native"
pace = "native"
pitch = "native"
spans = "native"            # the words of the line that the edit covers
[op.options]                # the line editor uses a plugin only when it declares every one of these
num_steps = {type = "integer", default = 32, minimum = 1, maximum = 32, label = {en = "Steps", zh = "步数"}}
guidance_scale = {type = "number", default = 1.0, minimum = 0.0, maximum = 3.0, label = {en = "Guidance", zh = "引导强度"}}
speaker_scale = {type = "number", default = 1.5, minimum = 0.0, maximum = 3.0, label = {en = "Strength", zh = "强度"}}
use_xvector = {default = true, enum = ["auto", true, false], label = {en = "Speaker guidance", zh = "说话人引导"}}
ode_method = {type = "string", default = "euler", enum = ["euler", "midpoint", "rk4"], label = {en = "Solver", zh = "求解器"}}
instructions = {type = "array", default = [], label = {en = "Instructions", zh = "指令"}}
enhance = {type = "boolean", default = false, label = {en = "Clean up the sound", zh = "清理声音"}}
speaker_audio = {type = "array", default = [], variants = ["mlx"], label = {en = "Voice clips", zh = "声音片段"}}
```

```json item edit_speech/1
{"key": "e1", "audio": "/abs/line.wav", "text": "The street is quiet.",
 "edits": [{"kind": "replace", "start": 14, "end": 19, "text": "busy"}], "seed": 7, "out": "/abs/edited.wav"}
```

```json result edit_speech/1
{"audio": {"uri": "/abs/edited.wav", "sample_rate": 24000, "channels": 1, "dur": 1.9},
 "said": "The street is busy.", "lowering": {"applied": ["replace"], "approximated": {}, "dropped": [],
 "native": {"instruction": "one per pass"}}, "flags": []}
```

Edit kinds: `emotion` (`type` and `level` 1 to 3, or `desc` in words), `pitch` (`semitones`), `rate` (`factor`),
`replace` and `insert` (`text`, and `say`: how the new words are said), `pause` (`act`: `ins` or `red`), `delete`.
`said` is what the new recording says. One edit of the line editor is one run of one item; the run's options carry
the settings above, and `instructions` (written by hand in the model's tags, one per pass) or `enhance` (clean up the
whole recording) replace the item's edits, which may then be empty.

**Errors**: `edits` empty with neither `instructions` nor `enhance`: `invalid`. An item without `key`, `audio`, `text`
or `out` answers `invalid` before `run_item`.

**Line editor**: the first plugin that is protocol 1, has a variant here, serves edit_speech/1 and declares in
`[op.options]` every option above (`services/edit.py`). It runs in the speech engine's GPU lane, so a line is never
generated and edited at once. The editor checks edits and shows the instruction with the bundled `dots.tts-edit`'s own
`lowering.py`, so its tags are that model's. When none is set up, the page says the editing model is not installed;
when its worker does not start, the edit fails with "the editing model did not start" and the log's path
(`work/plugins.log`). A plugin without those options can still make a plan's Change the Words step.

### separate/1

**For**: Separate into Tracks (a recording or a video's sound into a track per stem the model declares: vocals, drums,
bass, guitar, piano, other, ...), Remove the Music (voice and music each on a track of their own), the first step of
Dub, Add Voice (the voice without its music) and an audiobook's `separate` step.

```toml op
[[op]]
contract = "separate/1"
stems = ["speech", "music"] # the stems it makes, in the order their tracks are shown; the kit asks for every one
batch = 1
[op.options]
window_s = {type = "number", default = 60.0, minimum = 0.0, label = {en = "Window (seconds, 0 = whole file)", zh = "分段长度（秒，0 = 整个文件）"}}
```

```json item separate/1
{"key": "s1", "audio": "/abs/mix.wav", "stems": ["speech", "music"],
 "out": {"speech": "/abs/speech.wav", "music": "/abs/music.wav"}}
```

```json result separate/1
{"stems": {"speech": {"uri": "/abs/speech.wav", "sample_rate": 44100, "channels": 2, "dur": 2.0},
           "music": {"uri": "/abs/music.wav", "sample_rate": 44100, "channels": 2, "dur": 2.0}},
 "flags": []}
```

**Stems** are the plugin's own: lowercase ids of letters, digits and `_` (`vocals`, `lead_guitar`), unique, at most 16,
in the order the studio makes their tracks. A Demucs-style model declares `["drums", "bass", "other", "vocals"]` or six
with `guitar` and `piano`; a voice separator `["speech", "music"]`. A plugin that declares none is taken to make
`speech`, `music` and `other`, as before stems were declared. Its load settings may report `stems` (the model's own
list): the studio shows that over the declaration, as the runtime's own fact. A plan step asks only for stems a model
declares (`stem:<id>` needs, also for a step that names its plugin).

One file per stem asked for, no more, each exactly as long as the input (the kit allows half a sample), so they stay
aligned. The studio checks every result before keeping it: exactly the stems asked for, each the file it named,
readable and as long as the input; anything else fails the item and nothing of it is kept or placed.
`self.write_audio(item, samples, sr, key=("out", "speech"))` writes one stem. `sdk/examples/split-stub` is a complete
separate/1 plugin.

**Errors**: an item without `key`, `audio`, `stems` or `out` answers `invalid` before `run_item`; a recording that is
not there or cannot be read: `invalid` (`self.read_audio` says it).

**Step**: `separate`, when `stems` holds `"speech"` (Add Voice asks for the voice alone). Add Voice runs it with
`window_s = 0` (the whole file at once).

### transcribe/1

**For**: Transcribe…, Dub, an audiobook's timed sentences, Add Voice, the voice bank's clip check and the line check of
generated lines (does a line say its words?).

```toml op
[[op]]
contract = "transcribe/1"
languages = ["zh", "en"]    # more than one: it can be asked to find the language (lang null)
batch = 1
untimed = true              # honours times = false: may skip timing and answer segments [] with the flag "untimed"
own_text = true             # every answer carries text, the model's own whole text
```

```json item transcribe/1
{"key": "t1", "audio": "/abs/in.wav", "lang": null, "words": true, "speakers": false, "times": true}
```

```json result transcribe/1
{"lang": "en", "text": "Hello there.",
 "segments": [{"id": "s1", "start": 0.0, "end": 1.2, "text": "Hello there.", "speaker": null,
               "words": [{"start": 0.0, "end": 0.4, "text": "Hello"}, {"start": 0.45, "end": 1.2, "text": "there."}]}],
 "flags": []}
```

`lang` null asks the model to find the language; `words` (default true) times every word, `speakers` (default false)
labels who speaks, `times = false` wants the words only. A model without word times answers `words: []` and says so in
`flags`; times are never invented. `text` is the model's own: its words, spacing, punctuation and case, before
anything cut it into segments (undo your tokeniser's marks, add nothing).

**Errors**: an item without `key` or `audio` answers `invalid` before `run_item`; a recording that is not there or
cannot be read: `invalid`.

**Steps**: `asr` (timed sentences: nothing more; an untimed call, for a bank's clips or a designed take's words, also
needs `untimed = true` and `own_text = true`, asked per call) and `judge` (the line check: `untimed = true` and
`own_text = true` always, so it hears the model's own text of the whole line as one file).

### embed_speaker/1

**For**: voiceprints: Add Voice, a designed voice's checks (is it distinct, does a clone sound like it), every sentence
of an audiobook (who speaks), `voices`' centroids and `diarize`'s linking of speakers across files.

```toml op
[[op]]
contract = "embed_speaker/1"
dim = 192                   # numbers in a vector; the kit checks every vector has them
space = "funasr.campplus:mean-1.5s"   # the embedding space, one word: vectors of two spaces are never compared
sample_rate = 16000         # the rate it hears at
max_s = 30                  # the longest part it hears whole: a longer part is heard on its first max_s seconds, flagged "truncated"
batch = 256                 # parts handed to run_items at once
```

```json item embed_speaker/1
{"key": "v1", "audio": "/abs/chapter.wav", "start": 12.5, "end": 15.0}
```

```json result embed_speaker/1
{"vector": [0.5, -0.5, 0.5, -0.5], "dim": 4, "normalised": true, "flags": []}
```

`start` and `end` pick a part of the recording (seconds; default the whole of it), so the studio need not cut
sentences into files: `self.read_audio(item)` cuts it. `vector` has the `[[op]]`'s `dim` numbers (192 here; four shown);
`normalised` says it has unit length. A numpy array is fine: the shim makes it a list and fills in `dim`.

**Errors**: a part too short to embed, or with no sound in it, fails that item with `invalid` and
`data = {"reason": "too_short" | "silent", "dur": its seconds}`: `self.read_audio(item, sr=16000, shortest_s=0.5,
silent_ok=False)` raises both (silent: no sample of the part reaches 1e-4 of full scale); a vector is never made up.
An item without `key` or `audio` answers `invalid` before `run_item`.

**Step**: `voiceprint`, when `space = "funasr.campplus:mean-1.5s"`. The studio's voiceprint thresholds (`casting/design.py`
DISTINCT, CLONE_SIM, MOOD_SIM; `voices`' centroid trims; `diarize --link_threshold`) are cosines in that space, so a
plugin of another space is refused for the step (said once in the log when the setting names it for the step): the
thresholds are never moved to fit another space. The scaffold's `space` is your plugin's id, so `plugins new` says the
step does not use it as made. A file of voiceprints records its space beside it (`outputs/<ep>_report.json`, `"space"`), and `voices` and
`diarize` refuse to compare files of two spaces.

### score_quality/1

**For**: the quality score of the voice bank's clips (`kakapo quality`), added voices' clips, raw turns
(`voices --bank_per_voice`, the ranking of a voice's turns) and designed takes (a broken take is dropped).

```toml op
[[op]]
contract = "score_quality/1"
measure = "utmos22-strong"  # what the score measures, one word: scores of two measures are never compared
scale = {lowest = 1, highest = 5, better = "higher"}   # the range a score lies on; better: higher | lower
sample_rate = 16000         # the rate it hears at
max_s = 30                  # a longer part is scored on its first max_s seconds and flagged "truncated"
batch = 1
```

```json item score_quality/1
{"key": "q1", "audio": "/abs/clip.wav", "start": 0.5, "end": 1.5}
```

```json result score_quality/1
{"score": 3.87, "flags": []}
```

`start` and `end` pick a part (seconds; `end` null: the recording's end). The studio sends a 32-bit float WAV of its
own making (16 kHz mono for the quality step), and the kit sends one too: read it with `self.read_audio(item, sr=16000)`,
not the `wave` module. The kit checks every score lies on `scale`.

**Errors**: a part with nothing to score fails with `invalid` and `data = {"reason": "too_short" | "silent", "dur": its
seconds}`: `self.read_audio(item, sr=16000, shortest_s=0.2, silent_ok=False)` raises both (silent: no sample of the
part reaches 1e-4 of full scale), as the scaffold's worker does. An item without `key` or `audio` answers `invalid`
before `run_item`.

**Step**: `quality`, when `measure = "utmos22-strong"`. The studio's limits are that measure's scores: the floor for a
broken take (`QUALITY_FLOOR = 1.2`, `casting/design.py`) and the raw-turn ranking. A plugin with another measure is
refused for the step (said once in the log when the setting names it for the step; `steps --set quality=<id>` prints
"saved, but not used" and exits 1): the limits are never rescaled, and there is no way today to give the step limits
for a new measure. Declare the measure your model really gives. The scaffold's `measure` is your plugin's id, so
`plugins new` says the step does not use it as made; `plugins try` runs it all the same.

### emotion/1

**For**: the mood scores of the voice bank's clips (`kakapo moods`) and of added voices, and the checks of a
designed voice's mood clips.

```toml op
[[op]]
contract = "emotion/1"
languages = ["zh", "en"]
labels = ["neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]   # every label a score can name
max_s = 30                  # a longer clip is scored on its first max_s seconds and flagged "truncated"
batch = 1
```

```json item emotion/1
{"key": "m1", "audio": "/abs/clip.wav"}
```

```json result emotion/1
{"scores": {"neutral": 0.62, "happy": 0.05, "sad": 0.21, "angry": 0.04, "fearful": 0.03, "disgusted": 0.02,
            "surprised": 0.03}, "flags": []}
```

`scores` has one number from 0 to 1 for exactly the labels of `labels` (the kit checks), adding up to about 1. The
numbers are the model's own: the studio compares the clips of one voice with each other, never taking the largest as
the mood.

**Errors**: an item without `key` or `audio` answers `invalid` before `run_item`; a recording that is not there or
cannot be read: `invalid`.

**Step**: `emotion`, when `labels` holds the seven the studio reads (`emotion.LABELS`, above; more are allowed). A
plugin without them is refused for the step.

### diarize/1

**For**: who speaks when: `kakapo diarize` (speaker labels by voice), `kakapo speakers` and the studio's
several-speakers upload.

```toml op
[[op]]
contract = "diarize/1"
max_speakers = 8            # the most speakers it tells apart; the kit checks no result has more
overlap = true              # its turns may overlap (read by nothing today; a fact for a reader)
batch = 1
```

```json item diarize/1
{"key": "w1", "audio": "/abs/in.wav", "max_speakers": 2}
```

```json result diarize/1
{"turns": [{"start": 0.0, "end": 4.12, "speaker": "0"}, {"start": 3.8, "end": 9.5, "speaker": "1"}],
 "speakers": ["1", "0"], "flags": []}
```

Turns are sorted by start and may overlap. A label means something within this recording only. `max_speakers` null:
as many as the model finds; with a number, the speakers with the most speech keep their labels and the others' turns
are labelled `"OTHER"`. `speakers` lists the labels used, who speaks most first. No speech: no turns, flag
`"no_speech"`.

**Errors**: an item without `key` or `audio` answers `invalid` before `run_item`.

**Step**: `diarize`: nothing more.

### chat/1

**For**: every text step of the studio when the chat model in use is a bundled Director folder: casting, directing
lines, the assistant (a chat model in a folder of your own is run by the studio itself).

```toml op
[[op]]
contract = "chat/1"
json_schema = "constrained" # constrained (cannot leave the schema) | prompted (asked to; the host checks) | none
batch = 1
```

```json item chat/1
{"key": "c1", "prompt": "Who speaks this line?", "max_tokens": 800,
 "schema": {"type": "object", "properties": {"speaker": {"type": "string"}}, "required": ["speaker"]}}
```

```json result chat/1
{"text": "{\"speaker\": \"Anna\"}", "usage": {"prompt_tokens": 212, "completion_tokens": 9}, "flags": []}
```

No sampling: the same message gives the same answer. An answer that ran into `max_tokens` (default 800) is flagged
`"cut_off"`. With `json_schema` constrained or prompted, the kit checks an answer asked for with a schema fits it.

**Errors**: an item without `key` or `prompt` (an empty prompt too, which the kit's `item_failure` sends) answers
`invalid` before `run_item`.

**Step**: `chat`, only when the setting names the plugin (`kakapo steps --set chat=<id>`); otherwise it is the
chat model in use.

### sfx/1

**For**: Add a Sound Effect… in a project, and on a chapter's timeline strip, where the result goes on its Sounds track.

```toml op
[[op]]
contract = "sfx/1"
sample_rate = 44100
batch = 1
```

```json item sfx/1
{"key": "x1", "prompt": "A wooden door creaks open, then slams shut.", "dur_s": 2.0, "seed": 7, "out": "/abs/door.wav"}
```

```json result sfx/1
{"audio": {"uri": "/abs/door.wav", "sample_rate": 44100, "channels": 2, "dur": 2.0}, "flags": []}
```

The kit checks the sound is about as long as asked (within 25%).

**Errors**: the shim does not check this item's fields: raise `WorkerError("invalid", "...")` for an item without
`prompt`, `dur_s` or `out` (the kit sends one without fields when sfx/1 is your first operation).

**Bundled** (Mac): `openmoss.moss-soundeffect-2` (MOSS-SoundEffect 2.0, English and Chinese, at most 30 s, 48 kHz mono,
`quality = 2`) and `stabilityai.stable-audio-3-sfx` (Stable Audio 3 Small-SFX, English, at most 120 s, 44.1 kHz stereo,
`quality = 1`, a conditional licence). A sound longer than a model makes fails `invalid` with
`data = {"reason": "too_long", "most_s": …}`. MOSS runs its 100 steps at about a second each on an M3 Max, so an effect
takes about two minutes whatever its length, and the kit's three golden effects (one request) about five, far over its
60 s for a request: check it with `python -m vs_conformance --timeout 600`. Stable Audio 3 takes 8 steps and a few seconds.

### music/1

**For**: Add Music… in a project, and on a chapter's timeline strip, where the result goes on its Music track.

```toml op
[[op]]
contract = "music/1"
languages = ["en", "zh"]    # of lyrics
sample_rate = 44100
batch = 1
[op.controls]               # what it honours of the item: native | emulated | none
lyrics = "native"
dur_s = "native"
```

```json item music/1
{"key": "u1", "prompt": "A calm solo piano melody.", "lyrics": null, "dur_s": 30.0, "seed": 7, "out": "/abs/piano.wav"}
```

```json result music/1
{"audio": {"uri": "/abs/piano.wav", "sample_rate": 44100, "channels": 2, "dur": 30.0},
 "lowering": {"applied": ["prompt", "dur_s"], "approximated": {}, "dropped": ["lyrics"], "native": {}}, "flags": []}
```

The kit checks the music is about as long as asked (within 25%).

**Errors**: as sfx/1: check the item's fields yourself.

**Bundled** (Mac): `acestep.ace-step-1.5` (ACE-Step 1.5 turbo, 48 kHz stereo, 10 to 600 s: a shorter piece is made 10 s
long, cut with a short fade, and `lowering.approximated.dur_s` says so; its planner's tempo, key and caption are under
`lowering.native.plan`). It loads in about half a minute and made a 15 s piece in about 15 s on an M3 Max.

### enhance/1

**For**: Clean Up a Recording (noise and room echo out). The output keeps the input's length exactly. The bundled one
is DeepFilterNet 3 (`src/kakapo/plugins/rikorose.deepfilternet3/`), on the CPU, written at the input's rate.

```toml op
[[op]]
contract = "enhance/1"
sample_rate = 48000
batch = 1
```

```json item enhance/1
{"key": "n1", "audio": "/abs/in.wav", "out": "/abs/clean.wav"}
```

```json result enhance/1
{"audio": {"uri": "/abs/clean.wav", "sample_rate": 48000, "channels": 1, "dur": 12.0}, "flags": []}
```

**Errors**: a recording that is not there or cannot be read: `invalid` (`self.read_audio`). The shim does not check
this item's fields: answer `invalid` for an item without `audio` or `out` (`self.read_audio` and `self.output` do).

**The kit's checks**: three recordings (one a 32-bit float WAV) each cleaned into a WAV exactly as long as the input
(within half a sample) and at `sample_rate` when you declare one; one item whose output cannot be written fails alone;
a cancel during 50 long items. `kakapo plugins try <id> noisy.wav` runs it on files of your own.

### convert_voice/1

**For**: Change the Voice… (the same performance, speech or singing, in another voice). The output keeps the input's
length exactly.

```toml op
[[op]]
contract = "convert_voice/1"
sample_rate = 44100
batch = 1
[op.voice]
modes = ["clone"]
refs = {min = 1, max = 1}
```

```json item convert_voice/1
{"key": "k1", "audio": "/abs/in.wav", "voice": {"refs": [{"audio": "/abs/ref.wav", "text": null}]},
 "pitch_shift": 0, "out": "/abs/converted.wav"}
```

```json result convert_voice/1
{"audio": {"uri": "/abs/converted.wav", "sample_rate": 44100, "channels": 1, "dur": 8.0},
 "lowering": {"applied": ["voice"], "approximated": {}, "dropped": ["pitch_shift"], "native": {}}, "flags": []}
```

`pitch_shift` is a fixed shift in semitones. Zero preserves the source key. Studio resolves
the requested pitch mode once per performance before sending this field, including for previews.
A worker must apply that same shift to all internal windows and disable independent reference
pitch matching. Conversion pitch now lives in Change the Voice. Legacy per-model automatic
alignment switches no longer override the request.

Studio prefers one request for offline audio.cpp conversion and uses native source windows
when the runtime advertises them. The worker bounds whole-request feature extraction to
five minutes, falls back to overlapping windows for longer takes or missing runtime specs,
and can retry a capacity failure with the same fixed shift. These are Studio resource choices.
The model’s own limits can be lower. For long results, the worker compares vocal amplitude
envelopes before trimming to the source clock. It corrects small cumulative timing drift only
when several phrases agree across at least half the recording. For a substantial dropout the
worker may retry up to two short passages with the same settings. It crossfades a repair only
if the missing frames recover, and records the affected ranges in `lowering.phrase_retries`.
Studio flags sustained pitch departures or lost vocal phrases for review and keeps the
rendered take available.

**Errors**: as enhance/1.

**The kit's checks**: as enhance/1's (each output exactly as long as its input), with a reference clip in every item
and `pitch_shift` 0, 2 and -3. `plugins try` does not run convert_voice/1 yet: the kit's requests show its results.

### translate/1

**For**: Dub into Another Language… (separate, transcribe, translate, speak). Text to text, segment by segment, so times
carry over. No audio.

```toml op
[[op]]
contract = "translate/1"
languages = ["en", "zh", "ja"]   # the languages it translates between
batch = 1
```

```json item translate/1
{"key": "l1", "from": "en", "to": "zh", "context": "an interview about bread",
 "segments": [{"id": "s1", "text": "We bake every morning.", "dur_s": 2.4}]}
```

```json result translate/1
{"segments": [{"id": "s1", "text": "我们每天早上烤面包。"}], "flags": []}
```

One segment out per segment in, with the same ids; `dur_s` is the time the spoken result should fit.

**Errors**: the shim does not check this item's fields: answer `invalid` for an item without `to` or `segments`.

**The kit's checks**: three requests from the first language of yours it has words for into another you declare (one,
two and three segments; one with a `context`), each answered with one segment per segment in, with its id, in order;
one item without `segments` must fail alone, the items beside it succeeding; a cancel during 50 items of long segments.
`kakapo plugins try <id> --text "We bake every morning." --to zh` sends each line of the text as a segment (`--lang`
for `from`, else null; `--context`) and prints each segment's translation. The bundled one is
`src/kakapo/plugins/qwen.qwen3.5-translate/` (Qwen3.5 4B, an instruct model asked for one line at a time).

## 1. The manifest, `plugin.toml`

The studio reads the manifest before it starts anything: to list the model, to say what it may be used for, to pick
the variant for the machine, and to know which controls the model honours. Write only what is your model's own: a key
with a default may be left out. The rules are one file, `src/kakapo/runtime/manifest_rules.py`, copied unchanged
into the kit (`sdk/conformance/vs_conformance/manifest_rules.py`), so the studio and the kit never disagree; both list
every problem at once, each with what to do.

**"fill in".** `plugins new` writes `"fill in"` (or `"fill in: ..."`) where only you know the value: `code_licence`,
`[about] en` and `zh`, `[licence] weights`. Such a value has the right form, so the kit passes the folder as it is
made, but `kakapo plugins check` names every value that still starts with "fill in" in one line and exits 1, and
`kakapo plugins add` refuses the folder until they are written. `commercial_use = "no"` and `outputs =
"non-commercial"` are the cautious answers the scaffold starts with: change them only to what the weights' licence says.

The smallest manifest the studio and the kit take:

```toml manifest
[plugin]
id = "me.tone"              # publisher.name: lowercase letters, digits, dots and dashes
name = "Tone"
version = "1.0.0"           # of your plugin, not of the model
code_licence = "MIT"        # the licence of your folder's code

[about]                     # one sentence each, for a listener, not an engineer
en = "A tone as long as the words would take to say."
zh = "按文字朗读时长生成的测试音。"

[licence]                   # facts about the weights and what they make
weights = "none"
commercial_use = "yes"      # yes | conditional | no
outputs = "unrestricted"    # unrestricted | non-commercial | conditional | attribution

[[variant]]                 # one per way of running it
backend = "cpu"             # mlx | cuda | cpu | remote
python = "3.13"
memory_gb = 0.1             # peak, in GB

[[op]]
contract = "speak/1"
```

Every key, with its default:

| Table | Key | | What it is |
|---|---|---|---|
| `[plugin]` | `id`, `name`, `version`, `code_licence` | required | as above; `describe` answers `<id>@<version>` |
| | `protocol` | 1 | 0 is a legacy worker (`module` instead of `entry`), for older plugins only |
| | `homepage` | optional | |
| | `skills` | optional | up to 16 `.md` files in your folder: workflow guidance the assistant can load (below) |
| `[about]` | `en`, `zh` | required | what the Models sheet says the model is for |
| | `good_for`, `not_for`, `examples` | optional | lists, read by nothing today |
| `[licence]` | `weights`, `commercial_use`, `outputs` | required | the weights' licence by name; what may be done with it and with what it makes |
| | `verified` | false | leave it out: the registry maintainer sets it, never you |
| | `conditions` | optional | the conditions of a `conditional` licence, each a sentence a user can attest to |
| | `url`, `text`, `files` | optional | where the licence is: a link, a file in your folder (`MODEL_LICENSE`), or files of the weights' Hugging Face repo |
| | `hosted_service`, `train_on_outputs`, `redistribute_weights` | optional | yes / conditional / no; `hosted_service = "yes"` is needed under the hosted policy |
| `[[variant]]` | `backend` | required | `mlx` (the Mac's, MLX or PyTorch on the Apple GPU), `cuda`, `cpu` or `remote` |
| | `name` | the backend | another name when two variants share a backend |
| | `platforms` | by backend | mlx: `darwin-arm64`; cuda: `linux-x86_64` and `windows-x86_64` (then `preview` is `["windows-x86_64"]` unless you set it); cpu and remote: any |
| | `needs_gpu` | false | a cuda build whose worker cannot fall back to the processor: left out on a computer with no NVIDIA GPU. Other cuda builds are offered there and run on the processor |
| | `python` | required | the Python its environment is made with; not for `remote` or `env` |
| | `lock` | `locks/<name>.txt` | one file for every platform the variant names; when that file, `locks/<name>.in` or `requirements.in` is in the folder; with none, the environment is Python alone (no lock file needed without packages) |
| | `entry` | `worker.py` | started as `<the variant's python> <plugin folder>/<entry>` (a list adds arguments) |
| | `memory_gb` | required | peak; the studio corrects it with what your worker reports. Not for `remote` |
| | `no_deps` | optional | packages installed after the lock without their dependencies (below) |
| | `network` | `install` | `install`, `never` or `run`; read by nothing today |
| | `env` | optional | one of the studio's own environments (`main`, `pipeline`, `speech`, `voxcpm`, `edit`, `separate`), for bundled plugins |
| | `preview` | false | a build still being tested: true, or the list of the variant's platforms it is so on. Studio marks it **Experimental** and picks a tested build before it. `KAKAPO_PREVIEW_BUILDS=0` hides such builds; `1` picks the fastest whatever its state |
| | `args`, `load_s`, `measured`, `measured_on`, `stack` | optional | facts for a reader |
| `[[variant.weights]]` | `source` | required | `huggingface` (with `repo`), `url` (with `[[variant.weights.files]]`), `script`, `library` (with `file`) |
| | `name` | `main` | the key of `load`'s `weights`, and of `self.weights_dir(name)` |
| | `size_mb` | required | the sum of the files' for `source = "url"` |
| | `repo`, `revision`, `gated` | optional | a Hugging Face repo, a revision, and whether it is gated (below) |
| | `store`, `folder`, `upstream` | optional | where the studio's own models keep their weights (bundled plugins) |
| `[variant_defaults]` | any key of a variant but `name` | | inherited by every `[[variant]]`, which may give it again; a variant's own `weights` list replaces the inherited one whole |
| `[[op]]` | `contract` and the rest | | the operations: [the table above](#the-operations) and each operation's section |
| `[catalogue]` | `id`, `task`, `speech`, `package`, `default`, `order` | optional | the studio's own models only: a row's short id under Models (`kakapo models install <id>`), its group, place, and **Start here** |

A model with two backends says what they share once:

```toml manifest
[plugin]
id = "me.twin"
name = "Twin"
version = "1.0.0"
code_licence = "Apache-2.0"

[about]
en = "Speaks in a cloned voice."
zh = "用克隆的声音说话。"

[licence]
weights = "Apache-2.0"
commercial_use = "yes"
outputs = "unrestricted"

[variant_defaults]          # every [[variant]] below inherits these
python = "3.13"
memory_gb = 7.5
[[variant_defaults.weights]]
source = "huggingface"
repo = "someone/mymodel"
size_mb = 4800

[[variant]]
backend = "mlx"             # name "mlx", platforms darwin-arm64, lock locks/mlx.txt when it is there

[[variant]]
backend = "cuda"
memory_gb = 9               # its own
[[variant.weights]]         # its own list replaces the inherited one
repo = "someone/mymodel-cuda"
source = "huggingface"
size_mb = 5200

[[op]]
contract = "speak/1"
languages = ["zh", "en"]
sample_rate = 48000
[op.voice]
modes = ["clone"]
refs = {min = 1, max = 1}
[op.direction]
style_text = "native"
strength = "emulated"
```

**The licence of an engine with no weights.** `weights = "none"`. `commercial_use` and `outputs` still say what may be
done with what it makes: for code that is all yours (a filter, a test tone), `"yes"` and `"unrestricted"`; for an
engine someone else ships (an operating system's voices, a vendor's library), its terms decide, so unless you have
read them write `commercial_use = "conditional"`, `outputs = "conditional"` and
`conditions = ["the terms of <the engine> on this computer"]`, as a pass-through to a service does (section 8). Under
Personal use any licence is allowed; Commercial-safe and Hosted service also need `verified`, which only the registry
maintainer sets.

**`no_deps`.** `no_deps = ["some-package==1.2.3"]`: installed after the lock, each without its dependencies. Use it only
when a package cannot go in the lock, because what it declares as a dependency would overwrite or fight something the
lock pins (CosyVoice3's runtime declares another package that installs the same folder:
`src/kakapo/plugins/funaudiollm.cosyvoice3/`). Pin in the lock whatever the package really needs. Each entry is a
name at one version, nothing else: no address, no option, at most 8, and it needs a lock. (A plugin bundled with the
studio may also name a package at an address pinned to a commit, `name @ https://…/<commit>.zip`, because it is
reviewed with the studio; a plugin you add may not.)

**Weights.** A model never downloads its weights itself: the studio downloads what `[[variant.weights]]` names and
hands your worker the folders at `load` (`self.weights_dir("main")`).

**Gated weights and a licence kept in the repo.** Many models on Hugging Face are gated: the repo is readable only by
an account that agreed to the makers' terms on the repo's page. Say so, and name the licence files of the repo instead
of copying them into `MODEL_LICENSE`:

```toml
[licence]
weights = "Stability AI Community License"
files = ["LICENSE.md", "NOTICE"]   # read from the weights' repo when the user opens the licence; no copy to keep current

[[variant.weights]]
source = "huggingface"
repo = "stabilityai/stable-audio-3-small-sfx"
gated = true                       # the user agrees to the terms on Hugging Face first
size_mb = 3500
```

Set-up then says whether to sign in or to agree on the repo's page, links it, and checks again; the Models sheet's
Download does the same, then shows the repo's licence to read and downloads.

**Weights that are plain files, not a Hugging Face repo.** A checkpoint on a GitHub release, a project's own server, a
zip of code: name each file by its address, its SHA-256 and where it goes in the weights folder your worker is given.

```toml
[[variant.weights]]
source = "url"
[[variant.weights.files]]
path = "checkpoints/model.pt"      # inside the weights folder
url = "https://github.com/someone/model/releases/download/v1.0/model.pt"
sha256 = "9f2c…"                   # 64 hex digits: `shasum -a 256 model.pt`
size_mb = 411
[[variant.weights.files]]
path = "code"
url = "https://example.org/model-code-1.0.zip"
sha256 = "…"                       # of the unpacked content, not the archive: the tree hash, below
size_mb = 0.2
unpack = "zip"                     # or "tar.gz"; unpacked into `path` (an archive with one top folder gives its contents)
```

Set-up fetches each file into `<models>/plugins/<id>/<weights name>/`, the same way as a repo: the same progress, a
stopped download goes on from where it stopped, `remove` deletes them. A file whose SHA-256 is not the one you wrote is
never kept. The entry's size is the files' sizes when you give none. The plugin is set up once every file is there as
it was checked. Addresses are `https://`, or `http://localhost` / `http://127.0.0.1` to try a plugin out against a file
server of your own; the kit checks these keys.

A file that is already at its path with no note from set-up (a library such as torch.hub put it there) is checked once
against its SHA-256 and, when it matches, the plugin is ready with nothing fetched; when it does not, the plugin is not
ready and says why. The note `.<name>.sha256` beside it records the check, so it is not hashed again (in a folder the
studio cannot write, the answer is kept for the run instead).

A file that differs between systems names the ones it is for, `platforms = ["windows-x86_64"]`; give one such entry for
each, with the same `path`. One without `platforms` is for all of them. Each platform of the variant needs a file.

For an `unpack` entry the SHA-256 pins what the archive unpacks to, not the archive's bytes, so an archive GitHub makes
again of the same tag still matches, and a folder a library unpacked itself is recognised. The **tree hash** of a folder
is one SHA-256 fed, for each file in order of its path relative to the folder (POSIX `/` separators, sorted by the
path's UTF-8 bytes), with the path in UTF-8, a NUL byte, the file's size in bytes as decimal ASCII digits, a NUL byte,
and the file's bytes. Folders themselves, empty ones included, and file times and modes do not count; `__pycache__`
folders, `*.pyc` files, `.DS_Store` and the studio's `.<name>.sha256` notes are left out; a symlink counts as what it
points to. Set-up unpacks a fetched archive, checks its tree hash, and keeps it only when it matches. Compute the values
to write with

```
python -m kakapo.runtime.files --tree-hash <unpacked folder>
python -m kakapo.runtime.files --file-hash <file>          # the same as `shasum -a 256 <file>`
```

### Skills for the assistant (optional)

A plugin can ship advice on how to use its model in a workflow, for example "run the denoiser before the level
match". List the files under `[plugin] skills = ["skills/denoise.md"]`. Each is a short markdown file:

```markdown
---
name: denoise-first
description: One line the assistant sees in every request.
when: The situation it is for, sent with the body.
---
The guidance itself, at most 8000 characters.
```

The assistant lists every skill's name and description and loads one when it needs it. Yours appear as
`<plugin id>:<name>`, so they add to the studio's own skills and never replace one. A skill is advice: the model
reads it as data, and it cannot approve anything, widen a selection or change the studio's rules. A file that is
missing, outside your folder or malformed is left out without stopping the assistant.

## 2. The worker

```python
from _vs_worker import Worker, WorkerError

class MyModel(Worker):
    def load(self, weights, cache, tmp, options, progress):
        import mymodel                  # heavy imports here, not at the top of the file
        progress(0.3, "loading the model")
        self.model = mymodel.load(self.weights_dir("main"))
        return {"sample_rate": 24000}   # settings: anything worth recording with the results

    def run_item(self, op, item, options, progress):
        samples, sr = self.model.say(item["text"])   # your model here
        progress(0.9, "writing")        # raises Cancelled if the studio cancelled
        return {"audio": self.write_audio(item, samples, sr),
                "lowering": {"applied": [], "approximated": {}, "dropped": [], "native": {}}}

if __name__ == "__main__":
    MyModel().serve()
```

**`load`** gets `weights` (each weight name of the manifest mapped to a folder), `cache` (a folder that is yours across
runs, for things you compute once), `tmp` (a scratch folder), and `options` (the `[op.options]` defaults, and for a
remote plugin its settings). Load the model, call `progress` now and then, and return a dict of settings. `describe` is
answered without calling `load`, so the studio can check your plugin before it spends memory on it; that is also why
heavy imports belong inside `load`.

**`run_item`** gets one item of one operation (`op`, such as `"speak/1"`) and returns its result; the shim fills in `ok`
and `key`. Before it is called, the shim fails an item that lacks a field its operation requires (speak, separate,
design_voice, edit_speech, transcribe, embed_speaker, score_quality, emotion, diarize and chat) with `invalid`.

**Who the worker is.** `plugin` (`"<id>@<version>"`), `variant` and `ops` come from, in order: a class attribute you
set (it always wins), the variables `VS_PLUGIN`, `VS_VARIANT` and `VS_OPS` (comma separated) that the studio and the kit
set when they start a worker, the `plugin.toml` beside the worker's file (the first variant whose platforms fit this
computer), and last the defaults. So a worker class needs only `load` and `run_item`. `describe` also answers `shim`, the
shim's `SHIM_VERSION` (6 today; 3 added `read_audio(..., silent_ok=False)`, 6 lets libraries load on Windows while the worker waits for a request). `kakapo plugins shim <folder>` brings a
folder's copy up to date, and the kit's `shim` check says when it is older.

**The shim's helpers** (methods of `Worker` unless said otherwise). The shim imports only the standard library; a helper
imports numpy, soundfile or scipy the first time it needs one, and works without them where it says so.

| Helper | What it does |
|---|---|
| `self.read_audio(item, key="audio", *, sr=None, mono=True, cut=True, shortest_s=None, silent_ok=True) -> (samples, sr)` | the item's recording as float32 samples: PCM 8/16/24/32-bit and float 32/64-bit WAV (soundfile when installed reads more), `file://` references; `mono`: the channels' mean; `sr`: resampled to it; `cut`: only the item's `start`..`end`. Fails the item `invalid` with the contracts' sentences: no recording, not there, cannot be read (`data = {"type"}`), shorter than `shortest_s` (`{"reason": "too_short", "dur"}`), and with `silent_ok=False` silent: no sample of the part reaches 1e-4 of full scale, -80 dBFS (`{"reason": "silent", "dur"}`; shim 3) |
| `self.input_path(item, key="audio") -> str` | the checked plain path, for a model that reads the file itself |
| `self.write_audio(item, samples, sr, key="out", *, subtype="PCM_16") -> dict` | writes the item's output WAV under a temporary name, renamed when complete, removed when it fails or is cancelled; returns the result's `audio` facts. `key=("out", "speech")` reaches into the item |
| `with self.output(item, key="out") as part:` | the same for a model that writes the file itself, to `part` (pass `format="WAV"` to a writer that goes by the extension); `part.facts` after the block |
| `self.weights_dir(name="main") -> str` | the folder the studio passed for that weight, or a failure that says to set the model up under Models |
| `self.tmp` | the run's temporary folder, always one that exists |
| `self.free_memory()` | Python's garbage, then the MLX / PyTorch caches of what is already imported |
| `preload = ("soundfile",)` | a class attribute: modules imported before `load`, with the cancel interrupt held off |
| `self.path(ref) -> str`, `self.audio_facts(file, uri=None) -> dict` | a `file://` URI or a path as a path; what a result says about a WAV file |
| `self.torch_device() -> str` | the device the studio runs its own PyTorch on (below) |
| `self.cancelled() -> bool` | whether the studio cancelled, without raising |
| `self.batch_size(op) -> int` | override to say the batch otherwise than the manifest's |

**Errors.** Raise anything and that item fails with code `failed`; the other items of the run carry on. A failure that
is not a `WorkerError` says where it happened: "This item failed: KeyError 'language' at worker.py:29." To choose the
code, raise `WorkerError(code, "One plain sentence a user can read.", data)` with `invalid` (the request makes no sense),
`unsupported` or `failed`; `data` is the dict your operation's section names (`{"reason": "too_short", "dur": 0.2}`). An
out-of-memory error from MLX, PyTorch or C code is recognised and answered as `out_of_memory`, which stops the run so
the studio can restart the worker and try once more.

**Cancel.** When the studio cancels, the next `progress(...)` call raises `Cancelled`; `self.cancelled()` tells you
without raising. The shim also interrupts your Python code between two statements, as Ctrl-C would, but it cannot stop
a long call inside C code, so call `progress` between steps. `Cancelled` is not an `Exception`, so a broad
`except Exception` in model code does not swallow it; if you catch it to clean up, raise it again.

**Printing.** Print what you like: once `serve()` starts, everything printed goes to stderr, which the studio keeps as
your worker's log (`work/plugins.log`). Only the shim writes to the protocol stream. `serve()` sets `TQDM_DISABLE=1`
(unless it is set), so progress bars stay out of the log.

**Several items at once.** A model that is faster on a batch (a voiceprint network over many windows, a recogniser
over many clips) may add a third method. The shim then hands it the run's items in chunks of the op's `batch` from your
`plugin.toml`, and still sends each item's result on its own:

```python
    def run_items(self, op, items, options, progress):
        good, out = [], []
        for item in items:
            try:
                good.append(self.prepare(item))          # what one item needs, checked
                out.append(None)
            except WorkerError as ex:
                out.append(ex)                           # this item fails, the others go on
        made = iter(self.model.batch(good))              # call progress(...) between steps, as in run_item
        return [x if x is not None else {"vector": next(made), "flags": []} for x in out]
```

Return one entry per item, in order: its result, or the exception it failed with. Whatever `run_items` raises fails
every item of that chunk, except a cancel and running out of memory, which stop the run as they do for `run_item`. An
op whose `batch` is 1 still goes to `run_item`. A result must not depend on the items it was batched with; if it does,
say so with `batch = {max = 8, coupled = true}`. The shim reads the batch from the `plugin.toml` beside your worker's
file (whole with Python 3.11 or later; the few plain keys it needs otherwise).

**The device for a PyTorch model.** `torch_device()` (from `_vs_worker`, or `self.torch_device()`) is the device the
studio runs its own PyTorch steps on: `KAKAPO_DEVICE` when set, else the Apple GPU, else CUDA, else the CPU. It also
lets the few operations the Apple GPU lacks fall back to the CPU (`PYTORCH_ENABLE_MPS_FALLBACK`), so call it before your
code imports torch.

**The worker's environment.** Besides `VS_PLUGIN`, `VS_VARIANT` and `VS_OPS`, the studio sets `TORCH_HOME` to its
models folder's `torch/` and, for a remote plugin, `VS_REMOTE_KEY` (section 8). `VS_REMOTE_BASE_URL` is read by the
bundled remote example outside the studio.

**A library that downloads by itself.** Many model libraries load with `from_pretrained("someone/model")`, which
downloads into a shared cache, and some fetch helper models (a text encoder, a vocoder) the same way. In a plugin the
weights are already in the folder `load` is given, and nothing may be downloaded at run time. Four steps cover most
libraries (`stabilityai.stable-audio-3-sfx` was made this way):

```python
def load(self, weights, cache, tmp, options, progress):
    import os
    os.environ["HF_HUB_OFFLINE"] = "1"         # 1. before the libraries are imported: a download is an error,
    os.environ["TRANSFORMERS_OFFLINE"] = "1"   #    not a silent 5 GB fetch
    folder = self.weights_dir("main")
    for name in ("model_config.json", "model.safetensors", "text-encoder"):  # 2. say what is missing, in a sentence
        if not os.path.exists(os.path.join(folder, name)):
            raise WorkerError("failed", f"The model's files are not all there: {name} is missing. Set the plugin up again.")
    import json, somelib
    config = json.load(open(os.path.join(folder, "model_config.json")))
    config["text_encoder"]["path"] = os.path.join(folder, "text-encoder")  # 3. helper models: point them at the folder
    self.model = somelib.build(config, os.path.join(folder, "model.safetensors"))  # 4. build from the files, as
    progress(1.0, "ready")                                                         #    from_pretrained does inside
    return {"sample_rate": self.model.sample_rate}
```

Read the library's `from_pretrained`: it usually downloads, reads a config, then calls a function that builds from a
config and a checkpoint. Call that function yourself. If a helper model is in a subfolder of the repo, list the whole
repo as one `[[variant.weights]]` entry and point the helper at the subfolder.

**Progress from a sampler.** Diffusion and flow libraries usually take a `callback` called after each step. Pass one
that calls `progress(...)`: the studio's bar moves, and a cancel takes effect at the next step instead of after the
whole sound.

**Memory.** Results carry memory figures for you: MLX or PyTorch counters if your code has imported them, otherwise
the process's size. Your manifest's `memory_gb` should cover everything the worker holds, helper models included.

**The shim copy.** Keep `_vs_worker.py` as the SDK ships it (`sdk/kakapo_plugin/_vs_worker.py`);
`kakapo plugins shim <folder>` copies the current one in, and `--check` says whether yours is current.

## 3. The lowering report

Every result of an operation that takes direction (speak/1, design_voice/1, edit_speech/1, convert_voice/1, music/1)
says what happened to each control the studio asked for:

- `applied`: given to the model as it is (`"style_text"`, `"strength"`).
- `approximated`: emulated, with a few words on how (`{"strength": "the word 'slightly'"}`).
- `dropped`: ignored (`["events", "mood.secondary", "voice.refs"]`).
- `native`: what the model was actually given (`{"instruct": "slightly tired"}`), so a user can see why a take
  sounds the way it does.

The studio shows this in the inspector ("this model ignored: events") and records it with the audio. A control you do
not support is never an error: list it under `dropped`. If you forget, the shim adds every direction control your
result does not mention to `dropped` for you (speak/1, design_voice/1), because silently ignoring a request is the one
thing the report exists to prevent. Several takes: write the best one to `out` and report `native.takes` and
`native.chosen`.

## 4. The conformance kit

The kit is a fake studio. It starts your worker the way the studio does (with `VS_PLUGIN`, `VS_VARIANT` and `VS_OPS`
set) and checks everything above. The usual way to run it:

```
kakapo plugins check my-plugin --run
```

It says which Python it starts the worker with: for a folder whose id is installed (or an installed id), that plugin's
environment and the weights set-up downloaded, so a real model loads; otherwise the studio's own Python, which may find
a package your lock lacks. `--variant NAME` picks a variant, `--weights main=/path/to/folder` gives it real weights
(repeatable), `--python PATH` another Python. It exits 1 when the manifest is invalid, when a value of `plugin.toml`
still starts with "fill in" (named in one line; the kit still runs, and passes a fresh scaffold), or when the kit finds
problems; 0 otherwise. `--strict`, which used to ask for the last, is still accepted and changes nothing. The result is
remembered for the plugin of that id when it is installed, and for the folder: `plugins add` of that folder keeps a
run on the very files it adds, so `plugins list` says "kit passed (not in its environment)" right after `add` and
"kit not run since an edit" once a file changes (Quick start).

When a check fails, the report ends with what the worker wrote on stderr during that check's part of the run (the
first failing check that has any, its last 15 lines; `--json` gives them as `"stderr"`), not the last lines of the
whole run, so a traceback is shown beside the check it broke.

Without the studio installed (a plugin's own CI):

```
PYTHONPATH=sdk/conformance python -m vs_conformance my-plugin [--python PATH] [--variant NAME] [--weights main=PATH] [--json]
```

It exits with 0 when the plugin conforms and 1 when it does not; it does not read "fill in" (that is the studio's
`plugins check`). From Python: `vs_conformance.run(plugin_dir)` returns a report with `.ok`, `.findings` and `.text()`.

| Check | Passes when |
|---|---|
| `manifest` | `plugin.toml` passes the studio's own rules (`manifest_rules.py`, every problem at once with its fix), and the variant's `entry` and `lock` files are there |
| `recipes` | the tasks in `recipes/`, when there are any, are well formed (section 6) |
| `baseline` | advice, never a finding: what your lock shares with the studio's baseline (section 7) |
| `describe` | `describe` answers quickly with `loaded: false` |
| `describe_matches_manifest` | `plugin`, `variant` and `ops` agree with the manifest |
| `run_before_load` | a run before `load` answers `invalid` |
| `load` | `load` reports progress and memory |
| `golden` | three requests per operation succeed and fit the operation's schema (yours from `tests/golden.json`, or the kit's, which it has for every operation in [the table](#the-operations)). For an operation that hands over a recording (speak/1's clips included), at least one request always hands it over as a 32-bit float WAV, as the studio sends a recording it made itself, even with your own `tests/golden.json`: when none of yours is one, your last WAV recording goes converted (the same samples), or the kit adds its own request with one, and the check's line says which |
| `outputs` | each file exists, is a valid WAV, and matches the rate, channels and length reported (and the manifest's `sample_rate`); stems are exactly as long as the input; a sound or music is about as long as asked (within 25%); times lie inside the recording; untimed text is given when no times were asked for, and every answer has `text` when `own_text = true`; a vector has the manifest's `dim` and, said to be, unit length; a score lies on `scale`; emotion scores are exactly `labels`; no more speakers than `max_speakers`, and a turn's speaker is among `speakers`; a chat answer asked for with a schema fits it when `json_schema` says the model keeps to one; an enhanced or converted recording is exactly as long as its input (within half a sample); a translation has one segment per segment in, with its id, in order |
| `dropped` | (speak/1) every control the manifest marks `none`, and the reserved `pitch`, is listed under `lowering.dropped` and the item succeeds; the item carries a reference clip |
| `invalid` | a run without items, and an item without its fields, answer `invalid` (on your first operation) |
| `unsupported_op` | a run of an operation the plugin does not serve answers `unsupported` |
| `item_failure` | on every operation: one item that must fail (its output cannot be written, its recording is not there, it asks nothing (chat/1), or it has no `segments` (translate/1)) fails alone; the items beside it succeed |
| `cancel` | on every such operation: a cancel in mid-run answers `cancelled` (not checked when the 50 items were done before the cancel could land) |
| `serves_after_cancel` | the worker then serves another run |
| `shutdown` | `shutdown` answers and the worker exits with code 0 |
| `exits_on_stdin_close` | the worker exits when its stdin closes |
| `stdout_clean` | nothing but protocol messages appeared on stdout |
| `schema` | every message and result matches the protocol and operation schemas |

`sdk/examples/broken` shows three of these failing on purpose; `sdk/examples/split-stub` is a `separate/1` plugin
that passes.

The kit checks the protocol, not the sound. Before a plugin is listed, it also needs a smoke test with the real
weights: lines in each declared language, heard back and compared with the reference voice.

## 5. The edit loop and installing

While you write it, link the folder once and run the kit after each edit:

```
kakapo plugins add my-plugin --link --setup   # once
kakapo plugins check my-plugin --run          # after each edit: the kit, in the plugin's own environment
kakapo plugins try my-plugin clip.wav         # and its results on your own files (section 9)
```

With `--link`, `<workspace>/work/plugins/<id>` is a link to your folder (checked as a copy is: a `.venv` inside the
folder, or a link that leads out of it, is refused). The studio reads your files there: an edit of a `*.py` or
`plugin.toml` restarts the worker on its next use, with no version bump and no studio restart. Re-adding a link says so
and changes nothing. A copy (`add` without `--link`) is replaced with `add my-plugin --replace`; either way it says
"still set up" when the lock and weights did not change, and that it "must be set up again" when they did.

**The lock.** Write the packages your worker needs, one per line, in `locks/<variant name>.in` (for example
`locks/mlx.in`) or `requirements.in`, then:

```
kakapo plugins lock my-plugin
```

It runs `uv pip compile` for each variant's Python and platform, writes `locks/<variant name>.txt`, pins every package
with its hashes, and holds the big packages the studio's own models install to the studio's versions, so they share
disk space (`--no-baseline` when your model needs other versions; `--variant NAME` for one). A Mac lock is resolved
for macOS 14 and later, the oldest macOS the studio's torch has wheels for (uv would assume macOS 13); set
`MACOSX_DEPLOYMENT_TARGET` yourself to resolve for another. A worker that needs no packages needs no lock file.

**One lock for several systems.** A variant that names more than one platform gets one lock with the same versions for
all of them; only the lines that differ carry a marker (`; sys_platform == 'win32'`). Two variants may name the same
`lock`. PyTorch for NVIDIA needs one line of its own for Windows, where PyPI has only the CPU build:

```
torch==2.15.0 ; sys_platform != "win32"
torch @ https://download.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp313-cp313-win_amd64.whl ; sys_platform == "win32"
```

When a library pins a package you must replace (its own PyTorch, or one that is not published), put your line in
`locks/<name>.override` beside the lock. It stands in for what every package asks for, and the lock is then installed exactly as
written. ACE-Step 1.5 and Stable Audio 3 do this.

Tell Windows apart by `sys_platform` only. On an Arm PC its Python reports the Arm chip, so a marker with
`platform_machine` leaves the package out there.

### Installing a plugin

A plugin is installed by adding its folder; nothing in the studio's own code changes.

```
kakapo plugins check my-plugin            # the manifest only; nothing in the folder is run
kakapo plugins check my-plugin --run      # then the conformance kit, which RUNS the plugin's worker on this computer
kakapo plugins add my-plugin --setup      # copy it in, make its environment, download its weights, check it starts
kakapo plugins add my-plugin --link       # or use the folder where it is
kakapo plugins list                       # every plugin and its state in one line: ready, needs ..., kit passed
kakapo plugins remove <id>                # its environment, its weights, and its folder (of a link, only the link)
```

A plugin's worker is a program like any other: `check --run`, `add --setup` and every use in the studio run it on this
computer with your permissions. Run only plugins you trust.

`add` copies the folder to `<workspace>/work/plugins/<id>/` (or links it). A folder holding a link that leads out of it
is refused (links inside it stay links), and so is one whose `[licence] text` is not a file inside it, whose weights
`folder` names a function other than those the bundled plugins use, or whose `plugin.toml` still says "fill in"
(section 1). An installed plugin of the same id is replaced only
with `--replace`. Without `--setup`, `kakapo plugins setup <id>` does the rest later:

- **Licence.** Setup names the weights' licence and asks for no acceptance, as other local model tools do. When a
  weights repo is gated (`gated = true`), setup first asks Hugging Face whether this computer may download it, and
  stops with what to do (agree on the repo's page, or sign in) when it may not. `--accept-licence` is still taken and
  does nothing.
- **Environment.** The picked variant's environment is made with uv at `<workspace>/work/envs/<id>-<variant>/`, with
  the Python the variant names, from its lock file (Python alone without one). One that fails or is stopped is deleted,
  never left half-made. The variant's `no_deps` packages are then added with `uv pip install --no-deps`. A remote
  variant needs none. Plugins with the same lock share one environment, and its files are shared with the other
  environments' (section 7, "Sharing disk space with the other models").
  A variant with `env = "…"` runs in one of the studio's own environments instead (`main`, `speech`, `voxcpm`, `edit`,
  `separate`). The shared runtime owns its dependencies. A bundled consumer names its environment and entry
  point. Setup reads the [runtime lock](../src/kakapo/runtime/locks/) for this backend, regardless of which
  consumer was installed first. Removing the model leaves that environment in place. A plugin you add cannot
  create a named Studio environment.
- **Weights.** Each `[[variant.weights]]` goes into `<models>/plugins/<id>/<name>/`; that folder is what your
  worker's `load` gets as `weights["<name>"]`. Setup passes the requested `revision` to Hugging Face. A completed
  plugin download can be reused when its repo, revision and file selections (`only` and `skip`) match. This lets
  different models share one repository without confusing their weights. The copy uses copy-on-write clones when
  supported. Each installed model keeps its own files even if you remove the original.
  If an older installation has no file selection recorded, run setup once to recheck it. The downloader also checks
  partial copies from the Hugging Face cache. It can reuse large files whose hashes match. When replacing a finished
  download, setup keeps the old folder until the replacement has finished downloading.
  What is not on this computer is downloaded from Hugging Face; a stopped download goes on where it stopped. The
  studio's own models (bundled, with a `[catalogue]` table and weights that say `store`) keep their weights where the
  studio's code reads them: set-up downloads them there in one download for the whole model, a model installed before
  the models were plugins is found as it is, and removing one deletes those weights.
- **Check.** The worker is started with the new environment and asked `describe`; setup says what it answered.

The Models sheet is one list, grouped by what a model does (Speaking, Editing recordings, Listening and so on). A plugin
you add gets its row in the group of its first operation, under the studio's own models and marked **added by you**;
an operation the studio's own models do not do (`music`, `sfx`, `convert_voice`, `translate`) gets a group of its own
after theirs. Every row is a plugin, drawn from `/api/plugins` alone. The studio's own models are the bundled plugins
with a `[catalogue]` table, which gives a row its short id (`kakapo models install <id>`), its place in the list
(`order`), its group when that is not its first operation's (`task`), and **Start here** (`default`); there is no other
list of models (`src/kakapo/models.py` reads these manifests). A plugin whose licence text the studio has (its
`MODEL_LICENSE`, or `files` read from the repo) links its licence line to the licence sheet, to read; nothing there is
accepted. A model the studio does not bundle has no other way to make its lines: if its worker cannot start, the user is
told so in one sentence and asked to choose another model under Models.

**A model from Hugging Face, with no code: runtimes and their models** (docs/design/RUNTIMES.md). A runtime is a
plugin with a `[runtime]` table: a library that runs many models, with its worker and its environment, and no `[[op]]`
of its own. The bundled one is `kakapo.mlx-audio`. Its table says which kinds of work it finds models of and how
Hugging Face is asked for them (`[[runtime.search]]`: task, pipeline_tag, library, contract, tags asked for as well, and `listed` for a runtime that lists its models itself), how a repository is
recognised (`[runtime.match]`: the weights files it needs, the `config.json` keys that name a family, then the
repository's name), the file that says what each family takes (`families`), and the lock of a family that needs more
packages than its own (`[runtime.locks]`), and the program in its folder that converts the weights of a model published
in another layout, at set-up (`convert`, below). Recognising a repository only reads files: nothing of a runtime runs
until a model of it is set up.

`kakapo plugins search <words>` and `kakapo plugins get <owner/name>` (the model picker in the studio) write
a model of a runtime: a folder of data, `plugin.toml` with `[model] runtime = "kakapo.mlx-audio", family =
"kokoro"`, `model.json` and a README, no code. Its `[[variant]]` gives its weights (pinned to the commit that was read),
memory and platforms, and never `python`, `lock`, `entry` or `args`: the registry fills those in from the runtime's
variant of the same backend, with the family's own lock when the runtime has one, and starts the runtime's worker as
`worker.py --model <the model's folder>`. Set-up is then a plugin's like any other: the environment of that lock
(the runtime's own, locks/mlx.txt from locks/mlx.in, shared by every model of the runtime whose family needs nothing
more) and the weights. A model
whose runtime is not here is not loaded, and `plugins add` refuses it. The manifest's licence is the repo's licence tag,
`verified = false`.

The mlx-audio runtime (mlx-audio 0.6.10) finds speech models (`speak/1`, the Models sheet's Speech) and transcription
models (`transcribe/1`, Listening). Its worker loads a model by the `contract` in its model.json and passes only what
the model's `generate` takes: for speech a clip, its words, a voice of its own, an instruction, a language code; for
transcription a language and word times. A transcription is the model's own text with its pieces and their times as
the family gives them (Whisper's segments and words, Parakeet's sentences with their tokens made into words); a family
that gives no times answers the whole recording as one segment with the flag `no_word_times`. Its `families.toml` has
one table per operation (`[speak.<family>]`, `[transcribe.<family>]`), written by `scripts/hub_families.py` from
mlx-audio's own source and registry (mlx_audio/registry.py: the families of each kind, their other names, and the
generic names, `ambiguous`, that a repository's name never stands for). Run it again when the runtime's mlx-audio
changes; its `EXTRA` table holds what was written by hand: a family's extra packages, its language codes, how its
voices are named, the config.json keys that mark a family whose config names none, and which families were run with
the studio. A family with
extra packages runs once the runtime has a lock for it: `hub.compile_lock(<runtime folder>, family, requires)` writes
`locks/<family>.txt`, named in `[runtime.locks]` (Kokoro's: misaki and spaCy's small English model). A model that
speaks in its own voices is `modes = ["preset"]` with the voices its repository holds as `presets`, read from their
names as its family names them (Kokoro's `bf_emma` is British English, female), so it narrates (section `speak/1`).

The transformers runtime (`kakapo.transformers`, transformers 5.27 and PyTorch 2.15) runs the models with
PyTorch weights: those whose config.json `model_type` transformers knows and whose pipeline does the work as it is.
For Listening every CTC family (wav2vec2, HuBERT, WavLM, ...) and Whisper, Moonshine (and Moonshine Streaming) and
Speech2Text, and three families the pipeline gives no prompt to, which the worker asks as their own processor writes
it (`apply_transcription_request`), 30 s of the recording at a time, a segment for each with its times and no word
times: Qwen3-ASR (its `-hf` repos: a repo without `processor_config.json` is Qwen's own `thinker.*` layout, mlx-audio's,
and is refused by the family's `layout`), NVIDIA's Canary (told the recording's language: it cannot tell it) and
Cohere's Transcribe 2.0. Each was run through the worker on a tiny randomly-made model of its family, built from its
repo's config.json, chat template and processor files with a tokenizer made locally; none with its real weights yet.
Fun-ASR-Nano and Granite Speech need torchaudio, Voxtral mistral-common's tokenizer, and Cohere's first ASR repos
their own code's config and tokenizer, so they stay unsupported, as do SeamlessM4T and the speech families; for Speech
VITS (Meta's MMS-TTS, in 1,100 languages), Bark and FastSpeech2, each in its own voice; for Music MusicGen, without
singing and up to 30 s. Its `families.toml` is written by `scripts/hub_families_transformers.py` from transformers' own
tables of which model_type loads as which kind of model; the families it knows but whose pipeline needs more (prompts,
chat templates, a vocoder of their own) are written with `unsupported`, so the picker says so rather than offering a
download that would not run. It has two builds: `cuda` (Linux and Windows, locks/cuda.txt) and `cpu` (a Mac,
locks/cpu.txt, where PyTorch runs on the GPU through MPS and falls back to the CPU for what MPS lacks); a model of it
is written with a variant for each, and takes the platforms of the runtime's variant of its name. Its [runtime.match]
`weights` are in order of preference: a repo's `.safetensors`, else its `pytorch_model*.bin` (older repos such as
MusicGen medium and the wav2vec2 fine-tunes have only that). A `.bin` is a pickle, which can carry code, so the worker
sets `TORCH_FORCE_WEIGHTS_ONLY_LOAD`: PyTorch then takes tensors only, whatever a caller asks for, and refuses anything
else. The repo's other copies of its weights (`.bin` beside `.safetensors`, `.h5`, ONNX, GGUF, Core ML, NeMo) are left out of
the download: [runtime.match] `skip`, less what the chosen weights match, written into each model's weights entry as
`skip` (a Hugging Face weights entry's patterns of files not downloaded). A repo is claimed only by a
runtime of its library (Hugging Face's `library_name` and tags): mlx-community's Whisper is mlx-audio's, OpenAI's is
transformers'. The exception is a family's original repositories that mlx-audio loads as published (Qwen's Qwen3-TTS
and Qwen3-ASR, NVIDIA's Parakeet, MOSS-TTS, OmniVoice, VibeVoice, Higgs v3, Fish S2 Pro, Breeze-TTS 2, Cohere's ASR):
its families.toml lists, per family, the libraries Hugging Face names for them (`originals`, "" for none), checked by
running mlx-audio's loader on each repo's config.json and weight headers. The repo's config.json must name the family
(its name alone is not enough), and another layout of the family is still refused (Qwen3-ASR's `-hf` repos are
transformers'). A search of a kind such a family does also asks Hugging Face without the library filter, so these
repos are found as well as added by name. A forced aligner mlx-audio files under a transcription family (Qwen3-ForcedAligner, under
qwen3_asr) times a transcript rather than writing one: the family's `aligners` (model types, or words of a repo's name)
keep it out of Listening.

Some originals are published in a layout mlx-audio does not load: Kokoro's `.pth` and `voices/*.pt` (hexgrad/Kokoro-82M),
Chatterbox's PyTorch safetensors (ResembleAI/chatterbox, which has no config.json), VoxCPM2's `audiovae.pth`
(openbmb/VoxCPM2), Kitten TTS 0.8's ONNX graph (KittenML/kitten-tts-*-0.8). They run once set-up converted them. A
family's `[speak.<family>.convert]` table says how: `converter`, the name of a converter in the runtime's `convert.py`
([runtime] `convert`) and of its lock in [runtime.locks]; `libraries`, `files` and `config`, what marks a repo as such
an original (the library Hugging Face names, a file of each pattern, and a config.json that names the family or has
each of those keys); `only`, the files downloaded; `voices`, the voices it names before they are converted;
`requires`, what converting needs besides the family's packages (PyTorch, ONNX). A model of one is written with
`convert = "<converter>"` in its [model] table; its environment is its converter's lock (the family's packages and
the converter's), and set-up runs `python convert.py <converter> <weights folder>` in it after the download and
before the model is ready, once: the completion mark of the folder then names the converter, and such a folder is
never offered to another model of the same repo, whose files it no longer holds. Each converter is mlx-audio's own
code for its family (Chatterbox's and Kitten TTS's convert scripts; for Kokoro and VoxCPM2's VAE, the names their
sanitize maps, written as the safetensors its loader reads); pickles are read with `weights_only=True` and
`TORCH_FORCE_WEIGHTS_ONLY_LOAD`; nothing is fetched (Hugging Face is offline for it). What it writes goes to a folder of
its own first and replaces the folder's files only once it is all there; the files it was converted from are then
removed. A conversion that fails is one sentence, and the folder is downloaded and converted again at the next set-up.

The diffusers runtime (`kakapo.diffusers`, diffusers 0.43) runs the music and sound-effect pipelines in
diffusers' layout (a `model_index.json` and a folder per part). Its family is the pipeline's class, `_class_name` in
`model_index.json`, which Hugging Face lists as `config.diffusers` and the tag `diffusers:<class>`: for Music
ACE-Step 1.5 (`AceStepPipeline`, which sings the lyrics it is given, in the language of their script, 10 to 600 s),
Stable Audio Open, Stable Audio 3, AudioLDM2 and MusicLDM; for Sound effects Stable Audio Open, Stable Audio 3, AudioLDM,
AudioLDM2 and LongCat-AudioDiT. Its `families.toml` is written by hand from each pipeline's `__call__`: the argument
the length goes in, the shortest and longest piece, the rate, the dtype on a GPU. Most of these repositories name no
task on Hugging Face, so a `[[runtime.search]]` row may list `tags`, each asked for as well; a repository of another
library that also has diffusers' layout (Stability's Stable Audio Open) is recognised by its `model_index.json`, in a
search's listing and when it is typed by name, and its one-file copy of the weights (`model.safetensors`, `*.ckpt`) is
skipped. A gated repository shows its `model_index.json` only to those who agreed to its terms: typed by name or
added, it is read with this computer's Hugging Face sign-in (huggingface_hub in the studio's main environment, as
set-up downloads gated weights); otherwise the picker says to agree and sign in rather than guess. ComfyUI's one-file
ACE-Step stays refused: diffusers 0.43 has no single-file loader for it. Its locks pin the
same packages as the transformers runtime's (with diffusers and torchsde added to both), so the two share one
environment.

The audio.cpp runtime (`kakapo.audio-cpp`, audio.cpp 0.9.8, Apple-silicon Macs, on the GPU through Metal; experimental builds for Linux and Windows use an NVIDIA GPU through Vulkan, or the CPU) runs the
GGUF models audio.cpp knows: 65 speech families (Kokoro, XTTS-v2, F5-TTS, CosyVoice3, VoxCPM2, ...), 40 transcription
families (Parakeet, Canary, Qwen3-ASR, ...), 8 music families (ACE-Step 1.5, HeartMuLa, Stable Audio 3, YuE2, ...) and 2
sound effect families (MOSS-SoundEffect v2, Stable Audio 3). audio.cpp says itself which files on Hugging Face make each
family, often a folder of one repository (`audio-cpp/audio.cpp-gguf`) that holds many, so it is not searched for: its
`[[runtime.search]]` rows say `listed = true`, and its `families.toml` (written by `scripts/hub_families_audiocpp.py`
from audio.cpp's model specs and its licence table, video and talking-head families left out) lists every GGUF package
of each family as a model: the family's own, then its other quantisations and other repositories' builds made for
audio.cpp (CaptainArni's ACE-Step XL, dignome's Kitten TTS 2, the YuE2 GGUFs, ...; a few the specs do not list, each
checked by its GGUF header, are kept in the script). Each is called by `<repo>/<folder>` as on its page, or by
`<repo>/<file>` when several share a folder; the search matches that name or that page's address, and lists a family's
other packages when the words name one ("ace step xl", "q4", a repository's name). The program is given what audio.cpp
gives an installed package to its own server: the package's first GGUF, or, for a family whose parts it tells apart by
name (AuK, YuE2, LFM2.5-Audio, MiniMax Music 3), the package's folder with a session option naming each part
(model.json `session`); a part that is a package of its own (AuK's Qwen and VAE, YuE2's VAE) is downloaded with each
model that needs it. YuE2 takes no length: the description goes in its `style`, and what it makes is cut or padded to
the length asked (`dur_s = "emulated"`). A model added from it downloads only its files (its weights entry's `only`,
the Hugging Face patterns downloaded) and its licence is its family's as audio.cpp's docs summarise it, or, for a
package from another repository than the family's own, that repository's licence tag; still `verified = false`.
GGUFs made for other engines (Serveurperso's for qwentts.cpp and omnivoice.cpp, ggml-org's for llama.cpp) are not
audio.cpp's and stay refused. The program itself is the runtime's
own weights entry (`program`, the release's tar.gz pinned by the tree hash of what it unpacks to), composed into each of
its models and kept once, in the runtime's folder, whichever model is set up first. The worker starts the program's
server for its model on a Unix socket in a folder of its own (nothing listens on the network), sends it each item, and
stops it on a cancel (it starts again for the next item); it writes the rate the model's manifest names.
Kokoro 82M comes with Studio as a model of this runtime for Linux and Windows (`hexgrad.kokoro-82m`),
so a computer the larger narrators have no build for is offered one on the first run.

The transcribe.cpp runtime (`kakapo.transcribe-cpp`, transcribe.cpp 0.6.0, MIT) runs the transcription models
transcribe.cpp publishes as GGUF files on Hugging Face (`handy-computer/<name>-gguf`, `library_name: transcribe.cpp`):
79 models of 19 families, among them Parakeet, Canary, Qwen3-ASR, Whisper, Cohere Transcribe, Voxtral, SenseVoice,
Moonshine, GigaAM, Granite Speech and NVIDIA's Nemotron. Each of those repositories holds every quantization of one
model, so it is listed rather than searched (`listed = true`): its `families.toml` is written by
`scripts/hub_families_transcribecpp.py` from transcribe.cpp's own catalog (`catalog/<variant>.json`), one table per
model, called by its repository's name, with the one file the studio downloads (Q8_0, the one transcribe.cpp measures;
Q4_K_M for Voxtral Small 24B), its languages, how fine its times are and the longest recording it takes at once.
Its catalog's diarization, language-ID, voice-activity and end-of-turn models are left out. A repository it lists that
another runtime's search finds is shown once, as its model. The worker loads the GGUF in its own process through
transcribe.cpp's Python bindings (`transcribe-cpp`, whose native library is the platform wheel
`transcribe-cpp-native` from PyPI, pinned in the lock: there is no program to fetch). It sends the recording at 16 kHz,
the language as a hint in the spelling the model advertises, and a recording longer than the model takes in pieces
cut at the quietest tenth of a second before the limit; times are the model's own (its words, or its tokens made into
words, made into sentences; else its segments; else each piece as one segment, with `no_word_times`), and a cancel
asks the library to stop. Its builds: `metal` for a Mac (the GPU through Metal) and `vulkan` for the NVIDIA build
(the Linux wheel runs on the GPU through Vulkan, else the CPU; transcribe.cpp's CUDA wheel is on its GitHub release
only, not on PyPI, so it is not used yet).

The faster-whisper runtime (`kakapo.faster-whisper`, faster-whisper 1.2.1 on CTranslate2 4.9, MIT) runs Whisper
converted for CTranslate2 (`library_name: ctranslate2`: Systran's `faster-whisper-*` and `faster-distil-whisper-*`,
and the fine-tunes converted the same way) on the NVIDIA build only (`cuda`, Linux x86-64). It is searched: a
repository is recognised by `model.bin` and "whisper" in its name, or by its `config.json`'s `alignment_heads` and
`lang_ids`. Its lock carries NVIDIA's cuBLAS and cuDNN 9 for CUDA 12 as wheels; the worker starts itself again once
with their folders on `LD_LIBRARY_PATH`, so only NVIDIA's driver is needed on the system. A transcription is
Whisper's segments with each word's time (`word_timestamps`), in seconds; a cancel stops it between two segments. On a
Mac the picker refuses such a repository in the sentence its families file gives (`[not_here]`, English and
Chinese): mlx-audio and transformers already run Whisper on a Mac's GPU, from an MLX or PyTorch copy. A runtime's
families file may give `[not_here]` {en, zh} for this; and when no runtime runs a repository, the picker says the
sentence of the runtime whose library the repository is laid out for.

The kinds of work the model picker can search Hugging Face for are the runtimes' (`GET /api/plugins` `findable`); it
searches with `GET /api/hub/search?task=`, and for any other kind lists only the plugins. Another kind is another
runtime: a folder with a worker, a lock and a `[runtime]` table, and no change to the studio. A model added before
runtimes (with its own `worker.py` and lock) keeps working as an ordinary plugin; `plugins get <repo> --replace` writes
it again as a model of the runtime.

Open **Settings → Plugins → Add plugin…** to select a folder, ZIP, public GitHub repository or direct HTTPS ZIP link.
A ZIP can contain the plugin at its root or one level down. You can also [browse the community marketplace](COMMUNITY.md#find-and-install-plugins).
Studio checks a marketplace download against the listing’s SHA-256, ID, version and plugin type before you can install it.
The upload is written to
`<workspace>/work/tmp/plugin_uploads/` and checked as `plugins check` checks a folder, from its `plugin.toml` alone;
nothing in it is run. The sheet shows what was found (what it does, its licence, what set-up would download, or that it
does not run on this computer) and that a plugin's worker is a program you run with your permissions, and only **Add
Plugin** copies it in, with the same code and refusals as `add`. Paths that lead out of the folder, links in a zip,
more than 50 MB or 2000 files (a zip as it expands) and a bundled plugin's id are refused; `.git`, `__pycache__`,
`.venv`, `node_modules` and `.DS_Store` are left out. An installed plugin of the same id is replaced only after the
sheet says so. An upload not added is deleted when the sheet is cancelled, or after an hour. Installation copies the package without running a worker. Set up any required model separately under **My models**.

`kakapo plugins remove <id>` deletes the plugin's environment, its weights folders and its folder, nothing else
(an environment that another plugin with the same lock still uses stays until that one goes too). Of a linked plugin
it deletes the link instead of the folder: your folder is never deleted. Removing one of the studio's own models (the trash in its row)
deletes its downloaded weights only: it stays listed, and its environment stays. The Settings pages do the
same through `/api/plugins` (list, add, licence, accept, set-up as a job with progress, cancel, delete;
`/api/plugins/disk` for what the environments take, and its `/share`) and shows what the chosen model for each
operation can do through `/api/capabilities`.

## 6. Tasks your plugin adds (optional)

A plugin can add its own entries to the studio's Improve and Add menus, the inspector and the right-click menu. A task
is data, never code: a file in `recipes/` in the studio's own format (`src/kakapo/recipes/*.toml`), one file per
group (`improve`, `add` or `translate`), one `[[intent]]` per task. `sdk/template/recipes/tone.toml` is one:

```toml
group = "add"

[[intent]]
id = "timing-tone"                     # the studio calls it "example.tone:timing-tone"
needs = "none"                         # none: makes something new; clip: works on the selected clip (then list kinds)
kinds = []
title = {en = "Add a Timing Tone…", zh = "添加计时音…"}
about = {en = "A test tone as long as the words would take to say…", zh = "…"}

[[intent.param]]                       # what the sheet asks for
name = "text"
label = {en = "Words", zh = "文字"}
type = "longtext"                      # text | longtext | lang | number | voice | choice (with choices)
required = true                        # (a text field on a clip may add prefill = "words": it starts with what the clip says)

[[intent.step]]                        # the plan: one operation per step
op = "speak/1"
args = {text = "$text"}                # "$name" is a parameter's value, "$clip" the selected clip
what = {en = "Make a tone as long as the words", zh = "生成与文字等长的测试音"}
```

- Every step whose operation your plugin does is run by your plugin. Other steps (say a `transcribe/1` before your
  `translate/1`) are done by whichever model the studio would choose, as in its own tasks. At least one step must be
  yours, and a step may name no other plugin.
- The task is listed as soon as the plugin is added, greyed out with the sentence of what is still needed, and can be
  used once the plugin is set up. Removing the plugin removes it.
- The user always sees the plan before anything runs, with your plugin named on its steps.
- Words come in English and Chinese. A title is at most 60 characters and may not repeat one of the studio's own; an
  about is at most 300; a plugin brings at most 12 tasks.
- The studio checks the folder when the plugin is added and refuses it with one sentence when a file is not right.
  The conformance kit checks its shape too (the `recipes` check).
- An Add task whose last step makes music (`music/1`) or a sound (`sfx/1`) is also offered on a chapter's timeline
  strip, where its result goes on the chapter's Music or Sounds track. One that makes speech is not: a chapter's
  narration is its own lines.

### Book workflow plugins

A book workflow is a standalone, data-only plugin. Copy the [Cinematic Audiobook manifest](https://github.com/xiaozealer/kakapo-cinematic-audiobook/blob/main/plugin.toml) into a new folder, change its ID to match the folder and set its name and description. Replace the workflow section to make a plugin that only adds room tone or other ambience to existing recordings.

```toml
[book_workflow]
title_zh = "环境声"
steps = ["score"]
layers = ["ambience"]
sparse_music = true
soft_backing = true
place_voices = false
preview_lines = 6
```

Install the folder under **Settings → Plugins → Add plugin…**. Studio discovers it locally and shows it in Books. To make it searchable in the marketplace, [submit a listing](COMMUNITY.md#community-registry) from your own release. A workflow has no worker, model, operation or platform variant. The host validates its declaration before offering it. The reader chooses the chapters and can turn individual layers off. The ordinary chapter queue stays independent.

- Choose a subsequence of `split`, `cast`, `direct`, `generate`, `score` and `export`, in that order. Include `score`. Preparing speech requires `generate`. Omit `generate` to score existing recordings. Omit `export` to leave the mix on the timeline.
- Choose a nonempty subset of `music`, `ambience` and `effects` without duplicates. Sparse music follows emotional highlights. Soft backing lowers the initial mix by 4 dB. Voice placement spreads characters in stereo. The preview accepts 1–20 lines. The defaults for the four optional fields above are true, false, false and 8, respectively.
- The host owns permissions, queueing, rendering and revision checks. The workflow cannot supply code, model IDs, filenames or chapter selections. The selected speech model supplies the capabilities for direction.

## 7. Ship it

Pin your requirements in `locks/` (with hashes), put the model's licence text in `MODEL_LICENSE` (or name the repo's
`files`), and keep `_vs_worker.py` as the SDK ships it (`kakapo plugins shim <folder> --check`). Bundled plugins
live in `src/kakapo/plugins/<id>/`; a user installs others into `<workspace>/work/plugins/<id>/`.

### Sharing disk space with the other models

Your plugin gets its own environment, so nothing it installs can break another model. That does not have to cost the
disk a second PyTorch: files that are the same are kept once. What you can do for it:

- **Lock against the baseline.** `kakapo plugins lock` does it for you. By hand:
  `sdk/conformance/vs_conformance/baseline/<backend>-py313.txt` lists the versions the studio's own environments
  install of the packages that take the most disk (PyTorch, MLX, numpy, scipy, transformers and a few more); pass it
  as constraints:
  `uv pip compile requirements.in --python-version 3.13 -c .../baseline/mlx-py313.txt -o locks/mlx.txt`.
  A package your model needs at another version stays at that version; it only takes its own space.
- **Use the baseline's Python.** A compiled package is built once per Python version, so the same PyTorch on Python
  3.11 and on 3.13 is two sets of files.
- **Read the kit's `baseline` line.** The conformance kit compares your lock with the baseline and says what agrees
  and what does not. It is advice and never a finding.

What the studio does, whatever your lock says:

- Two plugins whose locks pin the same packages for the same Python, and that add the same `no_deps` packages (or
  none), run in one environment (`<workspace>/work/envs/lock-<key>/`; each plugin's own path is a link to it). A lock
  with `-r`, `-e` or a path in it is never shared.
- When an environment has been made, each file in it that another environment already has becomes a copy-on-write
  clone of that one: the same bytes, no more disk. Only the new environment is touched. This needs a disk with
  clones (APFS on a Mac; btrfs or XFS on Linux); elsewhere nothing is changed.
- The Models sheet reports total environment storage above the model groups. Opening it automatically shares
  eligible duplicates in existing environments. Each added plugin still shows what removing it would free.
  `kakapo plugins disk` reports usage from the CLI, and `kakapo plugins disk --share` runs sharing on demand.
- uv's cache is kept on the workspace's disk (uv's own when it is there, else `<workspace>/work/uv-cache`;
  `KAKAPO_UV_CACHE` names another folder), because from a cache on another disk uv copies every file.

## 8. Models that run somewhere else

A model on another machine of yours, or a speech service you pay for, is one more plugin. The difference is the
variant: `backend = "remote"`. The worker is still a small local program that speaks the protocol above; instead of
loading weights it makes calls to the service. `src/kakapo/plugins/generic.http-speech/` is a complete example:
it serves `speak/1` through `POST {base}/audio/speech` and uses the standard library only.

```toml
[[variant]]
backend = "remote"          # name "remote"; runs anywhere: the model is somewhere else
memory_gb = 0.05            # the local process only (default 0)
network = "run"
```

A remote variant needs no `python` and no lock: its worker runs with the studio's own Python, so keep to the standard
library.

What the studio does differently with it:

- **It is used only when the project allows it.** Each project has `remote` (default `false`; set it with
  `PATCH /api/projects/{id}` `{"remote": true}`). While it is false, a remote variant is never chosen. Even when it is
  true, a model on this computer that can do the step and fits in memory comes first. When a remote model is chosen,
  the reason says, in English and Chinese, that the text and audio of the step leave this computer and to which host.
- **The registry finds it on every computer.** A plugin whose only variant is remote is listed whatever the backend;
  a plugin with a local and a remote variant gets the local one, and the remote one only when the project allows it
  and the local one cannot be used.
- **Its worker runs with the studio's own Python**, so there is no environment to set up. It is not counted as a
  memory resident and does not wait for the GPU lane.
- **It does nothing until it is set up.** The address lives in `<workspace>/work/remote.json`, per plugin id:

  ```json
  {"plugins": {"generic.http-speech": {"base_url": "https://speech.example/v1",
                                       "key_env": "MY_SPEECH_KEY",
                                       "options": {"model": "tts-1", "voice": "alloy"}}}}
  ```

  `key_env` is the *name* of an environment variable that holds the key, never the key itself (the file refuses an
  address with a name and password in it, and options whose names look like secrets). Until the plugin has an entry,
  and while the variable it names is empty, the plugin is listed as not set up, with a sentence that says so.

What your worker gets:

- In `load`'s `options`: `base_url`, then the defaults your manifest declares in `[op.options]`
  (`name = {default = …}`), overridden by the entry's `options`.
- In its environment: the key, as `VS_REMOTE_KEY` (absent for a service without a key).

What your worker must do:

- **Keep the key in the request header and nowhere else.** Not in a result, a setting `load` returns, an error
  sentence, or anything printed (stderr is the worker's log). Do not follow redirects, which would carry the header to
  another host; do not use a proxy unless the user asked for one.
- **Be honest in the lowering report.** Declare in `[op.direction]` and `[op.voice]` only what the service really
  takes. A service with preset voices only declares `modes = ["preset"]`, so the studio never asks it for a clone
  (what it does with clips it is sent anyway: speak/1, "Reference clips sent to a preset-only plugin"). Put the host
  in `lowering.native` (the example writes `native.host`), so the record of every clip says where it was made.
- **Turn every failure into one sentence**: a time-out, a connection that cannot be made (retry once), an HTTP error
  ("did not accept the key (HTTP 401)"). Never copy the response body into the sentence: services echo keys and
  account details in their error bodies.
- **Answer a cancel at once.** Wait for the call on a thread and call `progress` while you wait; when the studio
  cancels, abandon the call.
- **Check that the output folder exists before the call**, so a paid request is not wasted on an item that cannot be
  written (`self.output(item)` checks it when it opens).

The licence facts of a pass-through are those of the service you configure, which the plugin cannot know:
`commercial_use = "conditional"`, `outputs = "conditional"`, `conditions = ["the terms of the service you configure"]`.
Under `commercial-safe` and `hosted` such a plugin is therefore never chosen until someone has read those terms. See
`docs/LICENSING.md`, "What leaves this computer".

To run the conformance kit on a remote plugin, point the worker at a test server you start on your own computer
(`VS_REMOTE_BASE_URL=http://127.0.0.1:8880/v1` for the example). Every check applies. The bundled example is older than
the rule for reference clips: it fails an item that carries clips unless `direction.x` names a preset, so it fails the
kit's `dropped` check; do not copy that part.

## 9. The studio's own steps

The studio's own listening, cleaning and chat steps ask the same workers a plugin's user would, through one small
module (`services/steps.py`). Each step has a bundled plugin, its default; the step's requests go to its worker, which
stays loaded between calls. No model of a step is loaded in the studio's or the pipeline's own process: the plugin's
worker is the only path. A plugin you add can answer a step too (below).

| Step | Default plugin | What goes through the worker |
|---|---|---|
| `emotion` | `astar.meralion-ser` (emotion/1) | the voice bank's and added voices' scores, a designed voice's mood clips |
| `quality` | `sarulab.utmos22-strong` (score_quality/1) | UTMOS22 for the voice bank (`kakapo quality`), added voices, raw turns (`--bank_per_voice`) and designed takes |
| `diarize` | `nvidia.nemotron3-diarization` (diarize/1) | `kakapo diarize`, `kakapo speakers` |
| `asr` | `qwen.qwen3-asr` (transcribe/1) | timed sentences (audiobook transcripts, Add Voice); untimed text (the bank's clips, a designed take's words: `times = false`, the aligner skipped) |
| `judge` | `funasr.paraformer-zh` (transcribe/1, `times = false`) | what a generated book line says (`speech_models.Scorer.transcribe`, the studio's line check), the voice bank's clip check (`bank`) |
| `voiceprint` | `funasr.paraformer-zh` (embed_speaker/1, CAM++) | `Scorer.emb` (Add Voice, a designed voice's checks), every sentence of an audiobook (`transcribe`, with each sentence's `start` and `end`) |
| `separate` | `kimberleyjensen.mel-band-roformer` (separate/1) | Add Voice (`window_s = 0`: the whole file at once) and the audiobook's `separate` step |
| `chat` | `kakapo.director-*` (chat/1) | every text step, when the chat model in use is a bundled Director folder (a chat model in a folder of your own is run by the studio itself) |
| `design` | `breezeblue.breeze-tts2` (design_voice/1, and speak/1 of the same worker) | a designed voice's anchor (design_voice/1) and the calm and mood clips cloned from it (speak/1), for Design a Voice, Make Mood Clips and a book job's design |

When no plugin can make a step here (none fits, the one that would is not set up, or its worker could not start or
load), a job that needs it ends with one sentence that names the job, the plugin chosen for it and what to do
(`steps.sentence`; the page shows it in Chinese too): "Checking what speech says needs Paraformer-zh, CAM++, which is
not set up here: set it up under Models, or choose another plugin for it with `python -m kakapo.services.steps
--set judge=<plugin id>`." A pipeline command ends with that sentence as its `error:` line, and a bank build's failed
step shows it. A job that was optional is skipped and said once in the log: the line check of a book's generated lines
is not made when no plugin makes the judge step (`studio/server.py` `default_checker`). Nothing falls back to a model
loaded in the studio's process; there is no setting that asks for one.

Every step was compared with the call the studio used to make itself, on the real models: mood scores, who speaks
when, timed sentences, music removal and chat on 2026-12-05; the judge, the voiceprints, untimed text and the quality
score on 2026-12-08 (the same text and verdicts, the same scores, vectors within 3e-6); voice design on 2026-12-08
(the same samples for a designed take and a clip cloned from it). A pipeline command starts workers of its own and
stops them when it ends; a worker whose host is killed ends by itself after the item it is making.

### A plugin of your own for a step

Any plugin answers a step, bundled or added with `kakapo plugins add`, when it speaks protocol 1, has a variant for
this computer, is set up, serves the step's operation and its `[[op]]` declares what the step needs (each operation's
section says it; in the code `steps.NEEDS`, `steps.VALUES` and `steps.ALSO`). When several can, the plugin named for
the step in the workspace's setting answers, else the step's default (the table above), else an added plugin, the
first by id. The setting is the `"steps"` table of `studio/custom/settings.json`, beside the models chosen under
Models. A plan's step on the timeline (Remove the Music, a recipe's step) uses the same answer, so a book and a project
agree: the plugin the setting names ("as chosen"), else the step's default when it is set up here, else the best that
fits (installed, then `quality`, then less memory). An operation two steps ask of different models (transcribe/1:
`asr` and `judge`) keeps that ranking until the setting names one plugin for both.

```
kakapo steps                                   # who answers each step here, and why not
kakapo steps --set voiceprint=acme.voiceprint  # name one; --set voiceprint= : the default again
kakapo steps --try quality a.wav b.wav         # run the step's plugin on files, as the studio asks it
kakapo plugins try acme.voiceprint a.wav       # run that one plugin on files, whether a step chooses it or not
```

`--set` saves the name and, when that plugin cannot answer the step here, prints "saved, but not used: <why>" and exits
1. `--try <step> <file> [...]` (quality, emotion, voiceprint, asr, judge, diarize, separate) sends each file through
the studio's own caller of the step (the quality step's clip made 16 kHz mono and sent as a 32-bit float WAV; diarize
and separate first convert the file with ffmpeg), prints which plugin answered and what each file gave, and exits 1 when
one failed; `--out` names where separate's files go. It starts the plugin's real worker. (`kakapo steps` is also
`python -m kakapo.services.steps`.)

`kakapo plugins try <id or folder> <file> [...]` runs the plugin you name instead, chosen for a step or not (a
folder not yet added, too): it starts that plugin's worker as `plugins check --run` does (its own environment when it is
installed or linked, the studio's Python for a folder that is neither, which it says), hands each recording over as a
32-bit float WAV (16 kHz mono for score_quality/1 and diarize/1, 44.1 kHz stereo for separate/1, as the studio's callers
send them; the file's own rate otherwise), prints each item's result in one line and exits 1 when one failed, with the
worker's last stderr lines. It runs score_quality/1, emotion/1, embed_speaker/1, transcribe/1, diarize/1, separate/1
and enhance/1 on recordings (`--op CONTRACT` chooses when the plugin does several; `--lang` gives transcribe/1 the
language; `-o FOLDER` keeps the files it writes), and speak/1, sfx/1 and music/1 on `--text "..."` (`--lang`, `--seed`,
`--ref FILE` and `--ref-text` for speak/1's clip, `--dur` seconds for sfx/1 and music/1, `-o out.wav`), and translate/1
on `--text "..." --to LANG` (each line a segment; `--lang` and `--context` as the item's `from` and `context`). `--python`,
`--variant` and `--weights NAME=FOLDER` are as for `check --run`.

A bundled plugin of another row answers a step only when the setting names it, and the chat step is the chat model in
use: an added `chat/1` plugin answers it only when the setting names it. A refused plugin is said once in the log
(and by `kakapo steps`) with the reason only when the setting names it for the step or it is the step's default;
the next plugin answers. An added plugin nothing names for a step is passed over without a word, so a plugin you are
writing for another use never fills the log.

| Step | Operation | The `[[op]]` must declare |
|---|---|---|
| `asr` | `transcribe/1` | nothing more for timed sentences; for untimed text `untimed = true` and `own_text = true`, asked per call |
| `judge` | `transcribe/1` | `untimed = true`, `own_text = true` |
| `voiceprint` | `embed_speaker/1` | `space = "funasr.campplus:mean-1.5s"` |
| `quality` | `score_quality/1` | `measure = "utmos22-strong"` |
| `emotion` | `emotion/1` | `labels` holding the seven the studio reads (`emotion.LABELS`) |
| `separate` | `separate/1` | `stems` holding `"speech"` |
| `diarize` | `diarize/1` | nothing more |
| `design` | `design_voice/1` | and a `speak/1` whose `[op.voice] modes` has `"clone"`, in the same plugin |
| `chat` | `chat/1` | nothing more; named in the setting |

A step's values are the measure, never the model's name: a plugin of another model that gives the same space or measure
answers, one that gives another does not, and the studio's thresholds are never moved to fit it. Two steps of one
plugin share its worker: `steps.cancel(step)` stops that step's runs only, and `steps.unload(step)` leaves the worker
alone while another step has a run on it.

The judge and the voiceprints are two steps of one plugin, Paraformer-zh's, and share its worker; the host takes the
spaces out of the judge's text, as before. A part the voiceprint worker refuses (too short, silent) is an error for
that part, never a vector made elsewhere. The worker runs FunASR's PyTorch parts on the CPU when the networks are in MLX
(as `ingest`'s own PyTorch work runs, `mlx_models.funasr_device`). `scripts/parity/judge.py`, `voiceprint.py`,
`untimed.py` and `design.py` are plugin-only runs: they print the plugin's results (and write them as JSON) to compare
with the earlier runs' logs.

The quality score's model is two files torch.hub reads: its code (GitHub's archive of a tag of
github.com/tarepan/SpeechMOS) and its checkpoint (a file of that repo's GitHub release). Its manifest names both by
address and SHA-256 (`source = "url"`) and keeps them in PyTorch's hub cache, `work/models/torch/hub`
(`store = "torch_hub"`, for the studio's own models only), laid out as torch.hub lays them out. Set-up fetches and
checks them there; a checkpoint torch.hub already put there is checked and kept, not fetched again. The Models sheet
shows its 0.4 GB with the usual actions, and `kakapo models install quality` sets it up. Its worker never fetches:
while the files are not there it is not set up, and a job that scores quality ends with the sentence that says to set
it up under Models.

Voice design: Breeze TTS 2's worker only makes takes; the words of each take are heard by the `asr` step's worker
(untimed), and the studio's thresholds are the same as before. Chosen automatically for a plan's speech step, VoxCPM2
comes before Breeze (the same runtime, less memory); Breeze's speak/1 says `auto = false`.

## Reference: the protocol in one screen

You do not need this to write a plugin; the shim does it. It is here for anyone writing a worker without the shim.
Newline-delimited JSON, one object per line, every message with `"v": 1`. Requests have an integer `id`, and the reply
repeats it; notifications have none. The full rules are `docs/design/CONTRACTS.md` section 1, and the schema is
`sdk/conformance/vs_conformance/schemas/protocol_1.json`.

```jsonc
{"v":1,"id":1,"method":"describe"}        -> {"v":1,"id":1,"result":{"protocols":[1],"plugin":"id@version","variant":"…","ops":["speak/1"],"loaded":false,"shim":2}}
{"v":1,"id":2,"method":"load","params":{"weights":{"main":"/abs"},"cache":"/abs","tmp":"/abs","options":{}}}
                                          -> {"v":1,"method":"progress","params":{"id":2,"frac":0.4,"stage":"loading the model"}}
                                          -> {"v":1,"id":2,"result":{"load_s":11.2,"memory":{"live_mb":4900,"peak_mb":5200},"settings":{}}}
{"v":1,"id":7,"method":"run","params":{"op":"speak/1","options":{},"items":[…]}}
                                          -> {"v":1,"method":"progress","params":{"id":7,"frac":0.5,"stage":"speaking","item":0}}
                                          -> {"v":1,"id":7,"result":{"secs":3.4,"memory":{…},"items":[{"ok":true,…},{"ok":false,"error":{…}}]}}
{"v":1,"method":"cancel","params":{"id":7}} -> {"v":1,"id":7,"error":{"code":"cancelled","message":"stopped","data":{"items":[…]}}}
{"v":1,"id":9,"method":"shutdown"}        -> {"v":1,"id":9,"result":{}}   and the worker exits
```

Error codes: `cancelled`, `out_of_memory` (`data = {"retryable": true, "items": [...]}`), `invalid`, `unsupported`,
`failed`. When an item finishes, the shim also sends a `progress` notification carrying that item's `result`, so the
studio can use it before the run answers. `shim` in `describe` is optional (a worker without the shim leaves it out).
