![Kakapo · An AI-native audio studio](docs/media/readme/banner-en.svg)

<p align="center"><strong>An open-source audio studio where you can bring your own LLM, connect audio models and edit audio in plain English.</strong></p>

<p align="center"><a href="https://github.com/xiaozealer/kakapo/releases"><strong>Download Kakapo</strong></a> · <a href="#quick-start">Install guide</a> · <a href="#try-the-scene">Try a project without downloading models</a> · <a href="README_zh-CN.md">中文</a></p>

<a href="docs/media/studio-timeline.png"><img width="54%" src="docs/media/studio-timeline.png" alt="The Last Train Home timeline with AI Kakapo previewing a quieter piano track"></a> <a href="docs/media/readme/plugin-installed.png"><img width="45%" src="docs/media/readme/plugin-installed.png" alt="Studio settings showing AI models and installed plugins, including speech models and a book workflow"></a>

<table>
<tr>
<td width="33%" valign="top"><strong>Edit audio</strong><br>“Cut the false start. Keep the welcome and the question.” Listen to the cut before applying it to your podcast.<br><br><a href="docs/PROJECTS.md#field-notes">Edit a podcast →</a></td>
<td width="34%" valign="top"><strong>Create audio</strong><br>Turn an EPUB into an audio drama. Cast the voices, then cut the music just before three knocks at the door.<br><br><a href="#three-knocks">Hear Three Knocks · 0:56 →</a></td>
<td width="33%" valign="top"><strong>Extend Kakapo</strong><br>Connect a new model or write a plugin that filters rumble out of an interview while leaving the music alone.<br><br><a href="docs/PLUGINS.md#podcast-rescue">Build a plugin →</a></td>
</tr>
</table>

<p align="center"><a href="#trailer">Trailer</a> · <a href="#studio-tour">Studio tour</a> · <a href="#audio-gallery">Audio gallery</a> · <a href="#bring-your-own-audio-model">Models</a> · <a href="#build-on-the-studio">Plugins</a> · <a href="#mcp-server">MCP</a> · <a href="docs/USAGE.md">Guide</a></p>

## Trailer

Turn on sound in each player. GitHub starts videos muted.

https://github.com/user-attachments/assets/57fd45c9-b19a-45d9-952a-fe3d5f088064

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

Open a sample and unmute the player. For the full audio drama, [listen to Three Knocks](#three-knocks).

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

<a id="three-knocks"></a>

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

## Quick start

[Download a preview installer](https://github.com/xiaozealer/kakapo/releases) for macOS, Windows or Linux. The desktop app for Windows and Linux is experimental and needs neither WSL2 nor an NVIDIA GPU. See the [installation guide](docs/USAGE.md#packaged-previews) for first launch and download verification.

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

Already have models? Run supported chat, Whisper and VITS folders in place, including cached Hugging Face snapshots. Choose **Models → Add model → Use local files** (or **Use local files or server**) to [reuse a folder or cached checkpoint](docs/MODELS.md#reuse-a-model-you-already-have). For Drama 3 on NVIDIA, [connect your local SGLang-Omni server](docs/MODELS.md#local-speech-server).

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

Runtimes such as Transformers, Diffusers and audio.cpp each load many kinds of model. Windows and Linux are offered the same built-in models, and those not fully tested on your system are marked **Experimental**. Large models are slow without an NVIDIA GPU. Models built on Apple's MLX need a Mac. [What runs where](docs/MODELS.md#windows-and-linux)

Choose each [role](docs/ASSISTANT_MODELS.md#choose-local-models-by-role) independently. A new architecture can use a [plugin](docs/PLUGINS.md#quick-start).

| AI agent | Director | Reviewer |
| --- | --- | --- |
| Reads the timeline and calls tools | Splits scripts, casts and directs | Checks previews with a compatible adapter |

## Build on the studio

Open **Settings → Plugins** to see what’s installed. Search the [community registry](https://github.com/xiaozealer/kakapo-registry) in **Marketplace**, or choose **Add plugin…** and paste a public GitHub repository URL or an HTTPS link to a ZIP. Review the source before installing.

[Cinematic audiobook](https://github.com/xiaozealer/kakapo-cinematic-audiobook) ships separately. Both the plugin and Marketplace require a Studio build with [the plugin update](https://github.com/xiaozealer/kakapo/pull/17). They aren’t available in v0.5.5.

**“Add three seconds of thunder right where this recording ends.”** With [Nightfall](docs/COMMUNITY.md#nightfall) installed, AI Kakapo can read the end time and discover the right plugin without its name in the request.

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

Build [Podcast Rescue](docs/PLUGINS.md#podcast-rescue) in your own repo. Add a filter, a menu action and a [skill](docs/PLUGINS.md#teach-ai-kakapo). Review plugin code before running it. Nightfall and the template are pending separate publication.

## MCP server

Connect Claude Code or another MCP client. [Setup and permissions →](docs/ASSISTANT.md#connecting-an-outside-agent-mcp)

| Goal | Server | Example |
| --- | --- | --- |
| Generate local audio | `mcp-audio` | “List ready models and make a bell sound.” |
| Propose a clip edit | `mcp --context …` | “Fade out this clip.” Review it in Studio. |
| Find plugins | `mcp` | “List installed plugins and search the marketplace for audiobook workflows.” |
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
