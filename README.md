![Kakapo · An AI-native audio studio](docs/media/readme/banner-en.svg)

<p align="center">
Design voices, direct audiobooks, edit podcasts and make music locally.<br><strong>Built to work with any audio model.</strong> Use compatible Hugging Face models or bring your own <a href="#build-on-the-studio">plugin</a>.
</p>

<p align="center">
<a href="#quick-start"><img src="docs/media/readme/quick.svg" width="130" alt="Quick start"></a> &nbsp; <a href="#try-the-scene"><img src="docs/media/readme/scene.svg" width="130" alt="Try the scene"></a>
</p>

<p align="center">
<a href="#what-you-can-do">Features</a> · <a href="#bring-your-own-audio-model">Models</a> · <a href="#mcp-server">MCP</a> · <a href="#build-on-the-studio">Community plugins</a> · <a href="README_zh-CN.md">中文</a>
</p>

## Studio in action

<p align="center">
<a href="docs/PROJECTS.md#field-notes"><img src="docs/media/readme/ice-card.svg" width="32%" alt="Podcast · Field Notes"></a> <a href="docs/PROJECTS.md#the-lighthouse"><img src="docs/media/readme/beacon-card.svg" width="32%" alt="Audiobook · The Lighthouse"></a> <a href="docs/PROJECTS.md#change-the-singer"><img src="docs/media/readme/record-card.svg" width="32%" alt="Music · Change the singer"></a>
</p>

![The Lighthouse in Studio. The cast and script sit above a timeline with narration, two effects tracks and a score.](docs/media/readme/lighthouse.jpg)

**The Lighthouse** · Select a line to hear the performance. Follow the playhead to see where the thunder and strings come in. [Explore all three projects](docs/PROJECTS.md)

## What you can do

<table>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/mic.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#design-a-voice">Voice design</a></strong><br><br>Describe a voice, audition it and save it to your cast. Clone a voice from a recording with the speaker’s consent.</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/book.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#books">Audiobooks</a></strong><br><br>Import EPUB, PDF or text. Split narration from dialogue, cast characters and let Director shape each line. Regenerate just one take.</td>
</tr>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/pod.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/ASSISTANT.md#adjust-a-clip-and-undo-the-edit">Podcast editing</a></strong><br><br>Reduce noise and room echo, transcribe by speaker and preview filler cuts. Raise a quiet guest’s solo turns.</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/film.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#projects-and-the-timeline">Dubbing & dialogue</a></strong><br><br>Fix a misread phrase, translate dialogue and audition the new performance against the picture.</td>
</tr>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/song.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/ASSISTANT.md#generating-music-with-a-local-model">Music & singing</a></strong><br><br>Turn lyrics into a song, separate vocals from the backing or try a different singer using an authorized voice.</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/fx.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#enhance-with-ai">Sound design</a></strong><br><br>Put thunder on a word, add wind under dialogue and bring in strings at the end. Hear the backing alone or in the mix.</td>
</tr>
</table>

[**On the timeline**](docs/USAGE.md#projects-and-the-timeline), compare alternate takes, trim clips, pan a voice and solo the backing. Save a portable `.vsproj` or export the mix as WAV or MP3. The [iPhone companion](docs/IPHONE.md) can queue new chapters on a Mac and download finished ones for offline listening.

The voice design model described here is for noncommercial use on Apple silicon. Availability varies by hardware, language, and plugin.
See the [model catalogue](docs/MODELS.md) for downloads and memory requirements.

[Script templates](docs/USAGE.md#templates) · [Speech repair](docs/ASSISTANT.md#model-proposals-and-scope) · [Singing voice conversion](docs/ASSISTANT.md#choose-a-voice-reference)

## What makes it AI-native?

AI Kakapo reads the open timeline on each turn. Ask **“What’s in this project?”** to check the tracks, clips and timing. Mute a track, then ask **“What’s muted now?”** in the same chat. It can distinguish a muted clip from a muted track.

With a compatible local chat model and [Nightfall](docs/COMMUNITY.md#nightfall) installed, try **“Add three seconds of thunder right where this recording ends.”** AI Kakapo can find the plugin and use the end time from your project. Preview the result before applying it.

> “Lower the piano by 6 dB so I can hear the footsteps.”

![Four tracks in Last Train Home. Studio Actions previews a 6 dB cut to the piano alongside the original mix.](docs/media/studio-timeline.png)

*Last Train Home* · A station chime, footsteps on the stairs, rain on the roof. Is the piano too loud?
This [Studio Actions](docs/ASSISTANT.md#work-with-editor-controls) preview lowers it by 6 dB.
[Open the editable scene](#try-the-scene) and listen for the footsteps in both mixes.

<details>
<summary><strong>Ask for an edit, compare alternatives or plan a longer job</strong></summary>

AI Kakapo works on the same clips, tracks, and takes you edit by hand. Select the piano and try
“Lower this by 6 dB.” With a compatible local chat model, the assistant can turn that request into an
editable mix proposal. You can see exactly which clip and settings would change.

- **Ask for an edit.** Shift-drag across a waveform, right-click the range, and choose **Edit with AI…**.
  Try “Mute just this part.” The proposal shows the affected range.
- **Compare alternatives.** Ask for a quieter alternative, or add “Also mute the rain” to a pending mix.
  Compare the versions in context. Compatible edits can share a single preview and a single undo.
- **Give it a longer job.** Try “Clean up the interview, transcribe it, and check it for podcast quality.”
  Review the steps, listen to the draft, and decide what to keep. In [Autonomous mode](docs/ASSISTANT.md#give-the-assistant-a-goal),
  the assistant can work through several rounds on private drafts. You decide when to apply them.

Studio checks the selection, available tools, and project permissions before rendering a preview.
You can switch to the timeline at any point to trim a clip, move a cue, or set a level by hand.

</details>

## Quick start

**Source preview** · Tested on Apple silicon. The x86-64 Linux setup requires an NVIDIA GPU and driver 580 or newer. Windows uses WSL2 with NVIDIA’s WSL driver. Fresh Linux and WSL2 installations still need verification. [Requirements and setup](docs/USAGE.md#requirements)

From the repository root, install the app and launch the local editor. The first command downloads dependencies,
skips model downloads, and leaves existing desktop launchers alone.

```bash
KAKAPO_MODELS=none KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

Open [localhost:8770](http://localhost:8770). If prompted to set up a speech model, choose **Cancel** to try the mix first.
If another studio is running, run `export KAKAPO_PORT=8771` before starting this copy and use that port instead.
Kakapo uses the `kakapo` command and `KAKAPO_*` environment variables.

### Try the scene

1. Beside **Projects**, choose **+ → New Project… → Open Project File…**. Select
   [`docs/media/last-train.vsproj`](docs/media/last-train.vsproj) from this checkout. The 16-second scene has four tracks and six synthesized clips.
2. **Select the Piano clip.** Press **⌘K** on Mac or **Ctrl+K** elsewhere. Search for **Edit clip**,
   enter `-6` in **Change (dB)**, and choose **Preview in Studio**. This works without a model.
3. **Listen to both mixes.** Compare **Before** and **Preview mix**. Choose **Apply to timeline** to keep
   the edit or **Dismiss** to discard it. After applying, **Undo** restores the previous mix.
4. **Try the same edit in words.** With a [local AI agent](#set-up-local-ai) selected and the original mix restored,
   open **AI Kakapo** with **⌘J** or **Ctrl+J**. Try “Lower the piano by 6 dB.” Check the target and level before applying.

To use your own material, create an empty project and drop in audio or video. **Export** saves the mix as WAV or MP3.

<details>
<summary>Commands, hardware, and storage</summary>

| Task | Command |
| --- | --- |
| Check the running studio | `bash scripts/launch.sh status` |
| Stop the studio | `bash scripts/launch.sh stop` |
| List models and hardware requirements | `./.venv/bin/kakapo models` |
| List plugins | `./.venv/bin/kakapo plugins list` |

Setup downloads about 2 GB of packages on Mac or 6 GB on Linux. Speech weights are extra. The recommended
speech model on Macs with at least 48 GB of memory is Fish Audio Drama 3 (22.7 GB download). Smaller Macs and
NVIDIA systems use VoxCPM2 (5 GB). Check [GPU requirements](docs/MODELS.md#nvidia-gpus) before installing.

Back up [your workspace](docs/USAGE.md#the-workspace) before removing the folder. Save a portable project
with **Save Project File…** to keep the active takes or all alternatives.

</details>

<details>
<summary>Make a multi-voice audiobook</summary>

Set up a Director and a speech model. Under **Cast**, choose **Add from Files…** to add recordings
you have permission to use. Open **Projects → + → Open a Book…** and choose a chapter.

1. Choose **Split into Lines** and check who speaks each line. Characters keep their voices across chapters.
2. Preview a few lines, adjust the delivery, and choose **Generate All**. You can regenerate individual lines.
3. Add music or effects with [Enhance with AI](docs/USAGE.md#enhance-with-ai), then **Export MP3**.
   Choose the current mix or narration alone.

![Designing a weathered voice for the lighthouse keeper from a text description](docs/media/readme/voice-design.jpg)

</details>

## Bring your own audio model

Choose models **per task**. Use one for narration, another for transcription and a third for music. Try a different sound-effects model on the same cue without changing the cast, the score or your AI agent.

- [**From Hugging Face**](docs/USAGE.md#models-as-plugins) — Open **Models → Add model → Search Hugging Face**. Pick an audio task, then search by name or paste an `owner/model` ID or link. **Compatible only** shows builds Studio can install for that task. Turn it off to see why another build needs a different runtime or format.
- **From a plugin** — Use **Add Plugin…** to load a trusted folder or ZIP. Check the requirements, then choose **Set Up**. Plugins run code on your computer.
- **From your own code** — Wrap a custom model in a [Python worker](#build-on-the-studio) and declare the tasks it handles. A model with a matching runtime needs no adapter code. A new architecture needs a plugin that maps its inputs and outputs to a Studio operation.

[**Try a comparison.**](docs/ASSISTANT.md#changing-the-model-for-a-draft) With two compatible models installed, ask the assistant to try the other model on a pending draft. On supported edits, Studio keeps the wording, timing and settings so you can hear what the model changed.

### Set up local AI

Open **Models**. Choose models independently for [three roles](docs/ASSISTANT_MODELS.md#choose-local-models-by-role).

| Role | What to choose |
| --- | --- |
| **AI agent** | A local chat model that can call tools. Place a compatible model folder under `work/models/chat/` and pick it here, or use a [local chat provider](docs/ASSISTANT_MODELS.md#choose-an-adapter). Request handling depends on the model. |
| **Director** | For script breakdown, casting, and delivery, choose a compatible [local Director](docs/ASSISTANT_MODELS.md#choose-local-models-by-role). |
| **Reviewer** | A model to interpret checks on a preview. Listening to audio also requires a supported audio adapter. |

**Choose a local agent.** In **Settings → Model library → Search Hugging Face**, choose a role and search by model name or repository ID. Review the size and license, download a compatible model and choose **Use as…** to assign it. You can switch agents without changing the voices in your project. Check [runtime and adapter support](docs/ASSISTANT_MODELS.md#choose-local-models-by-role) for tool calls and audio input.

For speech, music, sound effects, and cleanup, install the plugins you need through **Models → Manage Models…**.
Local processing keeps your recordings on your computer. Downloads require an internet connection. An optional
[hosted speech service](docs/USAGE.md#a-hosted-model-with-your-own-key) sends requests to the provider you configure.

## MCP server

An outside agent can work on a Studio selection through the **Model Context Protocol (MCP)**. The agent gets different tools depending on what you select.

| Selection | Example request | Tools the agent can discover |
| --- | --- | --- |
| Timeline clip | “Lower the piano by 6 dB so I can hear the footsteps.” | `studio_timeline_clip`, `studio_mix`, `studio_choose_take` |
| Book passage | “Put thunder on the word ‘storm’ and let the strings come in after the line.” | `studio_cues`, `studio_music_1`, `studio_performance` |

<details>
<summary><strong>Connect an MCP client to one clip</strong></summary>

Start Studio first. From the checkout, use this command as the server launch command in a **stdio** client. For a desktop client, use the full path to the executable. Replace the example IDs with the project’s `id` and a key from `clips` in your workspace’s `studio/projects/<project>/project.json`.

```bash
./.venv/bin/kakapo mcp --url http://127.0.0.1:8770 \
  --context '{"workspace":"timeline","project":"p-123456","clip":"c1"}'
```

1. Ask the agent for an edit. It can call `tools/list` to discover the available proposals.
2. Within ten minutes, select the same clip in Studio. Press **⌘K** or **Ctrl+K** and choose **External proposal**.
3. Check the target and settings. Choose **Preview in Studio** to listen, then apply or dismiss the change.

</details>

**Access matters.** With `--context`, the agent can propose changes within that selection. It cannot approve them. Omitting the flag also exposes project administration tools that can import files, run edits and export mixes. Only give that access to a trusted client.

[Client setup and project tools](docs/ASSISTANT.md#connecting-an-outside-agent-mcp) · [Local conversation API](docs/ASSISTANT.md#local-conversation-api)

## Build on the studio

**Bring an audio model, build an instrument, or turn several edits into one menu command.** A Python worker can handle one or more of Kakapo’s [15 operations](docs/PLUGINS.md#the-operations). Run it on CPU, Apple silicon or CUDA, or [connect a remote service](docs/PLUGINS.md#8-models-that-run-somewhere-else).

| What you can build | How it works in Kakapo |
| --- | --- |
| [**A singing voice converter**](docs/COMMUNITY.md#change-the-singer) | Convert an isolated vocal with `convert_voice/1`. Keep its timing so it still fits the backing track. |
| [**Podcast Rescue**](docs/PLUGINS.md#podcast-rescue) | Add one **Improve** command that separates speech from music and cleans just the speech. |
| [**Nightfall**](docs/COMMUNITY.md#nightfall) | Choose **Add a Night Forest…** to synthesize rain, wind and a kākāpō call on the timeline. No model download required. |
| [**A skill for AI Kakapo**](docs/PLUGINS.md#teach-ai-kakapo) | Include a short Markdown guide so the assistant knows when to use your tool and what to check afterward. |

**Companion examples** · Nightfall, the Chimes template and the community registry are pending separate publication. The [SDK](sdk/README.md) and plugin generator are included here.

**Use your plugin from chat.** AI Kakapo discovers [compatible menu actions](docs/PLUGINS.md#which-recipes-can-the-assistant-call) from installed plugins. Try “Use Nightfall to add eight seconds of rain at 0:12.” Review the plan, listen to the result, then apply or undo the edit.

[**Try the Chimes template**](docs/COMMUNITY.md#plugin-template) or start a cleanup plugin from the Studio checkout.

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

The starter reads and writes mono audio. [Add a filter and menu task](docs/PLUGINS.md#podcast-rescue), then submit a [community registry listing](docs/COMMUNITY.md#community-registry). Independent plugins live in your own repo, with your own license and release schedule. No Studio CLA is required.

[Apache-2.0 SDK](sdk/README.md) · [More project ideas](docs/COMMUNITY.md#what-to-build) · [Studio Actions for AI Kakapo and MCP](docs/ACTIONS.md)

[User guide](docs/USAGE.md) · [Architecture](docs/ARCHITECTURE.md) · [Local checks](docs/VERIFIED.md) · [iPhone companion](docs/IPHONE.md) · [Contributing](.github/CONTRIBUTING.md)

[AI Kakapo guide](docs/ASSISTANT.md) · [Model catalog](docs/MODELS.md) · [Plugin SDK](docs/PLUGINS.md)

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
