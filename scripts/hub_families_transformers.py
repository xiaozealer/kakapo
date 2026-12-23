"""Write the transformers runtime's families.toml (src/kakapo/plugins/kakapo.transformers/): the families of
audio model transformers knows, by the kind of work the studio has them do, so the studio can say of a Hugging Face
repo whether it runs here and write its manifest before anything is downloaded (kakapo/hub).

    <the runtime's environment>/bin/python scripts/hub_families_transformers.py

Run it with the Python of an environment made from the runtime's lock (locks/cpu.txt): it reads transformers' own
tables of which model_type loads as which kind of model (transformers.models.auto.modeling_auto: the CTC and
speech-to-text models, the text-to-waveform ones), which import nothing heavy.

A family runs when transformers' pipeline for the work runs it as it is: every CTC model and the sequence-to-sequence
families in PIPELINE for transcription, the text-to-waveform families in PIPELINE for speech and music. PROMPTED are
the transcription families the worker asks with the prompt their own processor writes (its PROMPTED: Qwen3-ASR,
Canary, Cohere's Transcribe 2.0). Each family of these two lists was run through the worker on a tiny randomly-made
model of it, built from its repo's config.json, chat template and processor files with a tokenizer made locally, as
no weights or tokenizer need be downloaded for that. The others are written with `unsupported` and why (NOT_YET), so
the studio says so instead of offering a download that would not run. EXTRA is written by hand: what each family
takes, its output's sample rate, the files a repo of it has in transformers' layout (`layout`: another layout of the
same model_type is refused), and which families were run with the studio."""
from __future__ import annotations

import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "kakapo.transformers" / "families.toml"

# the families transformers' pipelines run as they are, by the studio's operation
PIPELINE = {
    "transcribe": {"whisper", "speech_to_text", "speech-encoder-decoder", "moonshine", "moonshine_streaming"},  # and every CTC family
    "speak": {"vits", "bark", "fastspeech2_conformer_with_hifigan"},
    "music": {"musicgen", "musicgen_melody"},
}
# transcription families asked with the prompt their processor writes (the worker's PROMPTED)
PROMPTED = {"qwen3_asr", "canary", "cohere_asr_v2"}
EXTRA = {
    "whisper": {"lang": True, "words": True},
    "qwen3_asr": {"lang": True, "layout": ["processor_config.json"]},  # Qwen's own repos and their fine-tunes are thinker.*: mlx-audio's
    "canary": {"lang": True},
    "cohere_asr_v2": {"lang": True},
    "bark": {"sample_rate": 24000},
    "vits": {"sample_rate": 16000},
    "fastspeech2_conformer_with_hifigan": {"sample_rate": 22050},
    "musicgen": {"sample_rate": 32000},
    "musicgen_melody": {"sample_rate": 32000},
}
WHY = "transformers knows it, but its pipeline does not run it as it is (it needs prompts or parts of its own)"
# why a family transformers knows is not run yet, where more is known than WHY
NOT_YET = {
    "cohere_asr": "its repos ship their own code's config.json and tokenizer class (CohereAsrTokenizer), which transformers does not have",
    "fun_asr_nano": "its feature extractor needs torchaudio, which the runtime's environment does not have",
    "granite_speech": "its feature extractor needs torchaudio, which the runtime's environment does not have",
    "granite_speech_plus": "its feature extractor needs torchaudio, which the runtime's environment does not have",
    "voxtral": "its tokenizer is mistral-common's (tekken.json), which the runtime's environment does not have",
    "voxtral_realtime": "its tokenizer is mistral-common's (tekken.json), which the runtime's environment does not have",
    "seamless_m4t": "it is asked for a target language from its generation config's tables, and translates as much as it transcribes",
    "seamless_m4t_v2": "it is asked for a target language from its generation config's tables, and translates as much as it transcribes",
    "vibevoice_asr": "not tried on a model of its own: Microsoft's VibeVoice-ASR is published in its own layout (model_type vibevoice)",
}


def toml(xs) -> str:
    return "[" + ", ".join(f'"{x}"' for x in xs) + "]"


def key(name: str) -> str:
    return name if all(c.isalnum() or c in "_-" for c in name) else f'"{name}"'


def main() -> int:
    import transformers
    from transformers.models.auto import modeling_auto as m

    ctc = list(m.MODEL_FOR_CTC_MAPPING_NAMES)
    seq = list(m.MODEL_FOR_SPEECH_SEQ_2_SEQ_MAPPING_NAMES)
    wave = list(m.MODEL_FOR_TEXT_TO_WAVEFORM_MAPPING_NAMES) + list(m.MODEL_FOR_TEXT_TO_SPECTROGRAM_MAPPING_NAMES)
    tables = {
        "transcribe": [(f, "ctc", True) for f in ctc] + [(f, "seq2seq", f in PIPELINE["transcribe"] | PROMPTED) for f in seq if f not in ctc],
        "speak": [(f, "waveform", f in PIPELINE["speak"]) for f in dict.fromkeys(wave) if f not in PIPELINE["music"]],
        "music": [(f, "waveform", True) for f in PIPELINE["music"] if f in wave],
    }
    lines = ["# The families of audio model transformers knows, by the kind of work the studio has them do. Written by",
             "# scripts/hub_families_transformers.py from the library's own tables; do not edit by hand (the hand-written",
             "# part is PIPELINE and EXTRA in that script).", "",
             'runtime = "transformers"', f'version = "{transformers.__version__}"', ""]
    for table, rows in tables.items():
        for fam, kind, runs in sorted(rows):
            x = EXTRA.get(fam, {})
            lines.append(f"[{table}.{key(fam)}]")
            lines.append(f'kind = "{kind}"')
            if table == "transcribe":
                lines.append(f"lang = {'true' if x.get('lang') else 'false'}")
                lines.append(f"words = {'true' if x.get('words') or kind == 'ctc' else 'false'}")  # CTC: word times from its frames
            if x.get("sample_rate"):
                lines.append(f"sample_rate = {x['sample_rate']}")
            if x.get("layout"):
                lines.append(f"layout = {toml(x['layout'])}")
            if not runs:
                lines.append(f'unsupported = "{NOT_YET.get(fam, WHY)}"')
            lines.append(f"tried = {'true' if x.get('tried') else 'false'}")
            lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT} (transformers {transformers.__version__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
