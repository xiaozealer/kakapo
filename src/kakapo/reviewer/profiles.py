"""Review plans are capabilities, not model names. Select only the checks that fit the work."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    checks: tuple[str, ...]
    # No model gets to turn these creative decisions into a technical pass.
    judgment: tuple[str, ...] = ()
    mix: bool = False


LINE = ("signal", "artifacts", "transcript", "speaker", "performance", "duration")
RECORDING = ("signal", "artifacts", "hum", "balance", "segments")
MIX = ("signal", "duration", "loudness", "masking", "stereo", "music_break")
PROFILES = {
    "audiobook": Profile((*LINE, "continuity"), ("acting", "continuity")),
    "game_dialogue": Profile((*LINE, "continuity"), ("acting", "character")),
    "voice_clone": Profile((*LINE, "quality"), ("identity",)),
    "voice_design": Profile(("signal", "artifacts", "transcript", "quality", "performance", "duration"), ("brief",)),
    "voice_conversion": Profile((*LINE, "preservation", "quality"), ("identity",)),
    "voiceover": Profile((*LINE, "terms", "loudness"), ("brand",), True),
    "commercial": Profile((*LINE, "terms", "loudness"), ("brand",), True),
    "podcast": Profile((*RECORDING, "duration", "loudness", "masking", "joins"), ("meaning",), True),
    "recording": Profile(RECORDING),
    "cleanup": Profile(("signal", "artifacts", "hum", "preservation", "duration", "quality"), ("naturalness",)),
    "transcript_edit": Profile((*RECORDING, "joins", "transcript", "duration"), ("meaning",)),
    "transcription": Profile(("segments", "transcript", "terms"), ("spelling",)),
    "diarization": Profile(("segments", "speakers", "balance"), ("attribution",)),
    "translation": Profile(("translation", "terms"), ("meaning",)),
    "dubbing": Profile((*LINE, "translation", "terms", "sync"), ("meaning", "acting", "background")),
    "separation": Profile(("signal", "duration", "alignment"), ("isolation",)),
    "drama": Profile((*MIX, "sync"), ("scene", "acting", "spatial_continuity"), True),
    "music": Profile(("signal", "loudness", "duration", "sync", "stereo"), ("relevance",), True),
    "sfx": Profile(("signal", "duration", "sync", "stereo", "approach"), ("relevance",)),
    "mastering": Profile(MIX, (), True),
}
