![Kakapo · Bring your own LLM and audio models to create, edit and mix with AI Kakapo. “Clean up the dialogue, add rain and fade in the music.”](docs/media/readme/banner-en.svg)

<p align="center"><strong>Describe an edit in your own words. Listen to the preview before you apply it to the timeline.</strong></p>

<p align="center">
<a href="#trailer"><img width="32%" src="docs/media/readme/trailer.svg" alt="Trailer · 1:28"></a> <a href="#studio-tour"><img width="32%" src="docs/media/readme/tour.svg" alt="Full studio tour · 10:17"></a> <a href="#audio-gallery"><img width="32%" src="docs/media/readme/gallery.svg" alt="Audio gallery · 6 examples"></a>
</p>

<table>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/mic.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#ai-kakapo">AI Kakapo</a></strong><br>Reads the open timeline. Ask for an edit and audition it before applying.</td>
<td width="50%" valign="top"><img src="docs/media/readme/fx.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#build-on-the-studio">Skills and plugins</a></strong><br>Share editing instructions as Markdown. Add effects and model integrations with plugins.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/pod.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#mcp-server">MCP server</a></strong><br>Let Claude Code or another agent generate audio or propose an edit to a selected clip.</td>
<td width="50%" valign="top"><img src="docs/media/readme/sound.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#bring-your-own-audio-model">Bring your own models</a></strong><br>Choose an LLM for the agent and separate models for speech, music and effects.</td>
</tr>
</table>

<p align="center"><a href="#quick-start"><strong>Install Kakapo</strong></a> · <a href="#audio-gallery">Audio gallery</a> · <a href="docs/USAGE.md">Guide</a> · <a href="README_zh-CN.md">中文</a></p>

## Trailer

Turn on sound in each player. GitHub starts videos muted.

https://github.com/user-attachments/assets/57fd45c9-b19a-45d9-952a-fe3d5f088064

## The Lighthouse · From EPUB to audio drama

**Three Knocks** · Chapter 2 · Full stereo mix · 0:56

https://github.com/user-attachments/assets/33a80265-9109-496d-a4da-618d7f07f49d

At **0:16**, Mother speaks through the radio. At **0:32**, the music cuts out. Three knocks. At **0:50**, listen to where her voice comes from.

### AI Kakapo

Kakapo split the EPUB into lines for four voices. After directing the cast, we asked AI Kakapo to place wind, a radio switch, static, knocks and footsteps against the dialogue. Then we asked for one more edit.

> “Generate 32 seconds of instrumental music for the beginning of this chapter. Low pulsing cello and an unsettling sustained bass drone, psychological horror, no melody, no vocals. Leave the ending without music. Keep the existing effects.”

[![AI Kakapo shows the timing of five effects and a follow-up request for a cello score beside the chapter script and multitrack timeline.](docs/media/readme/lighthouse-ai.jpg)](docs/media/readme/lighthouse-ai.jpg)

The five effects shown here used a separate Sony Woosh plugin marked for noncommercial use. Kakapo does not include that plugin.

<details>
<summary>Read the chat up close · Five timed effects and a 32-second score</summary>

<a href="docs/media/readme/lighthouse-cues.jpg"><img width="49%" src="docs/media/readme/lighthouse-cues.jpg" alt="Request and preview five sound effects"></a> <a href="docs/media/readme/lighthouse-score.jpg"><img width="49%" src="docs/media/readme/lighthouse-score.jpg" alt="Applied effects and follow-up score request"></a>

</details>

## Studio tour

Watch the full 10:17 tour in three parts. Expand a chapter and turn on sound.

<details>
<summary><strong>1 · Edit and score a podcast with AI Kakapo · 3:24</strong></summary>

https://github.com/user-attachments/assets/7c693997-27e8-4d03-bef9-3e36ba726625

</details>

<details>
<summary><strong>2 · Cast an EPUB, direct the voices and mix Three Knocks · 3:54</strong></summary>

https://github.com/user-attachments/assets/fea11b44-56a8-483c-ba85-d13288e675ed

</details>

<details>
<summary><strong>3 · Generate a song, change the singer and explore plugins and models · 2:59</strong></summary>

https://github.com/user-attachments/assets/89251cc8-f95d-47e0-a7f7-bc9803f80966

</details>

## Audio gallery

Open a sample and unmute the player. For the full audio drama, [listen to Three Knocks](#the-lighthouse--from-epub-to-audio-drama).

<details>
<summary><strong>Voice direction · Original vs. directed</strong></summary>

Elias says “Turn that thing off!” Then Mara says “But you’re dead.” Listen for how their delivery changes.

**Before · Original takes**

https://github.com/user-attachments/assets/a1883cec-f553-47d3-9153-3c6198d61966

**After · Shout and whisper**

https://github.com/user-attachments/assets/866415b9-ec4c-43a3-bc63-26d42bdf3dbf

</details>

<details>
<summary><strong>Singing voice conversion · Original vs. Zealer</strong></summary>

Hear the original singer, then Zealer one octave lower over the same backing track.

**Before · Original singer**

https://github.com/user-attachments/assets/4de5a347-dc64-4def-975b-60d8b95f8cb5

**After · Zealer**

https://github.com/user-attachments/assets/166f31fe-2f23-4b92-aedc-12bae685d225

</details>

<details>
<summary><strong>Field Notes · Podcast · 0:32</strong></summary>

https://github.com/user-attachments/assets/37f4c1be-8a72-4e09-b220-fba7b2d1840a

</details>

<details>
<summary><strong>After Hours · Original song · 0:19</strong></summary>

https://github.com/user-attachments/assets/9a28cbcd-52cf-4fdb-a325-e6f9ceafcc25

</details>

<details>
<summary><strong>Nightfall · Plugin effects · 0:13</strong></summary>

https://github.com/user-attachments/assets/00a88f06-bb94-4a50-a78c-8cd6d9e7cca9

</details>

## Quick start

[Download a desktop installer](https://github.com/xiaozealer/kakapo/releases) for macOS, Windows or Linux. The desktop app for Windows and Linux is experimental and needs neither WSL2 nor an NVIDIA GPU. See the [installation guide](docs/USAGE.md#packaged-previews) for first launch and download verification.

**Which version do I need?** Use v0.6.0 or later for model library scanning, shareable skills, scene planning and optional cloud chat. If you have v0.5.5 or earlier, install the new desktop app manually once to get [in-app updates](docs/design/DESKTOP_UPDATES.md). See [feature availability](docs/USAGE.md#feature-availability) for setup steps by version.

To build from source instead, you need a Mac with Apple silicon, or x86-64 Linux or WSL2 with an NVIDIA GPU. Linux and WSL2 are experimental. [Requirements](docs/USAGE.md#requirements)

On Linux or inside WSL2, install the system tools first:

| Ubuntu or Debian | Fedora |
| --- | --- |
| `sudo apt-get update && sudo apt-get install git curl build-essential` | `sudo dnf install git curl tar procps-ng gcc gcc-c++ make` |

Then, on any platform:

```bash
git clone https://github.com/xiaozealer/kakapo.git
cd kakapo
KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

Open [localhost:8770](http://localhost:8770). The base install downloads about 2 GB on a Mac or 6 GB on Linux. Compare the speech models available on your computer by download size and estimated memory use, or skip the download and try the editor first. [Setup options and updates](docs/USAGE.md#setup)

Already have models? Choose **Models → Scan a folder** to [reuse compatible weights in your ComfyUI, audio.cpp or Hugging Face library](docs/MODELS.md#reuse-a-model-you-already-have). For Drama 3 on NVIDIA, [connect your local SGLang-Omni server](docs/MODELS.md#local-speech-server).

### Try the scene

**No models yet?** Open [Last Train Home](docs/media/last-train.vsproj) via **Projects → + → New Project → Open Project File**. Solo the footsteps, bring the music back and compare the mix. [Editing guide](docs/USAGE.md#projects-and-the-timeline)

## What you can do

<table>
<tr>
<td width="50%" valign="top"><a href="docs/PROJECTS.md#field-notes"><img src="docs/media/readme/podcast.jpg" width="100%" alt="Edit a podcast"></a><br><strong><a href="docs/PROJECTS.md#field-notes">Edit a podcast</a></strong><br>“Cut the false start. Keep the welcome and the question.”</td>
<td width="50%" valign="top"><a href="docs/USAGE.md#design-a-voice"><img src="docs/media/readme/voice-design.jpg" width="100%" alt="Design a voice"></a><br><strong><a href="docs/USAGE.md#design-a-voice">Design a voice</a></strong><br>“A lighthouse keeper in his sixties. Low, weathered, slow to answer.”</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/ASSISTANT.md#generating-music-with-a-local-model"><img src="docs/media/readme/vocal.jpg" width="100%" alt="Write a song"></a><br><strong><a href="docs/ASSISTANT.md#generating-music-with-a-local-model">Write a song</a></strong><br>“Turn these four lines into a late-night soul track with a warm lead vocal.”</td>
<td width="50%" valign="top"><a href="docs/PROJECTS.md#change-the-singer"><img src="docs/media/readme/conversion.jpg" width="100%" alt="Change the singer"></a><br><strong><a href="docs/PROJECTS.md#change-the-singer">Change the singer</a></strong><br>Separate the vocal, switch to an authorized voice and keep the backing.</td>
</tr>
</table>

**Direct a scene.** Open **Scene plan** in a saved chapter. Try “Keep the rain going through the argument. Save the thunder for the pause after the last line.” Edit the cues, compare the first preview with a reviewed revision, then [continue with more chapters](docs/ASSISTANT.md#produce-scenes-from-a-book).

## Bring your own audio model

**Models → Add model → Search Hugging Face.** Choose a task, paste a model ID and check compatibility. Swap the music model without changing the narrator. [Compare runtimes and memory](docs/MODELS.md).

Runtimes such as Transformers, Diffusers and audio.cpp each load many kinds of model. Windows and Linux are offered the same built-in models, and those not fully tested on your system are marked **Experimental**. Large models are slow without an NVIDIA GPU. Models built on Apple's MLX need a Mac. [What runs where](docs/MODELS.md#windows-and-linux)

For the LLM, [use a local model folder or chat server](docs/ASSISTANT_MODELS.md#choose-local-models-by-role). To leave room for other apps, [lower the model memory budget](docs/MODELS.md#reserving-memory-for-other-applications).

Choose each [role](docs/ASSISTANT_MODELS.md#choose-local-models-by-role) independently. A new architecture can use a [plugin](docs/PLUGINS.md#quick-start).

| AI agent | Director | Reviewer |
| --- | --- | --- |
| Reads the timeline and calls tools | Splits scripts, casts and directs | Checks previews with a compatible adapter |

**Optional cloud chat.** Use your own OpenAI or Anthropic API key for [one conversation](docs/ASSISTANT.md#start-a-cloud-chat). [Direct passage](docs/ASSISTANT.md#direct-a-passage-with-the-chat-model) adds voice suggestions and scene drafts for selected lines. [Check what text goes to the provider](docs/USAGE.md#feature-availability). Audio rendering stays local.

## Build on the studio

Open **Settings → Skills & plugins → Community** to browse the [public catalog](docs/COMMUNITY.md#community-registry).

- **Skills** teach AI Kakapo how to approach a task. [Create or import a Markdown skill](docs/ASSISTANT.md#share-a-skill), review and enable it, then type `/` in chat to select it.
- **Plugins** add tools. AI Kakapo can discover eligible actions from your request. Some plugins require their name, for example “Use [Nightfall](docs/COMMUNITY.md#nightfall) to add eight seconds of rain at 0:12.”

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

Build [Podcast Rescue](docs/PLUGINS.md#podcast-rescue) in your own repo. Add a filter, a menu action and a [skill](docs/PLUGINS.md#teach-ai-kakapo). Review plugin code before running it. Nightfall and the Chimes template require separate local copies.

## MCP server

Connect Claude Code or another MCP client. [Setup and permissions →](docs/ASSISTANT.md#connecting-an-outside-agent-mcp)

| Goal | Server | Example |
| --- | --- | --- |
| Generate local audio | `mcp-audio` | “List ready models and make a bell sound.” |
| Propose a clip edit | `mcp --context …` | “Fade out this clip.” Review it in Studio. |
| Manage a project | `mcp` | Run edits and export mixes. Trusted clients only. |

[User guide](docs/USAGE.md) · [AI Kakapo](docs/ASSISTANT.md) · [iPhone](docs/IPHONE.md) · [SDK](sdk/README.md) · [Community](docs/COMMUNITY.md) · [Architecture](docs/ARCHITECTURE.md)

Voice design with Breeze TTS 2 requires Apple silicon and is limited to noncommercial use.

## Models and licence

[Kakapo Studio](LICENSE) uses **AGPL-3.0-only**. The [plugin SDK](sdk/LICENSE) uses **Apache-2.0**.
See the [license map](docs/LICENSING-SCOPE.md) for exceptions. Substantive Studio contributions require
a [contributor agreement](docs/CLA.md) that permits commercial relicensing. SDK-only contributions
follow Apache-2.0 without a CLA. See [Contributing](.github/CONTRIBUTING.md).

Model weights are downloaded separately.
Review the terms for each model and its outputs in the [licensing guide](docs/LICENSING.md).
IndexTTS uses an [optional external worker](docs/OPTIONAL-WORKERS.md) and has its own license.

**Built with Fish Audio.** [Fish Audio Drama 3](https://huggingface.co/fishaudio/drama-3) and its
[MLX conversion](https://huggingface.co/zealerx/drama-3-mlx-4bit) use the
[Fish Audio Community License](https://huggingface.co/fishaudio/drama-3/blob/main/LICENSE).
The ebook reader adapts parts of [ebook2audiobook](https://github.com/DrewThomasson/ebook2audiobook).
See [NOTICE](NOTICE) for third-party credits.

Only clone a voice with the speaker’s consent. Disclose when speech has been edited.
