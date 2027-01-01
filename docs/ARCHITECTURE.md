# Architecture

## The idea

One narrator performs every character of an audiobook. From the recordings alone, the pipeline finds those performed
voices and keeps clean reference clips of each (the *voice bank*). New text is then spoken line by line by a zero-shot
speech model that copies whatever clip it is given, so the work is in choosing the right clips:

- the **speaker clip** fixes the timbre of a voice (one standing clip per voice);
- the **delivery clip** fixes how a line is said (mood, pace): one of the narrator's own real performances, chosen per
  line by an LLM "director" that reads the story around the line.

Nothing is typed in per book: the cast, name aliases, name pronunciations, mood scales and delivery levels are all
derived from the input audio and its transcripts. Book text is never an input (it may be used as a reference to
*measure* accuracy, see `kakapo tag`).

## Data flow

```
audio files
   │  ingest        Qwen3-ASR + forced aligner (timed clauses), CAM++ voice embedding and pitch per sentence
   ▼
outputs/<ep>_sentences.json, outputs/<ep>_emb.npy, work/episodes_all.json
   │  tag           LLM on the transcript: cast per episode -> one merge call (aliases, homophones) -> a label per sentence
   │  (or diarize)  conversations: Nemotron 3 Diarization finds who speaks when per recording, CAM++ voice prints link speakers
   │                across recordings (S01, S02, ...); two people at once -> OVERLAP, never used
   ▼
outputs/asr_tags.json, outputs/asr_tags_merge.json
   │  voices        turns; a voice = a name whose turns are acoustically consistent; choose audio to clean
   ▼
work/sel/selection.json, work/sel/voices.json
   │  separate      Mel-Band RoFormer removes background music from the chosen turns only
   ▼
work/sel/clean/<turn>.wav
   │  bank          ASR again on the clean audio (drop clips that disagree), first mood label
   │  moods         mood relative to the voice's own usual delivery (z-score per voice)
   │  quality       UTMOS22 recording quality per clip
   │  delivery      pace / pitch / loudness (low | normal | high within the voice) + the story around the clip
   │  lexicon       how the narrator says names that are written differently
   │  cards         LLM profile of the character behind each voice + how the voice sounds next to the narration
   ▼
clone/bank/bank.json, clone/bank/voice_cards.json, studio/lexicon.json

your recordings of one speaker ──► addvoice (studio upload)
   decode (optionally remove the music) -> recognition with sentence timestamps -> clips of 3-10 s cut at pauses
   -> typicality, quality, pace / pitch / loudness -> studio/custom/voices.json (+ a voice card when a gender is given)

new text ──► speak / studio
   split into lines (LLM speaker + mood; rules without an LLM)
   cast      characters without a voice -> a bank voice by profile (kept in studio/custom/cast_map.json)
   direct    per line: sheet (mood, pace, pitch, loudness, why) -> shortlist by measured delivery -> LLM picks the clip
   speak     VoxCPM2 (the default): timbre from the voice's clip, delivery from the director's words;
             or Drama 3: the voice's clip and its words as the reference, the director's words as a style prefix
             or IndexTTS 2.0: timbre from the voice's standing clip, delivery from the director's clip
   join      pauses between lines (longer on a voice change) -> MP3
```

## Package layout

| Module | Role |
|---|---|
| `kakapo.config` | workspace and environment settings; `models_dir()`, the one folder every downloaded model is kept in; `require()` input checks; environment for child processes |
| `kakapo.cli` | `kakapo <command>`; imports a command's module only when it is used |
| `kakapo.llm` | the chat model of the text steps: load on demand, JSON-schema answers with retries, unload |
| `kakapo.llm_builtin` | what runs the chat model inside the studio: mlx-lm (Apple silicon) or transformers on PyTorch (NVIDIA, CPU), answers constrained to the schema by xgrammar, one thread that owns the model |
| `kakapo.memory` | `make_room`: before a model loads, the idle models in the way are unloaded until it fits the memory budget (the smallest one that alone makes room, else the least recently used first) |
| `kakapo.speech_models` | the scores the studio takes of speech, each from its step's plugin worker (no model loads here): `load_utmos` (UTMOS22, `sarulab.utmos22-strong`), `Scorer` (predicted MOS, what Paraformer-zh hears and its CER, CAM++ voiceprints: `plugins/funasr.paraformer-zh`; moods); a step no plugin can make here raises `Unready`, whose message is `steps.sentence`'s; the text measures (CER, sound error rate) |
| `kakapo.diarizer` | who speaks when for `diarize` and `speakers`: the turns of the "diarize" step's plugin worker (NVIDIA Nemotron 3 Diarization, `plugins/nvidia.nemotron3-diarization`), at most 8 speakers; a given count caps them (the rest become OTHER) |
| `kakapo.progress` | live progress files for long runs (`work/progress/<name>.json`) |
| `kakapo.pipeline.*` | the bank-building steps above, one module and one command each |
| `kakapo.ebook` | an ebook (any of a dozen formats) -> title, author, cover, chapters of plain text |
| `kakapo.books` | books in the studio: chapters, their saved state, and the background job that splits, casts, generates and exports them |
| `kakapo.exports` | the exported MP3s in one place (the studio's Exports view): listing, keeping, renaming, deleting, a book's zip, where each line starts in a chapter's export |
| `kakapo.pipeline.addvoice` | a voice from your own recordings of one speaker (the studio's upload; `kakapo addvoice`) |
| `kakapo.pipeline.speakers` | the speakers of a recording: who speaks alone when, a sample of each (`kakapo speakers`; the studio's several-speakers upload) |
| `kakapo.pipeline.buildbank` | an audiobook's recordings to a new voice bank: every step, each in its environment, in a scratch workspace (`kakapo buildbank`; the studio's build) |
| `kakapo.emotion` | the moods the studio reads, MERaLiON-SER-v1's seven scores per clip: `PluginScorer`, made by the "emotion" step's plugin worker (the model's code is in `plugins/astar.meralion-ser`); used by `bank`, `moods` and added voices |
| `kakapo.casting.*` | character profile form, voice cards, casting |
| `kakapo.script` | text -> line list: split, speakers and moods, casting of characters without a voice (studio and `speak`) |
| `kakapo.director` | the director (`direct()` is used by the CLI and the studio) |
| `kakapo.tts.base` | `VoiceBank`: the voices of the bank in use, voices added in the studio (add, add clips, remove, hide and restore), the narrator, `pick_ref()` |
| `kakapo.tts.banks` | the workspace's voice banks: names, the active one, create, delete, save to a file, load from a file |
| `kakapo.tts.engine` | the speech engine (`SpeechEngine`): no model of its own; every line is made by the speech model's `speak/1` plugin worker through `services.speak`; it keeps the host's side of a line (the voice's clips, gains and the limiter, volume targets for a model that does not reach them, the speech settings) |
| `vs_indextts` | [Optional external worker](OPTIONAL-WORKERS.md) under the bilibili Model Use License. The Studio descriptor retains the original plugin ID. The worker runs in the speech environment over the JSON protocol. |
| `kakapo.mlx_models` | `mlx_missing` and `funasr_device` (where `ingest`'s own PyTorch work runs); the MLX versions of the bank-building networks are in their plugins' folders (`plugins/funasr.paraformer-zh/paraformer_mlx.py`, `plugins/kimberleyjensen.mel-band-roformer/roformer_mlx.py`) |
| `kakapo.tts.joining`, `.lexicon` | pauses + concat list; name respelling |
| `plugins/openbmb.voxcpm2/`, `plugins/fishaudio.drama3/` | VoxCPM2 and Drama 3 as speech models, each a plugin folder with its model code (`voxcpm_text.py`: long lines spoken a sentence at a time, runaway takes made again; `drama3_text.py`, `drama3_batch.py`), its lowering and its `adapter.py`; on a Mac both are run by the mlx-audio runtime's worker, given their adapter (docs/design/ADAPTERS.md), and VoxCPM2's NVIDIA build by its own `worker.py` |
| `kakapo.speech_edit` | editing a recording, the studio's side: what the page offers, a note in words -> proposed edits (LLM); the edits' checks and dots.tts.edit's tagged instruction read from the plugin's own `lowering.py`; long uploads cut at pauses |
| `kakapo.services.edit` | `EditService`: the chapter's line Edit through an `edit_speech/1` plugin's worker (the plan jobs' pool, the speech engine's GPU lane), the edit cache, stop, status and unload |
| `plugins/dots.tts-edit/` | the editing model as a plugin that stands alone: `worker.py` (edit_speech/1, the passes), `lowering.py` (edits -> tagged instructions), `mlx_backend.py` with `dots_mlx/` (the MLX editor on a Mac: the released weights converted by `dots_mlx/convert.py`, the editing input layout in `dots_mlx/model.py`), `torch_backend.py` (the makers' PyTorch runtime, the cuda variant) with `dots_stub/` (a stand-in for its unused text normaliser) |
| `kakapo.asr` | speech recognition, made by the "asr" step's plugin worker (Qwen3-ASR 1.7B and Qwen3-ForcedAligner 0.6B, `plugins/qwen.qwen3-asr`): the texts of a bank's clips and of a designed take (untimed; `bank`: Paraformer still decides which clips are kept) and the timed clauses of `transcribe` and `addvoice` |
| `kakapo.studio.server` | FastAPI application and engine lifetime. Feature routers handle projects, plugins, intents, jobs, the assistant, project files and chapter timelines. |
| `kakapo.studio.narration` | Speech request defaults, validation, batching and take history for the page and book runner |
| `kakapo.studio.models_api` | Speech and chat model selection, setup and checks before a plugin is removed |
| `kakapo.settings`, `kakapo.storage` | Workspace preferences and atomic file replacement |
| `frontend/`, `kakapo.studio.page` | Vue 3 and TypeScript sources, the shared editor and the bundled offline interface |
| `kakapo.plugins.<id>` | the bundled plugins: one folder per model with its `plugin.toml`, lock files and worker ([PLUGINS.md](PLUGINS.md)) |
| `kakapo.runtime.*` | plugins at run time: manifests, the registry, set-up (environments, weights, licences), worker processes and their pool, choosing a model for an operation, running a plan, the licence check (`policy`), hosted models (`remote_config`), disk sharing (`share`) |
| `kakapo.project.*` | projects: tracks and clips (`model`, `store`), the audio store with each file's record (`artifacts`), mixdown and export, the `.vsproj` file (`archive`) |
| `kakapo.ops`, `kakapo.recipes` | the JSON schemas of the protocol and the operations; the studio's own tasks as data |
| `kakapo.services.*` | an audiobook's lines (`speak`) and the studio's own listening, cleaning and chat steps (`steps`) made through the plugins' workers: a step is answered by any plugin whose `[[op]]` declares what it needs (the voiceprint space and the quality measure the studio's thresholds are set for), the bundled one by default, another when the workspace's setting names it ([PLUGINS.md](PLUGINS.md#a-plugin-of-your-own-for-a-step)) |
| `kakapo.mcp_server` | `kakapo mcp`: the running studio's projects, tasks, plans and jobs as Model Context Protocol tools ([ASSISTANT.md](ASSISTANT.md)) |
| `kakapo.feedback` | the record of takes (`kakapo feedback`) |
| `kakapo.tools.*` | `speak` (text file to audio), render, compare page, probe-based clip pick, static server + progress page |

## Workspace writes

Use `WorkspaceSettings(workspace).update(...)` for preferences and `steps.choose` for step plugins.
The settings store locks a sibling file while it reads the latest choices, merges the changed
keys and publishes the new document. The lock must survive replacement of the document itself.
A missing file starts with defaults. A malformed file must be recovered before saving over it.

Use `storage.write_json` for a complete document. It writes to a unique file in the destination
directory and replaces the old version only after the write succeeds. Readers see a complete
version. Callers that modify a previous version still need a lock around the entire update.
Progress reports and regenerable cache entries can use `sync=False` to skip the disk flush.

Use `storage.atomic_output` for encoders that need a filename. `storage.locked_update` protects
changes to a shared file across processes. The settings store and `tts/clip_index.py` lock a
stable sibling so another open bank can see which cached lines use a deleted recording.

## Files

`clone/bank/bank.json` — `{voice: [clip]}`; a clip has:

| Field | Written by | Meaning |
|---|---|---|
| `id`, `audio`, `text`, `dur`, `ep` | bank | turn id, clean wav, transcript of the clean audio, seconds, episode |
| `own_sim` | voices | cosine similarity to the voice's centroid (how typical the clip is) |
| `emotion`, `emotion_score`, `emotion_abs`, `emotion_scores` | bank, moods | relative mood label and its z-score; the model's absolute label and scores |
| `quality` | quality | UTMOS22 predicted MOS |
| `rate`, `f0`, `loud` and `*_level` | delivery | characters/s, median pitch, RMS dB; level = tercile within the voice |
| `ctx_before`, `ctx_after` | delivery | transcript sentences around the clip, with speakers |
| `probe` | probe (optional) | place of the clip in the test-synthesis ranking |

`studio/custom/voices.json` — voices added in the studio, same clip format (`custom: true`; uploaded clips also have
`src`, the uploaded file's name, and `start`, the clip's place in it). Their audio is in `studio/custom/voices/<voice>/`.
`studio/custom/voice_cards.json` — voice cards of uploaded voices that were given a gender (`casting/cards.py` format;
the profile comes from the uploader, the sound is measured). Casting reads both card files.

Line list (studio split, `render`, `direct`, `cast`): `[{label, voice, text, mood}]` — `label` is the character in the
text, `voice` the bank voice that speaks it.

Director output: `{line number: {sheet: {mood, rate, f0, loud, why}, delivery_id, delivery_text, delivery_was, reason, shortlist}}`.

## Choosing clips

- **Speaker clip** (`VoiceBank.pick_ref`): the probe winner when the probe test has been run; otherwise the cleanest
  5-9 s clip among the clips at least as typical of the voice as its median clip. Listening tests showed the clip
  matters more than the engine: moving from "most typical" to "cleanest typical" was the largest audible gain.
- **Delivery clip** (`director.direct`): the sheet uses the same low/normal/high scale that `delivery` measured on the
  real clips, so "fast" means fast *for this voice*. The LLM prompt shows real performances at both ends of each scale
  (grounding), urgency is expressed through pace and loudness rather than an "angry" mood, and the final choice is the
  clip from the most similar situation. A directed line takes 60% of the delivery clip's delivery (`DELIVERY_ALPHA`),
  preferred by ear over 100%.

## Voices added in the studio

`pipeline/addvoice.py` turns recordings of one speaker into clips that every consumer of the bank treats like the
audiobook's own: `pick_ref`, the director (pace / pitch / loudness levels, quality) and casting (a voice card).

1. **Decode** every file to 32 kHz mono with ffmpeg. With music removal, the files go through `separate --files` in the
   music-removal environment first (the same model and settings as for the bank).
2. **Recognise** with Qwen3-ASR + Qwen3-ForcedAligner (`kakapo.asr --timed`, in the ASR environment): pieces of at
   most 2 minutes, transcribed with Qwen's own punctuation and timed per character or word. A sentence here is a clause,
   up to the next punctuation mark. Any language Qwen hears (Chinese, English and 28 more).
3. **Cut** (`plan_clips`): neighbouring sentences are joined up to 9 s; a pause over 1 s ends a clip; a single sentence
   may run to 10.5 s; clips under 3 s are dropped. `snap_to_pauses` then moves each cut to the quietest 10 ms within
   0.3 s of it in the audio (the aligner's times are about 0.1 s from Paraformer's); two clips that met still meet.
4. **Measure** all clips of the voice together: CAM++ typicality (`own_sim`, cosine to the mean embedding), UTMOS22
   quality, pace, pitch (median F0, as `ingest`), loudness, and their low / normal / high levels within the voice
   (`delivery.add_levels`). Mood is "neutral": the bank's moods are relative to a voice's own spread, which a few clips
   do not give.
5. **Save** through `VoiceBank.add_custom_clips`, which re-reads `voices.json` before writing, so the studio and an
   `addvoice` process never overwrite each other. A clip's id comes from the voice, the file's content and the clip's
   start: uploading the same file again replaces its clips instead of doubling them.

Recording in the page: an AudioWorklet copies the microphone's samples (processing switched off) and the page writes
them as a 16-bit mono WAV at the microphone's sample rate; a take is uploaded as a file like any other, so the server
has no separate path for it.

**Voice banks** (`tts/banks.py`). A workspace holds several banks and uses one at a time. The default bank is what
existed before: the audiobook's voices (`clone/bank/bank.json`) plus `studio/custom/`. Every other bank is a folder
`studio/banks/<name>/` with the same layout as `studio/custom/` (voices.json, voices/, voice_cards.json, cast_map.json)
and offers only its own voices. `bank_meta.json` in a bank's folder says whether the audiobook's voices are offered,
which of them were removed from this bank (the audiobook's files are never changed, so they can be restored), and which
voice reads narration when there is no voice named NARRATOR. Narration lines keep the label NARRATOR in every bank;
`VoiceBank.narrator()` gives the voice that speaks them, and the engine resolves a line list that still says NARRATOR.
The active bank is `KAKAPO_BANK`, else `studio/active_bank.json` (written when the studio switches), else default;
the studio passes its bank to the `addvoice` child explicitly. A bank file is a zip with `bank.json` (kind, format,
voices with every clip's fields, cards, narrator) and the clips' audio under `audio/`; loading checks every member
before writing anything (only audio files inside `audio/`, size and count limits) and always makes a new bank.

**Several speakers.** `pipeline/speakers.py` (diarization environment) joins the uploaded recordings into one
`conversation.wav` (a second of silence between files, so one person keeps one label), runs Nemotron 3 Diarization, and for each
speaker keeps the stretches where only they talk: their turns joined across their own pauses of up to 1 s, minus
everything within 0.15 s of anyone else's speech, stretches under 0.5 s dropped. A speaker with less than 10 s of such
speech is not listed. The studio shows the speakers with a sample each; for every speaker the user names it runs
`addvoice conversation.wav --spans`, which keeps only the recognised sentences that lie inside that speaker's stretches,
so a clip never contains another voice.

**A bank from an audiobook.** `pipeline/buildbank.py` runs the audiobook steps unchanged, each as a child process of the
environment it needs, with `KAKAPO_WORKSPACE` set to a scratch workspace `studio/builds/<name>/` (the recordings
linked in as `audio/001.ext, ...` in natural order; the music-removal model folder linked from the main workspace so it
is not fetched again). A finished step leaves a marker, so a rerun continues after a stop or failure; the name lexicon
and the voice cards are optional steps whose failure is reported in the result. `banks.from_workspace` then copies the
built bank (clips, cards, lexicon, character aliases) into the new bank's folder and the scratch workspace is deleted.
The name lexicon and the aliases therefore belong to a bank (`VoiceBank.lexicon_path`, `VoiceBank.aliases()`), and a
bank file carries them. The studio starts the build in its own process group (Stop ends the running step too), unloads
the speech model first and refuses to generate lines meanwhile: one GPU job at a time.

**Text in other scripts, mood, language.** `script.segments` treats text with more Latin-letter words than Chinese
characters as written with spaces: whitespace is kept, sentences end at `. ! ?` followed by a capital (not after a
short list of abbreviations or a single initial), double quotes mark dialogue, a quoted fragment of one or two words
without punctuation is a term, lines are joined up to 220 characters (60 for Chinese), and never across two speeches.
`label_segments` then asks the LLM in English. A line's mood is asked from the model by name: the speaker clip stays
the voice's standing clip (a clip of that mood is no longer chosen, by the user's decision), the engine sends the
weights of the model's eight named emotions (`mood_vector`: our mood at strength 0.7 times the model's own damping
factor), and `model.named_emotion` mixes, per
emotion, the example vector whose speaker is closest to this one (the checkpoint's `feat1.pt` / `feat2.pt` tables,
converted with the weights) with the speaker's own emotion vector. IndexTTS 2.5 is told the language of each line (EN
for a line of Latin-letter words without Chinese characters, else ZH); 2.0 takes no language.

**Language packs.** What a further language adds to these rules is one module in `languages/` (German: `de.py`):
abbreviations, ordinals before a noun as in "23. Mai", pronouns, first-person words, chapter headings and the words
`language.detect` scores. The splitter adds them only to text detected as that language (`Rules.for_text`); `ebook.py`
reads every pack's headings, as a book's language is unknown while it is read. Requests are not yet tagged by
detection (`language.resolve`).

The studio runs `addvoice` as a child process in the pipeline's environment (`config.pipeline_python()`), one upload at a
time, reads its `@@ {json}` progress lines, reloads the bank when it ends, and deletes the uploaded files.

**Several speakers in one recording**: `build_voice(name, files, spans=...)` takes, per file, the time spans of one
speaker; sentences outside them are left out and a clip never runs across another speaker's sentence (`plan_clips`;
`--spans` on the command line). The spans come from `pipeline/speakers.py` (see "Several speakers" above).

## Designed voices

When no voice of the bank fits a character, Breeze TTS 2 designs one (`casting/design.py`; run by the mlx-audio runtime with its adapter, like VoxCPM2 on a Mac).
It only makes the voice: a designed voice is kept as clips, like a recorded one, and the speech model in use speaks the
book's lines from them. That is also what keeps a character's voice the same from chapter to chapter: the design is made
once and frozen, never made again per line.

Breeze's takes come from its plugin's worker (`plugins/breezeblue.breeze-tts2`, the default of the "design" step of
`services/steps.py`; a plugin serving `design_voice/1` and a clone `speak/1` may be named for the step instead): the
anchor is `design_voice/1` (the description, and how the take is said, which Breeze joins into its one instruction),
and every clip cloned from a take (calm or in a mood) is `speak/1` in clone mode of the same
worker. The worker only makes takes; `design.py` hears each one itself through the studio's recogniser
(`asr.transcribe`, untimed: the "asr" step's worker) and applies the same checks to what it heard. When no plugin can
make the takes here (not set up, or its worker cannot start), the design fails with one sentence that names the plugin
and what to do (`steps.sentence`). The design runs as its own process (`kakapo design --spec`), whose pool
starts the worker on the first take and stops it at the end; when the studio stops a design (it ends that process),
the worker's stdin closes, the take being made is cancelled and the worker exits.

- **When nothing fits** (`casting/cast.py`, a book whose casting is "fit"). A voice fits a character when its card's
  gender is theirs (不明 on either side fits anything) and its age band is theirs or the next adult band (青年 / 中年 /
  老年; 儿童 only with 儿童). For a main character (3 or more lines in the book) it must also be free: not the
  narration voice, not another main character's voice in the book, not speaking in the chapter. The LLM ranks only the
  voices that fit. When none does, a main character gets a designed voice of their own and a minor one the shared
  extra of their gender and age (群演·老人, Extra · old man: one voice for all of them, designed once). The note says
  why (no free female child voice). With "design", every main character is designed a voice.
- **The profile without reading the book to the LLM.** The character's lines from every chapter split so far, and up to
  40 sentences of the book's text that name them, spread over the book (a string search), go to the same profile
  question as before: one LLM call per character.
- **The description.** The LLM chooses the voice's pitch, one to three timbre words and its pace from fixed lists, and
  the sentence is built from them and the profile's gender and age ("一位老年男性的声音，音调偏低，嗓音沙哑、浑厚，语速慢。"):
  it says only what the voice is. Putting a mood in the description can color every clip.
- **The anchor**: one take of a fixed neutral sentence, always with the same seed. Checked: words (Qwen3-ASR, untimed,
  at most 10% wrong), not broken (UTMOS 1.2: stylised voices score about 1.6), pitch for the gender and age (a
  man's median f0 at most 185 Hz, a woman's at least 140, a child's at least 220) and distinct (CAM++ cosine under 0.65
  to the narration voice, the book's main characters and the voices designed in the same run). A failed check revises the
  description with fixed words (too high for a man: the pitch word becomes 很低, and 洪亮 or a fast pace, which made
  Breeze shout, go; too like a voice: a contrasting timbre) and the anchor is made again with the same seed, at most
  twice, and not when the revision changes nothing; then the take that failed least is kept and the voice is
  flagged. The seed is never changed: a voice is not picked from takes.
- **Freezing**: six neutral clips cloned from the anchor (the anchor and its words as reference), from the character's
  own lines that take 5-9 s (built-in sentences when there are too few), each kept at CAM++ 0.75 or more to the anchor
  with its words right; then three clips of each of MERaLiON's six moods (the character's own moods in the book first),
  in direction mode (the anchor as reference and how to say it). A mood clip is kept when MERaLiON-SER hears that mood
  rise most over the voice's neutral clips, by 0.10 or more, and it is still the voice (CAM++ 0.70); else it is made
  once more, milder, and dropped if that fails too. Moods are heard against the voice, as the studio labels them: a
  rough voice is heard as angry when calm, and a mood
  its calm clips already reach is not made. So a speech model asked for an angry line has
  an angry clip of this voice to clone.
- **Saving**: as an uploaded voice (`VoiceBank.add_custom_clips`): measured (typicality, quality, pitch, pace,
  loudness), one gain for the voice, the anchor as its standing clip, and a card with the profile and `designed`
  (model, description, seed, anchor, book, character, extra, flag). A voice designed for a book's character belongs to
  that book (`cast_unknown(book=)`): other books and texts are not cast to it. Its name is the character's, or
  "character · title" when the bank has that name. Designing the same character again replaces it, and the lines made
  from its old clips are made again.
- **Lines in a mood** (`VoiceBank.mood_ref`, for a model whose `[op.voice]` says `mood_matched`, Drama 3 and VoxCPM2:
  `services/speak.py` `choose_ref`): a line spoken from
  its voice's own clip (none chosen for the line) is spoken from a clip of its mood when the voice has one: the mood
  chosen for the line, else the feeling its director's words start with (`director.feeling_of`: "愤怒，大声" -> angry;
  "无奈，语气平缓" names none of the six and keeps the voice's clip). Drama 3's other references are then of that mood
  too (`SpeechEngine.more_refs`). The model copies its reference's delivery, so the clip carries the mood with the words. Measured
  against the words alone it did not help on a designed voice (VERIFIED.md); it is kept by choice.
- **Mood clips for a recorded voice** (`design.voice_moods`, `kakapo design --moods-for`, Make Mood Clips… in a
  voice's clips): Breeze in direction mode from the voice's standing clip, for the moods it has fewer than two of its own
  clips of, through the same mood check, held to CAM++ 0.75 to the voice's calm clips (a person, not a design), at its
  own loudness, marked `made`. They are not counted as the voice's own: adding recordings neither relabels them nor
  measures typicality against them (`addvoice.label_moods`, `measure`). Made again, the old ones go.
- **In a book job** with design possible, a job of several chapters splits them all first, then casts every chapter and
  designs every voice it needs in one run of `kakapo design --spec` (`books.Runner._design`), then directs,
  generates and exports chapter by chapter: Breeze and Drama 3 take turns in memory once, not per chapter
  (`memory.py`: the designer counts 23 GB and holds its lock while it runs).

## Books

`ebook.read_book` reads a book; `books.Shelf` keeps it in `studio/books/<id>/` (the id from the file's SHA-256, so the
same file opened again keeps its work): `book.json` (title, author, chapters with their title, length, kind and whether
they are read, the characters and their voices), `text/<n>.txt`, the cover and a square copy for album art,
`state/<n>.json` per chapter and `export/`.

- **Chapters.** EPUB: the book's own contents list (EPUB3 nav, else the NCX), each chapter from its entry to the next in
  reading (spine) order across files, so a list in another order or a chapter spread over files comes out right; text
  before the first entry is an opening chapter; an entry with no text of its own (a volume title) becomes the prefix of
  the next. Without a contents list: one chapter per spine document. Other formats: headings, else heading lines, else
  parts of about 5,000 characters at paragraph breaks. Documents marked cover, title page, copyright, contents,
  dedication, index or notes (epub:type, guide, or a title such as 版权信息 / 目录 / 注释) are kept but unticked.
- **Text.** Ruby readings, scripts, note references and notes are left out: by epub:type, by the markup of the tools
  that make books (Word, InDesign, LibreOffice, Calibre, Pandoc: the lists are adapted from ebook2audiobook, Apache
  License 2.0), and by a marker heuristic (a link or superscript like `1`, `[1]`, `①`), where a note reached only
  through its link is removed only if it starts with that marker. Elements marked noprint / noexport, tooltips, licence
  boxes and `display:none` are not read; neither are navigation bars (← previous … next →, 上一章 / 目录 / 下一章).
  Dialogue marked only with 『』 is given to the splitter as 「」.
- **A chapter's state**: its lines (the page's own line objects, each with a lasting `id`, its generation request
  `req` and `key`, a hash of the request), `results` (key -> the generated audio), `failures`, `checks` (what speech
  recognition heard) and a split that stopped halfway (the labels of its finished passages). Because a line's audio is
  keyed by its whole request, a line whose text, voice or settings change is generated again and nothing else is. The
  state lives in the chapter's own project (`book_project.py`): its locked, hidden Narration track has one speech clip
  per line, found by the line's id, whose takes are every audio made for that line (clones in the artifact store, so a
  cleared cache loses nothing); audio no line asks for any more is kept by the project under its request, so lines
  split again the same get it back. `Shelf` reads and writes the state there and writes `state/<n>.json` too, for an
  older studio; a file it did not write last is read in first.
- **The job** (`books.Runner`): one at a time, in a thread of the studio, over a list of chapters: split (the LLM,
  `script.split_text` with the book's known characters offered by name, saving after every passage of 50 segments),
  cast (characters still read by the narrator: one who has a voice in the book gets it; only those new to the book go
  to `cast_unknown`, with the others' voices as given, and what they get is added to the book; the bank's
  `cast_map.json` is for texts outside books and is not used here; with the book's casting "fit" or "design" a character
  no voice fits is designed one, see Designed voices), generate (every line without
  audio, re-reading the chapter before each line so the page's changes count; a failure is recorded and the run goes on;
  each result is checked by Paraformer and compared with the text by sound: numbers written out, toneless pinyin; the
  recogniser is the recognition plugin's worker, a memory resident of the steps' pool, when it is set up, so the studio
  process does not load Paraformer itself: `speech_models.Scorer.transcribe`, the "judge" step), and
  export (ffmpeg: the lines with their pauses, each line first brought to within 2 dB of the chapter's median loudness
  less what was asked of it (tts/joining.py level_gains), loudnorm to -20 LUFS / -3 dB peaks, ID3 tags and the square cover).
  Pause stops after the current line; stop also cancels it. The measured speeds (LLM seconds per character, speech
  seconds per second of audio) are kept for the estimate shown before a long run.
- **The page** saves a book chapter's lines after every change (only when they changed) and polls the job; Generate All
  and Export act on the server job for a book chapter. The chapter that was open is opened again after a reload.

## The speech engine and its memory

The speech model has its own Python environment, so its plugin's worker makes the lines and the studio speaks
protocol 1 with it (`speak/1`, [CONTRACTS.md](design/CONTRACTS.md)): `SpeechEngine` (`tts/engine.py`) has no model of
its own, and `services/speak.py` sends each line to the worker of the plugin that serves the model in use, in the
studio's pool. For IndexTTS that is `indexteam.indextts2`, whose worker is `vs_indextts.speak_worker`.

**Two builds.** The plugin's variant for this computer picks them: `mlx` on Apple silicon (below), `cuda` elsewhere,
where the worker drives `vs_indextts/cuda_worker.py` as its child: the official IndexTTS code in PyTorch on the NVIDIA
GPU, with the studio's controls as hooks on the official objects ([MODELS.md](MODELS.md#nvidia-gpus)). Everything below
the protocol is the same.

**No PyTorch in the MLX worker.** The worker runs IndexTTS (2.5 or 2.0) in MLX on the Apple GPU (`vs_indextts`, in
the optional worker package) and never imports PyTorch, torchaudio, transformers or librosa (a test checks the imports):

- `convert.py` is the one step that needs PyTorch and the official model code. It builds the official model once on the
  CPU, turns every network into its MLX counterpart and writes them with `store.py` (arrays as safetensors, the shape of
  each object as JSON), plus the embedding tables and tokenizer data the worker reads directly and a manifest with the
  size and date of every checkpoint file. About 20 s and 5 GB per version, in `work/models/speech_mlx/<version>`. The worker
  runs it by itself, in a separate process, when the converted files are missing, were made from other checkpoints, or
  have an older layout (`kakapo convert` does the same by hand).
- `model.py` redoes what the official `infer_v2_5.py` / `infer_v2.py` do around the networks: clip loading and
  resampling, w2v-BERT input features, the mel prompt and the CAM++ filterbank (`audio.py`, numpy), the GPT's prefix,
  2.0's second GPT pass, the length regulator's frame count, the decoder's padding and time steps, joining and fading.
  The networks are the ones already checked against PyTorch: the speech-token GPT with its sampling loop, the
  flow-matching decoder, BigVGAN, the length regulator, the codec (2.5: decoder; 2.0: quantizer and code embeddings),
  w2v-BERT (the 17 layers IndexTTS reads), CAM++, and the emotion and (2.0) speaker conditioning encoders.
- `text.py` imports IndexTTS's upstream text normalizer and 2.0 tokenizer from the MLX speech environment.
  Setup verifies the pinned source and installs it with the two CJK functions it needs. This keeps PyTorch out
  of the worker. The 2.5 tokenizer uses the data that the converter saved.
- Results that depend only on a clip (features, mel, style, prompt, emotion vector) are kept for the last 64 clips.
- Random numbers: the GPT samples with MLX's generator, the decoder's noise comes from numpy's; both are seeded per
  line, so a line is the same on every run and machine. The audio cache key records the noise source, so audio made
  when PyTorch drew the noise is never mixed with new audio.

Checked against the previous worker (official model loaded with PyTorch, networks in MLX) on three lines per version,
with and without a delivery clip: the clip features are identical, the text tokens are identical, the sampled speech
codes are identical, and with the same decoder noise the waveform differs by 78-87 dB below the signal.
Getting there needed the numpy features to round the way the official libraries do: the
resampler divides its phases in single precision, the w2v-BERT extractor rounds its spectrum to single precision and
normalises a transposed array; with any of these in double precision the features of near-silent frames move enough to
flip a code of 2.0's speaker-clip quantizer.

The bank-building steps load no model in their own process: each network runs in its plugin's worker, which keeps
its PyTorch library and switches the network to MLX on a Mac (`KAKAPO_PIPELINE_BACKEND`). The music-removal
plugin's worker runs the RoFormer network (Mel-Band) in MLX between PyTorch's STFT and inverse STFT
(`roformer_mlx.py`); the recognition plugin's worker (`plugins/funasr.paraformer-zh`) replaces the forward of the
Paraformer encoder and decoder on the loaded FunASR model (`paraformer_mlx.py`; features,
VAD, CIF firing, decoding and punctuation logic stay FunASR's). CAM++ runs in PyTorch without importing an external worker. `transcribe`, `bank` and the `Scorer` never load FunASR:
their text and voiceprints come from that worker. `quality` and the `Scorer` get UTMOS22 from `speech_models.load_utmos`:
PyTorch on the GPU, in the quality plugin's worker only. Without `mlx` in a worker's environment it runs PyTorch.

The model holds several GB, so its lifetime is managed:

- nothing loads until it is needed: creating the engine starts no process, the worker (and the model) starts with the
  first line that is not in the cache; the LLM loads on the first split, cast or direct; the scorers' plugin workers
  start, and the studio's transcript files load, on first use; importing the package, the command line or the studio server imports
  no heavy library (a test checks this);
- one speech worker at a time; stopping it (`runtime/worker.py`, the supervisor of every plugin worker) waits for the
  process to be gone; the server stops it on shutdown; the worker exits by itself when its parent is gone;
- after every line the worker collects garbage, empties MLX's buffer pool (capped at 512 MB while a line runs) and
  reports the memory it holds. Should that pass `KAKAPO_WORKER_MAX_GROWTH` (default 1.5) times its level after the
  first line, its supervisor restarts the worker before the next line; a line that runs out of memory is retried once on a
  fresh worker. (When PyTorch ran the model, the Metal driver kept up to 54 GB of freed buffers after one line and its
  compiled-graph caches grew with every line; the limits and the restarts that needed are gone with it.)
- the decoder and the vocoder run on inputs padded to multiples of 128 mel frames: the vocoder's compiled functions are
  kept per input length, so a handful of lengths are reused instead of a new set for every line;
- after `KAKAPO_IDLE_UNLOAD_S` (default 1800 s) without a generation the model is unloaded and loaded again on demand;
- a cancel is a message to the worker (protocol 1): the line stops, the model stays loaded; a worker that does not react
  within 10 s is killed and restarted on demand;
- progress: the worker reports the stage of the line (and, before it is ready, that it is converting or loading the
  model); the studio blends that with a time estimate from earlier lines.

Local chat uses [a registry of engines and loaders](../src/kakapo/runtime/chat_runtimes.py). The engine declares its compatible backends, Hugging Face library, packages, loaders and optional features. The loader checks the specific model configuration. A pinned loader takes priority within the selected engine. A model folder cannot add executable code. The same checks serve local imports and Hub downloads.

MLX-LM and MLX-VLM cover the MLX backend. Transformers on PyTorch handles CPU and CUDA. When a separate worker is needed, it validates the selected loader in its own environment. Studio checks the returned loader identity. Each engine supports optional sampling for free text. Structured text steps use greedy decoding and xgrammar to constrain tokens to the requested schema when it can be compiled.

One thread owns the model and answers the requests of all other threads
in turn (`llm.slots()` is 1), so the director's parallel calls are safe; `llm.together()` returns a step's answers in
order. The model stays loaded beside the speech model until Unload, or until `memory.make_room` needs its room.

The studio's own models are small ones fine-tuned on its steps: `script.label_segments` (lines with speakers),
`director.summarize`, `director.direct_words`, `director.direct` (sheet and clip choice), `speech_edit.plan_note`,
casting, voice cards and `kakapo tag`. A new version is a new folder: put next to the one in use, it is listed in
the Models popover.

Memory (`kakapo.memory`): the speech model, the editing model and the chat model (by its weights' size plus
1.2 GB) register with it. Before one of
them loads, `make_room` adds up the peak memory of the others that are loaded (the Models catalogue's `memory_gb`)
against the budget (`models.llm_room()`: 70% of a Mac's memory, an NVIDIA GPU's memory less 1 GB) and unloads, least
recently used first, only until the new model fits. A model in use is left alone (the chat model waits for the line
being generated); an edit, which holds the speech model's lock, stops that model directly. Building a bank unloads the
speech and editing models.

## Editing a recording

dots.tts.edit (studio-dots-ai, Apache-2.0) is a 2B model that rewrites an existing recording as an instruction says:
the recording's transcript with XML-style tags around the words they change (`<emo type="sad" level="2">…</emo>`,
`<emo desc="…">`, `<pitch, semitones=5>`, `<rate, factor=0.8>`, `<pause act="ins" level="2"/>`, `<sub targ="…">`,
`<ins>`, `<del>`, and `<enhance>` around everything). The page never writes tags: it sends edits as code-point ranges of
the line's words, and `compile_edit` (the plugin's `lowering.py`, which `speech_edit` loads) checks them with the makers' playground rules (no nesting or overlap;
a point edit may sit at a span's edge, not inside it; two point edits never share a place) and builds the instruction,
which matches the playground's own on every edit. The model works out the new words from the instruction itself.
Edits that claim the same words (or a pause inside an edited span) cannot share an instruction, so `plan_passes`
splits them into passes, each run on the previous pass's result: edits of how words are said first, in the order they
were added, and edits of the words themselves last, so every pass reads the line's original words (two edits of the
same kind on the same words are refused; at most three passes). The page's code view sends instructions written by
hand (`compile_code`, one per pass); `parse_instruction` reads them back into edits for the visual view. A replace or
insert may say how its new words are said (an emotion type or description): they exist only after the word pass, so
`compile_edit` adds a pass that reads the new text (each pass carries the text it reads) with an emotion exactly on
the new words; in the code view, every line reads the words the lines above it leave.

`services/edit.py` sends the plugin's worker one `edit_speech/1` item (the line's take, its words, the edits, the seed)
with the model's settings as the run's options (steps, guidance, speaker guidance and its strength, solver; the code
view's instructions, the clean-up and the voice's clips when given); the worker compiles the passes with the same
`lowering.py`, runs them in its own process and writes a new take; nothing else changes. Speaker guidance (the source's CAM++ x-vector) is
on for every edit: the makers' "auto" leaves it off for emotion-only edits, and on the sample chapter that moved the
voice as far from the original as another character's (docs/VERIFIED.md). For a line, the voice print comes from the
voice's real recordings, not from the take: the line's reference clip and the voice's 7 most typical other clips
(`server.voice_anchor`), averaged by the MLX worker. The take is a clone and already a little off the real voice;
anchored to the real clips, edits come out closer to it than anchored to the take (+0.10 CAM++ similarity). Each take is cached by the source file, the
words, the instruction and the options, so asking again costs nothing; a different seed is another take.

On a Mac the worker runs the released weights in MLX (converted once, kept bf16 as released, computed in float32); its
parts and whole edits were checked against the PyTorch runtime with the same noise. It holds about 6 GB, loads in
about 1.5 s, and unloads after 10 idle minutes (`KAKAPO_EDIT_IDLE_UNLOAD_S`). Its run takes the GPU lane the speech
engine's lock is, so the GPU never generates and edits at once; it makes room for itself as every plugin worker does.

A project's clip is edited by the same worker: the pool is the plan jobs' and the chapter editor's both. The binding (`ops/bindings.py`, `EditSpeech`)
finds the words the take in use says (`payload.said`, the clip's text or its transcript), works out one whole-word replace,
insert or delete from the words asked for, puts "how it is said" over all of it, and compiles the edits as the line
editor does; the new take is chosen and keeps what it says in `payload.said`. A clip longer than 40 s is refused with a
sentence before anything runs.

## Studio interface

The Mac app and browser open the same page. `studio/page.py` assembles the editor fragments
listed in `studio/index.html` and attaches the compiled assets from `studio/web/`. See the
[frontend guide](../frontend/README.md) for the source tree and build commands.

Vue owns the visible controls for the library, cast, chapter navigation, exports, model lists,
recording editor and timelines. The shared editor owns the playback clock, text selection,
pending jobs, inspector and native menu targets. The model picker and Models sheet use
`editor/model-status.js` for setup decisions. The chapter strip and project timeline use
one Vue component with separate layout inputs.

`editor/chapter-save.js` gives each loaded chapter a writer. Autosave, timeline, export and
book jobs wait on the same write. A failed request leaves the chapter dirty. Only the
response for the current edit can supply line keys.

`studio/server.py` connects the HTTP route groups to the workspace. `books_api.py` handles
books, personal chapters and templates. `book_workflow.py` connects the queue in `books.Runner`
to casting, direction, narration, checking and export. `exports_api.py` manages exported files.
`voices_api.py` handles banks, voice profiles and imports. `voice_jobs.py` coordinates the
workers and serializes voice design for book jobs and manual requests.

For a new speech control, keep defaults and request validation in `studio/narration.py`.
Both the page and book runner prepare all lines against one snapshot of model capabilities.
The speech service owns cache reuse and the worker protocol. The renderer reads supported
controls from the model's capabilities.

### Project and speech workflows

`studio/projects_api.py` submits plans to the same executor used by other clients.
`runtime/plans.py` validates references before dispatch, then resolves them against actual
outputs when each step runs. `project/media.py` probes and decodes uploads outside the project
lock. The project store attaches the reference, track and clip together in one revision.
A project edit also validates its licence changes before saving any fields.

Single lines and batches share the rendering path in `services/speak.py`. A request for the
same performance at different volumes needs one worker output. `services/speech_cache.py`
stages files in a private directory and checks the entire worker response before publishing
any line. `tts/audio.py` applies gain and peak limiting to speech and chapter exports.

## Studio API

| Route | Purpose |
|---|---|
| `GET /`, `GET /next/` | Open Studio. The second path supports existing bookmarks |
| `GET /api/info`, `/api/health` | engine, voices, model status |
| `GET /api/sample` | a held-out episode as the sample chapter |
| `POST /api/parse` | text -> lines (speaker, mood), automatic casting of new characters |
| `POST /api/direct`, `POST /api/direct/cancel` | director sheets and delivery clips for a passage (or one line); stop it, keeping what was decided |
| `POST /api/tts` | generate one line (cached); `409` when stopped |
| `GET /api/books`, `POST /api/books` | the books opened, with their totals; open an ebook (its chapters to review) |
| `GET`, `PATCH`, `DELETE /api/books/{id}`; `POST /api/books/{id}/merge?n=` | a book with every chapter's progress; edit its title, chapters (title, read or not), Simplified reading, characters; delete it; join chapter n with the next |
| `GET /api/books/{id}/chapters/{n}`, `PUT …/lines`, `POST …/reset`, `POST …/export` | a chapter's text, lines, audio, failures and checks; save the page's lines; forget them to split again; export the chapter (one export, `chapter_strip.export_chapter`: the narration, with the chapter's own tracks mixed under it when they hold anything). Chapters of your own are the chapters of the built-in book `books.OWN`, kept the same way, added, renamed and deleted one by one (`POST …/chapters`, `PATCH`/`DELETE …/chapters/{n}`), and hidden from the Books list, book jobs and the books in Exports |
| `POST /api/books/run`, `GET /api/books/job`, `POST /api/books/job/pause?stop=` | run steps on chapters (or "remaining") in the background; the job's progress; pause or stop it |
| `GET /api/books/{id}/estimate`, `GET /api/books/{id}/cover` | how long the remaining chapters should take; the cover (`square=1`: album art) |
| `GET /api/progress` | the line being generated + model status |
| `POST /api/cancel`, `/api/unload` | stop the current line; free the models |
| `GET /api/models`, `POST /api/model` | list and switch the speech model and the LLM (remembered in `studio/custom/settings.json`) |
| `POST /api/export` | join generated lines into an MP3 |
| `GET /api/refs`, `POST /api/voice` | a voice's clips; add a voice from one 3-10 s clip and its transcript |
| `POST /api/voices/upload`, `GET /api/voices/upload/{job}` | recordings of one speaker -> a voice, built in the background (`addvoice`); its progress and result |
| `DELETE /api/voices/{name}` | remove a voice from the bank in use: an added one is deleted (clips, card, cast-map entries), an audiobook voice is hidden |
| `GET /api/banks`, `POST /api/banks`, `POST /api/bank`, `DELETE /api/banks/{name}` | list the voice banks; make a new empty one; switch; delete |
| `POST /api/bank/restore`, `POST /api/bank/narrator` | bring back hidden audiobook voices; choose the voice that reads narration |
| `GET /api/bank/export`, `POST /api/banks/import` | the bank in use as one file; a new bank from such a file |
| `POST /api/voices/split`, `GET /api/voices/split/{job}` | recordings with several speakers -> the speakers found, each with a sample |
| `POST /api/voices/split/{job}`, `DELETE /api/voices/split/{job}` | names for the speakers to keep (a voice each, built in the background); or drop the upload |
| `POST /api/banks/build`, `GET /api/banks/build` | build a bank from an audiobook (uploaded files or a local folder; continues an unfinished build of the name); its progress |
| `POST /api/banks/build/cancel`, `DELETE /api/banks/build/{name}` | stop the build (it can be continued); discard an unfinished one |
| `GET /api/edit/info` | every edit and option the editing model takes, with their limits; whether it is installed |
| `POST /api/edit/compile` | check edits and show the instruction the model would get and the words it would say |
| `POST /api/edit` | a new take: a recording changed as the edits say (cached; `409` when stopped, through `/api/cancel`) |
| `POST /api/edit/plan` | a note in words -> proposed edits (the LLM; asked once more when its edits clash) |
| `GET /audio`, `/api/orig` | audio files of the workspace; the original recording of a sample line |

The server listens on localhost only and has no authentication.
