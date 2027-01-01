"""Language hints for audio requests. A locale is evidence only when attached to the material.

Use a real tag supplied with a take, chapter or translation before considering the writing
system. Script is a weak hint, particularly for shared alphabets. Never use a UI locale to
label alphabetic text. Callers that can detect the language should preserve an unknown.
"""

import re
import unicodedata
from collections import Counter

from kakapo.languages import PACKS

TAG = r"[a-z]{2,3}(-[A-Za-z0-9]{1,8})*"

DETECTABLE = tuple(PACKS)  # what detect() can answer
# Frequent in English, Dutch or Scandinavian prose: where they match a pack's words, a quote does not decide.
_OTHER = frozenset("""
and are but for from have he her his it not of she that the they this to with you
een het ik niet det ikke inte och og
""".split())
_MIN_HITS = 2
_MIN_SHARE = 0.15


def tag(value):
    """Canonical primary tag for operation capability matching, or None for an unspecified language."""
    if not isinstance(value, str):
        return None
    code = value.strip().replace("_", "-").lower()
    if re.fullmatch(TAG, code) and code.partition("-")[0] != "und":
        return code.partition("-")[0]
    return None


def script(text):
    """Use Unicode character names so a script outside our locale tables remains distinguishable."""
    if not isinstance(text, str):
        return ""
    letters = Counter(unicodedata.name(c, "").partition(" ")[0] for c in unicodedata.normalize("NFKC", text) if c.isalpha())
    if letters.keys() & {"HIRAGANA", "KATAKANA"}:
        return "KANA"
    if "HANGUL" in letters:
        return "HANGUL"
    if "CJK" in letters:
        return "CJK"
    return letters.most_common(1)[0][0] if letters else ""


def detect(text):
    """The code of a language pack for text that is clearly in that language, else None. Short or unclear text stays
    undecided."""
    if script(text) != "LATIN":
        return None
    words = re.findall(r"[^\W\d_]+", unicodedata.normalize("NFC", text).lower())
    other = sum(w in _OTHER for w in words)
    for code, pack in PACKS.items():
        if not any(w in pack.WORDS and w not in pack.WEAK_WORDS for w in words):
            continue
        found = [w for w in words if w in pack.WORDS or any(c in pack.LETTERS for c in w)]
        hits = len(found)
        # one word said again is no evidence: Polish "ich" is "their"
        if len(set(found)) >= _MIN_HITS and hits >= _MIN_SHARE * len(words) and hits > other:
            return code
    return None


# Compatibility hints for tools that require a spoken language. This never filters the
# languages a worker can declare, and never overrides the user's own language tag.
_HINTS = {"KANA": "ja", "HANGUL": "ko", "CJK": "zh", "LATIN": "en", "CYRILLIC": "ru",
          "ARABIC": "ar", "DEVANAGARI": "hi", "THAI": "th", "GREEK": "el", "HEBREW": "he"}


def book_hint(text, locale):
    """A book-wide default is weaker than line metadata. Keep a foreign-language passage's script."""
    lang = tag(locale)
    writing = script(text)
    if writing and lang in _HINTS.values() and _HINTS.get(writing) != lang:
        if writing != "CJK" or lang not in {"ja", "ko"}:
            return None
    return lang


def resolve(text, *hints, default=None):
    for hint in hints:
        if code := tag(hint):
            return code
    return _HINTS.get(script(text), default)
