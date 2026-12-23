# Setup and usage

Everything beyond the [quick start](../README.md#quick-start): every environment, every command, the settings and the known limits.

## Requirements

- macOS on Apple silicon, or 64-bit Linux (x86_64) with an NVIDIA GPU and driver 580 or newer (Windows: WSL2). On a
  Mac the speech and editing models run in MLX; on Linux the makers' own PyTorch code runs them with CUDA
  ([MODELS.md](MODELS.md#nvidia-gpus) has the VRAM each needs). `KAKAPO_BACKEND` (`mlx` or `cuda`) says which
  builds to use; it is chosen from the machine. The audiobook steps use PyTorch libraries whose device is
  auto-detected (`mps`, `cuda`, `cpu`).
- Choose a [compatible local chat model](ASSISTANT_MODELS.md#choose-local-models-by-role) for tagging, casting, directing and suggested edits. The example mix and manual edits work without one.
- `ffmpeg`: the studio uses the one on the PATH, else the copy the `imageio-ffmpeg` package ships. The audiobook
  steps (`kakapo ingest`) also need `ffprobe`.

## Setup

`scripts/install.sh` does the main setup in one go (see the [quick start](../README.md#quick-start)). Each model is
then one command, or one button under **Models → Manage Models…** in the studio; it sets up the model's environment
and downloads its weights ([MODELS.md](MODELS.md)):

```bash
kakapo models                         # what is installed
kakapo models install voxcpm2 dots-edit recognition
kakapo models env voxcpm              # only an environment
```

Studio and its bundled workers use Python 3.13. The installer reads `.python-version` and sets up the app in
`.venv`. Use **Models → Find a Model** to search by name or paste a Hugging Face link. Choose the kind of work
first. A known repository opens its existing model. For example, search for `openbmb/VoxCPM2`.

A runtime supplies the worker and Python packages. Models using the same runtime and backend share the environment.
[Runtime locks](../src/kakapo/runtime/locks/) pin packages for named environments. A runtime plugin can
also carry its own locks. Hugging Face imports supply data to a compatible runtime. Studio checks the model
family and files before offering to download it. Unsupported architectures need a runtime that understands them.

After upgrading, run setup once for the runtimes you use. Existing weights stay in the models folder. The new
named environments live under `work/runtimes/<name>-<backend>-py313`. Setup leaves older environments in place.

**IndexTTS is optional.** Its [external worker](OPTIONAL-WORKERS.md) must be configured before the model,
the speech runtime or the conversion command appears. On Apple silicon, setup for Dots or the optional
IndexTTS worker also installs the provider’s text code in its own environment.

### Managing runtime versions

Open **Settings → Runtimes** to manage MLX-LM, MLX-VLM, MLX Audio and Transformers. Each available
runtime offers one recommended action. Use it to install or activate the tested version, update it
or check for releases. Checking never installs anything.

Open **Advanced** to select a version, pin one model to an installed version or roll back a switch.
**Stable** uses Studio's tested packages. **Latest** lists upstream releases. **Experimental** lets
you choose a specific upstream commit. Studio validates a switch and reports what it checked.
A package check alone cannot confirm that a particular model will load.

Managed versions are shared across workspaces. They live under
`~/Library/Application Support/Kakapo/runtimes` on macOS or `$XDG_DATA_HOME/kakapo/runtimes`
on Linux. Set `KAKAPO_RUNTIMES` to choose another folder. Switching preserves model weights.
Models with special package requirements keep their tested environments. The Transformers setting
applies to compatible plugins. PyTorch chat still uses its existing environment.

For audio review, select the **Reviewer** under **AI models** before switching its runtime.
Studio checks that the new version can process a short synthetic clip. If necessary, it can keep
listening through a compatible bundled adapter. If a switch would remove
audio input, keep the Reviewer pinned to its working version and switch the other models.

### Local language models on Apple silicon

In **Models → Model library**, choose a role and search for a model. Studio recommends MLX-LM
when compatible. For OpenBMB’s 4-bit `MiniCPM5-15B-A2.5B-MLX`, it can use MLX-VLM in a separate
worker. If more than one runtime fits, choose one before downloading. The model appears under
**Local language models** with its runtime. Use **Use as…** to assign it to a role.

If the runtime is missing after an update, click **Set up** beside the installed model.
Studio sets up the runtime and keeps the weights and role assignments. It can reuse compatible
environments under `work/envs/`.
MiniCPM5 handles text and tool calls. For a reviewer that listens to recordings, choose a model
marked **Audio input**.

For a model copied into the workspace, Studio checks the installed loader on first use if the architecture
is missing from the catalog. **Test model** runs one short local generation. A successful tool check
confirms that the model can propose a call without actually executing it.

### Model defaults

Open **Model settings** for a model in the library. The listed controls depend on the runtime, model and
operation. A model with no adjustable controls has no settings to edit. **Expected** means the control
is declared. **Verified** means Studio has used the control in a successful run with this model and runtime.
The badge does not rate the quality of a particular value.

**Apply model recommendations** fills in the draft from local settings files and leaves explicit choices
in place. Review the values before choosing **Save settings**. **Restore defaults** clears custom values
in the draft. Opening the panel never runs a model.

For models linked to a public Hugging Face repository, **Inspect model card** reads the public README
and may load the local agent. These suggestions are unverified. Use one individually if it suits the task.

### Linux with an NVIDIA GPU

`scripts/install.sh` checks the GPU and driver with `nvidia-smi` and uses `requirements/pipeline-linux-py313.txt`.
Use the same Models sheet or CLI commands as on a Mac. Studio selects the CUDA runtime and checkpoints.

An index-tts checkout with its own `checkpoints` folder (`KAKAPO_INDEXTTS_DIR`) works too. What differs from a
Mac: the IndexTTS plugin's worker drives `vs_indextts/cuda_worker.py` (the official `IndexTTS2.infer`, with the studio's controls
added as hooks: decoder steps, mood strength and energy, the pitch/loudness adapter, hold), lines are generated one
after another rather than sharing the token loop, the same seed gives different audio than on a Mac, and speaker
guidance in editing (MLX only) is not available.

### The workspace

All data lives in one folder, the *workspace*: the current directory, or `KAKAPO_WORKSPACE`. The checkout itself
can be the workspace: `.gitignore` tracks only code and docs, and everything the commands write stays local.

| Path | Content |
|---|---|
| `work/` | 16 kHz audio, progress files, selected turns and their music-free audio, converted weights, third-party checkouts |
| `outputs/` | transcripts, voice embeddings, speaker tags |
| `clone/bank/` | the voice bank and the voice cards |
| `studio/` | generated and edited audio (`studio/cache/`), added voices (`studio/custom/`), further voice banks (`studio/banks/<name>/`), recordings uploaded to Edit Audio (before it became project tasks), exported MP3s (`studio/books/<id>/export/`, `studio/exports/`), the record of takes (`studio/feedback/takes.jsonl`) |
| `deliverables/` | line lists, director files, rendered audio |

Studio and the command-line tools keep model choices, speech preferences and plugin selections in
`studio/custom/settings.json`. The adjacent `settings.lock` coordinates saves. It can remain on disk
when Studio closes. Its presence does not mean Studio is running.

## Usage

`kakapo --help` lists the commands; each has `--help`. Every step checks that its inputs exist and says which
command writes a missing one. Long steps write live progress (`kakapo serve`, then open `/progress`).

### Studio shortcuts and search

The browser and Mac app open the same Studio. Existing bookmarks to `/next/` still work.

- Press **⌘K** on a Mac or **Ctrl+K** elsewhere to search commands, projects, your chapters, chapters of the
  expanded book, and voices.
- Press **⌘J** on a Mac or **Ctrl+J** elsewhere to open or close **AI Kakapo**.
- In the chapter search field, use **Enter** and **Shift+Enter** to move between matches.
  **Next missing** goes to a line without audio. **Issues** opens the list of flagged lines.
- In **Exports**, filter for out-of-date recordings or sort files within their groups.

### Ask AI Kakapo

Choose **AI Kakapo** in the toolbar. Ask a question, draft a line or describe the result you want.
The conversation follows the current selection. Choose **Studio · no selection** to start without
a project. A **Chat only** answer leaves your work untouched. If you meant an edit, choose
**Try as an edit** when available. It sends your original words for planning. Check the proposal
before approving anything.

For a book, open a chapter and try “Make the narrator 15% faster throughout this book, but leave character
dialogue alone.” Check the line count and skipped material. Listen to the example if available before
choosing **Apply pace**. Saved takes need FFmpeg. Unrecorded lines need a speech model with speed control.
For one line, right-click it in **Script** and choose **Edit with AI…**.

The inspector also offers a short prompt and suggestions for the current selection. A suggestion sends
a request. Check the proposed target and changes, play any previews, then approve only the result you want.
Choose **Dismiss** to leave the proposal unapplied. Send a follow-up in the sidebar to refine it, or use
**Undo** when offered. If you change selections or edit the source, request a fresh preview.

The selected local chat model can use saved excerpts and look up local model and voice names.
A reply about a performance can be based on text alone. Ask for a local review to check audio.
Some editing tools also work without a chat model. Check the reply for setup options. See [the AI Kakapo guide](./ASSISTANT.md) for
supported workflows and limits. You can also [edit part of a recording](#edit-part-of-a-recording)
or [edit files from Finder](#edit-files-from-finder-on-a-mac).

### Listen while editing

Open a chapter in **Script** and select a line. The inspector's **Director** tab controls delivery.
Use **Reviewer** to check a saved take. **Audition voice** lets you try a reference or test sentence
before changing the cast. Check the voice's permission record before using it in a production.

Choose **Timeline** below the script to expand or collapse the chapter timeline. Selecting a line in
either view selects it in both. Use the playback controls to audition the line and step through its
neighbors. Open **Mix controls** for track levels, cue times and **Voice preview** speed.

You can generate and export speech on its own. For optional sound design, choose **Enhance with AI**
or [add your own audio](#music-and-sounds-on-a-chapter). Once there is backing audio, **Solo narration**
lets you compare the voices alone with the mix. Click it again to restore the mix.

### Review a chapter

1. After generating a line, open **Check** or **Issues** in **Script** and choose **Check chapter**.
   Kakapo checks saved takes locally. Choose **Stop** to end the scan early.
2. Open **Issues** to listen near a flagged time without leaving your place. Select the issue to jump to
   the line, or select a flag in the script. In **Reviewer**, play the take and check the words, voice
   and delivery. A transcript difference can be a recognition error.
3. If a repair is available, choose its preview button, such as **Preview without repeat**. Compare
   **A · Original** with **B · Alternative**. Use **Listen in context** to hear adjacent lines.
   Check **Use B for line** only for a take you want, then choose **Apply selected**. Studio rechecks
   changed audio. Use **Undo** in the dialog or **Undo repair…** while the last repair is available.
4. For a manual fix, follow the suggested control or choose **Ask AI Kakapo**. Locked or approved takes
   are protected. **Ignore** sets a finding aside without changing the recording. Find it under
   **Review → Ignored** and choose **Reopen** to bring it back.

Open **Review** for the full **Review inbox**. Select up to 12 eligible lines and choose
**Preview selected repairs** to compare them one at a time. **Check changed audio** updates a previous
scan. **Check all** runs it again. See **Incomplete** for unavailable checks and missing takes.
A clear result covers only the checks that ran. Listen for acting choices yourself.

For slow narration, set **Minimum pace** in the Script issue list after a scan, or **Narration pace**
in Review. The session targets start off. Use English words or Chinese characters per minute, including
pauses within each line. **Preview faster take** can speed up eligible verified narration by up to 1.20×
while preserving pitch. Check music and effects timing after applying a speed change.

### Review a saved book take

Select a generated line and choose **Reviewer → Review take** in the inspector. Play from a flagged word or
compare the transcript with the script. The results show which local checks ran. On a line without
an acting direction, choose **Estimate mood** if you want that extra check. A similar voice or
an estimated emotion cannot tell you whether a performance fits the story.

If the recording repeats a line or reads the reference and the direction duplicates the dialogue,
Studio can try removing the copied direction. For a hard signal failure, a model that supports
different takes can try a new seed. **Preview one correction** runs a single attempt with the
same script and voice. It needs the original generation settings and cached audio. The preview
keeps the original in the chapter. A candidate must pass the transcript, speaker and previous
checks before **Use this take** is available. **Undo** restores the original while the dialog is open.

For a line meant to be whispered throughout, some voices and models support **Preview another
reading**. Select a whispered reference from the same actor that you have permission to use.
Listen for changes in voice identity as well as delivery.

**Compare takes** plays saved alternatives for the same line, wording and voice in random order.
When local feedback is on, you can save a preference or a tie, add a reason and withdraw it later.
This leaves the active recording in place and grants no permission to train on your work.
To withdraw an earlier choice, open **Chapters of the book** → **Saved comparisons**.
Find the chapter and line as numbered when you saved the comparison, then choose **Withdraw**.
This also works after a chapter reset or when feedback is off.

### Review a recording or timeline project

Use **Review → Recording fixes** to check for issues such as a quiet guest. Choose
**Identify speakers** when needed. Audition the proposed change before applying it to
one passage or all eligible passages. You can undo the edit after reopening the project.

Use **Review → Check an output** to check a clip or a supported project mix. Choose the
workflow and describe the result you wanted. Supply the original take, reference or text
when the check needs it. Play a finding to hear the surrounding audio. Missing checks and
questions of taste remain visible. Review again if you change the source or result.

If music covers the dialogue, choose **Mix & master → Full mix** and run the review.
**Lower music behind dialogue** lets you compare A and B through the affected passage,
including the transitions. Choose **Save music take** to keep B. **Check mix again**
shows any remaining dips and lets you undo. This works for one short passage with
separate dialogue and a single editable music clip. For a layered score, use the time
of the finding to adjust the mix by hand.

For a pause in the score, choose **Audio drama** or **Mix & master**, select the project
mix and choose **No music over this line**. With a suitable separate music track, you can
compare the two mixes, save the break as a new music take, recheck it and undo the change.
Dialogue and ambience stay in place.

See [the listening example](ASSISTANT_MODELS.md#testing-a-local-listening-pair) for the local adapter and its limits.

### Start and stop the studio

```bash
./scripts/launch.sh start     # start it in the background and open it in the browser (http://localhost:8770)
./scripts/launch.sh status    # is it running; which speech model and chat model it has
./scripts/launch.sh stop      # stop it and what it started (on a Mac, quitting Kakapo does the same)
./scripts/launch.sh restart   # after an update
./scripts/launch.sh fresh     # stop any studio of this folder or on the port, then start a new one
./scripts/launch.sh log       # the end of its log, work/studio.log
kakapo studio [--port 8770]          # or in the foreground of this terminal; Ctrl-C stops it
```

`KAKAPO_PORT` sets launch.sh's port, and `KAKAPO_NO_BROWSER=1` stops it opening the page. If the port is taken,
both say so and name another one to use.

On a Mac, **Kakapo** in Applications is the studio in its own window. The window has one bar: the sidebar,
toolbar and inspector reach its top, its buttons sit over the sidebar, and dragging any of those bars moves it. It
follows the system's light or dark appearance, and on macOS 26 and later the sidebar and the toolbar are drawn as
Liquid Glass. The menu bar has the studio's commands (Chapter, Cast, **Kakapo → Models…**) with their shortcuts. The app is in
the Mac's language, English or Chinese; **Kakapo → Settings…** (or System Settings → Language & Region) chooses
another for it. Each time it opens it starts a new studio (`launch.sh fresh`): a studio still running from before, by
an older app or started by hand, is stopped first, so the window never shows an older version's studio. It shows the end
of the log if the studio does not start. Quitting it stops the studio again, and the studio also stops by itself within
a few seconds when the app ends any other way (a crash, a force quit): the app gives it its process id
(`KAKAPO_PARENT_PID`). Stopping leaves nothing behind: the studio stops its jobs and its models' processes
and unloads the chat model; whatever is still running after 20 seconds is ended. It keeps the window when the studio is restarted (`launch.sh restart`). Downloads
go to ~/Downloads; links to the web open in your browser; **File → Open in Browser** opens the studio there too.
`scripts/make_app.sh <install folder> <app>` makes it again (install.sh does this). It is built on your Mac with the
Xcode command-line tools (`xcode-select --install`); without them, Kakapo opens the studio in the browser.
Its icon is a Liquid Glass icon when Xcode 26 or later is installed: `scripts/mac/Kakapo.icon` (an Icon Composer
document of flat layers) is compiled into the app, and macOS renders the glass itself, also for the dark, tinted and
clear icon styles. With the command-line tools alone the app draws its own flat icon.

On Linux, `kakapo app` is the studio in a window of its own, and **Kakapo** in the desktop's applications
menu runs it (`scripts/make_desktop.sh <install folder>` makes the entry; install.sh does this on a desktop). It
starts the studio with launch.sh, shows a small page until the studio answers (the end of the log with **Try Again**
if it does not start), and stops the studio when the window closes, unless the studio was already running. The
window is the first of these the computer has (`--window webview|browser|tab` asks for one):

- a native window, when the `pywebview` package and a toolkit for it (GTK with WebKit, or Qt) are in the studio's
  environment; this one also comes back by itself when the studio is restarted;
- Chrome, Chromium, Edge, Brave or Vivaldi in app mode: no tabs, no address bar, a profile of its own in
  `work/app-profile` (`KAKAPO_BROWSER` names another program);
- a tab in the default browser; nothing tells when a tab closes, so the studio keeps running until `launch.sh stop`.

On Windows the studio runs in WSL, and `scripts/windows/Kakapo.ps1` on the Windows side is its window: it
starts the studio in WSL (`-Distro`, `-Folder`, `-Port`), opens it in Edge or Chrome in app mode, and stops it when
that window closes. `Install-Shortcut.ps1` puts it in the Start menu; install.sh runs that when it is run inside WSL.
The launcher is tested with stand-ins for wsl.exe and the browser, not yet on a real Windows computer.

### Edit files from Finder on a Mac

The installed Mac app provides a Finder service. Select up to 200 local audio or video files, including
MP3, WAV and M4A. Right-click or Control-click, then choose **Services → Edit with Kakapo…**.
You can also open **File → Edit with Kakapo…** in the app (**⇧⌘O**). The file editor works
without an existing project.

If the service is missing, open **File → Set Up Finder Service…** in Kakapo and choose
**Refresh Services**. In System Settings, check **Keyboard → Keyboard Shortcuts → Services →
Files and Folders** and enable the service. A browser window alone cannot provide the Finder service.

1. Enter one request for every selected file. Try “Clean up all these recordings, match their loudness and
   export them as MP3s.” Choose **Preview**.
2. Select each file to compare **Before** and **After** and read its **Review**. Playback covers the
   first 30 seconds at most. The saved copy includes the full recording. **Refine** adjusts the last
   request for the whole batch. **From originals** starts over with a new instruction.
3. Use **Cancel** to stop pending work. Select a failed or cancelled file and choose **Retry preview**.
   Check which files are ready before saving.
4. **Save As…** or **Save Selected As…** writes one new copy. **Save … to Folder…** saves all ready
   copies, including any saved earlier, and numbers duplicate names. Originals stay untouched.
   **Open in Studio** creates a project for the selected file with the original and edited audio as takes.

The file editor uses local FFmpeg for gentle noise reduction, level changes, loudness matching and audio
conversion. MP3, WAV, M4A and FLAC are supported outputs. For MOV, MP4, MKV or WebM, omit the output
format to keep the picture with the first audio track edited. Other streams, chapters and metadata may
be dropped. Request an audio format to extract the sound. For a time range, open the recording in Studio.

### 1. Build the voice bank (once per audiobook)

Use only recordings that are yours to use: a narrator's voice, and the character voices they perform, belong to the
narrator.

```bash
kakapo ingest --prefix ep audio/*.mp3     # speech recognition + voice embedding per sentence
kakapo tag                                # LLM: cast, aliases, a speaker label per sentence (audiobooks)
# or, for conversations (podcasts, interviews, meetings), speaker labels by voice instead of the LLM (voxcpm runtime):
#   kakapo diarize [--names S01=老王,S02=小李]
kakapo voices --test_eps ep042            # discover voices, choose audio to clean (hold out an episode for testing)
kakapo separate                           # remove background music            (separate runtime)
kakapo bank                               # check clean clips, build the bank
kakapo moods && kakapo quality && kakapo delivery   # moods: MERaLiON-SER, relative to each voice; quality: UTMOS22
kakapo lexicon                            # how the narrator says names written in Latin letters
kakapo cards                              # voice cards for automatic casting
```

### 2. Speak new text

```bash
kakapo speak chapter.txt --name chapter   # fully automatic: split, cast, direct, generate -> deliverables/chapter.mp3
kakapo studio                             # the same steps interactively, at http://localhost:8770
```

`speak` runs the LLM steps first and unloads the LLM before the speech model loads. The direction follows the speech
model: words and a sound for each line with Drama 3 or VoxCPM2 (only the sounds the model has), a clip to copy with
IndexTTS. It saves the line list and the direction, so the lines can be edited by hand and a rerun only regenerates
what changed.

In Studio, paste a chapter and choose **Split into Lines**. Check the speakers and voices, then use **Direct**
for delivery, **Generate All** for the missing recordings and **Export MP3** to save the chapter.

How strongly the direction is applied is one setting for every line: **Strength** under **Models** > Direction, 80%
unless changed (`KAKAPO_DIRECTION` for the commands). IndexTTS applies that share of a line's mood strength or of
its delivery clip. Drama 3 and VoxCPM2 take direction as words and have no number for it, so there the strength moves
in steps: from 90% the words as written; from 50% a "very" is left out and the feeling is given as slight (the default);
below 50% every phrase is slight; 0 is no direction. Lines already generated keep their audio until they are generated
again.

For a short Drama 3 line, enter **whisper throughout** or **全句耳语** on its own in the delivery field.
Leave the script as written. This asks for a whisper across the full line at any positive Strength.
Zero turns it off. A longer passage falls back to ordinary style direction so the model can split it safely.
Listen through the end of each phrase, especially in Mandarin. If the speaker starts projecting again,
try a separate take at the next sentence break. Keep the original if the new voice sounds different.

To guide one line with a performance you have permission to use, open the line’s **Reference clips**.
Keep the usual clip selected, then choose **Second clip for this line**. For a whispered line, try a
short, clean whisper from that same voice. Both clips need accurate transcripts for Drama 3.
The model hears exactly those two in that order. Check the pace and voice before keeping the take.
Choose **Automatic extra clips** to keep the first clip and let the model pick the rest again.
Choosing a new first clip also clears the pair. The voice’s default is unchanged. This control needs
a model that accepts multiple clips, at least two available clips, and **Voice > Clips** set to two or more.
If you switch to a model that can’t use the pair, clear the second clip or switch back before regenerating.

Three more settings under **Models**, kept for every bank:

- **Voice > Clips** (Drama 3): how many of the voice's clips it hears for each line, the line's own clip first, then
  the voice's cleanest, most typical others; 1-5, 3 unless changed. Three clips were nearer the voice than one, by
  CAM++ and by ear, but also copy more of the recordings' own sound (docs/VERIFIED.md). Try 1-2 if lines sound noisy,
  4-5 if a voice does not sound like itself. Under Reference Clip, the inspector's drop-down picks which of the clips a made line heard to read and play.
  The first line of a voice takes about 1 s longer per extra clip; later lines of that voice do not (one line, M3 Max:
  3.3, 4.1 and 4.7 s with 1, 3 and 4 clips the first time, 2.9-3.2 s the second).
- **Chapters > Batch** (Drama 3): how many lines of a chapter it makes at once: 1, 2, 4 or 8 (default), for a book job,
  Generate All and Play All. The lines share the model's steps: 8 made 32 chapter lines 2.3x as fast as 1, with the same
  memory and the same voice and words (docs/VERIFIED.md). A line's take then depends on the lines made with it. Play All
  makes the first line and the two after it one at a time, so the first sounds as soon as it can, then the rest a batch at
  a time, each started while two made lines are still to play. A line played or regenerated alone is made alone.
- **Unload**: how long the speech model stays loaded without a line (Drama 3 holds about 23 GB): 5, 15, 30 (default) or
  60 minutes, or never. The next line after an unload waits a few seconds while it loads again.

- **Split into lines** works on Chinese text and on text written with spaces (English): there the spaces are kept,
  sentences end at `. ! ?` (not after "Mr." or an initial), dialogue is what stands in double quotes, and the LLM is
  asked in English. Two speeches in a row are never joined into one line. English lines are spoken as English.
- **Mood** (in the inspector; line rows no longer show it, editing a line's recording does that job): the speech model is asked for the emotion by name, for every voice; the line then shows "+ happy by the
  model". The speaker clip stays the voice's standing clip (or the one you chose for the line), so the timbre does not
  change with the mood. Its strength (0.7) is a first choice, not yet judged by ear. A directed line takes its delivery
  from its delivery clip instead.
- **Direct** can be stopped: **Stop** makes no further LLM request, and every line directed so far keeps its direction
  (the passage in progress returns what it had decided). **✦** on a line directs just that line. A generating line shows its progress and can be stopped; **Unload** frees the
models' memory. The **Models** box switches the speech model (VoxCPM2, Fish Audio Drama 3 on a Mac, or IndexTTS 2.0) and the LLM; the choice is remembered.

The individual steps, for a saved line list:

```bash
kakapo cast    deliverables/chapter_lines.json
kakapo direct  deliverables/chapter_lines.json --pick 1-40 --name chapter
kakapo render  deliverables/chapter_lines.json --pick 1-40 --name chapter --director deliverables/chapter_director.json
kakapo compare page.html "Title" "A=deliverables/a_lines.json=deliverables/a.mp3" "B=deliverables/b_lines.json=deliverables/b.mp3"
```

### Books

**+ → Open a Book…** under **Projects** in the sidebar opens an ebook: EPUB, TXT and Markdown (the encoding is found: UTF-8, GBK/GB18030, Big5,
UTF-16), HTML, DOCX, FB2, RTF/DOC/ODT (macOS `textutil`), PDF with a text layer (poppler's `pdftotext`; scans are
refused), and Kindle MOBI/AZW/AZW3 without DRM (the `mobi` package, or Calibre's `ebook-convert` when installed). Books
with DRM cannot be read, and the studio says so.

1. **Review**: the book's chapters come from its own table of contents (EPUB), its headings (DOCX, HTML) or its heading
   lines (第…章/回/节/卷, 序章, 楔子, Chapter 12; else parts of about 5,000 characters). The cover, title page,
   copyright, contents, notes and credits are unticked; nothing is dropped for being short. Rename a chapter in place,
   untick one, or join a chapter with the next. A book in Traditional characters can be read in Simplified (on by
   default: splitting and casting work best in Simplified). Footnotes, navigation bars and licence boxes of web exports
   are not read.
2. **A chapter**: **Split into Lines** as for your own chapter. A character keeps one voice through the book: the
   one they were first given, in every chapter split after that. Only a character new to the book gets a voice
   assigned. Under **Speakers**, **Cast Automatically** casts the characters of the chapter who have no voice yet (a
   character who has one in the book gets that one, without asking the LLM) and leaves the others alone; **Cast
   Everyone Again…** is the separate way to cast them all anew. A voice you choose by hand there becomes the
   character's voice in the book. **Design…** next to a speaker under Speakers designs one for them (below). Chapters already split keep their voices (changing them would throw away their
   audio); where a chapter differs, Speakers shows the book's voice next to the character.
   **Generate** runs on the server: the header shows each step (split, voices, direct, generate, export) and the line
   being made with the time left. **Pause** stops after that line, **Stop** at
   once; **Resume** goes on where it stopped, also after a reload, a failure or a restart of the studio. A line that
   fails is marked and the rest go on (**Retry**). With the Mandarin recognition check enabled, a **check**
   flag can indicate a difference from the script or unexpected extra speech. The check allows for homophones
   and numbers written as digits. It also runs after manual generation and when you open a chapter with
   unchecked lines. Use [chapter review](#review-a-chapter) for a closer listen with the available models.
3. **Export**: the chapter as `studio/books/<id>/export/<nnn> <title>.mp3`, levelled for audiobooks (about −20 LUFS,
   peaks under −3 dB) with the book's title, author, chapter number and cover as tags. Lines are evened out first:
   each stays within 2 dB of the chapter's usual loudness (a shout a little louder, a whisper a little quieter), and
   what you set with the Loudness slider or a volume target is kept.
   Playback uses the export's line levels, chapter loudness and peak ceiling. **Play All** keeps the
   export's pauses between lines, to the sample. Clear temporary solos and set playback speed to 1×
   to hear the saved mix.
4. **Remaining Chapters…** shows how many lines and how long (from the speeds measured so far), then splits, casts,
   generates and exports every chapter that is read and not finished, one after another. Casting follows the same
   rule: characters the book knows keep their voice, new ones are cast.

**Voices for new characters** (the book's sheet) says how a new character is cast:

- **The bank's voices**: the best voice of the bank for them, as before, even one another character speaks with.
- **Fitting voices, else designed** (the default once Breeze TTS 2 is installed): only a voice of their gender and age
  that no other main character (3 or more lines) has. When none fits, a voice is designed for them; minor characters
  share one designed extra per gender and age. With several chapters, the job splits them all first, then casts and
  designs every voice it needs at once, then generates.
- **Designed for main characters**: every main character gets a designed voice.

Command line: `python -m kakapo.ebook book.epub` lists the chapters the studio finds (with `--text N`, one chapter).

### 3. Edit recordings

In the studio, the **Edit** button on a line (or `E`) opens the editor right under the line (one line at a time; Esc or Done folds it):

- **Select** words (click, drag, or Shift-click) and choose **Emotion** (one of eight, at a strength), **Describe**
  (how they should sound, in your own words: pitch, energy, pace, breath, a smile; the model's one free-text tag),
  **Pitch** (±5, 7 or 9 semitones), **Speed** (0.55-1.95×), **Replace** or **Delete**; or click between two words for
  **Pause** (add or shorten) or **Insert**. Replaced and inserted words can have a voice edit of their own (an emotion,
  a description, a pitch or a speed): the new words only exist once the model has said them, so that is one more
  pass, on the new words. Edits show as coloured
  underlines with a number (click the number to change one). Edits may stack on the same words, slower *and* sad, or
  a pause inside a sad sentence: the model reads no nested tags, so they are made in passes, each on the result of the
  one before (at most three). **Clean up the sound** removes noise and echo.
- **Code** (next to *Visual*) shows the instructions the model is given, one pass per line, and lets you write them by
  hand; they are checked as you type, and switching back shows them as marks.
- **Preview** makes a quick draft of the edits (10 steps) to listen to, without touching the chapter. **Apply** then
  keeps exactly what you heard; it is not made again (a new run is a new performance, which could lose what you
  liked). **Re-make at Best** makes it again at the quality in Settings, when you want that instead.
- **Say how it should change** turns a note into proposed edits (the local LLM) to check and change before applying.
- A line's edits stay with it: its row shows them as tags and coloured underlines on the edited words, and
  **Edit** opens them again on the take they were made from, to change or add to; applying makes a new take from
  that take, never an edit of an edit. Edits on different words, and a pause, insert or deletion inside another edit,
  go in one pass; only edits that share words (slower *and* sad) take more.
- **Apply** makes a new take and closes the editor (the line's row shows the progress and can stop it); the take in the chapter is the one played and exported, and **Takes** puts any earlier
  one back. **Settings** (hover a name for what it does and what it costs): quality (Draft 10 steps, Good 20, Best 32),
  guidance, solver, seed, and *Keep the voice* (speaker guidance, on by default: without it an emotion edit can change
  the voice). For a line it keeps the voice of the voice's real clips, its reference clip and its most typical others,
  rather than of the generated take, which measured closer to the real voice (docs/VERIFIED.md).

Edits are made by the dots.tts.edit plugin's worker (its row under **Models**), the same worker a project's
**Change the Words** uses; it loads on the first edit, never while a line is being generated, and unloads after ten
idle minutes. Without the plugin set up, Edit says the editing model is not installed.

During chapter playback, Studio estimates word highlights from the voiced parts of each recording.

For an imported recording, [open a project](#projects-and-the-timeline) and right-click the clip.
Choose **More clip tools → Transcribe…**. Then use **More clip tools → Change the Words…** to edit
the transcript or describe a new delivery. Check the plan before choosing **Run**. The speech editor
works on up to 40 seconds at once and saves a new take.

With a transcript, choose **Edit Word by Word…** in the inspector for individual words, pauses, pitch or
speed. **Apply Edit** shows the plan before **Run**. On an eligible untrimmed recording, **Edit transcript**
opens the cut editor. Use **Undo cuts** when offered to restore the original take.

**Exports** (sidebar) lists every exported MP3 in one place: each book's chapters in order, then the chapters you
pasted, Edit Audio's exports (made before it became project tasks) and what `kakapo speak` made. Play one in place; **Download** it; the **⋯** menu shows
it in Finder (or its folder), renames it or deletes it. Deleting removes only the MP3: a chapter, its lines and their
audio stay. For a book: **Download All** (one zip, in chapter order) and **Show Folder**.

An export is a copy of its chapter's lines, so it is changed in the chapter and exported again, not edited as a file:
**Open Chapter** goes there, and while a chapter plays the line being said is shown with **Edit This Line**, which opens
the chapter at that line. A chapter whose lines changed after its export is marked **Out of date** and offers **Export
Again**. A chapter pasted into the studio is kept as `studio/exports/<first words> <date>.mp3`; exporting the same lines
again takes the place of that file.

### Starter voices

A voice bank with no voice cannot speak a line. Its screen says so and offers **Make Starter Voices…** beside Record a
Voice…, and Split into Lines and Generate All ask the same question when they meet an empty bank. Starter voices are
three synthetic voices: a narrator (a man in his forties), a woman and a man in their twenties, called Narrator, Emma
and James (旁白, 小雅 and 小林 when the text is Chinese). A speech model that designs voices makes each from a fixed
description, sentence and seed, with no clip of anyone: VoxCPM2 does (`design_voice/1`), in about half a minute for
the three once it is loaded. No recording of a person is used, and none is shipped with the studio, so the voices read
**Designed** and no basis of use is asked for. Each has its gender and age on its voice card, so a template's speakers
are cast from them, and the narrator is made the bank's narrator.

Nothing hears or scores these takes, unlike Design a Voice… below. The one check is the take's pitch against the
voice's sex: a take that fails it, or runs on past its words, is made again with the next seed (three tries). Play
each under Cast; delete one you do not like, or record or design your own over time. When the speech model in use
does not design voices and none that does is set up, the question offers to set up VoxCPM2 (5 GB), which also speaks
the lines; with no such model for this computer, it offers Record a Voice….

### 4. Add voices of your own

In the studio, **+ Add a voice** (under Cast): name the voice and choose one or more recordings of **one** speaker, in
any format ffmpeg reads and of any length (a minute or more gives the voice several clips to choose from). Or press
**● Record** and read anything aloud at your normal pace in a quiet room, half a minute or more; **■ Stop** ends the
take. A take is an unprocessed mono WAV from the microphone (no echo cancelling, noise suppression or automatic gain,
which would change the voice); it can be played, saved as a file (⬇) or discarded (✕), several takes can be made, and
they are uploaded together with any chosen files. A take that hit full scale or stayed very quiet is marked. The
browser (or macOS, for the Kakapo app) asks for microphone access the first time. Tick **Remove
background music** for recordings with music under the speech. Optionally give a gender, an age band and one sentence
about the character: with a gender the voice gets a voice card and automatic casting can choose it; without, choose it
per line by hand. The voice is built in the background (about 25 s for 30 s of audio with music removal): music
removal, levelling, speech recognition, clips of 3-10 s cut at pauses, and the same measurements the bank's clips have.
Each clip's mood is heard by MERaLiON-SER and labelled against the voice's own clips, as a bank's are; a voice with fewer
than 20 clips keeps every clip "neutral" (its scores are saved, and are used once more clips are added).
Every recording is brought to the same speech loudness first (and each voice's own clips once more), because the speech
model copies the level of the clip it is given: a quiet recording would otherwise make a quiet voice. A voice added
before this was built in keeps its level until its recording is uploaded again (the same file replaces its clips), or
until `kakapo addvoice --name 老周 --level` (`--name '*'`: every recorded voice of the bank) brings its clips to the
usual loudness: one gain for the whole voice, so its soft clips stay softer than its loud ones; lines made from them are
made again. A bank built from an audiobook gets the same, one gain per voice, when it is built. The clip
list opens when it is done; **✕** next to a voice removes it again. From the command line:

```bash
kakapo addvoice --name 老周 interview.m4a more.mp3 --clean --gender 男 --age 老年 --about "退休的老船长"
```

A voice added before clips had moods, or before they were heard by MERaLiON-SER (2026-12-02), gets them with
`kakapo addvoice --name 老周 --relabel` (only the mood fields of its clips change); a bank built before then, with
`kakapo moods`.

**Several speakers in one recording** (a conversation, interview, meeting). Tick **Several speakers** in the same
form, choose or record the conversation and press **Find speakers**. The speakers are found by their voices
(Nemotron 3 Diarization, at most 8 per recording, in the VoxCPM2 environment); each is listed with a sample to play and how much they speak. Type a name
next to the ones you want and press **Add these voices**: each becomes a voice of the bank in use, cut only from the
stretches where that person speaks alone. Speakers left without a name are skipped. Several files are treated as one
conversation, so a person keeps one label across them. A speaker needs at least 10 s of speech of their own to be
listed. From the command line:

```bash
kakapo speakers meeting.m4a --out work/speakers/meeting    # who speaks when, a sample each
kakapo addvoice work/speakers/meeting/conversation.wav --name 老王 --spans spans.json     # one speaker's stretches -> a voice
```

`spans.json` is `{"<path of conversation.wav>": [[start, end], ...]}` with one speaker's `spans` from the
`speakers.json` the first command writes.

**Whose voice it is.** A voice made from a recording is that person's voice, so the form asks on what basis you use it,
with the scheme a project's imported recordings have: *Not stated*, *Mine*, *Licensed to me* or *Used with the
speaker's consent*, and a note (who recorded it, the licence, where the consent is kept). *Not stated* never stops you
making or using the voice (private study is fine); the voice is marked "basis not stated" under Cast, and the licence
check of a project counts every clip spoken in it as it counts a recording whose rights are not stated: refused under
*Commercial-safe* and *Hosted service*, fine under *Personal use*. Several speakers found in one recording all get the
basis chosen in the form. The voice's clip list (Cast, then the voice) shows and changes it; a designed voice shows
*Designed* and has nothing to state. The basis is kept with the voice in its bank (`bank_meta.json`), goes with it in a
saved bank file, and is dropped when the voice is deleted. Adding clips to a voice without choosing a basis keeps the
one it has. From the API: `basis` and `note` form fields on `POST /api/voices/upload`, `/api/voices/split`,
`/api/banks/build` and `/api/banks/import`, and `POST /api/voice/rights {voice, basis, note}`.

### Design a voice

With Breeze TTS 2 installed (Models; Mac only, research and non-commercial use), **Design…** next to each speaker
under Speakers makes a voice for them from a description; **Design a Voice…** at the foot of the sidebar (or the
sparkles button next to Cast) makes one with a name of your own. In a book it suggests one from what the book says of
the character (their lines and up to 40 sentences naming them): who speaks, pitch, timbre, pace, so **Design** is the
only click. To change it, edit the sentence or open **Choose the voice yourself**. In about four minutes the voice has
an anchor, six calm clips and up to three clips of each of six moods, and it reads all of the speaker's lines. The
dialog shows each take as it is made (the calm clip or mood being said, and why a take was kept or dropped); it goes on
when hidden. A voice that did not pass every check (its pitch for the gender and age, too like
another voice, words) is marked; **Redesign…** next to it changes the description and makes it again. Breeze runs as a
plugin's worker (`breezeblue.breeze-tts2`; its older worker when the plugin cannot start), and the words of each take
are heard by the studio's speech recognition (Qwen3-ASR, the same model as before).

```bash
kakapo design --book <id> --character 林小安            # profile, description and voice from the book
kakapo design --name 老周 --gender 男 --age 老年 --description "一位老年男性的声音，音调偏低，嗓音沙哑。"
kakapo design --moods-for 阿明                           # mood clips for a voice you recorded
```

**Lines in a mood** are spoken from a clip of that mood when the voice has one (a designed voice's mood clips, or a
recorded voice's own clips the mood model labelled), unless you chose a clip for the line. **Make Mood Clips…** in a
voice's clips (Cast, then the voice) has Breeze TTS 2 make up to three clips for each mood the voice has fewer than two
of its own clips of, from its default clip; only clips that still sound like the voice are kept, marked "made by
Breeze TTS 2". Listen to them: they are an imitation, and audio made from them falls under Breeze's non-commercial
licence. A clip you do not like can be avoided by choosing another for the line.

### 5. Voice banks: start fresh, load, remove

The **Voice bank** box (above Cast) chooses the set of voices in use. *Audiobook (default)* holds the voices built from
the audiobook plus the ones you added to it.

- **New empty** makes a bank with no voices: add voices by recording or choosing recordings, and nothing of the
  audiobook is offered. No audiobook is needed for this: the studio also starts in a workspace that has none.
- **Save to file** downloads the bank as one `.voicebank.zip` (voices, their clips with transcripts and measurements,
  voice cards). **Load file…** makes a new bank from such a file, on this or another machine; it never overwrites a bank.
  The audiobook bank can be saved too; loaded again, its voices are ordinary voices of that bank.
- **✕** next to a voice removes it from the bank in use. Deleting a voice you added also deletes its clips and the
  audio generated from them in saved chapters and projects. Previously exported files stay on disk. **Restore**
  brings back a hidden audiobook voice with its original clips. Any clips you added to it and the audio generated
  from those added clips are deleted permanently.
- **Delete** removes the bank in use with all its voices (not possible for the audiobook bank).
- **Narration by**: in a bank without the audiobook's narrator, choose which voice reads narration (the first voice until
  you choose). Characters of a new text are cast from the bank's other voices that have a gender.

- **Build from audiobook…** makes a new bank from an audiobook read by one narrator: give a name and choose the audio
  files, or type a folder of them on this computer (better for a whole book than uploading it). Every step of section
  1 then runs in the background in a scratch folder (`studio/builds/<name>/`), so your current audiobook's files are
  not touched: speech recognition, finding the characters with the LLM, choosing the voices, music removal, clip
  checks, measurements, the name lexicon and the voice cards. The box shows the step and its progress. **Stop** ends
  it; what it finished is kept, and **Continue** resumes from the first unfinished step (**Discard** deletes it). While
  a bank is being built the speech model is unloaded and lines cannot be generated: the build uses the GPU and the
  LLM. A whole book can take hours. The new bank is not switched to automatically. From the command line:

  ```bash
  kakapo buildbank --name 新书 /path/to/audiobook/*.mp3      # the same command again continues a stopped build
  ```

- **Whose voices** (in **Build from audiobook…**): the narrator's voice belongs to the narrator, even when you own the
  book, so the form asks on what basis you use it (as **Add a voice** does); every voice of the new bank gets it when
  the build finishes, and a continued build keeps the one it was started with. A bank file keeps the bases stated where
  it was saved; **Load file…** says how many of its voices have none.

The sample chapter belongs to the audiobook bank and is hidden in the others. The choice of bank is remembered and the
command-line tools (`speak`, `cast`, `render`, `addvoice`) use it too; `KAKAPO_BANK=<name>` overrides it for one command.

Uploading again under the same name adds clips to that voice. One speaker per upload: a recording of several speakers
must be split by speaker first (see `docs/ARCHITECTURE.md`, "Voices added in the studio").

### The record of takes

Studio keeps a local log in `studio/feedback/takes.jsonl` by default. The log contains one JSON object per event.
People with access to your workspace can read the file. The app does not send it to a training service.

| Line | Written when | Holds |
|---|---|---|
| `take` | a line is made, by you on the page or by a book job | the text, voice and clip, the model, what was asked (mood, words, strength, speed, take number), the take it replaces, how long it is and how long it took |
| `heard` | the automatic check hears a book's line | the share of sounds heard wrong and what was heard |
| `kept` | a chapter is exported | the takes the MP3 was made from, and whether you pressed Export or a book job exported it |
| `preference` | you explicitly like or dislike a book take, or log a correction | the choice, chapter, request, take path, direction and reason. New single-take votes include the line ID and verified audio digest. Training permission stays false. |

`kakapo feedback` shows the location and generation counts. Use `--json` for structured output.
Replacing a take or exporting a chapter does not establish a listening preference. A later vote adds a new event.
Deleting a book leaves this log and the audio cache intact. You can remove the log without affecting your projects.

**Saved comparisons** lists the A/B choices you explicitly saved with the book. Withdraw an individual choice there.
Deleting the book removes its comparisons and direction notes. Likes and dislikes remain in the separate log.
Neither kind of feedback grants permission to train. Set `KAKAPO_FEEDBACK=off` before launching Studio to stop new
events and comparison saves. Existing records and notes remain available and you can still withdraw past comparisons.

### The AI mark in exported files

Every audio file the studio exports says in its own metadata that it was made by AI: a chapter's MP3 (from Export, a
book job or a chapter's timeline), a pasted chapter, a project's WAV or MP3, and the MP3 of
`kakapo speak` and `kakapo render`. There is no setting to turn it off.

| Tag | Holds | In |
|---|---|---|
| `comment` | `AI-generated audio. tool=Kakapo <version>; models=<plugin ids>; date=<day>; digital_source_type=<IPTC URI>` | MP3, WAV |
| `encoded_by` (`encoder` in a project's WAV) | `Kakapo <version>` | MP3, WAV |
| `date` | the day it was made | MP3, WAV |
| `ai_generated`, `digital_source_type`, `ai_models` | `yes`, the IPTC URI, the plugin ids | MP3 only (WAV cannot keep custom tags) |

The IPTC digital source type is `http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia`, or
`.../compositeWithTrainedAlgorithmicMedia` (and a comment starting "Contains AI-generated audio") when the file also
holds audio no model made: a recording imported under a chapter or into a project. A project made only of imported recordings is not marked. The zip of a book's exports carries the
same comment as its zip comment; a chapter exported before the mark existed goes into the zip as a marked copy.

`kakapo mark <file>` prints the mark of a file or zip (`--json` for all of it; exit status 1 when there is none);
`ffprobe -show_format <file>` or any tag editor shows the same tags. The mark is metadata only, not a watermark:
re-encoding the audio, converting it with a tool that drops tags, or stripping the tags removes it, and nothing in the
sound itself says it was made by AI.

### Templates

New › Start from a Template… lists ready starts beside the audiobook and an empty project. Each opens filled in, and
each sets up different work:

| Template | What it opens | What it sets up |
|---|---|---|
| **Podcast** | a chapter of your own: two hosts, as `Name: what they say` | an intro tune under the first line and an outro after the last; Maya and Leo are cast when the script is split |
| **Audio Drama** | a chapter of your own: a narrator and two characters, with cues in brackets | one sound effect for each cue, under the line it comes before |
| **Voiceover** | a chapter of your own: one voice reading a 30-second advert | a 30-second length target, and a music bed under the whole reading, as long as the target |
| **From a Recording or Video** | An empty timeline project | Import a file, then ask **AI Kakapo** for an edit or right-click the clip and choose **More clip tools**. |

Each tile says what it needs of the models on this computer: **Ready: its models are set up**, or **Sets up VoxCPM2
and ACE-Step 1.5 first (15.1 GB)**. Starting a template whose models are not here offers that one set-up, by name and
size, instead of the whole Models list; so does the studio's first start, for a speech model alone. Set Up opens
Models at that row, where the progress shows, and the next model starts when one is done.

In a script template, change the words and press **Generate All**. That one button does what is still missing, in
order: a speech model when none is set up (the one set-up, and it goes on by itself when that is done, if Models is
still open); voices when the voice bank has none (**starter voices**, below); the text split into lines, with the
template's speakers given their voices; the speech; and then the template's music and sounds, offered as one plan with
one Run. If lines could not be made it says how many and why, with a button to Models, and never reports them as
generated. What the template
set up also waits under **Set Up** on the chapter's timeline, one chip each, with **Make All** when there are several:
pressing a chip opens Add Music… or Add a Sound Effect… already filled in (the description, the length, and where it
starts), so its plan says which model makes it before anything runs; once it runs, or when its × is pressed, the chip
goes. When the music or sound-effect model is not set up, pressing a chip or Make All offers that set-up first.

A script written as `Name: what they say`, one speech per line (or `名字：说的话`), is split by those names, with no
LLM needed; `Narrator:` or `旁白：` is the narrator, and a whole line in brackets (`[Rain on the roof]`) is a cue for you
and is not spoken. This works for any text you paste, not only a template's.

A template can also say who its speakers are (the Podcast's hosts: a young woman and a young man). Then Split into
Lines gives each of them a voice of the bank at once, with no LLM: a voice whose voice card has the same gender and
age (or the next adult age), not one already speaking for someone else in the chapter. A speaker no voice fits stays
with the narrator, and the line under Split into Lines says so; Speakers (S) changes any of them.

A template can also give the length the piece should be (the Voiceover: 30 seconds). The chapter's timeline then shows
**Target (s)** with the reading's length against it (`≈28.6 s: 1.4 s short`; ≈ while lines are not generated yet, from
their length in characters). **Fit** sets every line's speed so the reading lasts that long; the pauses between lines
stay as they are, and the speed stays within 0.5× to 1.5× (beyond that, change the words). Lines that had audio are
generated again at their new speed. Fit needs a speech model with a speed control; with one that has none it is greyed
out and the words are what you change. Type another number to change the target, or clear it to remove it.

The music bed under the whole piece follows the target: the Music clip that starts at the top and lasts the old target.
A shorter target trims it at once, with its last two seconds fading out (drawn as a slope on the clip); a longer one, up to the length it was made at, lets it out again. Longer than
that, music is not stretched: the studio asks, then makes the bed again at the new length as a new take of the same
clip (the earlier take stays among its takes). A bed still waiting under Set Up is made at the target when you make it.

A template is one TOML file in `src/kakapo/templates/`: a new template is a new file, with its title, a sentence
about it, the first step, and its script (or its tracks) in English and Chinese; a script template's `[[make]]`
tables say what music and sounds it sets up, its `[[cast]]` tables who its speakers are, and `target_s` how long it should be. The module's docstring
(`src/kakapo/templates/__init__.py`) gives the format, and `tests/test_templates.py` checks every file.

### Projects and the timeline

The sidebar has **Exports** at the top and one **Projects** list under it: your books, **My Chapters** and your
projects, the one changed last first. **+** beside the heading opens **New Project…**, **Open a Book…** and **New
Chapter**. A book or My Chapters unfolds to its chapters.

A project holds speech, music and effects as clips on tracks, on one timeline. **+ → New Project…** under
**Projects** in the sidebar makes one. **Import** in its toolbar (or a drop on the timeline) brings in audio or video: each file becomes a
clip on a track of its own, and a video is shown above the timeline and kept in step with it.

- Click a waveform to select the clip and seek to that point. Drag the vertical playhead or the ruler to seek.
  If audio is playing, it resumes where you release. If paused, press Space to play from there.
- Drag a clip away from the playhead to move it along its track or onto another track. Drag either edge to trim.
  Each track has its own level, **Mute** and **Solo**. Drag the dots beside its name to reorder tracks, or select
  the dots and press ↑ or ↓.
- In the inspector, edit **Name**, **Start**, **Level** or stereo **Pan**. Check **Length** after trimming.
  **Source** shows where the clip came from. A speech clip also has **Text** and **Generate** or **Generate Again**.
- Under **Takes**, audition alternatives and choose **Use** to switch. The trash button removes a take from
  this clip only. Removing the active take selects a playable alternative. The last take stays on the clip.
  Choose **Undo removal** before making another edit to restore the take and your previous selection.
- Right-click a clip for **Edit with AI…** and **More clip tools**. Right-click a blank track to import or
  add audio at that point.
- **Export** mixes every track down to one file, **WAV (lossless)** or **MP3 (smaller)**, in `studio/exports/`. The
  licence check runs first ([below](#the-licence-check)).
- **⋯** (Project actions): **Add a Speech Track**, **Add a Music Track**, **Add an Effects Track**, **Licence and
  Rights…**, **Save Project File…** (the whole project as one `.vsproj` file, with every take or only the takes in use),
  **Duplicate** and **Delete Project…** (exported files are kept). **Open Project File…** in the New Project sheet opens a
  saved file as a new project.

Book chapters open in **Script** with the timeline below. Standalone recording and podcast projects
open on **Timeline**. For a larger view of a chapter, **Chapter actions → Open in Timeline** opens
its linked project. **Narration** is locked there. Change spoken lines in **Script** and edit backing
tracks in either view. The sample chapter offers **Open a Copy in Timeline**, which copies only lines
with audio. Projects live in `studio/projects/` and their audio in `studio/artifacts/`.

**Chapters of your own** are kept by the studio as chapters too, of a built-in book the Books list, book jobs and
Exports never show (`studio/books/000000000000/`). The sidebar lists them under **My Chapters** in the Projects list;
**New Chapter** there (or **+ → New Chapter**) makes a new, empty one with its paste box open. Each one's text and lines are saved as you work, so they are there in
any browser and after this one's data is cleared; the first time, what an older studio kept in this browser moves into
the first one (the browser's copy is left as it was).

- A chapter is called by its first words (its first sentence, when that is short) until you name it: type a name in
  the toolbar where its title is. Clearing the name gives it its first words back.
- A right click on a chapter's row gives **Rename** and **Delete Chapter…**. Deleting asks first, and removes the
  chapter's lines and its Music and Sounds; its exported files stay in Exports. Delete the last one and an empty one
  takes its place.
- While a chapter's lines are being made in the page (**Generate All**, **Direct**), it stays on screen: stop first to
  open or add another.
- Chapters under **My Chapters** also have **Timeline**, **Add Audio…** and **Export MP3**. Find the result
  under the chapter name in **Exports**. The [licence check](#the-licence-check) applies to these exports too.

### Music and sounds on a chapter

Use **Script → Timeline** in a book or under **My Chapters**. Recorded lines appear at their export times.
Studio estimates the length of missing takes. You can add a score or place clips by hand.

#### Enhance with AI

1. In a saved chapter, click **Enhance with AI** next to **Script** and **Review**. This proposes
   cinematic music, ambience and timed effects. It uses the whole chapter by default. Click a
   line to attach it to chat or remove its selection chip to return to the chapter. Unrecorded
   lines stay silent at their estimated positions and protected lines are skipped.
2. For a custom request, open **AI Kakapo** with **⌘J** on a Mac or **Ctrl+J** elsewhere.
   You can specify a range such as “lines 3 to 5” or choose **Entire book** for included chapters.
   A named sound can span up to ten minutes of one recorded chapter. Try “Only add environmental sounds, no music” or “Use music sparingly
   during emotional scenes.” You can also request effects or character positioning.
   Check the scope, layers and skipped passages before choosing **Render preview** when prompted.
3. Compare **Before**, **Preview mix** and, when available, **Backing alone**. The sample covers up to
   45 seconds of one chapter, even for a book-wide request. Check the listed cue times. The local Director
   can suggest changes in mood and setting. Script cues provide a fallback. Effects may use estimated
   times when reliable word timings are unavailable.
4. Try “Make it quieter” in the same conversation. If you pause to ask a question, use **Back to preview**
   to hear the same audition again. Choose **Apply to timeline** only when the proposed
   changes sound right. Newly added layers lower their level around speech. You can adjust them on the
   timeline or use **Undo** while available. Existing takes stay in place. Check warnings for protected
   lines and overlapping layers that Studio left untouched.

#### Add audio by hand

Choose **Add Audio…** to place clips on **Music** or **Sounds**.

- **Music from a File…** and **Sound from a File…** place a file at the selected line; a file dropped on the strip goes
  where it is dropped.
- **Add Music…** and **Add a Sound Effect…** make one from a description, once a model that makes music or sound effects
  is set up under Models: ACE-Step 1.5 (music), MOSS-SoundEffect 2.0 or Stable Audio 3 Small-SFX (sound effects) come
  with the studio for the Mac, or add another as a plugin, [below](#models-as-plugins).
- Choose **Add Track** to layer overlapping speech, music or effects. Drag the dots to reorder a track.
  Narration stays at the top. Drop a file on a track or right-click where you want to add it.

A clip stays with the line it was placed under (the last line to start at or before it), at the same distance from the
line's start: when a line before it is made again, edited, added or removed, the clip moves with it. Moved by hand, it
belongs to the line it is moved under; its line removed, it stays where it was, under the line there now.

#### Compare and export

Open **Mix controls** to select cues and adjust track levels or mutes. These settings are saved. Use
**Solo** to hear a backing layer by itself and **Solo narration** for the voices alone. These temporary
solos and the **Voice preview** speed affect playback only.

When the chapter has backing clips or stereo voice positions, **Export MP3** offers two choices.

- **Current mix** uses the saved track settings and voice positions. Book generation jobs also use this mix.
- **Narration only** saves a separate MP3 in **Exports** with all spoken lines, including character dialogue,
  centered and without backing tracks. It leaves the current mix in place.

With just centered speech, export proceeds directly. **Download MP3** retrieves the existing book chapter
file. Choose **Export Again** after changing the mix. The [licence check](#the-licence-check) covers the
audio in the export, including the speech.

### Audition a scene

To try a separate arrangement, open **Script → Timeline → Mix controls → Create scene copy**.
Select 1–32 consecutive recorded lines lasting 2–90 seconds. You can spread the characters slightly left
and right while keeping the narrator in the center. **Create & open** copies the selected voices into
a new project. The chapter and its existing mix stay intact.

1. In the project, open **Score scene**. Pick an emotional arc and setting. If a local Director is available,
   **Ask Director** offers an arc and a setting that you can accept or ignore.
2. Choose a line for a music break, or let the music follow the arc. Place an effect on a different line.
   Score scene plays only what you choose here: Studio reads no sounds or moods from the words. To have
   the effects and moods read from the story, ask AI Kakapo to score the chapter with a chat model.
   The model also reads where each sound is heard (left or right), whether its source approaches or
   recedes, and its manner where the synthesizer has one (a signal or a person whistling, keys on a
   surface or in a pocket).
   Local speech recognition can refine the timing of some cues. Listen to any marked **Estimated**.
3. Choose **Preview score** and switch between **A · Current** and **B · Scored** at the same point.
   Listen to B before saving. Changing a cue requires a fresh preview.
4. **Add tracks** saves editable layers. If you selected dialogue balancing, **Apply mix** also adjusts dialogue
   levels. Saving mutes existing music and effects tracks and keeps them in the project. **Undo score** is
   available until the next project edit or app restart.

The preview uses local synthesized instruments and effects. You can replace individual layers on the timeline.

### Adding and improving audio by task

Choose **Add** in a project to create a new layer. For an existing clip, right-click or Control-click it
and choose **Edit with AI…** to describe an edit, or **More clip tools** to select a task manually.
For a longer request, open **AI Kakapo** in the toolbar or press **⌘J** on Mac or **Ctrl+J** elsewhere.

#### Edit clips in Projects and chapters

Drag the name at the top of a waveform to move a clip. Dragging left or right on
the same track changes its start. Dropping on another track keeps its exact start
and uses the destination track's mixer settings. Drop on the row below the tracks
or choose **Move to new track** for a new track with the original mixer settings.
Use **Move to…** to pick a track by name. Click the waveform itself to seek.

Choose **Unstack all** on a track with overlapping clips to give each recording its
own track. Non-overlapping pieces of the same take stay together. Moving and
unstacking preserve the original recordings and alternate takes.

Drag the horizontal line on a waveform up or down to adjust that clip's level.
The label shows the change in dB. Double-click the line for 0 dB, or focus it
and use the arrow keys for 0.5 dB steps. Enter a precise level in the inspector.
The number under the track name adjusts the whole track.

**Mute clip** silences one clip in playback and export. **Listen alone** temporarily
plays the selected clip with its trim, level and pan, even on a muted track.
Use **End preview** or Escape to stop. This leaves the exported mix unchanged.

Press Escape during a drag to cancel. Press ⌘Z on Mac or Ctrl+Z on other systems
to undo recent clip edits while the project still matches the last edit.
The chapter's script controls locked narration. Edit music and sounds directly
in the chapter timeline or open the project.

#### Work with multiple songs

Right-click a recording and choose **Separate into Tracks…**. Each stem gets a track
and waveform named for its role and recording, such as **Music · melody**. Importing
the same name again adds a number. Separating the same clip again adds takes to its
existing stems. Overlapping clips on one track appear in rows and share its controls.

When other clips overlap or a solo is active, **Solo the separated tracks** starts
checked. Uncheck it to keep the other tracks in the mix. To switch songs, right-click
the original or a stem and choose **Solo separated tracks**. This also moves stems
off shared tracks in older projects without generating audio. **Undo solo** restores
the earlier layout and mixer settings until the next edit.

**M** mutes a track and clears its solo. **S** solos a track and clears its mute.
Multiple tracks can be soloed together. Turn off all active **S** buttons to hear
the regular mix. Timeline mute and solo affect the exported mix.

#### Sing with a saved voice

In **Voices**, choose a clean reference recording and record permission to use it. For a local
personal project, the voice picker lists the active bank alongside clips from the project.

- **Keep an existing performance.** In **Models → Changing voices**, add a conversion model
  such as Seed-VC, SoulX-Singer or Vevo2. For a full song, use **Separate into Tracks…** first.
  Select the isolated vocal, open **More clip tools → Change the Voice…** and choose a reference.
  **Preserve original key** keeps the vocal in tune with the existing backing. **Match reference pitch**
  compares the typical voiced notes of the entire take and reference and applies one whole-semitone
  shift to every section. **Manual shift** uses a fixed number of semitones. Both shift only the vocal.
  Preview uses the same pitch decision as the full conversion. If a strong vocal fades out in
  the result, Studio can retry up to two short passages. If Studio flags a pitch change or a drop in vocal level,
  compare the indicated passage with the original before mixing it with the backing tracks.
- **Start with lyrics.** Add a text-to-singing model such as **Vevo2 (text to singing)** from the
  speech catalog. Choose **Add → Sing Lyrics…** and enter the lyrics, language and saved voice.
  The model supplies the melody and timing. Your narration model stays selected.

In **Reference Voice**, check the selected length beneath the waveform. **Auto** picks a section
within the model's declared limits. When no preferred length is available, Studio starts with
10 seconds, adjusted to any declared minimum or maximum. You can keep the entire recording in
the bank while using just this section for a take. **Project clip** uses the active take within
its trimmed boundaries. The clip and track volume controls affect playback and mix exports.
They leave the level sent to the model unchanged.

When the model has no published maximum, Studio warns about long references. You can still
choose **Use reference** immediately. **Preview 10 seconds** is optional. It uses the entire
selected reference to convert a short part of the source vocal, skipping a silent intro unless
you set **Vocal start** yourself. If you hear silence, try **Auto** or a shorter section.
**Cancel preview** stops the conversion and keeps your selection. Closing the picker also stops
the preview. Neither action adds a take.

#### How Studio handles voice levels

Studio levels a temporary copy of each voice reference for speech and voice conversion plugins.
It measures active sound, ignores long pauses and aims for −20 dBFS RMS with 1 dB of peak headroom.
If the source vocal is unusually quiet, Studio raises the whole performance toward −26 dBFS RMS.
Input boosts are limited to 24 dB. Neither the saved recording nor the timeline controls change.

For voice conversion, Studio also adjusts the generated vocal gradually to follow the performance.
This helps adjacent phrases keep their relative volume even when a model changes levels between
sections. Very quiet output stays quiet so the preview can detect a failed conversion. Clip and
track gain still apply during playback and export. Existing takes keep their previous sound.

#### Edit part of a recording

1. **Shift-drag** across one unlocked audio waveform, then right-click the selection and choose
   **Edit with AI…**. Alternatively, choose **Time range** in that prompt and enter **From** and **To**
   in seconds from the visible left edge of the clip. Select at least 10 ms.
2. Check the clip name and bounds. Try “Make this section 4 dB quieter” or “把这一段静音”. With a clip
   selected, you can also give one interval directly, such as “Mute from 1 to 2 seconds”.
3. Compare **Before** and **Preview mix**. A follow-up such as “A little quieter?” keeps the same range.
   If the requested times conflict with the selection, select the intended range again. Choose **Use whole
   clip** to clear the selection before requesting a wider edit.
4. Choose **Apply to timeline** to keep a new take. Range edits support level changes, mute, fades and
   cleanup. Samples outside the range stay intact. **Undo** restores the previous take while available.

For one speaker's level, use the exact speaker label from a timed transcript. Studio leaves overlapping
speech alone. If the target is unclear, dismiss the proposal and select the intended clip or range again.

#### Run a manual task

Fill in any requested details and check the steps and models in **The Plan**. Choose **Run** to start
the task. A missing model may lead to setup first. Availability depends on the clip and installed plugins.

| Where | Task | Model capability |
|---|---|---|
| Add | **Add Speech…** | Speech synthesis |
| Add | **Add Music…** | Music generation |
| Add | **Add a Sound Effect…** | Sound effect generation |
| Actions, or a clip's right-click menu | **Separate into Tracks…** | Multi-stem separation: choose a model, then the tracks it makes (vocals, drums, bass, ...); each becomes an aligned track, and the original stays, muted by default so nothing plays twice |
| More clip tools | **Remove the Music…** | Voice and music separation |
| More clip tools | **Clean Up a Recording…** | Recording cleanup |
| More clip tools | **Change the Words…** | Speech editing |
| More clip tools | **Change the Voice…** | Voice conversion |
| More clip tools | **Transcribe…** | Speech recognition |
| More clip tools | **Dub into Another Language…** | Separation, transcription, translation and speech synthesis |
| Inspector → Transcript | **Edit Word by Word…** | Speech editing |

Plugins can add tasks through [recipes](PLUGINS.md#6-tasks-your-plugin-adds-optional).

For cleanup and loudness matching without a dedicated cleanup model, clear any waveform selection,
open **AI Kakapo** from the project toolbar and choose **New chat**. Try “Clean up all these recordings,
match their loudness and export them as MP3s.” Check the list of imported recordings, choose **Preview
copies**, compare each pair and choose **Save to Exports**. This works for up to 32 eligible recordings.
For a larger batch, use [Finder on a Mac](#edit-files-from-finder-on-a-mac).

### Models as plugins

Every model the studio runs is a plugin: a folder with a `plugin.toml` (what the model does, what it needs, its
licence) and a worker, a small program the studio starts in the model's own Python environment. The models that come
with the studio are in `src/kakapo/plugins/`; one you add goes to `<workspace>/work/plugins/<id>/`.

**Models → Manage Models…** is one list of them, grouped by what they do (Speaking, Editing recordings, Listening and so
on). Each row says what the model does, its download and memory, and its licence (a link to read it), with
**Download** or **Set Up**, **Use** for a chat model, and the trash to remove it. Nothing asks you to accept a licence;
when the weights' Hugging Face repo is gated, **Download** first says to agree to the maker's terms on that page, with
**Open Hugging Face** and **Check Again**. A plugin you add is marked **added by you**. The storage total above the list covers all model environments. On disks that support copy-on-write clones, Studio shares identical files after setup and checks existing environments when you open the sheet.

Use **Models…** in a task sheet to check the relevant group. **Other models…** beside a step in
**The Plan** shows alternatives. Design a Voice, the line editor and Build Voice Bank also link to Models.

**Find a Model** is the one place a model is chosen when a task has none. A task whose model is not set up stays in its
menu with that sentence; pressing it (Add Music… in a new podcast, say) opens the picker for that kind of work: the
models the studio has for it, each with **Download**, and, for speech, the most downloaded models on Hugging Face under
them. Download one and leave the sheet open: once it is set up, the task you pressed opens, as if it had been there all
along. The same picker opens from a step of The Plan that has no model (**Choose a Model…**, after which the plan is
made again), from Generate All or a template's music and sounds when no model of their kind is offered, from
**Find More…** beside a group's name in Models, and from **Find a Model…** beside Models' **Done**.

In **Models → Add model → Search Hugging Face**, choose an audio category or an agent role.
Type a keyword, an exact `owner/model` ID or a Hugging Face model link. Keyword search includes
repositories with missing tags and models outside the category. Studio checks each result
against the chosen task. An exact repository link keeps the owner you requested.

**Compatible only** hides results without a matching build. Turn it off to see why a repository
cannot be installed or what information is missing. Some runtimes require a particular packaged
build. The original training checkpoint may still appear in search. **Download** is available
only for supported builds and Studio checks the repository again before setup.

A model that clones a voice from a clip speaks a chapter's lines in the cast's
voices. One that speaks in voices of its own (Kokoro) can narrate too: each voice of the cast is given one of the
model's voices of its gender (from its voice card), no two alike while there are enough, and the cast list says which
("as Heart (American)"). To change it, open the voice's clips: **Speaks as** lists the model's voices, **Hear It** says
a line of the chapter in the one chosen, and the voice's lines are made again in it. Each line's chip names that voice
instead of a clip. The voice's clips are kept for the models that copy a voice.
The licence is read by a program from the model's page and marked unverified: read the page before you rely on it.

**Add Plugin…** beside **Done** takes a plugin's folder or a `.zip` of one. It is checked from its `plugin.toml` alone
(nothing in it runs) and the sheet shows what it does, its licence and what set-up would download; **Add Plugin** then
copies it in, and its row's **Set Up** makes its environment and downloads its weights. A plugin's worker is a program
that runs on this computer with your permissions: add only plugins you trust.

From the command line:

```bash
kakapo plugins search kokoro              # speech models on Hugging Face, and whether each runs here
kakapo plugins get mlx-community/Kokoro-82M-bf16 --setup   # add one as a plugin, then download and set it up
kakapo plugins list                       # every plugin: bundled, installed or linked; ready or what it needs; the kit's last run
kakapo plugins check my-plugin            # read its plugin.toml; nothing in the folder runs
kakapo plugins check my-plugin --run      # also run the conformance kit, which runs its worker (in the plugin's
                                               # environment, with its weights, when its id is installed); exits 1 when
                                               # the kit finds problems or plugin.toml still says "fill in"
kakapo plugins check <id> --run           # the same on an installed plugin (--variant, --weights NAME=FOLDER)
kakapo plugins lock my-plugin             # write its lock files from locks/<variant>.in or requirements.in
kakapo plugins add my-plugin --setup      # copy it in, make its environment, download its weights
kakapo plugins add my-plugin --link       # use the folder where it is: an edit restarts its worker
kakapo plugins add my-plugin --replace    # install over an installed copy or link of the same id
kakapo plugins setup <id>                 # make its environment, download its weights, check its worker starts
kakapo plugins try <id> clip.wav          # run that plugin on recordings and print each result (starts its worker)
kakapo plugins try <id> --text "Hello."   # a speak/1, sfx/1 or music/1 plugin on a text (-o out.wav keeps the file)
kakapo plugins try <id> --text X --to zh  # a translate/1 plugin: each line of X a segment, each translation printed
kakapo plugins remove <id>                # its environment, weights and folder (of a linked one, only the link)
kakapo plugins disk --share               # what the environments take; --share: identical files kept once
kakapo steps                              # which plugin answers each of the studio's own steps, and why not
kakapo steps --set quality=<id>           # name one (exits 1, "saved, but not used", when it cannot answer)
kakapo steps --try quality clip.wav       # run a step's plugin on a file as the studio would (starts its worker)
```

In `plugins list`, **ready (environment and weights here)** means set-up is done; whether its worker works is the
kit's word beside it: **kit passed**, **kit failed**, **kit not run**, or **kit not run since an edit** (a `check --run`
on a folder counts for the plugin `add` makes of those very files). `plugins try` runs the plugin you name, whether a
step would choose it or not; `steps --try` runs the one a step chooses. `kakapo steps` names a refused plugin only
when the setting names it for the step or it is the step's default.

`kakapo models` and `kakapo models install <id>` still work for the studio's own models, under the ids in
[MODELS.md](MODELS.md). Writing a plugin, the manifest and the conformance kit: [PLUGINS.md](PLUGINS.md), which starts
with `kakapo plugins new`.

### A hosted model with your own key

The studio can also use a speech service you have access to, on another machine or online, with your own key: the
bundled plugin **Speech service (HTTP)** (`generic.http-speech`) sends `POST {address}/audio/speech` and speaks in the
service's preset voices (it cannot clone a voice). It does nothing until you set it up in `<workspace>/work/remote.json`:

```json
{"plugins": {"generic.http-speech": {"base_url": "https://speech.example/v1",
                                     "key_env": "MY_SPEECH_KEY",
                                     "options": {"model": "tts-1", "voice": "alloy"}}}}
```

`key_env` is the name of an environment variable that holds the key, never the key itself: set that variable in the
terminal you start the studio from (`MY_SPEECH_KEY=… ./scripts/launch.sh start`). Until then its row under
Models says what is missing.

In Studio, a project must explicitly allow hosted models under **Licence and Rights…**, **Allow Models That Run Somewhere
Else**. This is off by default. Studio uses a hosted model only for a step no local model can do. The plan
names the host the step's text goes to, and the clip's inspector says where it was made. What such audio may be used
for is set by the service's terms, so the licence check treats it as conditional and unverified. Details:
[PLUGINS.md](PLUGINS.md#8-models-that-run-somewhere-else) and [LICENSING.md](LICENSING.md#what-leaves-this-computer).

The separate `kakapo mcp-audio` server offers local models by default. To let an agent use a configured service,
start that session with `kakapo mcp-audio --allow-remote speech.example`. Use the exact hostname and include
the port if the address specifies one. Repeat the flag for each permitted host. The tool description names the
destination, and the agent must explicitly choose the hosted model. Automatic selection stays local.

### The licence check

Each model's licence says what its audio may be used for, and every recording you import belongs to someone. A
project's **⋯ → Licence and Rights…** shows both:

- **What the audio is for**: **Personal use** (any model you installed), **Commercial-safe** (only models whose licence
  allows it, verified, and recordings whose owner you have named) or **Hosted service**. A new project is Personal use.
- **Check**: every clip that cannot be used under that setting, with what it was made from, followed back to the
  recordings (a line spoken from a voice that Breeze TTS 2 designed counts as made with Breeze TTS 2), and what can be
  done: make it again with another model, change the setting, **Attest…** to a condition a licence names, or say whose
  recording it is.
- **Who made what**: the models that made the clips and the recordings they were made from, and what each is allowed
  for.

**Whose Recording**, in the inspector of an imported clip, records the basis it is used on: **Mine**, **Licensed to
me**, **Used with the speaker's consent**, or **Not stated** (the default), with a note. Under Commercial-safe and
Hosted service, audio made from a recording whose owner is not stated is refused.

**Export** runs the check first: if anything fails, nothing is written and the sheet opens on the reason. A file that is
written gets `<file>.licence.json` beside it, saying which models made it and what it may be used for. Today every
bundled model's licence is marked unverified, so under Commercial-safe and Hosted service no audio made by a model
passes yet. These are
engineering rules about recorded licence facts, not legal advice: [LICENSING.md](LICENSING.md).

### An outside agent

`kakapo mcp` lets a program that speaks the Model Context Protocol (Claude Desktop, Claude Code and others) use a
studio running on the same computer, through its local HTTP API: list and make projects, import audio, list the tasks,
plan one (`plan_intent`, which runs nothing), run a plan, follow or stop a job, read the licence report and export. Start
the studio first, then give the client the command:

```json
{"mcpServers": {"kakapo": {"command": "kakapo", "args": ["mcp", "--url", "http://127.0.0.1:8770"]}}}
```

The agent is meant to show you the plan before it calls `run_plan`; the tools that change a project or write a file say
so in their descriptions. The tools and the client set-up: [ASSISTANT.md](ASSISTANT.md#connecting-an-outside-agent-mcp).

## Configuration

Environment variables, all optional (see [.env.example](../.env.example) and `src/kakapo/config.py`):

| Variable | Default | Meaning |
|---|---|---|
| `KAKAPO_WORKSPACE` | current directory | the data folder |
| `KAKAPO_BACKEND` | `mlx` on Apple silicon, else `cuda` | which builds of the speech and editing models run: the MLX ports, or the makers' PyTorch code on an NVIDIA GPU |
| `KAKAPO_DEVICE` | best available | `mps`, `cuda` or `cpu` for the audiobook steps' PyTorch libraries |
| `KAKAPO_MODELS` | `work/models` | the one folder every downloaded model is kept in ([MODELS.md](MODELS.md)); `HF_HUB_CACHE` and `TORCH_HOME` are set to its `hub` and `torch` unless you set them |
| `KAKAPO_LLM_PATH` | the last by name of the folders in `work/models/chat` | the chat model's folder (Hugging Face format, or MLX on a Mac) |
| `KAKAPO_PACKAGES` | unset | Absolute parent folder of the [optional worker](OPTIONAL-WORKERS.md) |
| `KAKAPO_INDEXTTS_DIR` | `work/ext/index-tts` | optional upstream checkout |
| `KAKAPO_SPEECH_PYTHON` | `work/runtimes/speech-<backend>-py313/bin/python` | speech runtime interpreter |
| `KAKAPO_SPEECH` | the model last chosen under Models, else the first set up | the speech model to start with: a speech plugin's id (`indexteam.indextts2`), or its short name (`2.0`, `voxcpm2`, `drama3`) |
| `KAKAPO_VOXCPM_PYTHON` | `work/runtimes/voxcpm-<backend>-py313/bin/python` | the VoxCPM2 environment |
| `KAKAPO_SPEECH_WEIGHTS` | `work/models/speech_mlx` | converted (MLX) weights: one folder per IndexTTS version, and `dots_edit` |
| `KAKAPO_CUDA_WEIGHTS` | `work/models/speech_cuda` | the official IndexTTS checkpoints for the CUDA worker: one folder per version, helper models in `hf_cache` |
| `KAKAPO_CUDA_HALF` | off | `1`: the CUDA IndexTTS worker runs the GPT in half precision (less VRAM; not judged by ear) |
| `KAKAPO_VOXCPM_COMPILE` | off | `1`: the CUDA VoxCPM2 worker uses torch.compile (needs a C compiler; the first line is slow) |
| `KAKAPO_PAD_FRAMES` / `_DECODER_STEPS` | `128` / `16` | speech settings chosen by blind test; `0` / `25` restores the model's own behaviour |
| `KAKAPO_PIPELINE_BACKEND` | `mlx` with the mlx backend, else `pytorch` | run the networks of the audiobook steps in MLX inside their PyTorch libraries |
| `KAKAPO_PIPELINE_PYTHON` | `.venv/bin/python` if it exists | the environment that builds an uploaded voice (FunASR, torch) |
| `KAKAPO_SEPARATE_PYTHON` | `work/runtimes/separate-<backend>-py313/bin/python` | the music-removal environment |
| `KAKAPO_DIARIZE_PYTHON` | the VoxCPM2 environment's python | the speaker-diarization environment |
| `KAKAPO_BANK` | the bank last chosen in the studio | the voice bank the commands use (`default` = the audiobook's) |
| `KAKAPO_CHECK_LINES` | `1` | `0`: book lines are not checked by speech recognition after they are generated |
| `KAKAPO_IDLE_UNLOAD_S` | `1800`, or Unload set in the studio | unload the speech model after this many idle seconds (0 = never) |
| `KAKAPO_REF_CLIPS` | `3`, or Clips set in the studio | how many clips of a voice Drama 3 hears for a line, 1-5 |
| `KAKAPO_BATCH` | the model's own default, or Batch set in the studio | how many lines of a chapter a speech model with a batch option makes at once, one of its choices (Drama 3: 1, 2, 4 or 8) |
| `KAKAPO_DIRECTION` | `0.8`, or the Strength set in the studio | how strongly every line's direction is applied, 0-1 |
| `KAKAPO_WORKER_MAX_GROWTH` | `1.5` | restart the speech worker when its GPU memory passes this multiple of its first-line level (0 = never) |
| `KAKAPO_DOTS_DEVICE` / `_PRECISION` | the NVIDIA GPU, else the Apple GPU / `bfloat16` on CUDA, else `float32` | the PyTorch editor's device and precision |
| `KAKAPO_DOTS_MLX_PYTHON` / `KAKAPO_DOTS_PYTHON` | `work/runtimes/edit-mlx-py313/bin/python` / `work/runtimes/edit-cuda-py313/bin/python` | the MLX editor's environment / the makers' PyTorch runtime |
| `KAKAPO_DOTS_MLX_DTYPE` | `float32` | the MLX editor's compute (`bfloat16` drifted from the release and was not faster) |
| `KAKAPO_EDIT_IDLE_UNLOAD_S` | `600` | unload the editing model after this many idle seconds |
| `KAKAPO_FEEDBACK` | on | `off` keeps no record of takes ([below](#the-record-of-takes)) |

## Development

```bash
# Run from the root of this checkout.
KAKAPO_APP=none bash scripts/install.sh                                  # the studio's environment in .venv, for this checkout
uv pip install --python .venv/bin/python -e ".[dev]"     # pytest and ruff
.venv/bin/ruff check src tests sdk
.venv/bin/python scripts/test.py           # isolated processes, longest files first
.venv/bin/pytest -q -n 6 --dist loadfile   # six reusable workers, keeping each file together
.venv/bin/pytest -q                        # serial debugging
PYTHONPATH=src python -m unittest discover -s tests -t .  # unittest discovery
```

`scripts/test.py` runs one pytest per test file, the longest first (each file's time is kept from the last run), and
prints the output of any file that failed. `-j N` sets how many at once, `--backend mlx|cuda|both` runs the tests as on a
Mac, as on Linux, or both, `-x` starts no more files after a failure, and anything after `--` goes to every pytest
(`scripts/test.py -- -k narration`). It needs nothing beyond pytest.

Default runs keep playback silent and leave app windows closed. The macOS Finder integration
test opens real editor windows. To run it explicitly with muted playback, use
`KAKAPO_INTERACTIVE_TESTS=1 .venv/bin/pytest -q tests/test_mac_file_service.py`.

Choose one runner for each check. The pytest-xdist command reuses workers across files.
Lower `-n` for a smaller machine or while running browser checks. For CPU-heavy audio tests
set `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS` and `VECLIB_MAXIMUM_THREADS`
to 1 in the test shell so each worker uses a single thread for its numerical libraries.
The [browser tests](../frontend/README.md) can run alongside Python in separate workspaces.

Follow the [test environment setup](../.github/CONTRIBUTING.md#set-up) for a new checkout.
The recognition tests use PyTorch and torchaudio on the CPU for audio features and batched tensors.
Install `ffmpeg` and `poppler` with Homebrew or apt. Start Studio with `.venv/bin/kakapo studio`, then open
http://localhost:8770; it reloads nothing by itself, so restart it after changing Python files (the page is read anew
on every load). For Vue changes, [build the frontend](../frontend/README.md) and refresh the page.

The unit tests need no models, GPU, LLM or audio: the speech and editing engines are tested against stand-in workers
that follow the same protocol, and the LLM steps against a fake `llm.ask`. CI runs lint and tests on Python 3.13
(on Ubuntu, so with the cuda backend; `KAKAPO_BACKEND=mlx pytest -q` runs them as on a Mac).

## Repository layout

```
src/kakapo/   the package: pipeline, casting, director, speech engines (tts/), editing (speech_edit.py, services/edit.py; the model itself is the plugin plugins/dots.tts-edit/), studio
  studio/          FastAPI server and feature routers, narration.py for chapter speech, page.py for the shared
                   editor (index.html and editor/), compiled Vue assets in web/
  settings.py      shared preferences for the Studio and command-line tools
  storage.py       atomic file and JSON writes
  desktop.py       `kakapo app`: the studio in a window of its own (Linux)
  plugins/         the studio's own models, one folder each: plugin.toml (what it needs, its licence), its lock file, its worker
  models.py        the models by their short ids, read from those plugin.toml files; where their weights go
  runtime/         plugins at run time: manifests, the registry, set-up, worker processes, choosing a model, running a
                   plan, the licence check (policy.py), hosted models (remote_config.py), shared disk space
  project/         projects: tracks and clips, the audio store, mixdown, the .vsproj file
  ops/             the JSON schemas of the protocol and of each operation (speak/1, separate/1, ...)
  recipes/         project tasks for Add and More clip tools, defined as data
  templates/       ready starts (Podcast, Audio Drama, Voiceover, From a Recording or Video), as data
  services/        the audiobook's lines and the studio's own steps, made through the plugins
  mcp_server.py    `kakapo mcp`: the running studio as tools for an outside agent
  feedback.py      the record of takes
frontend/          Vue 3 and TypeScript source, components, translations and browser tests
sdk/               for plugin authors: the worker shim, a template, examples and the conformance kit (docs/PLUGINS.md)

tests/             unit tests
docs/              usage, models, plugins, licensing, the assistant, architecture, what has been verified; design/: plans
requirements/      frozen package lists of every environment
scripts/           install.sh (the one-line installer), launch.sh, make_app.sh and mac/ (the Mac app),
                   make_desktop.sh (the Linux menu entry), windows/ (the launcher for WSL), make_release.sh
```

Each module in more detail: [ARCHITECTURE.md, Package layout](ARCHITECTURE.md#package-layout).

## Data, models and licences

The repository contains code and notes only. Audiobook recordings, transcripts, the voice bank and generated audio
are not included and must not be committed: they are someone else's copyrighted work, and a cloned voice is a real
person's voice. The speech, recognition, editing and separation models are downloaded from their publishers and come
with their own licences; check them before any use beyond private study. dots.tts.edit (Apache-2.0) asks that the
speaker of a recording has agreed to its editing and that edited speech is disclosed as such.

## Known limits

- Building a voice bank expects Mandarin (recognition and the LLM prompts are Chinese). New text can be Chinese or
  English; English pronunciation has not been judged by ear.
- Wrong readings of ambiguous characters are not corrected automatically yet, and there is no automatic tone check.
- Pauses between lines are two fixed values (same voice / voice change), not learned from the narrator.
- The director is the slowest LLM step (about 12 s per line with a 27B local model before the clip choice was made
  reason-free and sent two at a time; not re-timed since). Casting quality has not been judged by listening.
- Small voices (a handful of clips) leave the director little to choose from.
- English text: lines are split, cast, directed and spoken, but generated English lines are not checked automatically
  (the line check is Paraformer, a Mandarin recogniser). Uploaded voices are heard by Qwen3-ASR in Chinese, English and
  28 other languages.
- Uploaded voices: one speaker per upload; under 20 clips they are all "neutral" (a mood scale per voice needs more
  clips than an upload usually has); recordings with no Mandarin speech recognised are used only when 3-10.5 s long, whole.
- The dots.tts.edit word editor accepts up to 40 seconds at a time. Split longer clips first. Quiet
  deliveries such as whispers are less reliable. Check the suggested words, voice and emotion by ear.
- Tests for `kakapo mcp`, the hosted speech plugin and plugin installation use stand-in workers.
  See the [local checks](VERIFIED.md) for the scope of the audio and editor tests.
- AI Kakapo supports a defined set of edits. Check the scope and listen to available previews before
  approving a change. Some plans show steps and model requirements without rendering an audio preview.
- Built-in recording cleanup uses FFmpeg. Model-based cleanup, voice conversion and dubbing depend on
  compatible plugins or local models. The bundled music and sound-effect models (ACE-Step 1.5,
  MOSS-SoundEffect 2.0 and Stable Audio 3 Small-SFX) are Mac only. You can also import audio on a book
  chapter or under **My Chapters**.
- CosyVoice3 0.5B (Mac) is a bundled plugin for projects; its set-up (environment and downloads) has not been run end to
  end.
- The hosted speech plugin speaks only in the service's preset voices, and is set up by editing `work/remote.json` by
  hand; the page has no form for it.
- The licence facts in the bundled manifests are unverified, so under Commercial-safe and Hosted service no audio a model
  made passes the check yet.
