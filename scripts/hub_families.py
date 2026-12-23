"""Write the mlx-audio runtime's families.toml (src/kakapo/plugins/kakapo.mlx-audio/): what each family of
model in an installed mlx-audio takes, one table per kind of work the runtime does ([speak.<family>] for its speech
models, mlx_audio/tts; [transcribe.<family>] for its transcription models, mlx_audio/stt), read from its source with
nothing imported, so the studio can say of a Hugging Face repo whether it runs here and write its manifest before
anything is downloaded (kakapo/hub).

    python scripts/hub_families.py <site-packages of an environment with mlx-audio>

The families and their other names are mlx-audio's own (mlx_audio/registry.py: the folders of each kind and its
MODEL_REMAPPING), as are the generic names a repository's name never stands for (`ambiguous`: "llama", "qwen3").
Per family: the parameters of its Model.generate the studio's worker uses (speak: ref_audio -> clone, ref_text, voice,
instruct, lang_code -> lang, speed; transcribe: language -> lang, word_timestamps -> words) and `missing`, the modules
its files import at their top that the environment does not have (convert.py aside: it is for converting weights).
EXTRA below is written by hand: packages set-up adds for a family, the family's own language codes, how its voices are
named, the config.json keys that mark a family whose config names none (as mlx-audio's model_type_from_config finds
them), which families were run with the studio, ORIGINALS: the families whose original
repositories it loads as published, by their library on Hugging Face, and CONVERTS: those whose original repositories
it runs once set-up converted their weights (the runtime's convert.py). A family with `requires` runs only once the
runtime has a lock for it: hub.compile_lock(<runtime folder>, family, requires) writes locks/<family>.txt, to be named
in the manifest's [runtime.locks]; so does a conversion, under its converter's name, with the family's packages and
its own."""
from __future__ import annotations

import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "kakapo.mlx-audio" / "families.toml"
EXTRA = {
    # misaki's English G2P (spaCy's small English model, from spaCy's own releases: misaki would download it on first
    # use, and an environment uv makes has no pip to do it with) and espeak-ng for words it does not know; not
    # misaki[en], which also pulls spacy-curated-transformers and with it PyTorch, which the small model does not use
    "kokoro": {"requires": ["misaki==0.9.4", "num2words", "spacy", "phonemizer-fork", "espeakng-loader",
                            "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"],
               "langs": {"en": "a"}, "default_voice": "af_heart", "voices": "voices/*.safetensors",
               # its voices are named <language><gender>_<name> (af_heart: American English, female; bm_george)
               "voice_langs": {"a": "en", "b": "en", "e": "es", "f": "fr", "h": "hi", "i": "it", "j": "ja", "p": "pt", "z": "zh"},
               "voice_genders": {"f": "female", "m": "male"}, "voice_accents": {"a": "American", "b": "British"},
               "sample_rate": 24000, "tried": True},
    "voxcpm2": {"sample_rate": 48000, "tried": True},
    # a config.json that names no model_type: the keys mlx-audio recognises the family by (registry.model_type_from_config)
    "pocket_tts": {"config_keys": ["flow_lm", "mimi"]},
    "fluid_speech": {"config_keys": ["fluid_speech"]},
}
# the families whose original repositories (not mlx-community's conversions) mlx-audio loads as published, by the
# library Hugging Face names for them ("" for none): its loader run on each repo's config.json and weight headers,
# nothing downloaded (2026-12-10; the note runtime-set-cover.md). Another library's layout of the same family is not
# among them (Qwen3-ASR's -hf repos are transformers', whose weights are named otherwise), nor a family where some of
# its originals failed (granite_speech 3.3: LoRA weights; whisper: CrisperWhisper's extra weights)
ORIGINALS = {
    ("speak", "qwen3_tts"): ["", "qwen-tts"], ("speak", "moss_tts"): ["", "transformers"],
    ("speak", "omnivoice"): ["omnivoice"], ("speak", "vibevoice"): ["", "transformers"],
    ("speak", "higgs_audio_v3"): ["transformers"], ("speak", "fish_qwen3_omni"): [""], ("speak", "breeze_tts"): ["transformers"],
    ("transcribe", "qwen3_asr"): [""], ("transcribe", "parakeet"): ["", "transformers"],
    ("transcribe", "vibevoice_asr"): ["transformers"], ("transcribe", "cohere_asr"): ["transformers"],
}
# the families whose original repositories run once set-up converted their weights with the runtime's convert.py, which
# uses mlx-audio 0.6.10's own converter or sanitize code (mlx_audio/tts/models/<family>): `converter`, its name there and
# the name of its lock in [runtime.locks]; a repo is such an original when Hugging Face names one of `libraries` for it
# ("" for none), it has a file of each of `files`, and its config.json names the family or has each of `config`; `only`,
# the files downloaded (the repo's others are other copies, samples or code); `voices`, the voices it names before they
# are converted; `requires`, what converting needs besides the family's packages (the note runtime-set-cover.md, 1a)
CONVERTS = {
    # hexgrad/Kokoro-82M (and v1.1-zh): kokoro-v1_0.pth, the five parts' state dicts, and voices/*.pt; kokoro.py's
    # sanitize maps the PyTorch names, and its pipeline reads voices/<name>.safetensors
    ("speak", "kokoro"): {"converter": "kokoro-torch", "libraries": [""], "files": ["*.pth", "voices/*.pt"],
                          "config": ["istftnet", "plbert"], "only": ["config.json", "*.pth", "voices/*.pt"],
                          "voices": "voices/*.pt", "requires": ["torch"]},
    # ResembleAI/chatterbox: no config.json, and PyTorch's safetensors of its three parts (with other variants beside
    # them); chatterbox/scripts/convert.py writes the English model as mlx-community's Chatterbox-TTS-fp16 is
    ("speak", "chatterbox"): {"converter": "chatterbox-torch", "libraries": ["chatterbox"],
                              "files": ["ve.safetensors", "t3_cfg.safetensors", "s3gen.safetensors", "tokenizer.json"],
                              "only": ["ve.safetensors", "t3_cfg.safetensors", "s3gen.safetensors", "tokenizer.json"],
                              "requires": ["torch"]},
    # openbmb/VoxCPM2: its model.safetensors loads as published, its audio VAE is audiovae.pth (voxcpm2.py's sanitize
    # reads it with PyTorch); the code beside it (tokenization_voxcpm2.py) is not downloaded
    ("speak", "voxcpm2"): {"converter": "voxcpm2-torch", "libraries": ["voxcpm"], "files": ["audiovae.pth", "model.safetensors"],
                           "only": ["config.json", "model.safetensors", "audiovae.pth", "tokenizer.json", "tokenizer_config.json",
                                    "special_tokens_map.json"],
                           "requires": ["torch"]},
    # KittenML/kitten-tts-{nano,micro,mini}-0.8*: one ONNX graph, its voices.npz and a config.json that names its file;
    # kitten_tts/convert.py reads it (kitten-tts-2's layout, one graph per language, it does not); phonemizer and
    # espeak-ng are what the family speaks with
    ("speak", "kitten_tts"): {"converter": "kitten-onnx", "libraries": [""], "files": ["*.onnx", "voices.npz"],
                              "config": ["model_file", "voices"], "only": ["config.json", "*.onnx", "voices.npz"],
                              "requires": ["onnx", "phonemizer-fork", "espeakng-loader"]},
}
# forced aligners mlx-audio files under a transcription family: they time a transcript they are given rather than write
# one, so they are not offered for listening (by their config's model_type, or a word of the repo's name, dashes and
# underscores aside: Qwen's own aligner names the family's model_type, qwen3_asr)
ALIGNERS = {("transcribe", "qwen3_asr"): ["qwen3_forced_aligner", "forcedaligner"]}


def main(argv) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from kakapo.runtime import native_discovery, native_probe

    sp = Path(argv[0])
    version = next((p.name[len("mlx_audio-"):-len(".dist-info")] for p in sp.glob("mlx_audio-*.dist-info")), "")
    have = {p.name.split(".")[0].split("-")[0].lower() for p in sp.iterdir()} | set(sys.stdlib_module_names) | {"mlx_audio"}
    reg = native_probe.read_mlx_audio(sp / "mlx_audio", have=lambda module: module.lower() in have)
    rows = native_discovery.mlx_rows(reg)
    lines = ["# What each family of model in mlx-audio takes, by the kind of work it does. Written by scripts/hub_families.py",
             "# from the package's source; do not edit by hand (the hand-written part is EXTRA in that script).", "",
             'runtime = "mlx-audio"', f'version = "{version}"',
             f"ambiguous = {toml(reg['ambiguous'])}               # names a repository's name never stands for", ""]
    for kind, contract in native_discovery.CONTRACTS.items():
        table = contract.split("/")[0]
        for name, row in rows[contract].items():
            x = EXTRA.get(name, {})
            req = x.get("requires", [])
            covered = {r.split("[")[0].replace("-", "_").lower() for r in req}
            missing = [m for m in row.get("missing", []) if m.lower() not in covered]
            lines.append(f"[{table}.{name}]")
            for _, key in native_discovery.MLX_TAKES[kind]:
                lines.append(f"{key} = {'true' if row[key] else 'false'}")
            aliases = row.get("aliases")
            if aliases:
                lines.append(f"aliases = {toml(aliases)}")
            if x.get("config_keys"):
                lines.append(f"config_keys = {toml(x['config_keys'])}")
            if req:
                lines.append(f"requires = {toml(req)}")
            if missing:
                lines.append(f"missing = {toml(missing)}")
            for k in ("langs", "voice_langs", "voice_genders", "voice_accents"):
                if x.get(k):
                    lines.append(f"{k} = {{" + ", ".join(f'{a} = "{b}"' for a, b in x[k].items()) + "}")
            for k in ("default_voice", "voices"):
                if x.get(k):
                    lines.append(f'{k} = "{x[k]}"')
            if x.get("sample_rate"):
                lines.append(f"sample_rate = {x['sample_rate']}")
            if (table, name) in ALIGNERS:
                lines.append(f"aligners = {toml(ALIGNERS[(table, name)])}")
            if (table, name) in ORIGINALS:
                lines.append(f"originals = {toml(ORIGINALS[(table, name)])}")
            lines.append(f"tried = {'true' if x.get('tried') else 'false'}")
            conv = CONVERTS.get((table, name))
            if conv:  # a table of its own, after the family's keys
                lines.append(f"[{table}.{name}.convert]")
                for k, v in conv.items():
                    lines.append(f"{k} = {toml(v) if isinstance(v, list) else chr(34) + v + chr(34)}")
            lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT} (mlx-audio {version})")
    return 0


def toml(xs) -> str:
    return "[" + ", ".join(f'"{x}"' for x in xs) + "]"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
