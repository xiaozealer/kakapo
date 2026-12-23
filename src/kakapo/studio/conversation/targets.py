"""Let a tool say where in a chapter it acts, as plain arguments the host can check.

Any tool can take a Spot, alone or in a list. The model copies the words it
means from the line, so Studio can find the place itself: a wrong line number
is corrected from the quote, and the quote gives the moment inside the line.
Nothing here reads the user's message or knows what a tool will do there.
"""
from __future__ import annotations

import re

from pydantic import Field

from .context_pages import RECORD_CHARS
from .planning import Args


class Spot(Args):
    line: int = Field(ge=1, le=100000, description="One-based line number in the current chapter.")
    quote: str = Field(min_length=1, max_length=RECORD_CHARS, description=(
        "Copy just the first few words at the intended position, verbatim in the script language."))


def _letters(text):
    return "".join(c for c in text.casefold() if c.isalnum())


def locate(lines, spot):
    """Zero-based line. Trust the quoted words over the number when they disagree."""
    wanted = _letters(spot["quote"])
    hits = [i for i, row in enumerate(lines) if wanted and wanted in _letters(row["text"])]
    i = spot["line"] - 1
    if i in hits or not hits:
        return i
    return min(hits, key=lambda hit: abs(hit - i))


def onset(text, seconds, words, quote):
    """Seconds into the line where the quoted words begin, and whether word timing confirmed it."""
    plain, wanted = text.casefold(), quote.casefold().strip()
    at = plain.find(wanted)
    if at <= 0 or not wanted:
        return 0., False
    first = _letters(re.split(r"\s+", wanted)[0])
    before = len(re.findall(r"\w+", plain[:at]))
    if len(words) > before and first and _letters(words[before]["text"]) == first:
        return float(words[before]["start"]), True
    # No word timing: the position in the text is the best estimate there is.
    return seconds * at / max(1, len(plain)), False
