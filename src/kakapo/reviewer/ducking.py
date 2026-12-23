"""Lower one isolated music bed through a measured stretch of masked dialogue."""

from __future__ import annotations

import math

from kakapo.project import mixdown

from . import masking, score_edit
from .report import Review

OP = score_edit.DUCK_OP
FADE_S = 0.4
MAX_REGION_S = 20
MAX_REDUCTION_DB = 24
MANUAL = "manual_mix_needed"


def _saved(project, artifacts, times, clip, record):
    """Rebuild only bounded parameters. Undo also has to reproduce the current audio byte for byte."""
    args, inputs = record.get("args"), record.get("inputs")
    if (not isinstance(args, dict) or not isinstance(inputs, list) or len(inputs) != 1
            or inputs[0] == clip.take or inputs[0] not in clip.takes or not artifacts.exists(inputs[0])
            or record.get("origin") != "made" or record.get("received")):
        return None, MANUAL
    a, b, reduction = (args.get(key) for key in ("start", "end", "reduction_db"))
    rate = project.sample_rate
    if (any(type(x) is not int for x in (a, b, reduction)) or not 1 <= reduction <= MAX_REDUCTION_DB
            or not 0 <= a < b or b - a > MAX_REGION_S * rate):
        return None, MANUAL
    offset = round(times[clip.id][0] * rate) - max(0, round(float(clip.trim.get("start_s") or 0) * rate))
    edit, reason = score_edit.region(project, artifacts, times, a + offset, b + offset, FADE_S, reduction_db=reduction)
    if not edit or edit.args != args:
        return None, reason or MANUAL
    return edit, None


def plan(project, artifacts, times, review):
    """Preserve effects, cancellation and layered scores for manual mixing."""
    result = review.evidence.get("masking")
    if not result or result["cancellation_regions"]:
        return None, MANUAL
    beds = [(track, clip) for track in mixdown.playing_tracks(project) if track.kind != "dialogue"
            for clip in mixdown.unmuted_clips(project, track)]
    if len(beds) != 1 or beds[0][0].kind != "music":
        return None, "isolated_music_needed"
    _, clip = beds[0]
    record = artifacts.record(clip.take)
    if record.get("op") == OP:
        return _saved(project, artifacts, times, clip, record)
    problems = [f for f in review.findings if f["code"] == "masked_dialogue"]
    if len(problems) != 1:
        return None, MANUAL
    issue = problems[0]
    at, stop = (round(issue[k] * project.sample_rate) for k in ("at_s", "end_s"))
    if stop - at > MAX_REGION_S * project.sample_rate:
        return None, "shorter_duck_needed"
    # Give quieter syllables room without letting one outlier silence the piano.
    # Use a fixed gain across the phrase and remeasure the exact candidate.
    levels = issue["evidence"]
    margin = min(levels["p20_margin_db"], levels["sustained_margin_db"])
    reduction = math.ceil(masking.MARGIN_DB + 0.5 - margin)
    if not 1 <= reduction <= MAX_REDUCTION_DB:
        return None, MANUAL
    return score_edit.region(project, artifacts, times, at, stop, FADE_S, reduction_db=reduction)


def verified(review, project, artifacts, *, replacement):
    """Require a real signal on replay and no remaining sustained masking or dialogue cancellation."""
    if review.evidence["masking"]["regions"] != 1:
        return False
    candidate = Review(review.workflow, review.target)
    masking.inspect(candidate, project, artifacts, replacement=replacement)
    data = candidate.evidence.get("masking")
    return bool(data and data["active_windows"] == review.evidence["masking"]["active_windows"]
                and not data["regions"] and not data["cancellation_regions"])
