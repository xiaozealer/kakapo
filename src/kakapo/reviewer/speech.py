"""Small on-device checks and the adapter for the saved performance editor."""

from __future__ import annotations

import re

from kakapo import artifact_reviewer, whisper_reviewer

from .content import rate
from .report import Review

# A Director sheet can express a single style as a list of modifiers. The
# listener cares about the intent. It never rewrites the plugin's instructions.
_WHISPERS = {
    "whisper throughout", "whisper", "whispering", "whispered", "in a whisper", "soft whisper",
    "全句耳语", "耳语", "轻声耳语", "低声耳语",
}
_MODIFIERS = {
    "soft", "close", "soft and close", "soft and clear", "clear", "gentle", "playful", "urgent",
    "excited", "slightly faster", "slightly slower", "轻声低语", "轻柔", "轻声", "轻轻地", "急切", "温柔", "语速稍快", "语速稍慢",
}


def requests_whisper(words):
    """No keyword matches on transitions, negation, near-whispers or story text."""
    if not isinstance(words, str):
        return False
    style = " ".join(words.strip().rstrip(".。").casefold().split())
    parts = set(re.split(r"\s*[,，、]\s*", style))
    return bool(parts & _WHISPERS) and parts <= (_WHISPERS | _MODIFIERS)


def acoustic_checks(path, signal, result, models, *, whisper=False, recording=False):
    """Enrich the existing signal/recognition report without granting a model an unattended retry."""
    if signal.get("fault"):
        return
    for name, model in (("artifacts", artifact_reviewer), ("whisper", whisper_reviewer)):
        if name == "whisper" and not whisper:
            continue
        issues = model.inspect(path, recording=recording) if model is artifact_reviewer else model.inspect(path)
        if issues is None:
            continue
        models[name] = model.MODEL_ID
        result["checked"].append(name)
        result["issues"].extend(issues)
        if issues and result["status"] in {"partial", "pass"}:
            result["status"] = "check"


_SOURCE = {
    "words": "transcript", "repeated_line": "transcript", "reference_audio": "transcript",
    "cast": "cast", "ambiguous_cast": "cast", "voice": "speaker", "delivery": "emotion", "rushed": "timing", "slow": "timing",
    "click": "artifacts", "hidden_clipping": "artifacts", "voiced_whisper": "whisper", "script_whisper": "whisper",
    "level_jump": "continuity", "role_voice": "continuity", "overrun": "duration",
    "faster_than_cue": "relative_pace", "slower_than_cue": "relative_pace",
    "contraction": "transcript", "homophone": "transcript", "readings_differ": "transcript", "script_laughter": "transcript",
}


def conversion(review: Review, before: float, after: float):
    """Did the output move towards the selected actor? Movement cannot establish identity."""
    delta = after - before
    review.checked("voice_change", dict(before=before, after=after, delta=delta))
    # Keep the 0.05 separation used for comparative speaker warnings. A weak
    # absolute match already has its own voice warning. Do not duplicate it.
    if delta <= -.05 and after >= .30:
        review.flag("farther_from_voice", "voice_change",
                    "The original was closer to this voice. Listen to all three and check the reference.",
                    before=before, after=after)
    elif abs(delta) < .05:
        review.uncertain["voice_change"] = "similar_match"


def add_speech(review: Review, report, *, generated=True):
    """Reuse all evidence, including the distinction between missing recognition and empty recognition."""
    review.models.update(report.get("models", {}))
    review.missing.update(report.get("missing", {}))
    details = {
        "signal": report["signal"],
        "transcript": dict(heard=report.get("heard"), differences=report.get("differences"),
                           spelling_only=report.get("spelling_only", False)),
        "speaker": dict(similarity=report.get("similarity")),
        "cast": dict(comparisons=report.get("cast_size"), closer=report.get("closer_voice")),
        "emotion": dict(scores=report.get("scores")),
    }
    if second := report.get("confirmation"):
        review.models["confirmation"] = second["model"]
        details["confirmation"] = second
    for field in ("manuscript_cue", "direction_target", "cast_evidence"):
        if field in report:
            review.checked(field, report[field])
    if (report.get("cast_evidence") or {}).get("state") == "uncertain":
        review.uncertain["identity"] = "listen_in_context"
    for key in report["checked"]:
        review.checked(key, details.get(key, report.get(key, True)))
    for item in report["issues"]:
        code = item["code"]
        check = _SOURCE.get(code, "signal")
        action = ("regenerate" if generated else "repair") if item.get("retry") else "ask"
        message = item["action"]
        if not generated and item.get("retry"):
            message = "Check the source recording and restore an undamaged version if available."
        review.flag(code, check, message, at=item.get("at_s"), action=action)


def performance(report, line, *, whisper, directed):
    """The lightweight chapter scan and full take review use the same evidence vocabulary."""
    review = Review("audiobook", dict(line=line.get("id"), key=line.get("key")))
    add_speech(review, report)
    if (line.get("label") or line.get("voice")) == "NARRATOR" and report["differences"] == []:
        estimate = rate((line.get("req") or line).get("text"), report["signal"])
        if estimate and estimate["unit"] != "mixed":
            review.checked("pace", estimate)
    review.require("transcript", "recognition_unavailable")
    review.require("speaker", "reference_or_model_needed")
    review.require("artifacts", "unsupported_audio")
    if whisper:
        review.require("whisper", "insufficient_signal")
    if directed or report.get("manuscript_cue"):
        review.uncertain["acting"] = "listen_in_context"
    return review.result()
