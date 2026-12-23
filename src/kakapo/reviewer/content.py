"""Evidence from time-coded transcripts, translated text and the audio that was actually heard."""

from __future__ import annotations

import math
import re
from collections import Counter

from kakapo.audio_review import tokens
from kakapo.spoken_words import written_numbers


def speaker_label(value):
    """Use the same identity for label counts and gain regions without rewriting saved captions."""
    name = value.strip() if isinstance(value, str) else ""
    return name if name and name != "OTHER" else None


def transcript_rows(audio):
    """Map source seconds to the frames being reviewed. Never compare a cropped sentence to its full text."""
    return visible_segments(audio.transcript.get("segments"), audio.trim, audio.seconds, audio.file_seconds)


def visible_segments(rows, trim, seconds, file_seconds):
    """Validate against the original recording before skipping rows outside the current trim."""
    if not isinstance(rows, list):
        return [], 0
    visible, invalid, last = [], 0, -1
    for row in rows:
        if not isinstance(row, dict):
            invalid += 1
            continue
        a, b = row.get("start"), row.get("end")
        if (type(a) not in (int, float) or type(b) not in (int, float) or not math.isfinite(b)
                or not 0 <= a < b or a < last
                or (file_seconds is not None and (a >= file_seconds or b > file_seconds + 0.15))):
            invalid += 1
            continue
        last = a
        a -= trim
        b -= trim
        if b <= 0 or a >= seconds:
            continue
        complete = a >= -0.001 and b <= seconds + 0.001
        text = row.get("text")
        visible.append(dict(start=max(a, 0), end=min(b, seconds), complete=complete,
                            text=text.strip() if complete and isinstance(text, str) else "",
                            speaker=speaker_label(row.get("speaker"))))
    return visible, invalid


def transcript_text(rows):
    if rows and all(r.get("text") for r in rows):
        return " ".join(r["text"] for r in rows)
    return None


def segments(review, rows, invalid, *, speakers=None, labels=False, need_text=False):
    if invalid:
        review.flag("invalid_times", "segments", "Check the order and duration of these transcript segments.",
                    invalid=invalid, action="repair")
    if not rows:
        review.require("segments", "transcript_needed")
        if labels:
            review.require("speakers", "transcript_needed")
        return
    partial = [r for r in rows if not r["complete"]]
    if partial:
        review.flag("partial_segment", "segments", "The trim crosses a transcript segment. Listen for a cut word.",
                    at=partial[0]["start"], count=len(partial))
    review.checked("segments", dict(rows=len(rows), invalid=invalid, partial=len(partial)))
    if need_text:
        empty = [r for r in rows if r["complete"] and not r["text"]]
        if empty:
            review.flag("empty_text", "segments", "Check the empty transcript passage.", at=empty[0]["start"],
                        count=len(empty), action="repair")
    if not labels:
        return
    if invalid:
        review.require("speakers", "invalid")
        return
    missing = [r for r in rows if not r["speaker"]]
    distinct = {r["speaker"] for r in rows if r["speaker"]}
    review.checked("speakers", dict(count=len(distinct), expected=speakers, unassigned=len(missing)))
    if missing:
        review.flag("unassigned", "speakers", "Confirm who is speaking here.", at=missing[0]["start"], count=len(missing))
    if speakers is not None and len(distinct) != speakers:
        review.flag("speaker_count", "speakers", "Compare the speaker labels to the expected cast.",
                    expected=speakers, observed=len(distinct))


def terms(review, required, output, *, basis):
    if not required:
        return
    if output is None:
        review.require("terms", "output_text_needed")
        return
    # Token boundaries matter. 'art' is not confirmed by 'cart'. Han characters form their own units.
    text = tokens(output)
    missing = []
    for term in required:
        phrase = tokens(term)
        if not phrase or not any(text[i:i + len(phrase)] == phrase for i in range(len(text) - len(phrase) + 1)):
            missing.append(term)
    review.checked("terms", dict(checked=len(required), missing=missing, basis=basis))
    if missing:
        review.flag("missing_terms", "terms", "Confirm the required names and terminology.", terms=missing)


def translation(review, original, translated):
    if not original or not translated:
        review.require("translation", "source_and_translation_needed")
        return

    before, after = Counter(written_numbers(original)), Counter(written_numbers(translated))
    copied = tokens(original) == tokens(translated)
    review.checked("translation", dict(source_digits=list(before.elements()), output_digits=list(after.elements()),
                                       unchanged=copied))
    if before != after:
        review.flag("numbers", "translation", "Verify quantities and dates. The written numbers changed.",
                    removed=list((before - after).elements()), added=list((after - before).elements()))
    if copied:
        review.flag("unchanged", "translation", "The translation repeats the source. Confirm that this was intended.")


def rate(text, signal):
    """Use a confirmed script and count internal pauses, excluding silence at the edges."""
    if signal.get("fault") or not text:
        return None
    seconds = round(signal["seconds"] - signal["leading_s"] - signal["trailing_s"], 9)
    words = tokens(text)
    if seconds < 1 or len(words) < 4:
        return None
    han = sum(bool(re.fullmatch(r"[\u3400-\u9fff]", w)) for w in words)
    unit = "han" if han == len(words) else "words" if not han else "mixed"
    return dict(rate=60 * len(words) / seconds, unit=unit, units=len(words), seconds=seconds,
                at_s=signal["leading_s"])


def pace(review, text, signal, min_rate):
    """Report estimated units per minute only for a confirmed script. Never change performance speed."""
    if min_rate is None:
        return
    if signal.get("fault") or not text:
        review.require("pace", "verified_text_needed")
        return
    estimate = rate(text, signal)
    if not estimate:
        review.require("pace", "longer_passage_needed")
        return
    review.checked("pace", dict(estimate, minimum=min_rate))
    if estimate["rate"] < min_rate:
        review.flag("slow", "pace", "Audition a faster reading and check the pauses.", at=signal["leading_s"],
                    rate=estimate["rate"], minimum=min_rate)
