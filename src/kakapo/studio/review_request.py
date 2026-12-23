"""Wire inputs for the read-only reviewer. Media is always a project handle, never a path."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from kakapo.project.model import ProjectError
from kakapo.reviewer.profiles import PROFILES

Key = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ClipRef(Fields):
    clip: Term
    take: Key


class MixRef(Fields):
    mix: Literal[True]


class Intent(Fields):
    script: Text | None = None
    brief: Text | None = None
    language: Literal["en", "zh"] | None = None
    # A pasted translation is an intermediate output, not evidence that a take says those words.
    translation: Text | None = None
    source_text: Text | None = None
    terms: list[Term] = Field(default_factory=list, max_length=32)
    duration_s: float | None = Field(default=None, gt=0, le=86400)
    cue_s: float | None = Field(default=None, ge=0, le=86400)
    target_lufs: float | None = Field(default=None, ge=-60, le=0)
    speakers: int | None = Field(default=None, ge=1, le=100)
    mood: Term | None = None
    whisper: bool = False
    min_rate: float | None = Field(default=None, ge=1, le=1200)
    side: Literal["left", "center", "right"] | None = None
    approach_from: Literal["left", "right"] | None = None
    music_break_clip: Term | None = None

    @property
    def expected_text(self):
        """The translation and the listening check must use the same target words."""
        return self.translation or self.script


_BY_CHECK = {
    "script": "transcript", "language": "transcript", "terms": "terms", "duration_s": "duration",
    "cue_s": "sync", "target_lufs": "loudness", "speakers": "speakers", "mood": "performance",
    "whisper": "performance", "min_rate": "transcript", "side": "stereo", "translation": "translation",
    "source_text": "translation", "music_break_clip": "music_break", "approach_from": "approach",
}


def validate_targets(workflow, targets):
    """Reject incompatible requested checks before an audition or pipeline is approved."""
    if workflow not in PROFILES:
        raise ProjectError("Choose a supported review workflow.")
    for name in targets:
        if name in _BY_CHECK and _BY_CHECK[name] not in PROFILES[workflow].checks:
            raise ProjectError(f"This workflow cannot check {name}.")


class Request(Fields):
    contract: Literal["review/1"]
    revision: Key
    workflow: Term
    target: ClipRef | MixRef
    # Source is the original content, or the dialogue stem when timing footsteps.
    # A reference anchors voice identity independently of those words.
    source: ClipRef | None = None
    reference: ClipRef | None = None
    intent: Intent = Field(default_factory=Intent)

    @property
    def profile(self):
        return PROFILES[self.workflow]

    @property
    def reviews_captions(self):
        return self.workflow in {"transcription", "transcript_edit"}

    @classmethod
    def parse(cls, body):
        try:
            request = cls.model_validate(body)
        except ValidationError as exc:
            # Never echo an audio path, transcript or free-form brief into the application log.
            location = exc.errors(include_input=False)[0]["loc"]
            if location and location[0] in cls.model_fields:
                raise ProjectError(f"Check the review request field {location[0]}.") from None
            raise ProjectError("Check the review request fields.") from None
        validate_targets(request.workflow, request.intent.model_dump(exclude_defaults=True, exclude_none=True))
        if isinstance(request.target, MixRef) and not request.profile.mix:
            raise ProjectError("Choose a single clip for this workflow.")
        checks = request.profile.checks
        if (request.workflow == "dubbing" and request.intent.translation and request.intent.script
                and request.intent.translation != request.intent.script):
            raise ProjectError("Use one target script for the translation and the spoken dub.")
        if isinstance(request.target, MixRef) and request.intent.whisper:
            raise ProjectError("Choose a single dry speech take for the whisper check.")
        if request.intent.music_break_clip and not isinstance(request.target, MixRef):
            raise ProjectError("Choose the full mix to check for music under a line.")
        if request.reference and "speaker" not in checks:
            raise ProjectError("This workflow does not compare a voice reference.")
        if request.intent.approach_from and request.intent.side:
            raise ProjectError("Choose either a fixed position or approaching footsteps.")
        if (request.source and not request.intent.approach_from
                and not {"preservation", "alignment", "translation", "joins", "continuity"}.intersection(checks)):
            raise ProjectError("This workflow does not compare a source.")
        if isinstance(request.target, ClipRef) and any(
            other and request.target.take == other.take for other in (request.reference, request.source)
        ):
            raise ProjectError("Choose an independent recording to compare.")
        return request
