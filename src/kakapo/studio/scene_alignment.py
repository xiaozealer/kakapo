"""Resolve the handful of proposed actions that lack trustworthy word starts."""

from __future__ import annotations

import re
from dataclasses import replace

from kakapo import audio_review
from kakapo.cinematic.alignment import matched
from kakapo.cinematic.plan import Spot, cue_position, plan
from kakapo.runtime import protocol

from .listening import ListeningPass, transcription

_OP = "transcribe/1"


def saved_words(clip, text, seconds):
    """A stored transcript has its own binding to the current take."""
    saved = clip.checks.get("transcript")
    if not text or not isinstance(saved, dict) or saved.get("take") != clip.take:
        return ()
    try:
        script, words = transcription(saved, seconds)
        if words and audio_review.tokens(script) == audio_review.tokens(text):
            return tuple(matched(text, words, seconds))
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
        pass
    return ()


def _language(clip, row):
    lang = str(clip.payload.get("lang") or "").lower().split("-")[0]
    if lang:
        return lang if lang in {"en", "zh"} else None
    if re.search(r"[\u3400-\u9fff]", row.text):
        return "zh"
    if re.search(r"[a-z]", row.text, re.I):
        return "en"
    return None


def _recognize(session, source, lang, row, exclude):
    """Only missing word times warrant trying another local specialist."""
    models = {}
    try:
        # Request the transcription step. A faster text-only judge may return
        # correct words with no timestamps, forcing a second worker to start.
        result = session.run(models, {}, _OP, [source], ["lang:" + lang], step="asr",
                             exclude=exclude, lang=lang, times=True, words=True)
        if result:
            _, words = transcription(result[0], row.duration)
            if not words:
                return (), models.get(_OP)
            return tuple(matched(row.text, words, row.duration)), None
    except protocol.Cancelled:
        raise
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RuntimeError, protocol.WorkerError):
        # An unavailable recognizer or a malformed result leaves the estimate in place.
        pass
    return (), None


def recover(executor, media, private, rows, brief):
    """One short clip per request. Group second passes to avoid switching models per line."""
    if not brief.align or not executor:
        return ()
    duration = max(start + length for start, length in media.times.values())
    events = plan(rows, duration, brief.mood, brief.setting)
    actions = {}
    for spot in events.effects:
        if spot.source == "estimated":
            actions.setdefault(spot.line, []).append(spot.effect)
    pending = []
    for row in rows:
        if row.id not in actions or row.duration > 30 or len(row.text.strip().splitlines()) != 1:
            continue
        clip = media.project.clip(row.id)
        lang = _language(clip, row)
        if (lang and clip.kind in {"speech", "audio"} and not clip.trim.get("start_s")
                and clip.trim.get("end_s") is None and not clip.trim.get("fade_out_s")):
            pending.append((row, private.artifacts.path(clip.take), lang, None))
    if not pending:
        return ()
    session = ListeningPass(executor, media.project)
    resolved = []
    for _ in range(2):
        retry = []
        for line, source, lang, exclude in pending:
            media.verify()
            marks, primary = _recognize(session, source, lang, line, exclude)
            if primary and not exclude:
                retry.append((line, source, lang, primary))
            if marks:
                aligned = replace(line, timings=marks)
                for action in actions[line.id]:
                    at, origin = cue_position(aligned, action)
                    if origin == "aligned":
                        resolved.append(Spot(action, at, line.id, origin))
        pending = retry
    media.verify()
    return tuple(resolved)
