# Community plugins

Want to build a voice model adapter, a sound generator or a tool for podcast editors? Start with the part of the workflow you want to change. Kakapo handles the project and timeline. Your worker receives requests and returns audio or structured results.

[Try Chimes](#plugin-template) · [Run Nightfall](#nightfall) · [Build Podcast Rescue](PLUGINS.md#podcast-rescue) · [List a release](#community-registry)

## Find and install plugins

Open **Settings → Plugins**. **Installed** lists bundled and added plugins, including ones that need setup. Select **Marketplace** to fetch the public directory and search by name or operation. Select a release to review it. Studio checks its ZIP against the listing before you confirm installation.

For an unlisted plugin, choose **Add plugin…** and paste a public GitHub repository URL or a direct HTTPS link to a ZIP. A repository link uses a release ZIP when available and can fall back to a source archive. For private projects, download the files yourself and select a folder or ZIP. Check the source before installing. A link alone gives no independent assurance of who published the code.

Try [Cinematic Audiobook](https://github.com/xiaozealer/kakapo-cinematic-audiobook). After installation, open a chapter and ask AI Kakapo to “preview the opening with ambience and no music.” [Review the plan](USAGE.md#create-a-cinematic-audiobook) before starting.

## What to build

These are **project ideas** mapped to the current SDK. Each operation defines what a worker receives and what it must return. One plugin can implement several operations.

| Project | Operations to use | First useful result |
| --- | --- | --- |
| Character voice designer | [`design_voice/1`](PLUGINS.md#design_voice1), [`speak/1`](PLUGINS.md#speak1) | Design a voice from a description, then use the same worker to read a line in that voice. |
| Dialogue editor | [`edit_speech/1`](PLUGINS.md#edit_speech1) | Replace a mispronounced name in a recording. Listen for changes to the surrounding words. |
| Singing voice converter | [`convert_voice/1`](PLUGINS.md#convert_voice1) | Change the vocal timbre and keep the performance aligned with the backing track. |
| Podcast Rescue | [`separate/1`](PLUGINS.md#separate1), [`enhance/1`](PLUGINS.md#enhance1) | Use an installed separator and your own filter to reduce rumble on the speech track. |
| Foley or music generator | [`sfx/1`](PLUGINS.md#sfx1), [`music/1`](PLUGINS.md#music1) | Generate a timed footstep cue or a short underscore. On a chapter timeline, the final operation determines the Sounds or Music track. |
| Dubbing workflow | [`transcribe/1`](PLUGINS.md#transcribe1), [`translate/1`](PLUGINS.md#translate1), [`speak/1`](PLUGINS.md#speak1) | Bring your own translator to the [built-in dubbing recipe](../src/kakapo/recipes/translate.toml) and reuse other installed models. |
| Interview analysis | [`diarize/1`](PLUGINS.md#diarize1), [`embed_speaker/1`](PLUGINS.md#embed_speaker1) | Mark speaker turns or produce voice embeddings for comparison. |
| Voice library checks | [`score_quality/1`](PLUGINS.md#score_quality1), [`emotion/1`](PLUGINS.md#emotion1) | Score recording quality or estimate mood for candidate voice clips. |
| Text model adapter | [`chat/1`](PLUGINS.md#chat1) | Implement chat requests. Check the [requirements for each role](ASSISTANT_MODELS.md#choose-local-models-by-role) before promising directing or assistant support. |

## Change the singer

Think of a song with a vocal and a piano recorded together. Your plugin can focus entirely on the vocal.

1. Separate the vocal from the accompaniment using a compatible separator, or start with an isolated vocal. Keep the accompaniment on its own track.
2. Wrap a speech or singing conversion model in `convert_voice/1`. Accept the vocal and a reference voice you have permission to use. Report whether your model actually applies pitch shifting.
3. Return audio of exactly the same duration. Compare the converted vocal with the original over the same piano track. Check the first consonant and the final note for drift.

**Check the stem name when writing a recipe.** The [four-track Demucs manifest](../src/kakapo/plugins/demucs.htdemucs/plugin.toml) calls its vocal stem `vocals`. The [two-track speech separator](../src/kakapo/plugins/kimberleyjensen.mel-band-roformer/plugin.toml) uses `speech` and `music`. Match the recipe’s `pick` value to the actual output of the preceding step.

Start with `kakapo plugins new me.singer --op convert_voice/1`. The scaffold is a starting point. Supply your model, complete the manifest and run `kakapo plugins check me.singer --run`. Use **Change the Voice…** in Studio for a listening test. The CLI’s `plugins try` does not accept voice conversion requests.

## How plugins fit together

- **Book workflow** — Declare the steps and layers for a [book production](PLUGINS.md#book-workflow-plugins). Studio runs them without a separate Python worker.
- **Worker** — Implement a supported operation in Python, call a local model, or [wrap a remote API](PLUGINS.md#8-models-that-run-somewhere-else). Declare network access and tell people what leaves their machine.
- **Recipe** — Add a task with fields such as a voice, language, duration or preset. Studio builds the form and previews the steps. Your plugin must provide at least one step. Studio chooses compatible providers for the others.
- **Skill** — Give [AI Kakapo guidance](PLUGINS.md#teach-ai-kakapo) about when to use those capabilities. Studio discovers [compatible menu actions](PLUGINS.md#which-recipes-can-the-assistant-call) directly from the recipe. A skill is optional.

The current SDK works on requests such as a clip, a line or a prompt. Custom editor panels, real-time audio callbacks and brand-new operation types require changes to Studio.

## Try the local examples

**Nightfall and the Chimes template are pending publication.** The commands below require local copies. To get started with just this checkout, use the [SDK example](../sdk/README.md) or [generate a plugin](PLUGINS.md#quick-start).

**Plugins run with your permissions.** Inspect the code, dependencies and model terms before setup. A listing alone cannot establish trust. The examples below assume the companion folders are next to `kakapo/` and you are in that checkout with its Python environment activated. You can also install a trusted ZIP through **Settings → Plugins → Add plugin…**.

## Nightfall

`kakapo-nightfall` is an independent stereo sound generator. Open **Add → Add a Night Forest…** after setup, choose a sound and set its duration and start time. The recipe maps those choices to `sfx/1`. The worker synthesizes the sound on a CPU without downloading a model.

```sh
kakapo plugins check ../kakapo-nightfall
# After reviewing the source
kakapo plugins add ../kakapo-nightfall --setup
kakapo plugins try kakapo.nightfall --text "night forest" --dur 10 --seed 7 -o forest.wav
```

Try `rain and thunder` for a storm or `kākāpō` for the call alone. These are preset keywords. In AI Kakapo, try “Use Nightfall to add eight seconds of rain at 0:12.” Naming the plugin selects its recipe. Nightfall opts out of automatic selection for general requests.

## Plugin template

`kakapo-plugin-template` starts as **Chimes**, a playable glass, wood and bronze instrument. Ask AI Kakapo to “preview a two-second bronze bell with Chimes” before making changes. Then change the glass frequency in `worker.py` from `659` to `494` and render again with the same seed and a new filename. Listen for the lower starting pitch.

```sh
kakapo plugins check ../kakapo-plugin-template --run
kakapo plugins try ../kakapo-plugin-template --text glass --dur 4 --seed 7 -o glass.wav
```

1. Copy the starter files into your own Git root. Change the ID in `plugin.toml` from `example.chimes` to `publisher.name`. Describe your operations, hardware, dependencies and terms.
2. Replace `render` in `worker.py`. For a model, load its weights once in `load` and map each request in `run_item`. Adapt the [menu recipe](PLUGINS.md#6-tasks-your-plugin-adds-optional) and `tests/golden.json` to your inputs.
3. Run `kakapo plugins check . --run` from your repo. Link it during development with `kakapo plugins add . --link --setup`. Commit a tested version with its own license and the SDK notices.

For a different operation, use [the CLI generator](PLUGINS.md#quick-start). The [SDK](../sdk/README.md) includes a separate speech example and a standard-library test kit. From the Studio checkout you can also run `PYTHONPATH=sdk/conformance python3 -m vs_conformance ../kakapo-plugin-template` without installing Studio. Runtime checks execute the worker.

## Community registry

The [community registry](https://github.com/xiaozealer/kakapo-registry) is a searchable directory. The author hosts the source, handles issues and releases the ZIP. The listing records the operation, backend, licensing information, version, full Git revision and release SHA-256. Listing a standalone plugin requires no Studio CLA. Contributions to Studio follow the [contribution guide](../.github/CONTRIBUTING.md).

```sh
cd ../kakapo-registry
python3 registry.py list book_workflow
python3 registry.py verify kakapo.cinematic-audiobook ../kakapo-cinematic-audiobook
```

**Which repo gets the pull request?** Send starter improvements to `kakapo-plugin-template`, plugin code to the author’s repo, and listing changes to `kakapo-registry`. Studio users can install a trusted ZIP directly.

To submit, build the ZIP and JSON with `registry.py build`, check the release with `verify` and submit only `plugins/publisher.name.json` for review. Follow the [registry submission checklist](https://github.com/xiaozealer/kakapo-registry/blob/main/CONTRIBUTING.md). Once the PR merges, the registry workflow updates the marketplace index. Browsing the directory never installs a plugin.
