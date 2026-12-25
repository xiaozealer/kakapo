# Licence facts of the plugin manifests

*This is a reading aid, not legal advice.* It compares what each `plugin.toml` says about its model's licence with
what the publisher's own pages said when they were read on **2026-12-06**. A maintainer checks each row before setting
`verified = true`. Every manifest still says `verified = false`. Three licence links were corrected
after this reading (listed near the end); no licence name or commercial-use fact was changed.
The three music and sound-effect plugins (ACE-Step 1.5, MOSS-SoundEffect 2.0, Stable Audio 3 Small-SFX) were added on
**2026-12-08** and read that day; they too say `verified = false`.

Field meanings are in [LICENSING.md](LICENSING.md). In the tables, "Manifest" is what the manifest said when it was read.
The `acceptance` rows are kept as read; the studio no longer asks for acceptance, so they decide nothing now.

## Summary

| Plugin | Commercial use | Outputs | Biggest catch | Ready? |
|---|---|---|---|---|
| fishaudio.drama3 | conditional: annual revenue under USD 500,000 | yours, but no training other speech models; consent needed for real voices | Products using it must show "Built with Fish Audio". No hosted service. The card's metadata names a different licence and links a missing file | to decide |
| indexteam.indextts2 | conditional: no more than 100M MAU and revenue under a threshold | treated as Derivative Works; no improving other commercial AI models | The binding Chinese text sets revenue at **RMB 100 million**; the English says RMB 1 billion | hold for downstream terms and codec review |
| openbmb.voxcpm2 | yes (Apache-2.0) | unrestricted | none found | ready |
| funaudiollm.cosyvoice3 | yes (Apache-2.0 per card metadata) | unrestricted | The model repo has no LICENSE file and the card says "academic purposes only". The plugin's MODEL_LICENSE gives the Apache-2.0 text and the card's note | read the card |
| breezeblue.breeze-tts2 | no | non-commercial | Self-hosted outputs are non-commercial. Training on outputs and hosting are banned. A NOTICE line is required on distribution | ready |
| dots.tts-edit | yes, if Apache-2.0 applies | unrestricted, if so | The model card says `license: other` and refers to the dots.tts project, whose licence line does not name the edit model | to decide |
| astar.meralion-ser | yes, by reference to MIT | unrestricted | Read from a third-party copy because the publisher's PDF could not be opened. Use is conditional on agreeing to the terms | PDF to read |
| funasr.paraformer-zh | yes (Apache-2.0 per HF) | unrestricted | FunASR's GitHub also has its own custom MODEL_LICENSE (attribution, termination clause) | to decide |
| qwen.qwen3-asr | yes (Apache-2.0) | unrestricted | none found | ready |
| kimberleyjensen.mel-band-roformer | yes (MIT on HF card) | unrestricted | The GitHub repo has no licence. The file the studio fetches comes through audio-separator under another name | one local copy matched, verify other downloads |
| sarulab.utmos22-strong | yes (MIT), as read from SpeechMOS's own files | unrestricted (a score) | Added 2026-12-08 and read only from the copy torch.hub keeps, not from the makers' pages. The checkpoint's MIT rests on one comment in SpeechMOS's hubconf.py; the UTMOS22 repo's LICENSE and the wav2vec 2.0 weights inside the checkpoint were not read | not yet |
| rikorose.deepfilternet3 | yes (MIT or Apache-2.0, at your option) | unrestricted | Added 2026-12-08. The README has named the model weights in its dual licence only since the author's commit of 2026-11-06; before it, and at the tag v0.5.6 the Python package was released from, it said "All code". The weights file is the same at both | ready |
| qwen.qwen3.5-translate | yes (Apache-2.0) | unrestricted (text) | Added 2026-12-08. The weights it downloads on a Mac are LM Studio's 8-bit MLX conversion, whose repo has no LICENSE file of its own (its card says apache-2.0 and names Qwen/Qwen3.5-4B as its base). Training data is not described on the card | ready |
| nvidia.nemotron3-diarization | yes (OpenMDW-1.1) | unrestricted | The manifest URL is the version index, not the 1.1 text | ready (URL fix) |
| kakapo.director-0.8b | yes in manifest, unverified | unrestricted in manifest, unverified | See the training sources below | keep unverified |
| kakapo.director-2b | yes in manifest, unverified | unrestricted in manifest, unverified | See the training sources below | keep unverified |
| acestep.ace-step-1.5 | yes (MIT) | unrestricted | The card's line on using what it makes was read only as a summary. The library's lock carries its web interface and training packages (gradio, lightning), unused by the worker | ready |
| openmoss.moss-soundeffect-2 | yes (Apache-2.0) | unrestricted | The converted mlx-community repo has no LICENSE file of its own (its card says Apache-2.0). The MLX port is a third party's (xocialize), Apache-2.0 | ready |
| stabilityai.stable-audio-3-sfx | conditional: annual revenue under US$1M, after registering with Stability | yours, within the Acceptable Use Policy; never to train a foundational model | Gated. Shows "Powered by Stability AI" and ships the licence and Notice. The T5Gemma text encoder brings the Gemma Terms of Use and its use restrictions. The library's README points at the Community License though its LICENSE file is MIT | to decide |
| generic.http-speech | depends on the service | depends on the service | No model: the facts are the configured service's terms | stays unverified by design |
| sdk/template, sdk/examples/broken, sdk/examples/split-stub | n/a | n/a | No model (`weights = "none"`) | nothing to verify |

---

## fishaudio.drama3: Fish Audio Drama 3

Sources:
- https://huggingface.co/fishaudio/drama-3 (card and API metadata)
- https://huggingface.co/fishaudio/drama-3/blob/main/LICENSE

Both read 2026-12-06.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights (name) | Fish Audio Community License | LICENSE file: "Fish Audio Community License Agreement", Version 1.0 (FACL v1.0); the card body agrees. The card's YAML says `license_name: fish-audio-research-license` with `license_link: LICENSE.md`, and that file does not exist (404) | yes, with the file; the card metadata is inconsistent |
| url | …/drama-3/blob/main/LICENSE | the file that exists | yes |
| commercial_use | conditional | allowed while you and your affiliates have annual revenue under USD 500,000; at the threshold you must notify within 30 days, get a 90-day transition, then need a written licence | yes |
| outputs | conditional | you own the outputs (as far as law allows), and no revenue test applies to them. Outputs may not be used to train or improve other speech, audio or foundation generative models (synthetic-audio detection excepted). Acceptable use bars imitating an identifiable person without consent | yes (`conditional` fits) |
| hosted_service | no | "no license is granted under this Agreement to offer a Hosted Service". Exceptions: your own content, managed production work that delivers only finished audio, and free non-monetised demos | yes |
| acceptance | true | the repo is not gated; the licence binds on use | consistent (studio's choice) |
| other conditions | none recorded | distributed copies must carry the licence and a Notice file. Products or services using the materials must prominently display "Built with Fish Audio". The licence ends automatically on breach of the use restrictions. California law applies | missing from manifest |
| S2 family | (brief asked about an "S2-family licence") | FACL names Drama 3. It covers the S2-Pro codec only for use with Drama 3. The S2-Pro weights are under the separate Fish Audio Research License | n/a |

To decide:
- Add the USD 500,000 revenue cap and the no-hosting rule as named `conditions`, so an attestation has something concrete to attest.
- Decide how the studio shows "Built with Fish Audio". The trigger is a product that uses the materials, so the studio itself is arguably covered.
- Check that the converted repo the plugin downloads (`…/drama-3-mlx-4bit`) carries the LICENSE and a Notice file. I did not open it (see "Could not read").

## indexteam.indextts2: IndexTTS 2.0 (and 2.5)

Sources, all read 2026-12-06:
- https://github.com/index-tts/index-tts/blob/main/LICENSE
- https://github.com/index-tts/index-tts/blob/main/LICENSE_ZH.txt
- https://huggingface.co/IndexTeam/IndexTTS-2: no licence in the card metadata; the repo holds LICENSE.txt and LICENSE_ZH.txt
- https://huggingface.co/IndexTeam/IndexTTS-2.5: `license_name: bilibili-model-license`; its LICENSE is the same agreement and still names "bilibili indextts2"

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights / code_licence | bilibili Model Use License | "bilibili Model Use License Agreement" (Chinese: bilibili模型使用许可协议) | yes |
| url | …/index-tts/blob/main/LICENSE_ZH.txt | exists. It is the governing version: the English text's section 9 says the Chinese version prevails | yes |
| commercial_use | conditional | a royalty-free limited licence. Section 2.2: if you or your affiliates had over 100 million monthly active users last month, or annual revenue over the threshold last year, you need a separate licence at bilibili's discretion. **The threshold is RMB 100 million in the Chinese text (年收入超过1亿人民币) and RMB 1 billion in the English** | yes, but the threshold to attest is the Chinese one |
| outputs | conditional | outputs and works based on them are within "Derivative Work" (1.5). Outputs must comply with law (4.1d). Liability for infringement through outputs is the user's (3.2) | yes |
| hosted_service | conditional | not addressed directly. "Use" includes running and communicating to the public, so the 2.2 thresholds apply. 4.2 bars high-risk deployments | yes |
| train_on_outputs | no | 3.4(c): no using the model or Derivative Works to improve any AI model except itself, its derivatives or non-commercial models | yes |
| acceptance | true | binds on use ("by otherwise using") | yes |
| other | — | 3.4(b): keep copyright notices and a copy of the agreement in every copy. 4.1(a): Derivative Works need the not-endorsed disclaimer (NOTICE has it). PRC law applies | — |

The optional worker exposes IndexTTS 2.0. Its source and its weights are outside the Studio distribution.

**Distribution review pending.** [Section 3.4(a)](https://github.com/index-tts/index-tts/blob/main/LICENSE) requires downstream contractual terms. Check the source port as well as any packaged or hosted version. The [pinned 2.0 loader](https://github.com/index-tts/index-tts/blob/d9e41aac89fd00b3d71497fddb287b7f24613712/indextts/utils/model_download.py#L175) references the [MaskGCT codec](https://huggingface.co/Amphion/MaskGCT) (CC BY-NC 4.0). The separately supplied converter includes a semantic codec. Check the actual component provenance and grants for each conversion before recommending commercial use. The bilibili thresholds alone cannot settle that question.

## openbmb.voxcpm2: VoxCPM2

Sources:
- https://huggingface.co/openbmb/VoxCPM2: `license: apache-2.0`; card: "Apache-2.0 license, free for commercial use"
- https://github.com/OpenBMB/VoxCPM: README says weights and code are Apache-2.0

Both read 2026-12-06. The HF repo has no LICENSE file of its own (404).

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 | yes |
| url | apache.org LICENSE-2.0 | generic Apache text; the publisher states Apache-2.0 | yes |
| commercial_use | yes | yes | yes |
| outputs | unrestricted | no licence terms on outputs. The README forbids impersonation, fraud and disinformation (a usage statement, not a licence term) | yes |
| hosted_service | yes | Apache-2.0 allows it | yes |
| acceptance | false | none needed | yes |

Ready to mark verified.

## funaudiollm.cosyvoice3: Fun-CosyVoice3 0.5B

Sources, all read 2026-12-06:
- https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512: `license: apache-2.0`; no LICENSE file among the repo's files
- https://github.com/FunAudioLLM/CosyVoice: Apache-2.0 LICENSE for the code; the README states no licence for checkpoints
- Downloaded conversions `mlx-community/Fun-CosyVoice3-0.5B-2512-8bit` and `mlx-community/S3TokenizerV3`: no licence field; their base_model is the FunAudioLLM repo

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 (card metadata only) | yes |
| url | *(missing)* | https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512 | add |
| commercial_use | yes | Apache-2.0 allows it. The card's disclaimer says the content is "for academic purposes only" | yes, with a caveat |
| outputs | unrestricted | no terms on outputs | yes |
| acceptance | false | none | yes |
| MODEL_LICENSE file | Apache-2.0 text, citing the card's metadata and its disclaimer (2026-12-08) | — | done |

To decide: whether the "academic purposes only" disclaimer is a usage note or a restriction; I read it as a disclaimer about the demo content.

## breezeblue.breeze-tts2: Breeze TTS 2

Sources:
- https://huggingface.co/BreezeBlue/Breeze-TTS-2: card; `license_name: breezeblue-research-and-non-commercial-license`
- https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/main/LICENSE

Both read 2026-12-06.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | BreezeBlue Research and Non-Commercial License (weights and what they make) | "BreezeBlue Research and Non-Commercial License Agreement", Version 1.1. The card says weights, derivative models and self-hosted outputs are research and non-commercial only | yes |
| url | …/Breeze-TTS-2/blob/main/LICENSE | exists | yes |
| commercial_use | no | section 3: "No Commercial Purpose is permitted under this Agreement" | yes |
| outputs | non-commercial | you own lawful outputs (7.3), but commercial use of them needs a separate licence. Only outputs made through BreezeBlue's own hosted service may be used commercially | yes |
| hosted_service | no | 1.7(b) defines hosting through an API, SaaS or website as a Commercial Purpose | yes |
| train_on_outputs | *(not set)* | 5(b): no training, fine-tuning or distilling non-BreezeBlue generative models on outputs | could add `no` |
| acceptance | true | — | yes |
| other | — | 4(c): distributions carry a NOTICE stating the licence. 4(d): derivatives must say "Derived from Breeze TTS 2 by BreezeBlue" | — |

Ready to mark verified. Optionally add `train_on_outputs = "no"`.

## dots.tts-edit: dots.tts.edit

Sources:
- https://huggingface.co/dots-studio/dots.tts.edit: `license: other`. Its License section only points to the repo metadata and the dots.tts project; no LICENSE file in the repo
- https://github.com/studio-dots-ai/dots.tts: Apache-2.0 LICENSE. README: "dots.tts code and released checkpoints are licensed under Apache-2.0." The backbone is initialised from Qwen2.5-1.5B-Base (Apache-2.0)

Both read 2026-12-06.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | the edit model's card says `other`; the project README says released checkpoints are Apache-2.0 without naming the edit model | probably, not certain |
| url | apache.org LICENSE-2.0 | the dots.tts LICENSE would be the publisher's own | — |
| commercial_use / outputs / hosted_service | yes / unrestricted / yes | follow from Apache-2.0, if it applies | conditional on the above |
| acceptance | false | — | yes |

To decide: whether the dots.tts README's "released checkpoints" covers dots.tts.edit despite the card's `other`. The safest route is to ask the publisher or wait for the card to change. If accepted, point `url` at https://github.com/studio-dots-ai/dots.tts/blob/main/LICENSE.

## astar.meralion-ser: MERaLiON-SER-v1

Sources:
- https://huggingface.co/MERaLiON/MERaLiON-SER-v1: `license_name: meralion-public-license`, linking `MERaLiON-Public-Licence-SER-V1.pdf`; not gated
- The PDF itself redirected to a CDN that could not be fetched. The text was read instead from the scancode licence database's copy: https://scancode-licensedb.aboutcode.org/meralion-pl-2025.LICENSE (category "Permissive", owner A*STAR I²R)

Both read 2026-12-06.

| Field | Manifest | Source (third-party copy) | Agree? |
|---|---|---|---|
| weights | MERaLiON Public Licence (MIT terms, with attribution) | "MERaLiON Public Licence". Under "MERaLiON-SER-v1" it names "The MIT License" with a link, then adds terms of use | yes |
| url | …/MERaLiON-Public-Licence-SER-V1.pdf | the card's licence link (as `resolve/`; the manifest's `blob/` is fine) | yes |
| commercial_use | yes | not stated in words; follows from the MIT reference | inferred |
| outputs | unrestricted | no terms on outputs; a disclaimer that it is not safety-aligned | yes |
| acceptance | false | "Your use of the Software is conditional on your agreement to these terms" | may want `true` |
| other | — | distributing it or derivatives requires keeping the creators' identity and a copyright notice, a warranty disclaimer, marking changes, and stating or linking the terms. Derivatives also require indemnifying the creators | — |

To do: open the PDF on the model page and confirms it matches the copy above. Then decide `acceptance`.

## funasr.paraformer-zh: Paraformer-zh and CAM++

Sources, all read 2026-12-06:
- https://huggingface.co/funasr/paraformer-zh: `license: apache-2.0`; the card body says nothing more
- https://huggingface.co/funasr/campplus: `license: apache-2.0`
- https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE: "FunASR Model Open Source License Agreement" v1.1. It requires attribution and keeping model names. It ends the licence automatically on breach, including "unjustified denigration". It does not mention commercial use

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 on both HF repos the plugin downloads | yes |
| url | apache.org LICENSE-2.0 | — | yes |
| commercial_use | yes | yes under Apache-2.0 | yes |
| outputs | unrestricted | — | yes |
| acceptance | false | — | yes |

To decide: whether FunASR's own MODEL_LICENSE also applies to these weights. The HF repos say Apache-2.0 and do not mention it. If the HF metadata is accepted as governing, this is ready to mark verified.

## qwen.qwen3-asr: Qwen3-ASR 1.7B and Qwen3-ForcedAligner 0.6B

Sources (read 2026-12-06) are the HF repos below. All say `license: apache-2.0` and none is gated:
- `Qwen/Qwen3-ASR-1.7B`
- `Qwen/Qwen3-ASR-1.7B-hf`
- `Qwen/Qwen3-ForcedAligner-0.6B`

The mlx-community conversions inherit this licence.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 | yes |
| commercial_use / outputs | yes / unrestricted | yes / no terms | yes |
| acceptance | false | — | yes |

Ready to mark verified.

## kimberleyjensen.mel-band-roformer: Mel-Band RoFormer (vocals)

Sources, all read 2026-12-06:
- https://github.com/KimberleyJensen/Mel-Band-Roformer-Vocal-Model: **no LICENSE file and no licence statement**. The README points to the weights on HF
- https://huggingface.co/KimberleyJSN/melbandroformer: `license: mit`; holds `MelBandRoformer.ckpt`
- audio-separator's model list names `vocals_mel_band_roformer.ckpt` "MelBand Roformer | Vocals by Kimberley Jensen", without a source URL

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | MIT | MIT (HF card) | yes |
| url | opensource.org MIT | publisher's statement is the HF card | better: https://huggingface.co/KimberleyJSN/melbandroformer |
| homepage | GitHub repo (no licence) | — | fine as homepage |
| commercial_use / outputs | yes / unrestricted | MIT | yes |
| acceptance | false | — | yes |

A local copy of `vocals_mel_band_roformer.ckpt` matched the publisher’s [MelBandRoformer.ckpt](https://huggingface.co/KimberleyJSN/melbandroformer/blob/main/MelBandRoformer.ckpt) by SHA-256 (`87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e`, 913,106,900 bytes). The [card](https://huggingface.co/KimberleyJSN/melbandroformer) lists MIT. Compare the hash again if the download changes. This evidence covers that checkpoint only.

## sarulab.utmos22-strong: UTMOS22 strong learner (quality score)

Added 2026-12-08, after the reading above, by the builder that made the plugin, with no network. Sources: the files
`torch.hub.load("tarepan/SpeechMOS:v1.2.0", "utmos22_strong")` had left in the studio's hub cache on the machine where it was read
(`work/models/torch/hub/tarepan_SpeechMOS_v1.2.0/`: LICENSE, hubconf.py, README.md, pyproject.toml). The makers' pages
were not read.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| code (SpeechMOS, what runs) | not a manifest field; homepage github.com/tarepan/SpeechMOS | LICENSE: MIT, "Copyright (c) 2023 tarepan" | yes |
| weights (name) | MIT | hubconf.py: the checkpoint `utmos22_strong_step7459_v1.pt` is converted from the official sarulab-speech/UTMOS22 strong learner checkpoint, which it names as MIT, copyright 2022 the Saruwatari & Koyama laboratory (The University of Tokyo), linking that repo's LICENSE | yes, on SpeechMOS's word |
| url | github.com/sarulab-speech/UTMOS22/blob/master/LICENSE | the link hubconf.py gives | not opened |
| commercial_use | yes | MIT, if it applies | yes, if so |
| outputs | unrestricted | the output is a number | yes |
| where the weights come from | `source = "url"`, `store = "torch_hub"`: the code archive (v1.2.0 tag) and the checkpoint (v1.0.0 release file) by address and SHA-256, fetched by set-up into PyTorch's hub cache | hubconf.py: a GitHub release file of tarepan/SpeechMOS (v1.0.0), which torch.hub fetches | consistent (PLUGINS.md, "The studio's own steps") |

To check: the UTMOS22 repo's LICENSE (that it covers the strong learner's checkpoint), and the licence of the wav2vec 2.0
base weights the strong learner was fine-tuned from (fairseq's), which the checkpoint contains.

## rikorose.deepfilternet3: DeepFilterNet 3 (Clean Up a Recording)

Added 2026-12-08, after the reading above, by the builder that made the plugin. Sources, all read 2026-12-08 on the
publisher's own GitHub repository (Hendrik Schröter, `Rikorose/DeepFilterNet`) and on PyPI:
- https://github.com/Rikorose/DeepFilterNet (README, "License"), at the head of `main`, commit `7b14b895` of
  2026-11-06 by Hendrik Schröter, "Update license section to include model weights": "All code and model weights in
  this repository are dual-licensed under either: MIT License ... Apache License, Version 2.0 ... at your option."
- The same README at the tag `v0.5.6` (commit `978576aa`, 2023-08-31): "All code in this repository is dual-licensed
  under either" the same two licences. The weights were not named until the 2026-11-06 commit.
- https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE-MIT ("The MIT License (MIT)", "Copyright (c) 2021
  Hendrik Schröter") and LICENSE-APACHE (Apache License 2.0, "Copyright 2021 Hendrik Schröter"); both the same files
  (same git blobs) at `v0.5.6` and at `7b14b895`. Copied into the plugin's `MODEL_LICENSE`.
- `models/DeepFilterNet3.zip` (7,986,207 bytes) is the same git blob (`ea53bac0`) at `v0.5.6` and at `7b14b895`; the
  manifest fetches it from `7b14b895`, whose README covers the weights.
- https://pypi.org/project/deepfilternet/: 0.5.6 (2023-08-31), "MIT License". https://pypi.org/project/deepfilterlib/
  (the Rust extension, 0.5.6): no licence field in its metadata; its source is the `libDF` folder of the same
  repository, under the same README sentence.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| code (the worker) | `code_licence = "Apache-2.0"` | written for Kakapo; imports `deepfilternet` (MIT) | yes |
| weights | `MIT OR Apache-2.0` | README since 2026-11-06: code and weights dual-licensed MIT / Apache-2.0 | yes |
| url | https://github.com/Rikorose/DeepFilterNet#license | the README section quoted above | yes |
| text | `MODEL_LICENSE`: both licence files, with the README sentence and the commits read | LICENSE-MIT, LICENSE-APACHE | yes |
| commercial_use / outputs | yes / unrestricted | MIT and Apache-2.0 place no limit on use or on what the model makes | yes |
| verified | false | — | the owner decides |

To weigh: the weights were published in 2022–2023 while the README named only the code; the author's 2026-11-06 commit
states they are under the same licences, and the file has not changed since. The model card of the paper and the
training data (DNS Challenge and others) were not read.

## qwen.qwen3.5-translate: Qwen3.5 4B (translate/1)

Added 2026-12-08, after the reading above, by the builder that made the plugin. Sources, all read 2026-12-08 at the
revisions the manifest pins:
- https://huggingface.co/Qwen/Qwen3.5-4B (revision 851bf6e8): the card's metadata says `license: apache-2.0` with
  `license_link: https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/LICENSE`; the repo has that LICENSE file, the Apache
  License 2.0 with "Copyright 2026 Alibaba Cloud" in its appendix; the repo is not gated. Its base model is
  Qwen/Qwen3.5-4B-Base. The card states no terms on outputs and no use restrictions beyond the licence.
- https://huggingface.co/lmstudio-community/Qwen3.5-4B-MLX-8bit (revision 59098e5f), what the mlx variant downloads: the
  card says `license: apache-2.0`, the same `license_link`, `base_model: Qwen/Qwen3.5-4B`, and that it is an 8-bit MLX
  quantization made by the LM Studio team with mlx-vlm. No LICENSE file in the repo; not gated.
- The plugin's `MODEL_LICENSE` is the Qwen repo's LICENSE file as fetched at that revision, unchanged.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 (card metadata and LICENSE file) | yes |
| url | https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/LICENSE | the card's license_link | yes |
| commercial_use | yes | Apache-2.0 allows it | yes |
| outputs | unrestricted | no terms on outputs | yes |
| mlx weights | lmstudio-community/Qwen3.5-4B-MLX-8bit | a conversion of the Apache-2.0 weights; Apache-2.0 lets a converted copy be redistributed with the licence | consistent; the repo omits the LICENSE file Apache §4 asks a redistributor to give, which the plugin's MODEL_LICENSE supplies to the user |

Why not a dedicated translation model (cards and licence files read 2026-12-08): NLLB-200
(facebook/nllb-200-distilled-600M) and SeamlessM4T v2 (facebook/seamless-m4t-v2-large) say `cc-by-nc-4.0`, which is
non-commercial; Hunyuan-MT-7B's License.txt "does not apply in the European Union, United Kingdom and South Korea" and
needs a separate licence above 100 million monthly users. MADLAD-400 (google/madlad400-3b-mt, `apache-2.0`) was passed
over for fit, not licence: it translates a sentence at a time, with no way to give it the lines around one or a length
to keep to.

To check: nothing further was found. The card does not describe the training data, as is usual for the Qwen models.

## nvidia.nemotron3-diarization: Nemotron 3 Diarization

Sources:
- https://huggingface.co/nvidia/Nemotron-3-Diarization: `license: openmdw-1.1`. The card says the model is governed by OpenMDW 1.1 (linking https://openmdw.ai/license/1-1/) and is "ready for commercial or non-commercial use"
- OpenMDW-1.1 text: https://raw.githubusercontent.com/OpenMDW/OpenMDW/refs/heads/main/1.1/LICENSE.OpenMDW-1.1

Both read 2026-12-06.

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | OpenMDW-1.1 (commercial use allowed) | OpenMDW License Agreement 1.1 | yes |
| url | https://openmdw.ai/license/ | that page only lists versions 1.1 and 1.0; the card links …/license/1-1/ | correct to the 1.1 URL |
| commercial_use | yes | grants dealing "without restriction" | yes |
| outputs | unrestricted | the licence imposes no restrictions or obligations on outputs | yes |
| acceptance | false | none | yes |
| other | — | distributions keep the agreement and notices. Rights end if you sue claiming the materials infringe | — |

Ready to mark verified after the URL correction. The mlx-community conversion inherits this licence.

## kakapo.director-0.8b and kakapo.director-2b: the studio's own chat models

The [0.8B card](https://huggingface.co/zealerx/kakapo-director-0.8b#training)
and [2B card](https://huggingface.co/zealerx/kakapo-director-2b#training) both list Apache-2.0.
They identify the respective Qwen3.5 base models and name [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B)
as the teacher. These are separate downloads. Kakapo ships the workers without model weights or training data.

Both cards describe fiction in English and Chinese, annotated dialogue and audiobook excerpts.
The [Project Dialogism Novel Corpus](https://github.com/Priya22/project-dialogism-novel-corpus#license)
lists CC BY 4.0 and provides citation instructions. The exact corpus version, the Chinese annotation
datasets and the source records for the audiobook excerpts remain to be confirmed.

Keep both manifests at `verified = false`. Before making claims about commercial use, check the training
records against the published descriptions and document the sources, permissions and attribution for each.
This review concerns the downloadable 0.8B and 2B models. The local Director 4B and 12B display names
are described in [Assistant models](ASSISTANT_MODELS.md#local-director-names).

## acestep.ace-step-1.5: ACE-Step 1.5 (turbo)

Sources, read 2026-12-08:
- https://huggingface.co/api/models/ACE-Music/Ace-Step1.5 (`license: mit`, not gated; the org `ACE-Step` on Hugging
  Face now redirects to `ACE-Music`) and its model card
- https://github.com/ACE-Step/ACE-Step-1.5/blob/main/LICENSE (MIT, "ACEStep" 2026) and its `pyproject.toml`
  (`license = {text = "MIT"}`)
- the text encoder inside the repo, Qwen3-Embedding-0.6B: Apache-2.0 on its own card

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | MIT | MIT on every part of the repo (DiT turbo, VAE, 5 Hz LM 1.7B); the text encoder is Apache-2.0 | yes |
| code (`ace-step`, in the lock at commit ca1e85f) | — | MIT | n/a |
| commercial_use / outputs | yes / unrestricted | MIT has no terms on outputs; the card says generated music may be used commercially (read as a summary, not word for word) | yes |
| gated | false | not gated | yes |

Ready to mark verified. The lock also installs what the library declares (gradio 6.2.0, lightning, tensorboard,
modelscope, peft and others), which the worker never imports; all permissive but frozendict (LGPL-3.0) and the
MPL-2.0 packages listed below.

## openmoss.moss-soundeffect-2: MOSS-SoundEffect v2.0

Sources, read 2026-12-08:
- https://huggingface.co/OpenMOSS-Team/MOSS-SoundEffect-v2.0 (card: `license: apache-2.0`, not gated)
- https://github.com/OpenMOSS/MOSS-TTS (LICENSE: Apache-2.0; `moss_soundeffect_v2/pyproject.toml`: Apache-2.0)
- https://huggingface.co/api/models/mlx-community/MOSS-SoundEffect-v2.0-bf16 (`license: apache-2.0`, not gated; no
  LICENSE file in the repo), the weights the plugin downloads
- https://github.com/xocialize/moss-soundeffect-mlx (LICENSE: Apache-2.0), the MLX port, in the lock at commit 4e8e3e3
- the text encoder inside the repo, Qwen/Qwen3-1.7B: Apache-2.0 on its own card

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Apache-2.0 | Apache-2.0 (upstream and conversion); the text encoder and DAC VAE come in the same repo under it | yes |
| commercial_use / outputs | yes / unrestricted | Apache-2.0; neither page has terms on what it makes | yes |
| gated | false | not gated | yes |

Ready to mark verified. The v1 repo (OpenMOSS-Team/MOSS-SoundEffect, an 8B model) is a different model, not used.

## stabilityai.stable-audio-3-sfx: Stable Audio 3 Small-SFX

Sources, read 2026-12-08:
- https://huggingface.co/stabilityai/stable-audio-3-small-sfx: gated (agreed automatically once asked), so its files
  were not opened; the same licence files were read from the ungated
  https://huggingface.co/stabilityai/stable-audio-3-small-sfx-base (LICENSE.md, LICENSE_GEMMA.md, NOTICE)
- https://stability.ai/community-license-agreement (Stability AI Community License, dated July 5, 2024)
- https://github.com/Stability-AI/stable-audio-3: LICENSE is MIT (Stability AI, 2026), while the README says to
  refer to the Community License; the library is in the lock at commit 4007b6f

| Field | Manifest | Source | Agree? |
|---|---|---|---|
| weights | Stability AI Community License | the same; the T5Gemma text encoder (t5gemma-b-b-ul2) in the repo is under the Gemma Terms of Use | yes |
| commercial_use | conditional | free for research, non-commercial and commercial use while annual revenue is under US$1M, and commercial users must register with Stability; above it, an Enterprise licence. The licence is revocable | yes |
| outputs | conditional | the user owns the outputs, within the Acceptable Use Policy; outputs may not be used to create or improve a foundational generative AI model. Google claims no rights in the text encoder's outputs | yes |
| hosted_service | conditional | within the same revenue cap | yes |
| train_on_outputs | no | no training of foundational models on outputs | yes |
| conditions | four sentences | registration and the cap; keep the licence and Notice and show "Powered by Stability AI" when sharing; no training of foundational models; the Gemma use restrictions passed on to users | yes |
| files | LICENSE.md, NOTICE, LICENSE_GEMMA.md | the three files in the repo | yes |
| gated | true | gated (auto) | yes |

To decide: whether the studio itself, as "an integrated end user product", must show "Powered by Stability AI" when
the model is set up (section III of the licence does not reach a recipient of such a product, but the attribution
duty of the distributor stands); and whether the library's own code is MIT (its LICENSE) or under the Community
License (its README). Neither changes the manifest's `conditional`.

## Music and sound-effect models not bundled

Read 2026-12-08, for the choice of the three above; none is a plugin.

| Model | Weights | Commercial use | Why not |
|---|---|---|---|
| ACE-Step 1.5 XL (4B) | MIT | yes | 20 GB; the turbo model is the default of the library |
| ACE-Step v1 3.5B | Apache-2.0 | yes | the older model; its umt5-base encoder's licence was not confirmed |
| YuE v1 (m-a-p) | Apache-2.0 | yes | about 18 GB per language set; Mac support not stated |
| YuE2-3B | CC BY-NC 4.0 with a creator permission | conditional (companies need a licence) | Linux and a 24 GB NVIDIA GPU; Apple silicon "experimental" |
| HeartMuLa-oss-3B | Apache-2.0 | yes | on a Mac only through a community Swift port |
| Stable Audio 3 small-music | Stability AI Community License + Gemma | conditional | no sung words; English only |
| Stable Audio Open 1.0 / Small | Stability AI Community License | conditional | superseded by Stable Audio 3 |
| MusicGen | CC BY-NC 4.0 | no | non-commercial |
| AudioGen medium | CC BY-NC 4.0 | no | non-commercial |
| TangoFlux | non-commercial, research only (also under the Stability Community License and WavCaps' academic terms) | no | non-commercial |
| MMAudio | CC BY-NC 4.0 (checkpoints); code MIT | no | non-commercial; made for video-to-audio |
| AudioLDM 2 | CC BY-NC-SA 4.0 | no | non-commercial |
| Dasheng-AudioGen (Xiaomi) | Apache-2.0 | yes | 16 kHz; Mac support not stated |

## generic.http-speech: speech service over HTTP

No model and no weights. The manifest records `conditional` on "the terms of the service you configure", and its
MODEL_LICENSE says the same. There is nothing to read. It is meant to stay `verified = false`, as `docs/LICENSING.md`
explains.

## sdk/template, sdk/examples/broken, sdk/examples/split-stub

Examples with `weights = "none"` and no model, so there is nothing to verify. The template's MODEL_LICENSE explains
what a real plugin puts there.

---

## Manifest corrections made after this reading

| File | Field | Was | Now | Source |
|---|---|---|---|---|
| src/kakapo/plugins/nvidia.nemotron3-diarization/plugin.toml | `[licence] url` | `https://openmdw.ai/license/` | `https://openmdw.ai/license/1-1/` | model card's licence link, https://huggingface.co/nvidia/Nemotron-3-Diarization |
| src/kakapo/plugins/funaudiollm.cosyvoice3/plugin.toml | `[licence] url` | *(absent)* | `https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512` | card metadata `license: apache-2.0` |
| src/kakapo/plugins/kimberleyjensen.mel-band-roformer/plugin.toml | `[licence] url` | `https://opensource.org/license/mit` | `https://huggingface.co/KimberleyJSN/melbandroformer` | the publisher's MIT statement is on that card |

Suggested additions, which are not corrections and were not made:
- **Drama 3:** `conditions` naming the USD 500,000 annual-revenue cap, no hosted service, and "Built with Fish Audio".
- **IndexTTS 2.0:** `conditions` naming 100M MAU and RMB 100 million annual revenue (the Chinese text).
- **Breeze TTS 2:** `train_on_outputs = "no"`.
- **MERaLiON-SER:** possibly `acceptance = true`.

No licence name was wrong, and commercial use was never stated the wrong way round.

---

## Python packages that are not permissive

Taken from the package metadata of an installed environment where the package was installed, otherwise from PyPI's
JSON metadata (latest release), on 2026-12-06. The list covers `pyproject.toml`, `requirements/*.txt`,
`src/kakapo/plugins/*/locks/*.txt` and the then-local IndexTTS package metadata. Nothing was installed.

| Package | Licence (metadata) | Pulled in by |
|---|---|---|
| mobi | GPL-3.0-only | `books` extra (already in NOTICE) |
| praat-parselmouth | GPLv3+ | runtime/locks/voxcpm-mlx.txt |
| distance | GPL (classifier; licence field "UNKNOWN") | runtime/locks/speech-cuda.txt |
| [diffq](https://github.com/facebookresearch/diffq#license) | **Creative Commons Attribution-NonCommercial 4.0** | Excluded from new separation environments. The MDXC path uses audio-separator 0.48.0 installed with `--no-deps` after the other pins. Package checks can report the intentionally missing requirement. Recheck on upgrades and rebuild old environments separately. |
| frozendict | LGPL-3.0-only | acestep.ace-step-1.5 lock (2026-12-08) |
| soxr | LGPL-2.1-or-later | most environments (speech, pipeline, separate, studio, dots, voxcpm-cuda, many locks) |
| pyphen | GPL-2.0+ OR LGPL-2.1+ OR MPL-1.1 (choose one) | requirements/indextts-*.txt; indextts2 cuda lock |
| nvidia-* CUDA wheels (cublas, cuda-runtime, cudnn, cufft, curand, cusolver, cusparse, cusparselt, nvjitlink, nvtx, cufile, nccl, nvshmem, cuda-toolkit) | NVIDIA proprietary (LicenseRef-NVIDIA-Proprietary or empty) | the linux/cuda requirement and lock files (pulled by torch) |
| [uv](https://github.com/astral-sh/uv) 0.13.10 | MIT OR Apache-2.0 | the desktop app: its executable ships beside the bundled Python and sets up models |
| msvc-runtime (Microsoft Visual C++ runtime DLLs) | proprietary (Microsoft; PyPI's licence field says "Proprietary") | the preview Windows locks of kakapo.transformers, kakapo.diffusers, kakapo.faster-whisper, kakapo.transcribe-cpp and kakapo.audio-cpp: downloaded at set-up, not shipped with Kakapo; terms not read further |
| certifi, tqdm | MPL-2.0 (tqdm: MPL-2.0 AND MIT), weak copyleft | almost every environment |
| orjson | MPL-2.0 AND (Apache-2.0 OR MIT) | acestep.ace-step-1.5 lock (via gradio); read 2026-12-08 |
| kakapo-indextts (optional external worker) | bilibili Model Use License Agreement (classifier "Other/Proprietary") | speech environment |

These have no licence in their metadata, so check them by hand:
- kaldiio 2.18.1
- pyannote-core 6.1.0, pyannote-database 6.2.0, pyannote-metrics 4.2.0
- tojyutping 3.2.0
- torchcodec 1.0.0 (also in the acestep.ace-step-1.5 lock)
- torchao 0.16.0 (acestep.ace-step-1.5 lock, 2026-12-08)
- wetextprocessing 1.3.0

Their projects are commonly Apache, MIT or BSD, but the metadata does not say so.

---

## NOTICE

NOTICE carries the entries these licences ask for: "Built with Fish Audio" for Drama 3, Breeze TTS 2's licence line,
the models with their licences (CosyVoice3, MERaLiON-SER, CAM++, the directors' Qwen3.5 base, Nemotron 3 Diarization
under OpenMDW-1.1, ACE-Step 1.5, MOSS-SoundEffect 2.0, and Stable Audio 3 Small-SFX with "Powered by
Stability AI") and the packages under GPL, LGPL or CC BY-NC.
