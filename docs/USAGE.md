# Using Kakapo

[Install](#setup) · [Edit a recording](#projects-and-the-timeline) · [Make an audiobook](#books) · [Add a model](#models-as-plugins) · [Back up your work](#the-workspace)

Start with [Last Train Home](../README.md#try-the-scene). It’s a 16-second mix you can edit before downloading any models.

## Requirements

| Platform | What you need |
| --- | --- |
| macOS | Apple silicon. Compatible workers use MLX. |
| Linux | x86-64, NVIDIA GPU and driver 580 or newer. Check [GPU memory](MODELS.md#nvidia-gpus). |
| Windows | WSL2 with the NVIDIA WSL driver. Use the Linux instructions inside Ubuntu or Fedora. |
| Windows or Linux, experimental desktop app | Windows 11 or Ubuntu 22.04 and later, x86-64. No WSL2 or GPU needed. See [Packaged previews](#packaged-previews). |

The source preview was tested on Apple silicon. Fresh source installs also passed on Ubuntu 22.04 with an NVIDIA RTX 5090 and RTX PRO 6000. WSL2 still needs verification. The installer sets up Python 3.13. Kakapo can use bundled FFmpeg for editing. Install `ffprobe` as well for audiobook ingestion. It comes with `ffmpeg` on Homebrew and Ubuntu, and `ffmpeg-free` on Fedora.

## Setup

For a ready-made installer, see [Packaged previews](#packaged-previews). To install from source, follow the steps below.

**1. Prepare Linux or WSL2.** Skip this step on a Mac. If macOS offers to install the command line developer tools when you run `git`, accept and run the command again.

For WSL2, install the NVIDIA driver on Windows. Run `wsl --list --online` in PowerShell to see the current distribution names, then `wsl --install -d <name>` with Ubuntu or Fedora. Run every later command inside that distribution and keep the checkout in its home folder, not under `/mnt/c`.

Install Git, the download tools and a C compiler:

```bash
# Ubuntu or Debian
sudo apt-get update && sudo apt-get install git curl build-essential
```

```bash
# Fedora
sudo dnf install git curl tar procps-ng gcc gcc-c++ make
```

Music removal and some [local Drama 3 server](MODELS.md#local-speech-server) dependencies need a compiler. If it is missing, `scripts/install.sh` offers to install it with `apt-get`, `dnf` or `yum`. On distributions that only provide `yum`, substitute it for `dnf` above. If you already installed Fedora’s development tools with `sudo dnf install @development-tools`, check that `gcc`, `g++` and `make` are on your path.

**2. Install and start Kakapo.**

```bash
git clone https://github.com/xiaozealer/kakapo.git
cd kakapo
KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

Before any models, the installer downloads about 2 GB on a Mac or 6 GB on Linux. If it stops, run it again to continue. Open [localhost:8770](http://localhost:8770). If another workspace uses that port, set `export KAKAPO_PORT=8771` before starting and open the matching port. Run one server per workspace.

**Choosing a narrator.** Setup shows the speech models available for this computer. Check both the download size and the memory estimate. If you plan to run a chat model alongside the narrator, leave room for both. You can skip this step and choose a voice model later under **Models → Add model**. The editor and sample project work without a narrator.

**Options.** To skip the model prompt, run `KAKAPO_MODELS=none KAKAPO_APP=none bash scripts/install.sh`. Leave out `KAKAPO_APP=none` to add Kakapo to Applications on a Mac, the applications menu on Linux or the Start menu from WSL2.

**Update.** From the checkout, run `git pull`, the same install command and `bash scripts/launch.sh restart`.

### Start and stop the studio

Use `bash scripts/launch.sh status` to check the server and selected models. Use `stop` to shut it down or `restart` after updating. Quit the Mac app to stop its own server. Run `.venv/bin/kakapo studio` to see logs in a terminal.

### Packaged previews

Open [GitHub Releases](https://github.com/xiaozealer/kakapo/releases) and expand **Assets** under the preview you want. Pick the macOS disk image, the experimental desktop app for Windows or Linux, or the setup program for Linux or Windows WSL2 with an NVIDIA GPU. Models are downloaded separately.

**Updating Kakapo** · In desktop builds with [signed updates](design/DESKTOP_UPDATES.md), choose **Settings → General → Check for updates…**. Daily checks are optional. You decide when to download and restart. Version 0.5.5 and earlier need one more manual installation to get the updater.

**Verify your download.** Compare the SHA-256 checksum with the one on the release page. The Mac preview is ad hoc signed and has not been notarized. Windows SmartScreen may warn about the unsigned installer. If you cannot establish that the download is trustworthy, [install from source](#setup) instead. See [Apple’s guidance on opening downloaded apps](https://support.apple.com/en-us/102445).

**Mac preview builds** · On Apple silicon, open the DMG and drag Kakapo to Applications. At first launch, choose **Download Editor** (about 80 MB) or **Editor + AI Tools**. To add AI tools later, choose **Kakapo → Download AI Tools…**, then reopen the app. Use **Models** to download the models you want. Once installed, the editor starts offline. To try a project, download [Last Train Home](media/last-train.vsproj) separately. The app stores your workspace in `~/.local/share/kakapo` by default.

<details>
<summary>Build the DMG locally</summary>

Use an Apple silicon Mac with Xcode command line tools and uv. The build packages the Python sources and sample from the current Git commit. It uses the launcher and dependency list from the checkout.

```bash
uv python install 3.13
bash scripts/make_dmg.sh
```

The disk image and SHA-256 file appear in `dist/`. Without further settings the image is signed ad hoc.

To build one that opens without a Gatekeeper warning, install a **Developer ID Application** certificate and save notary credentials once with `xcrun notarytool store-credentials kakapo`. Then build with both settings:

```bash
KAKAPO_SIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)" KAKAPO_NOTARY_PROFILE=kakapo bash scripts/make_dmg.sh
```

Before distributing it publicly, review the runtime licences and verify the final download on a clean Mac. The manual release workflow creates a private draft for review.

</details>

**Experimental desktop app for Windows and Linux** · It brings its own Python and editor, so it needs no WSL2, terminal or GPU.

| Platform | How to install | How to open |
| --- | --- | --- |
| Windows 11 | Run `Windows-x64-Desktop-Experimental.exe`. It is not signed, so SmartScreen may warn about it. | Open Kakapo Preview from the desktop or Start and choose **Open Studio**. |
| Ubuntu or Debian | In the download folder, run `sudo apt install ./Kakapo-*-Linux-x86_64-Desktop-Experimental.deb`. | Open Kakapo Preview from Applications and choose **Open Studio**. |

At first launch, choose **Kokoro 82M** (0.3 GB) to generate speech on the computer's own processor. On Windows it uses an NVIDIA GPU when there is one. It speaks in its own voices and does not clone yours. Windows and Linux are offered the same models; those built on Apple's MLX need a Mac. Large models can run without an NVIDIA GPU, but slowly. **Experimental** marks one not fully tested on your system: it may be slow or fail. Recording from a microphone, waking from sleep and upgrading over an older version have not been tested on real computers, so keep a copy of work you care about with **Save Project File…**. The app keeps its own workspace and does not open a library from WSL2 by itself. [Bring a project over](../desktop/README.md#bring-a-project-over-from-wsl2).

**Linux and Windows WSL2 setup programs** · Use the matching x86-64 installer. Both include the editor, its source and two sample projects. Setup downloads about 6 GB of dependencies on the first run. Choose models separately in Kakapo.

| Platform | How to install | How to open |
| --- | --- | --- |
| Linux | In the download folder, run `chmod +x Kakapo-*-Linux-x86_64-Setup` and then `./Kakapo-*-Linux-x86_64-Setup`. Keep just one version in that folder. | Choose Kakapo in Applications or use the command printed by setup. |
| Windows | Configure an x86-64 WSL2 distribution such as Ubuntu as the default, then run the `Windows-x64-WSL2-Setup.exe` installer. | Open Kakapo in Start. The editor uses Edge or Chrome and the backend runs in WSL2. |

Both installers use `~/.local/share/kakapo` inside Linux. Projects and models live outside the versioned application folders. A separate source checkout keeps its own workspace. These are test builds pending verification on Linux and Windows hardware.

<details>
<summary>Build both setup programs locally</summary>

With Git, Bash and Go 1.27.5 installed, run `bash scripts/make_installers.sh`. It packages the tracked application from the current Git commit and cross-compiles the installers using the Go standard library. Find both files and a shared SHA-256 list in `dist/`. Pass `--verify` to either executable to check its embedded archive without installing anything.

</details>

### Studio shortcuts and search

| Action | Mac | Linux / Windows |
| --- | --- | --- |
| Find a command, project, chapter or voice | ⌘K | Ctrl+K |
| Toggle [AI Kakapo](ASSISTANT.md) | ⌘J | Ctrl+J |
| Generate all lines (press again to stop) | ⌘↩ | Ctrl+Enter |
| Stop what is running | ⌘. | Ctrl+. |
| Show or hide the sidebar | ⌃⌘S | Ctrl+B |
| Show or hide the inspector | ⌃⌘I | Ctrl+I |
| Next / previous match in a chapter | Enter / Shift+Enter | Enter / Shift+Enter |

### Templates

Choose **New → Start from a Template**. Podcast sets up two hosts and music cues. Audio Drama starts with a narrator, two characters and bracketed effects. Voiceover targets 30 seconds. From a Recording or Video opens an empty timeline for imports.

## Projects and the timeline

1. Import a recording. Select a clip, or Shift-drag across its waveform to limit an edit.
2. Right-click → **Edit with AI**. Try “Transcribe this clip and remove ‘let me start that again’.” Check the words and cut points.
3. Render the preview. Listen across both edges of the cut and compare with the original. Apply the edit or dismiss it. **Undo** restores the previous version when available.
4. Kakapo saves edits locally. Reopen a project from **Projects** to keep working. For a portable backup, use **⋯ → Save Project File** and choose all takes or only the selected takes. Import the `.vsproj` via **Projects → + → New Project → Open Project File** to create a separate copy. Export WAV or MP3 for listening. Check [model terms](LICENSING.md) before sharing.

### Enhance with AI

In a saved chapter, choose **Enhance with AI**. Try “Place thunder on the word ‘storm’ and fade in low strings after the last line.” Check each cue, then compare **Before**, **Preview mix** and **Backing alone**. For a long chapter, switch from the sample to **Full chapter** before applying.

### Sing with a saved voice

Separate the vocal from the backing. Select the isolated vocal and choose **Change Voice → Reference Voice**. Pick a voice you have permission to use. Check the pitch and timing solo, then listen with the backing. [Compare the two arrangements](PROJECTS.md#change-the-singer).

## Books

1. Choose **Projects → + → Open a Book**. Start with EPUB, plain text, Markdown, HTML or DOCX. PDFs need a text layer and `pdftotext`. Scans and DRM-protected books won’t open.
2. Check chapter boundaries. Split one chapter and correct dialogue labels before casting. Assign a saved voice or design one for each speaker.
3. Review Director’s instructions alongside the script. Generate a short passage first. Compare takes, then generate the rest and revisit only the lines that need work.
4. [Score the chapter](#enhance-with-ai), review the mix and export. The [iPhone companion](IPHONE.md) can queue chapters on a Mac.

### Design a voice

Choose **Design** next to a speaker or **Design a Voice** in the sidebar. Describe sound and delivery, for example “Low, weathered voice, slow pace, a catch before the last word.” Audition the result on dialogue before assigning it. The bundled Breeze TTS 2 integration is for research and noncommercial use on Apple silicon.

### Create a cinematic audiobook

Install [Cinematic Audiobook](https://github.com/xiaozealer/kakapo-cinematic-audiobook) from **Settings → Plugins → Marketplace**. Review the release and confirm. The plugin supplies a production plan. You still need to set up the models you want to use.

Open a book chapter and choose **Cinematic audiobook…** (or **Book workflow…** if several are installed). Select the chapters to produce, or use **Select All** for the included book. Choose music, ambience and sound effects independently. An optional brief such as “Keep the narration close and quiet. Save the music for emotional turns.” guides new performances and the score.

- **Preview opening** saves the script, casting and up to eight opening lines of narration in the open chapter. Keep that chapter checked. Compare the original and preview mixes, and listen to the backing alone when available. The preview leaves the chapter's backing and exports unchanged.
- **Produce** fills in missing recordings, positions characters in stereo, adds editable tracks and exports the current mix for each selected chapter. The full run reads the story again with more context, so the score can differ from the sample. Existing recordings, hand-directed passages and manual backing stay in place. Review or unlock protected chapters before starting.
- **Pause** stops at a safe point. Reopen the workflow with the same brief and speech model to continue. Completed narration is reused. If a chapter has unfinished direction from another setup, finish with the original setup or use **Direct Again** first.

The Director uses the selected speech plugin's style instructions, delivery examples or mood controls. A voice without expressive controls can still narrate. A local chat model helps identify speakers, acting choices and sound cues. The built-in instrumental and sound library is limited. An effect needs a passage quote and a second reading that agrees on the event. Unsupported actions may stay silent. Inspect the mix on the timeline and add custom music or effects there.

### Review a chapter

Use **Next missing** to find lines without audio and **Issues** to inspect flags. Listen to the surrounding lines before replacing a take. Check names, pauses and speaker changes yourself. In **Exports**, look for recordings that have fallen behind the script.

### Build a voice bank from recordings

For authorized recordings, activate the environment with `source .venv/bin/activate`. The bank pipeline expects Mandarin. For conversations, use `kakapo diarize` instead of the audiobook tagging step. Check each command’s `--help` before a large run.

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

## Models as plugins

Use **Settings** to manage the software, the models it runs and your choices for the current project.

| Page | What you can change |
| --- | --- |
| General | Language, conversation history and desktop updates. |
| AI models | Assign the assistant, Director and Reviewer. Set assistant limits and permissions. |
| Speech | Choose the narrator model and adjust performance controls supported by that model. |
| Model defaults | Tune one model and operation, save presets or override defaults for the current project. |
| My models | Find, download, connect or import models. Manage model files and disk usage. |
| Plugins | Install, update or remove plugins. Browse the community marketplace or review a link, folder or ZIP. |
| Runtimes | Manage shared software and versions used by compatible models. |

Open **My models → Add model → Search Hugging Face**. Pick a task and search by name, repository ID or link. **Compatible only** filters by supported runtime and format. If a model needs a new integration, [build a plugin](PLUGINS.md#quick-start). Review code before installing third-party workers.

| To change… | Choose… |
| --- | --- |
| Conversation, casting or review | Set [AI agent, Director and Reviewer](ASSISTANT_MODELS.md#choose-local-models-by-role) separately. |
| One sound or take | Try a [different provider for the draft](ASSISTANT.md#changing-the-model-for-a-draft). |
| A model’s usual behavior | Review its settings and save defaults. **Verified** means the control ran successfully, without a quality guarantee. |

Check [downloads and memory](MODELS.md) or run `.venv/bin/kakapo models`. Models can share a runtime. Check which models depend on it before changing versions.

### A hosted model with your own key

The optional HTTP speech plugin sends text to your chosen service and uses preset voices. Configure `work/remote.json` in the workspace. Set the named environment variable before starting Studio. Keep the key out of the file.

```json
{"plugins": {"generic.http-speech": {"base_url": "https://speech.example/v1",
                                     "key_env": "MY_SPEECH_KEY",
                                     "options": {"model": "tts-1", "voice": "alloy"}}}}
```

Review what leaves the computer and the provider’s terms. [Remote worker setup](PLUGINS.md#8-models-that-run-somewhere-else) · [Outside agents](ASSISTANT.md#connecting-an-outside-agent-mcp)

## The workspace

Kakapo uses the current folder unless you set `KAKAPO_WORKSPACE`. Back up the actual data if these paths are links. A Git clone alone won’t restore your recordings.

| Path | What to keep |
| --- | --- |
| `studio/` | Projects, books, custom voices, settings, takes, assets and exports |
| `work/` | Models, worker environments, plugin settings and intermediate audio |
| `mcp-audio/` | Standalone MCP sessions and generated files |
| `outputs/`, `clone/bank/`, `deliverables/` | Transcripts, speaker embeddings, voice banks and rendered chapters |

Keep keys and pairing files private. See [environment settings](../.env.example), [model storage](MODELS.md) and the [license map](LICENSING-SCOPE.md).

## Development

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/ruff check src tests sdk
.venv/bin/python scripts/test.py
```

Run `.venv/bin/pytest -q tests/test_plugin_docs.py` to check plugin examples and documented commands. For the system design see [Architecture](ARCHITECTURE.md).
