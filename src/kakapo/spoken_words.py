"""Shared word boundaries for transcript edits and listening checks."""

import re
import unicodedata

_WORD = r"[^\W_\u3400-\u9fff]"
SPOKEN_UNIT = re.compile(rf"[\u3400-\u9fff]|{_WORD}+(?:['’]{_WORD}+)*")

# A sign is part of the quantity. An ASCII hyphen inside a name, date
# or range (RX-3, 2026-01, 4-8) is a separator. Han prose needs no space.
_RANGE = re.compile(r"(?<=\d)[ \t]+-[ \t]+(?=\d)")
_NUMBER = re.compile(
    rf"(?:(?:[+−]|(?<!{_WORD})-)[ \t]*)?"
    rf"(?:(?:\d{{1,3}}(?:,\d{{3}})+(?!\d)|\d+)(?:[.:]\d+)*|(?<!{_WORD})\.\d+)"
    r"(?:[ \t]*[%‰])?"
)
# Keep alphanumeric words intact (a required "20" cannot match "20th").
_REVIEW_UNIT = re.compile(rf"({_NUMBER.pattern})({_WORD}*)|{SPOKEN_UNIT.pattern}")


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("’", "'")


def _quantity(raw):
    value = "".join(raw.split()).replace("−", "-").replace(",", "")
    return re.sub(r"^([+-]?)\.", r"\g<1>0.", value)


def written_numbers(text):
    """Keep quantities embedded in identifiers too when comparing translated text."""
    text = _RANGE.sub(" ", _normalized(text))
    return [_quantity(m[0]) for m in _NUMBER.finditer(text)]


def review_tokens(text):
    """Keep signed values and percentages together in script, caption and recognition evidence."""
    text = _RANGE.sub(" ", _normalized(text))
    return [_quantity(m[1]) + m[2] if m[1] else m[0] for m in _REVIEW_UNIT.finditer(text)]


def tokens(text):
    """Transcript edit indices must remain aligned with the original word marks."""
    return SPOKEN_UNIT.findall(_normalized(text))
