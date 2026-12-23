![Kakapo · An AI-native audio studio](docs/media/readme/banner-en.svg)

<p align="center"><strong>Design voices, direct a cast and score a scene. Ask AI Kakapo to edit the mix in your own words.</strong></p>

<p align="center">
<a href="#trailer"><img width="32%" src="docs/media/readme/trailer.svg" alt="Trailer · 1:28"></a> <a href="#studio-tour"><img width="32%" src="docs/media/readme/tour.svg" alt="Full studio tour · 10:17"></a> <a href="#audio-gallery"><img width="32%" src="docs/media/readme/gallery.svg" alt="Audio gallery · 6 examples"></a>
</p>

<table>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/mic.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#ai-kakapo">AI Kakapo</a></strong><br>Reads the open timeline. Ask for an edit and audition it before applying.</td>
<td width="50%" valign="top"><img src="docs/media/readme/fx.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#build-on-the-studio">Community plugins</a></strong><br>Add an effect or menu action. AI Kakapo can discover it by what it does.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/pod.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#mcp-server">MCP server</a></strong><br>Let Claude Code or another agent generate audio or propose an edit to a selected clip.</td>
<td width="50%" valign="top"><img src="docs/media/readme/sound.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#bring-your-own-audio-model">Any audio model</a></strong><br>Swap compatible Hugging Face models per task. Connect other architectures with a plugin.</td>
</tr>
</table>

<p align="center"><a href="https://github.com/xiaozealer/kakapo/releases"><strong>Download Kakapo</strong></a> · <a href="#quick-start">Quick start</a> · <a href="#audio-gallery">Audio gallery</a> · <a href="docs/USAGE.md">Guide</a> · <a href="README_zh-CN.md">中文</a></p>

## Trailer

Turn on sound in each player. GitHub starts videos muted.

https://github.com/user-attachments/assets/f37fc869-33f9-4001-882c-d0805d5d6d2b

## The Lighthouse · From EPUB to audio drama

**Three Knocks** · Chapter 2 · Full stereo mix · 0:56

https://github.com/user-attachments/assets/28642ef9-dfe9-47ec-ae7c-d142fe73bb11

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

https://github.com/user-attachments/assets/69f4e879-5b94-4da0-bb86-fd9529816d28

</details>

<details>
<summary><strong>2 · Cast an EPUB, direct the voices and mix Three Knocks · 3:54</strong></summary>

https://github.com/user-attachments/assets/7e1a71e7-b1f2-45dc-9bcd-366c53ea7886

</details>

<details>
<summary><strong>3 · Generate a song, change the singer and explore plugins and models · 2:59</strong></summary>

https://github.com/user-attachments/assets/c79525f4-3f06-43fa-9194-6a06c23ea8ad

</details>

## Audio gallery

Open a sample and unmute the player. For the full audio drama, [listen to Three Knocks](#the-lighthouse--from-epub-to-audio-drama).

<details>
<summary><strong>Voice direction · Original vs. directed</strong></summary>

Elias says “Turn that thing off!” Then Mara says “But you’re dead.” Listen for how their delivery changes.

**Before · Original takes**

https://github.com/user-attachments/assets/5fdf92cb-acec-4236-baf6-f86870fdd1db

**After · Shout and whisper**

https://github.com/user-attachments/assets/6e2af2b3-1396-47b0-b3f0-ab6590cae50d

</details>

<details>
<summary><strong>Singing voice conversion · Original vs. Zealer</strong></summary>

Hear the original singer, then Zealer one octave lower over the same backing track.

**Before · Original singer**

https://github.com/user-attachments/assets/a4009005-a81e-462f-8fa1-7f68691b1c25

**After · Zealer**

https://github.com/user-attachments/assets/840e54a1-a50a-4084-b3b8-2cae4f759f63

</details>

<details>
<summary><strong>Field Notes · Podcast · 0:32</strong></summary>

https://github.com/user-attachments/assets/b8ba3868-80d7-470a-babd-2b00841f2a0c

</details>

<details>
<summary><strong>After Hours · Original song · 0:19</strong></summary>

https://github.com/user-attachments/assets/af6cff22-c0a8-4b3c-ae8d-e27de92f0468

</details>

<details>
<summary><strong>Nightfall · Plugin effects · 0:13</strong></summary>

https://github.com/user-attachments/assets/01e5f274-09d3-4851-b46a-ea87a7dca1cb

</details>

**Downloads** &nbsp; [Offline gallery · 79 MB ZIP](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Gallery.zip) · [Full tour · 1080p](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Tour.mp4) · [Trailer captions](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Trailer.srt) · [Tour captions](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Tour.srt)

## Quick start

Choose your installer in [GitHub Releases](https://github.com/xiaozealer/kakapo/releases). On Apple silicon, download just the editor at first launch or include the AI tools. You can add them later from **Kakapo → Download AI Tools…**. Choose individual models in the studio.

The Linux x86-64 and Windows x64 (WSL2) installers are experimental. They require NVIDIA hardware and download about 6 GB of dependencies on first install. [Requirements](docs/USAGE.md#requirements)

The Mac preview has not been notarized and the Windows installer is unsigned. Check the SHA-256 files on the release page before installing.

**Run from source**

```bash
git clone https://github.com/xiaozealer/kakapo.git
cd kakapo
KAKAPO_MODELS=none KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

Open [localhost:8770](http://localhost:8770). The commands above skip model downloads.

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

## Bring your own audio model

**Models → Add model → Search Hugging Face.** Choose a task, paste a model ID and check compatibility. Swap the music model without changing the narrator. [Compare runtimes and memory](docs/MODELS.md).

Choose each [role](docs/ASSISTANT_MODELS.md#choose-local-models-by-role) independently. A new architecture can use a [plugin](docs/PLUGINS.md#quick-start).

| AI agent | Director | Reviewer |
| --- | --- | --- |
| Reads the timeline and calls tools | Splits scripts, casts and directs | Checks previews with a compatible adapter |

## Build on the studio

**“Add three seconds of thunder right where this recording ends.”** With [Nightfall](docs/COMMUNITY.md#nightfall) installed, AI Kakapo can read the end time and discover the right plugin without its name in the request.

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

Build [Podcast Rescue](docs/PLUGINS.md#podcast-rescue) in your own repo. Add a filter, a menu action and a [skill](docs/PLUGINS.md#teach-ai-kakapo). Review plugin code before running it. Nightfall, the template and community registry are pending separate publication.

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
