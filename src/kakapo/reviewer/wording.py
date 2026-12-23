"""Conservative triage for recognition differences in generated dialogue.

Keep the exact script and both readings. Recognition can suggest a spelling
variant but never establishes pronunciation or authorizes replacement audio.
"""
from __future__ import annotations

import re

from kakapo.audio_review import tokens

_EXPANSIONS = {
    "i'm": ("i", "am"), "you're": ("you", "are"), "we're": ("we", "are"), "they're": ("they", "are"),
    "i've": ("i", "have"), "you've": ("you", "have"), "we've": ("we", "have"), "they've": ("they", "have"),
}


def _expanded(words):
    return [v for w in words for v in _EXPANSIONS.get(w, (w,))]


def _han_pair(changes):
    """Leave deletions, numbers, changes to negation and multi-word substitutions at full priority."""
    if len(changes) != 1:
        return False
    expected, heard = changes[0]["expected"], changes[0]["heard"]
    if len(expected) != 1 or len(heard) != 1:
        return False
    pair = expected[0] + heard[0]
    return bool(re.fullmatch(r"[\u3400-\u9fff]{2}", pair)) and not any(
        c in "没不非无無未别別莫否勿零〇一二两兩三四五六七八九十百千万萬亿億" for c in pair
    )


def _same_reading(changes, *, possible=False, primary=False):
    """An ambiguous shared tone can justify a second opinion, never a pass."""
    try:
        from pypinyin import Style, pinyin
    except ImportError:
        return False
    for change in changes:
        a, b = (pinyin(change[name][0], style=Style.TONE3, heteronym=True) for name in ("expected", "heard"))
        if not (len(a) == len(b) == 1 and set(a[0]).intersection(b[0])):
            return False
        if primary:
            # A single pronunciation in the script matches the recognizer's
            # first reading. Other spellings are still shown for a listener.
            if len(a[0]) != 1 or a[0][0] != b[0][0]:
                return False
        elif not possible and not (len(a[0]) == 1 and a == b):
            return False
    return True


def _checkable(changes):
    # A long discrepancy or a missing word must not be dismissed as spelling.
    if len(changes) == 1:
        return _han_pair(changes)
    return (2 <= len(changes) <= 3 and all(_han_pair([item]) for item in changes)
            and _same_reading(changes, possible=True))


def _opening_laugh(text, changes, language):
    """Keep every scripted word. Only a short, separate laugh may precede them."""
    if len(changes) != 1 or changes[0]["kind"] != "insert" or changes[0]["index"] != 0:
        return False
    extra = tuple(changes[0]["heard"])
    script = tokens(text)
    if not script or script[0] in {"呵", "哈", "ha", "haha", "hahaha"}:
        return False
    if language == "zh":
        return extra in {("呵", "呵"), ("哈", "哈"), ("哈", "哈", "哈")}
    return language == "en" and extra in {("ha", "ha"), ("ha", "ha", "ha"), ("haha",), ("hahaha",)}


def triage(result, text, heard, language, confirm, *, narrated_laugh=False):
    """A second local listener is used only on a short, ambiguous Mandarin substitution."""
    item = next((x for x in result["issues"] if x["code"] == "words"), None)
    if not item or not heard:
        return
    if narrated_laugh and _opening_laugh(text, result["differences"], language):
        item.update(code="script_laughter", action="The narration mentions laughter. Check whether the opening sound is a laugh.")
        return
    if language == "en":
        if _expanded(tokens(text)) == _expanded(tokens(heard)):
            item.update(code="contraction", action="Listen for a contracted or expanded word.")
        return
    if language != "zh" or not _checkable(result["differences"]):
        return
    # Re-running speech recognition cannot determine the spelling of an
    # isolated same-sounding word. Retain both texts and the listener veto.
    changes = result["differences"]
    if len(changes) == 1 and _same_reading(changes, primary=True):
        item.update(code="homophone", action="The characters may sound alike. Confirm the wording in context.")
        return
    second = confirm()
    if second:
        result["confirmation"] = second
        result["checked"].append("confirmation")
        if tokens(second["heard"]) == tokens(text):
            item.update(code="readings_differ", action="The second listener heard the script. Check this word by ear.")
            return
    if _same_reading(result["differences"]):
        item.update(code="homophone", action="The characters may sound alike. Confirm the wording in context.")
