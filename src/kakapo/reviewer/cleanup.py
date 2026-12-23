"""Check what survived a processing step against both listening and saved words.

Two passes through one recognizer can make the same mistake. A disagreement
with the script or captions is a reason to listen, never permission to edit.
"""

from __future__ import annotations

from kakapo import audio_review

from . import content


def saved_words(source):
    rows, invalid = content.transcript_rows(source)
    captions = content.transcript_text(rows) if not invalid else None
    return source.script or captions, rows if not invalid and not source.script else []


def _anchor(text, index, rows):
    """Locate the start of the affected word or caption only when tokens line up."""
    aligned = [(t, row["start"]) for row in rows for t in audio_review.tokens(row["text"])]
    if not aligned or [t for t, _ in aligned] != audio_review.tokens(text):
        return None
    return aligned[min(index, len(aligned) - 1)][1]


def _difference(change, basis, source_at):
    details = dict(basis=basis, source_at_s=source_at)
    # The complete difference list stays in evidence. Keep the finding short
    # even when a whole recording was omitted.
    if change["expected"]:
        details["removed"] = change["expected"][:12]
    if change["heard"]:
        details["added"] = change["heard"][:12]
    return details


def disputed_word(readings):
    """Limit a second pass to one isolated word on a pair with speech on both sides."""
    (heard, _), (original, _) = readings
    if not heard or not original:
        return False
    changes = audio_review.differences(original, heard)
    return len(changes) == 1 and max(len(changes[0][k]) for k in ("expected", "heard")) == 1


def corroborate(review, readings, second):
    """Preserve every primary finding, including changes to names, numbers and negations."""
    if not second:
        review.uncertain["preservation"] = "single_reading"
        return
    review.models["confirmation"] = second["model"]
    review.checked("confirmation", second)
    if any(audio_review.tokens(second[field]) != audio_review.tokens(first[0])
           for field, first in zip(("heard", "source"), readings)):
        review.uncertain["preservation"] = "readings_differ"


def compare(review, source, readings, saved, expected):
    (heard, words), (original, prior_words) = readings
    captions, segments = saved
    if not original:
        review.require("preservation", "no_source_words")
        return
    evidence = dict(source=original, heard=heard, differences=audio_review.differences(original, heard),
                    aligned=source.aligned)
    review.checked("preservation", evidence)
    sources = [("source_audio", original, [dict(text=t, start=a) for t, a, _ in prior_words], evidence["differences"])]
    if captions and audio_review.tokens(captions) != audio_review.tokens(original):
        changes = audio_review.differences(captions, heard)
        evidence.update(saved_source=captions, saved_differences=changes)
        sources.append(("source_words", captions, segments, changes))
    for basis, before, rows, changes in sources:
        if not changes:
            continue
        change = changes[0]
        source_at = _anchor(before, change["index"], rows)
        if source_at is None and segments:
            source_at = _anchor(before, change["index"], segments)
        if source_at is not None and source_at > source.seconds:
            source_at = None
        at = _anchor(heard, change["index"], [dict(text=t, start=a) for t, a, _ in words])
        if at is not None and at > review.target["seconds"]:
            at = None
        if at is None and source.aligned:
            at = source_at
        details = _difference(change, basis, source_at)
        if audio_review.tokens(expected or "") == audio_review.tokens(before):
            # Reuse the transcript finding when it identifies the same loss.
            issue = next((i for i in review.findings if i["check"] == "transcript"), None)
            if issue:
                issue["evidence"].update(details)
                if issue["at_s"] is None:
                    issue["at_s"] = at
                continue
        message = ("Compare the saved source words with the processed recording." if basis == "source_words"
                   else "Compare the words before and after processing.")
        review.flag("content_changed", "preservation", message, at=at, **details)
