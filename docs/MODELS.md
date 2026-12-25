# Models

IndexTTS entries below apply only after you enable its [external worker](OPTIONAL-WORKERS.md). A standard install omits it.

Every model runs on your own machine: a Mac with Apple silicon, or [Windows or Linux](#windows-and-linux), where an
[NVIDIA GPU](#nvidia-gpus) makes the large ones much faster.
The one exception is a speech service you set up yourself, with your own key
([USAGE.md](USAGE.md#a-hosted-model-with-your-own-key)).
Download them in the studio under **Models → Manage Models…**, or from the command line:

```bash
kakapo models                                  # what is installed
kakapo models install voxcpm2                 # download the build for this computer
```

**Where they are kept.** Every model is downloaded into one folder, `work/models` of the workspace
(`~/Kakapo/work/models`; `KAKAPO_MODELS` puts it elsewhere, such as another disk). The Models sheet shows the
folder and how much is in it.

| In it | Holds |
|---|---|
| `speech_mlx/` | the MLX speech and editing weights: Drama 3, IndexTTS 2.0, dots.tts.edit |
| `speech_cuda/` | on an NVIDIA GPU: the official IndexTTS checkpoints and their helper models |
| `chat/` | the chat models, one folder each (and any model folder you put there) |
| `separator/` | the music-removal model |
| `hub/` | the models libraries fetch from Hugging Face by name: VoxCPM2, FunASR, Whisper, MERaLiON-SER, Nemotron 3 Diarization |
| `torch/` | PyTorch's hub cache: the quality scorer's code and checkpoint (UTMOS22, `quality`), fetched by its set-up (Models) |

The studio sets `HF_HUB_CACHE` and `TORCH_HOME` to the last two for itself and everything it starts, so nothing goes to
the shared caches in your home folder; set either yourself and it is kept. Models an earlier version kept elsewhere are
brought in the first time a command runs: the workspace's own folders (`work/speech_mlx`, `work/speech_cuda`,
`work/sep_models`, `work/llm`) are moved, and a model of the list above that is already in `~/.cache/huggingface` or
`~/.cache/torch` is taken over without downloading it again and without touching those caches (on a Mac as a copy that
shares its disk space, elsewhere as a link). Studio uses `.venv`. Named runtimes live in `work/runtimes/` and plugin environments in `work/envs/`.

### My models

Open **Models** or **Settings → My models** to see downloaded files, disk usage and model assignments.
Choose **Add model** to browse available downloads, including the recommended narrator and Director. Search
Hugging Face there to add a model outside the catalog. Select a downloaded model's name to expand its controls.

#### Local chat controls

Studio checks the checkpoint configuration and the available loaders before assigning a folder. A local model may run inside Studio or in its own Python environment. Only an unavailable runtime needs setup.

MLX and PyTorch both support per-folder temperature, top-p, top-k and min-p for free text. Temperature defaults to zero. Raise it to enable sampling. A zero cutoff disables that filter. Structured requests with a JSON schema always use greedy decoding. Reasoning controls appear only for a compatible engine and template. Native tool calling and audio review require separate support.

#### Choose a narrator

Open **Models → Add model → Choose a narrator**. From a source checkout, run `.venv/bin/kakapo models choose` to compare narrators in the terminal. Press Enter at the list to skip. Selecting a model shows its licence before a download begins.

Compare the **memory estimate** with the budget shown for your computer. The **download size** tells you how much data the weights require. Runtime packages take additional space.

| Label | What it means |
| --- | --- |
| **Should fit** | The estimated memory use is within the model budget. Leave room for other models you run at the same time. |
| **Tight on memory** | The estimate is slightly above budget. Close other models or choose a smaller narrator. |
| **Exceeds memory budget** | The model is likely to run out of memory. Try a smaller model first. |
| **Memory unknown** | There isn't enough information to estimate whether the model will fit. |
| **Depends on server** | Check the memory requirements of the server and checkpoint you use. |

#### Reading Hugging Face results

Studio also shows these labels in audio and chat search. **Compatible only** checks whether a runtime supports the model. A supported model may still exceed your memory budget.

For audio, Studio reads public file metadata and small configuration files to estimate the same build it would install. For chat, it adds working memory to the size of the selected weight shards. Neither check downloads weights. Estimates can vary with precision, context length and other running models. Gated audio results and incomplete metadata may have no estimate.

#### Reuse a model you already have

Choose **Models → Add model → Use local files** (or **Use local files or server**). Leave **Use in place** selected. Choose a cached Hugging Face snapshot or select the folder containing the model's config and weights. In a browser, paste the full path on the computer running Kakapo. Examples include `D:\Models\Whisper` on native Windows and `/Volumes/Studio/Whisper` on a Mac. Only use a WSL path like `/mnt/d/Models/Whisper` when the server runs inside WSL.

1. **Check folder** reads local files without contacting Hugging Face. Check the detected task, runtime and memory estimate. If a file is missing, finish downloading that checkpoint outside Kakapo and check again.
2. **Chat** — Choose a role, then **Use this folder**. Kakapo validates the local model before changing the selection. This works with supported chat folders containing a configuration, tokenizer and Safetensors weights. An existing local server remains an option for chat GGUF.
3. **Speech and transcription** — For Transformers VITS and Whisper Safetensors folders, choose **Add to library**. Kakapo reads the files to calculate their hashes. This can take a while on a slow disk. The original folder stays in place. A VITS checkpoint speaks in its own voice.
4. In **My models**, install the runtime if needed, then choose **Test model**. Runtime setup can require a separate internet download. Adding the model leaves existing assignments alone. Choose **Use for narration** for a tested voice or **Use for transcription** for a tested Whisper model. **Restore default transcription** clears only that transcription choice.

Keep the original drive available. A cleanup in another tool can remove a cached snapshot. **Locate folder** reconnects identical files at another location. If timestamps change, **Recheck files** can confirm the contents. For different weights or a changed tokenizer, add a new version. **Remove from Kakapo** forgets an external audio model and keeps its files. Switch any roles using the model before removing it.

**Other audio checkpoints** — Under **Use files for**, select a listed plugin to **Verify and copy** instead. This option checks hashes against Hugging Face online and requires the exact checkpoint for a supported single-repository plugin. Kakapo won't overwrite a partial install or fetch missing weights to complete the import. For Drama 3 on NVIDIA, [connect a local server](#local-speech-server).

**Uninstall** removes managed weights after confirmation. Kakapo protects shared caches and blocks whole-folder removal when it cannot verify ownership of all revisions. For older downloads in a custom models folder, you may need to remove the files yourself. Studio shows the affected roles and keeps
your projects, plugins and runtimes. Wait for running jobs to finish. A removed recommendation is still available
under **Add model**. For chat downloads with a source receipt, **Download again** opens the original repository
for inspection in the Hugging Face search panel.

**Review files** shows interrupted downloads, unreferenced Hugging Face files and caches without a known model.
Check the paths before deleting them, since another tool could use a cached repository. A manually added model
in the Studio chat folder can have unique files. Removing it deletes that whole folder and Studio may have no way
to restore it. Linked or external model folders are read-only here.

### Runtimes

**Settings → Runtimes** offers independent installation and removal of MLX-LM, MLX-VLM, MLX Audio,
Transformers and audio.cpp on supported computers. Runtimes with no build for your computer are not
shown. Where Studio doesn't manage a runtime's versions, it comes with each model that uses it. Select a runtime's
name for more details. **Check for updates**
checks the installed libraries and shared executable. Only verified builds are recommended. **Specialized audio workers**
lists the separate environments used by older audio plugins. These follow the locks shipped with Studio.

Uninstalling a runtime clears its version pins. Projects and downloaded model files stay on disk. Models that used
that runtime may need setup again. Dependencies shared by another installed runtime stay until the last user is
removed. Studio leaves external interpreters and its own application environment alone.

The first download of a model also sets up the Python environment it runs in (with [uv](https://docs.astral.sh/uv/),
using the [shared runtime locks](../src/kakapo/runtime/locks/) or the runtime plugin’s own locks). Downloads resume where they stopped. The ids are the same on
both kinds of machine; each offers the build that runs there.

## What each model does (Mac)

| Id | Model | Needed for | Download | Memory | Licence |
|---|---|---|---|---|---|
| `voxcpm2` | [VoxCPM2](https://github.com/OpenBMB/VoxCPM), MLX ([weights](https://huggingface.co/mlx-community/VoxCPM2-bf16)) | speaking lines (the default on smaller Macs and NVIDIA), using the Director’s wording. Mood control is limited | 5.0 GB | ~8 GB* | Apache-2.0 |
| `drama3` | [Fish Audio Drama 3](https://huggingface.co/fishaudio/drama-3), MLX ([weights](https://huggingface.co/zealerx/drama-3-mlx-4bit): 4-bit experts, 8-bit dense layers and audio tower) | speaking lines (the default on a Mac with 48 GB or more), with the director's words as a style prefix and sounds as point tags; Chinese, English and many other languages | 22.7 GB | 24 GB, 28.8 GB peak | Fish Audio Community License |
| `indextts-2.0` | [IndexTTS 2.0](https://github.com/index-tts/index-tts), MLX ([weights](https://huggingface.co/zealerx/IndexTTS-2-mlx)) | speaking lines, copying the delivery of the director's clip | 6.0 GB | 6.4–7.7 GB | bilibili Model Use License |
| `dots-edit` | [dots.tts.edit](https://github.com/studio-dots-ai/dots.tts), MLX ([weights](https://huggingface.co/zealerx/dots.tts.edit-mlx)) | editing recordings from a note | 5.2 GB | 6.2 GB, 10.2 GB peak | Apache-2.0 |
| `breeze-tts-2` | [Breeze TTS 2](https://huggingface.co/BreezeBlue/Breeze-TTS-2) (BreezeBlue), MLX ([weights](https://huggingface.co/mlx-community/Breeze-TTS-2-mlx), bf16), run by the mlx-audio runtime with its adapter | designing a voice for a character from a description, when none of the bank's voices fits ([ARCHITECTURE.md](ARCHITECTURE.md#designed-voices)) | 7.6 GB | 10.7 GB peak (with Qwen3-ASR in its worker, ~18 GB) | BreezeBlue Research and Non-Commercial License (the weights and what they make) |
| `director-0.8b` | [Kakapo Director 0.8B](https://huggingface.co/zealerx/kakapo-director-0.8b), a Qwen3.5 0.8B fine-tuned on the studio's text steps | the chat model: lines and speakers, casting, directing, edit plans (the one to start with) | 2.2 GB | 1.4 GB, 2.6 GB peak | Apache-2.0 |
| `director-2b` | [Kakapo Director 2B](https://huggingface.co/zealerx/kakapo-director-2b), a Qwen3.5 2B fine-tuned on the same | the chat model, larger: better at naming who speaks, twice as slow | 5.5 GB | 3.5 GB, 4.7 GB peak | Apache-2.0 |
| `asr` | [Qwen3-ASR 1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) with [Qwen3-ForcedAligner 0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B), MLX ([weights](https://huggingface.co/mlx-community/Qwen3-ASR-1.7B-bf16), [aligner](https://huggingface.co/mlx-community/Qwen3-ForcedAligner-0.6B-bf16)), in the VoxCPM2 environment | hearing recordings: the timed sentences of uploaded voices and audiobooks, the words of a project's clips; Chinese, English and 28 other languages | 5.9 GB | 5.2 GB (recogniser); ~7 GB* with the aligner | Apache-2.0 |
| `recognition` | [FunASR](https://github.com/modelscope/FunASR) Paraformer-zh, CAM++ | checking generated lines (it writes what was said, slips included), picking a bank's clean clips, voice prints | 0.9 GB | ~3 GB* | Apache-2.0 |
| `emotion` | [MERaLiON-SER-v1](https://huggingface.co/MERaLiON/MERaLiON-SER-v1) (A*STAR), PyTorch | moods, when building a voice bank from an audiobook or adding a voice | 3.1 GB | 4.3 GB peak | [MERaLiON Public Licence](https://huggingface.co/MERaLiON/MERaLiON-SER-v1/blob/main/MERaLiON-Public-Licence-SER-V1.pdf) (MIT terms, with attribution) |
| `music-removal` | [Mel-Band RoFormer](https://huggingface.co/KimberleyJSN/melbandroformer) (Kimberley Jensen) via [audio-separator](https://github.com/nomadkaraoke/python-audio-separator), its network in MLX | removing music from recordings | 0.9 GB | ~4 GB* | MIT |
| `quality` | [UTMOS22](https://github.com/sarulab-speech/UTMOS22) strong learner (UTokyo SaruLab) as [SpeechMOS](https://github.com/tarepan/SpeechMOS) v1.2.0 re-implements it, PyTorch | scoring how clean each clip sounds: the cleanest clips of a voice, broken designed takes | 0.4 GB | ~1.5 GB* | MIT (code and, by SpeechMOS's account, the converted checkpoint) |
| `diarize` | [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) (NVIDIA), in the VoxCPM2 environment | telling the speakers of a conversation apart, up to 8 per recording | 0.2 GB (0.7 GB for the CUDA build) | ~1 GB* | OpenMDW-1.1 |

Memory is what the model's process holds on the Apple GPU, measured on an M3 Max ([VERIFIED.md](VERIFIED.md)).
\* Estimates, not measured yet.

You also need a chat model for splitting text into lines, casting and directing (below). On top of the models above,
plan for its memory: the studio's small one holds 1.4 GB (2.6 GB at its peak). Everything was built and tested on a 48 GB
M3 Max; 16 GB Macs are untested.

Drama 3 is the largest: 23 GB loaded and 26.5 GB at its peak (with MLX's buffer cache capped at 1 GB), so it and a
large chat model do not fit together in the 33.6 GB the studio budgets on a 48 GB Mac (70% of its memory). Before any model loads, the studio adds up what is loaded (the memory figures
in the tables here) and unloads only what is idle and in the way, the smallest model that alone makes room (else the least recently used first): a large chat
model and Drama 3 would take turns, while the studio's small chat model stays loaded next to either speech model (each loads again when it
is next needed). Its weights,
[zealerx/drama-3-mlx-4bit](https://huggingface.co/zealerx/drama-3-mlx-4bit) (with the licence and a NOTICE of the
changes), are converted from [fishaudio/drama-3](https://huggingface.co/fishaudio/drama-3) with mlx-audio's converter
(`mlx_audio.tts.models.fish_drama3.convert`, `--expert-bits 4 --dense-bits 8 --tower-bits 8`; the audio tower stays
at 8 bits because 4 bits cost it most of its agreement with the full model, per mlx-audio). On NVIDIA, [connect a local SGLang-Omni server](#local-speech-server) to use the original checkpoint.

Breeze TTS 2 only makes voices: it designs one from a description, and the studio keeps it as clips like a recorded
voice, which the speech model in use then speaks from. Its worker runs mlx-audio's port at full precision (bf16, the
codec in float32), about real time on an M3 Max (0.93 s per second of audio); the makers' PyTorch code on the Apple GPU
took 11.7 s for the same take. An 8-bit build matched it on words, quality and voice over 60 takes, and bf16 was kept
([VERIFIED.md](VERIFIED.md)). Designing loads it with Qwen3-ASR (in its worker, to check each take's words) and the
scorers (CAM++, UTMOS, MERaLiON-SER), about 23 GB together, so Drama 3 is unloaded while voices are designed and loads
again for the lines. Its licence allows research and non-commercial use only, of the weights and of what they make:
an audiobook with designed voices falls under it.

To turn a book into audio you need a speech model (`drama3`, `voxcpm2` or `indextts-2.0`), an LLM and, to add voices
from recordings, `asr`, `recognition` and `emotion` (the studio offers to download them when you add the first voice;
with `recognition`, Chinese books' lines are also checked). Add the others for the features they serve.

Three more bundled plugins have no short id and are set up from their row under Models or with
`kakapo plugins setup <id>`: CosyVoice3 0.5B (`funaudiollm.cosyvoice3`, Mac, 2.3 GB at most), which speaks in
projects; DeepFilterNet 3 (`rikorose.deepfilternet3`, Mac, an 8 MB download, on the CPU), which takes noise and hum out
of a recording for **Clean Up a Recording** and leaves a strong room echo mostly as it is (MIT or Apache-2.0); and
Speech service (HTTP) (`generic.http-speech`), which downloads nothing and needs your own service and key.
Every model is a plugin; `kakapo plugins list` shows them all ([PLUGINS.md](PLUGINS.md)).

## The LLM

One chat model does the text work: Split into Lines (who says each line, and its mood), the story summary, the
director, planning an edit from a note, casting, voice cards and tagging a bank's audiobook. The studio runs it in its
own process: there is no server, and nothing else to install.

**Where the model comes from.** Put a compatible model folder in `work/models/chat` or set `KAKAPO_LLM_PATH` to its location. Choose **Use** under **Models**. The catalogue also lists Director entries. Availability and training-data documentation for these checkpoints have not been verified for this preview. A folder is in Hugging Face
format as a fine-tune is saved (`config.json`, `tokenizer.json`, `model.safetensors`), or an MLX conversion on a Mac.

**Choosing between them.** The Models popover lists the folders in `work/models/chat` and those beside the one in use: choose
one there and it loads at the next Split into Lines or Direct. The choice is remembered
(`studio/custom/settings.json`); with none made, the last folder by name is used.

| Where | Runs in | Packages |
|---|---|---|
| a Mac with Apple silicon | [mlx-lm](https://github.com/ml-explore/mlx-lm) | `mlx-lm`, `xgrammar` |
| an NVIDIA GPU, or no GPU | [transformers](https://github.com/huggingface/transformers) on PyTorch: bfloat16 on the GPU, float32 on the CPU | `transformers`, `xgrammar` |

`scripts/install.sh` installs them (the `llm` extra). [xgrammar](https://github.com/mlc-ai/xgrammar), which vLLM also
uses, holds every answer to its step's JSON schema while it is written. On an NVIDIA GPU, transformers runs Qwen3.5's
linear-attention layers with its own PyTorch code unless `flash-linear-attention` and `causal-conv1d` are installed,
which it says are faster; the studio does not need them.

**Director 4B** and **Director 12B** are [local display names](ASSISTANT_MODELS.md#local-director-names).
Their weights are separate from this distribution. The two downloadable models are described below.

**The studio's own models** are fine-tuned from Qwen3.5 on the studio's twelve text steps (Split into Lines, the story
summary, the director's words, sheets and clip choices, planning an edit, casting, voice cards, tagging a bank), on
answers a 27B model gave to the same requests. The catalogue records the model licenses. The training-data history needs separate verification.

| | [Director 0.8B](https://huggingface.co/zealerx/kakapo-director-0.8b) | [Director 2B](https://huggingface.co/zealerx/kakapo-director-2b) |
|---|---|---|
| Download | 2.2 GB | 5.5 GB |
| Memory on a Mac (loaded, peak) | 1.4 GB, 2.6 GB | 3.5 GB, 4.7 GB |
| Answer tokens per second (M3 Max) | about 150 | about 75 |
| A passage: split, directed in words, sheets | 2.2 s, 0.9 s, 4.8 s | 4.4 s, 1.8 s, 9.8 s |
| Who speaks a quoted line, held-out books (the 27B: 80.6%) | 69.8% | 79.5% |

The speaker scores come from the model authors. The [timing and memory checks](VERIFIED.md) used local copies. Check the speakers after splitting a chapter.

Its answers are checked before they are used (`llm.ask`): values are fitted to what the step asks for (a mood or
speaker code matched regardless of case, a number given as text converted, an integer kept in range); a line whose
answer still does not fit falls back on its own (the narrator, or the voice's usual delivery) while the rest of the
passage is used; any other answer is asked again, telling the model what was wrong. A spoken direction not in its
line's language is not used.

**Earlier measurements, for comparison.** Before the studio ran its own model it asked general chat models through LM
Studio. On the same texts and steps (four public-domain texts with 183 quoted lines against hand-checked speakers, and
15 directed lines; M3 Max, 4-bit builds):

| Model | Download (Mac / other) | Needed | Quality for the studio |
|---|---|---|---|
| Qwen3.8 27B | 16.1 / 16.8 GB | about 20 GB | the model it was built with: 110 of 183 quoted lines to the right voice; the reference for the director |
| Qwen3.6 35B-A3B | 20.4 / 21.2 GB | 19.2 GB | 5-6 times faster; names 147 of 183 speakers right but gives only 85 to the right voice; 11 of 15 directed lines plain |
| Qwen3.5 9B | 6.0 / 5.6 GB | 7.0 GB | 57 of 183 speakers right; directs with variety (11 different sheets for 15 lines) and, by ear on one scene of 药 with VoxCPM2, on par with the 27B, though it also directs narration the 27B leaves plain |
| Qwen3.5 4B | 3.1 / 2.7 GB | 4.6 GB | 38 of 183 speakers right; every directed line plain, so Direct changes little |

Measured on an M3 Max with the same texts and steps for all four:
splitting four public-domain texts (183 quoted lines, two Chinese, two English) against hand-checked speakers, and
directing 15 lines of two passages. "Speakers right" counts the name the model wrote; "to the right voice" counts the
voice the studio then picked, which needs the name matched to the voice bank as well. The small models are fast enough
(9B 3.5 s, 4B 2 s per directed line, against 10 s for the 27B) but check the speakers after Split into Lines with them.

"Speakers right" counts the name the model wrote; "to the right voice" counts the voice the studio then picked, which
needs the name matched to the voice bank as well. These models are no longer wired into the studio.

## Swapping models

| To use | Set |
|---|---|
| another speech model in the studio | the Models popover (VoxCPM2, Drama 3 or IndexTTS 2.0); remembered |
| another chat model, or a new version of it | download it under Manage Models…, or put its folder in `work/models/chat`; then choose it in the Models popover |
| other VoxCPM2 weights (e.g. a quantised mlx-community build) | `KAKAPO_VOXCPM_MODEL` |
| another recogniser, diarization model, or any model of a studio step | a plugin of your own for the step ([PLUGINS.md](PLUGINS.md#a-plugin-of-your-own-for-a-step)): `python -m kakapo.services.steps --set asr=<plugin id>` |
| IndexTTS converted from the official checkpoints yourself | `kakapo convert` (needs the index-tts checkout and PyTorch; [USAGE.md](USAGE.md)) |
| weights in another folder | `KAKAPO_SPEECH_WEIGHTS` |

**Adding a speech engine.** A speech model is a plugin: a folder with a `plugin.toml` and a worker that speaks
protocol 1 and serves `speak/1` ([PLUGINS.md](PLUGINS.md)). The worker to copy is a plugin's:
[`plugins/openbmb.voxcpm2/`](../src/kakapo/plugins/openbmb.voxcpm2/) (`worker.py`, the cuda variant's, running OpenBMB's
PyTorch package, with its `lowering.py` and the model code beside them; on a Mac the mlx-audio runtime runs the same
lowering with the folder's `adapter.py`), or the kit's template
(`sdk/template`). The studio finds the plugin in its registry, starts its worker for this computer's variant
and offers it under Models; nothing is added to [`models.py`](../src/kakapo/models.py), which reads the bundled
plugins' manifests.

## Local speech server

On Linux, Windows or WSL2, Kakapo connects to **Fish Audio Drama 3** through SGLang-Omni. Use the NVIDIA checkpoint you already have. The MLX conversion in the table above is for Apple silicon.

If your server is running on this machine, skip to step 3.

1. Install the compiler tools in the [setup guide](USAGE.md#setup). In a **separate environment** follow the [SGLang-Omni instructions for Drama 3](https://sgl-project.github.io/sglang-omni/cookbook/fishaudio_drama3.html), including the Fish Audio dependencies. The [INT4 checkpoint](https://huggingface.co/fishaudio/drama-3-int4) needs about 20.8 GB for engine weights alone. Leave additional VRAM for the cache, preprocessing and vocoder. Check that `nvcc` matches the CUDA version in the server’s PyTorch build. Allow network access on first launch to fetch the audio codec, even with local engine weights.
2. Start the server in the same Linux or WSL2 environment as Kakapo. For a 32 GB card, see the [RTX 5090 example](#drama-3-on-a-32-gb-rtx-5090). Substitute your checkpoint folder below. To download weights instead, use `fishaudio/drama-3-int4` as the model path.

   ```bash
   sgl-omni serve --model-path /path/to/drama-3-int4 --host 127.0.0.1 --port 8000
   ```

3. Open **Models → Add model** and search for **Fish Audio Drama 3**. Enter the port and choose **Connect local server**. Kakapo checks `/health` before saving the port. The check sends no text or recordings. Only connect a server you trust.
4. Under **My models**, choose **Use for narration**. Speech generation sends text and reference clips to `127.0.0.1` on that port. No cloud key or remote project setting is required. Stop the external server yourself to free its GPU memory. Switch to another narrator before using **Disconnect**.

If the server is unavailable, start it again and check `curl -f http://127.0.0.1:8000/health` from the shell running Kakapo. Replace 8000 if needed. A healthy endpoint alone does not establish that the expected model is loaded.

### Drama 3 on a 32 GB RTX 5090

The default server settings ran out of room for the attention cache on our test card. With [SGLang-Omni at a23f168](https://github.com/sgl-project/sglang-omni/tree/a23f168d890cc4d3802e4770669455d109a19ee8), we used this command for step 2. First launch can take several minutes while CUDA kernels compile.

```bash
SGLANG_OMNI_STARTUP_TIMEOUT=1200 sgl-omni serve \
  --model-path fishaudio/drama-3-int4 --host 127.0.0.1 --port 8000 \
  --tts_engine.gpu_memory_fraction 0.73 \
  --preprocessing.total_reserve_bytes 3GiB \
  --preprocessing.factory.reference_encode_graph_max_seconds 0 \
  --tts_engine.factory.max_running_requests 2 \
  --tts_engine.factory.max_new_tokens 512 \
  --vocoder.factory.non_streaming_cuda_graph_max_frames 128
```

This limits each request to 512 generated tokens. Keep lines short to avoid cutting off longer takes. Leave room for the server before loading other models on the same GPU.

## Windows and Linux

The experimental [desktop app](USAGE.md#packaged-previews) for x86-64 Windows and Linux offers the same built-in models on
both, from the same builds. Kakapo decides what to offer from what a build needs, such as an NVIDIA GPU or Apple's MLX.

| What you add | Windows and Linux |
|---|---|
| A built-in model | The same on both. [IndexTTS](OPTIONAL-WORKERS.md) is an optional package for Mac and Linux only. |
| A model from Hugging Face | Any model type Kakapo's runtimes support: Transformers, Diffusers, audio.cpp, faster-whisper and transcribe.cpp. **Compatible only** shows these. |
| Another kind of model | Write a [plugin](PLUGINS.md#quick-start) for it. |
| A model built on Apple's MLX | Needs a Mac. Look for a PyTorch or GGUF version of the same model. |

- **Experimental** marks a build not fully tested on your system. It may be slow or fail. Kakapo picks a tested build first.
- **Without an NVIDIA GPU**, small models such as Kokoro run on the processor. Large ones can too, but slowly.
- **Tested so far:** 18 models on Windows with an NVIDIA Tesla T4. GeForce cards are untested on Windows. [Results](VERIFIED.md#one-set-of-builds-for-linux-and-windows-2026-12-25)

## NVIDIA GPUs

On Linux or Windows (x86-64) with an NVIDIA GPU, the speech and editing models are their makers' own PyTorch code and weights,
not the MLX ports: the official [index-tts](https://github.com/index-tts/index-tts) code with IndexTeam's checkpoints (Linux only),
OpenBMB's [voxcpm](https://github.com/OpenBMB/VoxCPM) package, and the [dots.tts](https://github.com/studio-dots-ai/dots.tts)
runtime. The listening models are the same as on a Mac and run on the GPU through PyTorch. `kakapo models` and the
Models sheet show these builds automatically (`KAKAPO_BACKEND=cuda` forces them; `mlx` forces the Mac ones).

Needs: the NVIDIA driver 580 or newer (the main environment's PyTorch is a CUDA 13 build; the speech, editing and
VoxCPM2 environments use PyTorch 2.8 with CUDA 12.8), a GPU of the RTX 20 series or newer with 12 GB or more (24 GB to keep speech and editing loaded together), and
disk: 6 GB for the main environment, 8 GB for the speech environment (the others share most of its files), plus the
models. The disk sizes are for a source install on Linux.

| Id | Build | Download | VRAM | Speed (RTX 3090) | Licence |
|---|---|---|---|---|---|
| `indextts-2.0` | official code, [IndexTeam/IndexTTS-2](https://huggingface.co/IndexTeam/IndexTTS-2) + helper models | 9.0 GB | 7.9 GB | 1.2–1.3× real time (4 lines) | bilibili Model Use License |
| `voxcpm2` | OpenBMB's voxcpm 2.0.3, [openbmb/VoxCPM2](https://huggingface.co/openbmb/VoxCPM2) | 5.0 GB | 6.3 GB | 1.3× real time (1 line; the first line took 17 s) | Apache-2.0 |
| `dots-edit` | the makers' runtime in bfloat16, [dots-studio/dots.tts.edit](https://huggingface.co/dots-studio/dots.tts.edit) | 5.2 GB | 6.2 GB | 44–51 s per edit of a 5 s line (2 edits, 32 steps) | Apache-2.0 |
| `asr` | [Qwen/Qwen3-ASR-1.7B-hf](https://huggingface.co/Qwen/Qwen3-ASR-1.7B-hf) + [Qwen/Qwen3-ForcedAligner-0.6B-hf](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B-hf) through Transformers 5.24.1, in the VoxCPM2 environment | 5.9 GB | ~7 GB* | not timed (run on a Mac's CPU only) | Apache-2.0 |
| `recognition` | FunASR, as on a Mac | 0.9 GB | 1.9 GB† | 7.6 s for a 4 s clip, loading included | Apache-2.0 |
| `emotion`, `music-removal`, `diarize`, `quality` | as on a Mac | as above | ~3–4 GB* each (`quality` ~1.5 GB*) | not timed | as above |

Measured on 2026-11-29 on a rented RTX 3090 (24 GB, driver 580.178, Ubuntu 22.04), installed from scratch with
`scripts/install.sh` and `kakapo models install`. VRAM is nvidia-smi's peak for the worker's process while it
spoke or edited (2 to 6 lines each: Chinese, English, a mood with slower pace and hold, the energy control, two lines in
one request); PyTorch's own peak was 0.3–0.5 GB lower. Speed is seconds of audio per second of work after the first
line. Every output was transcribed by Whisper large-v3-turbo: 16 of 16 had the intended words (character error rate 0
on 15, 6% on one, a single character). \* Estimates, not measured. † PyTorch's own count; the process adds about 0.4 GB
of CUDA context. The edit times were slower than on an M3 Max (20–24 s); this was a shared community machine and the
cause was not looked into. The full install with every CUDA model, its environments and caches took 56 GB of disk
(9 GB of it Hugging Face's download cache, `~/.cache/huggingface/xet`, which can be deleted). Not checked on the GPU:
music removal, Nemotron 3 Diarization, MERaLiON-SER, the studio's pages themselves, and how the audio sounds (by ear).

Each model runs in its own process and stays loaded until it has been idle a while (speech 30 minutes, editing 10),
so plan for the sum of the ones you use together (speech and editing together: about 14 GB), or lower
`KAKAPO_IDLE_UNLOAD_S`. Any one model in the table above should fit a 12 GB card (the largest measured 7.9 GB), not tested; 8 GB cards are untested and likely too small for IndexTTS. The helper models of IndexTTS
(w2v-BERT 2.0, the MaskGCT semantic codec, CAM++ and BigVGAN, 3.2 GB) are what the official code downloads; 2.0 and
2.5 share one copy. Music removal and some SGLang-Omni dependencies need a compiler. Install it with `sudo apt-get install build-essential` on Ubuntu or `sudo dnf install gcc gcc-c++ make` on Fedora.

What is the same and what differs from a Mac:

- The studio's controls work on both: speed, mood and mood strength, delivery clips, pitch and loudness (the energy
  axis or the trained adapter), hold, VoxCPM2's words. On NVIDIA they are added to the official model as small hooks
  (`vs_indextts/cuda_worker.py`) that compute what the MLX model computes (`vs_indextts/controls.py` is shared).
- The same seed gives different audio on the two builds (different random number generators), so audio is cached per
  build. Several lines in one request are generated one after another; the MLX worker shares the token loop between them.
- Editing: speaker guidance toward the voice's other recordings is in the MLX editor only.
- `KAKAPO_CUDA_HALF=1` runs the IndexTTS GPT in half precision, as the official `use_bf16`/`use_fp16` (less VRAM;
  not judged by ear).
