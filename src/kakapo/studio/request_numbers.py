"""Recognize explicit amounts shared by duration and level requests."""

CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_number(s: str) -> float | None:
    """A small Chinese numeral (up to 99): 三, 十, 十五, 三十, 二十五."""
    if not s or any(ch not in CN_DIGITS and ch != "十" for ch in s):
        return None
    if "十" in s:
        a, _, b = s.partition("十")
        if len(a) > 1 or len(b) > 1 or "十" in b:
            return None
        return float((CN_DIGITS[a] if a else 1) * 10 + (CN_DIGITS[b] if b else 0))
    return float(CN_DIGITS[s]) if len(s) == 1 else None


NUM = r"(\d+(?:\.\d+)?|[零一二两三四五六七八九十]+)"

# An ordinal heading a noun phrase can address part of the audio. A bare
# ordering adverb ("check first, then edit") addresses no media at all.
ORDINAL_LIMIT = (
    r"\b(?:the|its|only|from|to|at|in|for|on|during)\s+(?:first|second|third|last)\b"
    r"|\b(?:first|second|third|last)\s+(?!(?:and|then|but)\b)\w+")
