"""Accept recognizer marks only when the spoken words support the written cue."""

from __future__ import annotations

from difflib import SequenceMatcher

from kakapo import audio_review


def matched(text, marks, seconds):
    """Keep repeated words only in a complete match, and otherwise only unique matches."""
    if not isinstance(text, str) or not 0 < len(text) <= 1600 or not isinstance(marks, (list, tuple)) or len(marks) > 1600:
        return []
    expected = audio_review.tokens(text)
    heard, stamps = [], []
    for row in marks:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            return []
        word, a, b = row
        if not isinstance(word, str) or len(word) > 64:
            return []
        parts = audio_review.tokens(word)
        if not parts:
            continue
        if (len(parts) != 1 or type(a) not in (int, float) or type(b) not in (int, float)
                or not 0 <= a <= b <= seconds + .05 or a >= seconds or (stamps and a < stamps[-1]["start"])):
            return []
        heard.append(parts[0])
        stamps.append(dict(text=word, start=a, end=min(seconds, b)))
    # A recognizer can put both ends of a short article on the same
    # frame. Use it to check the sentence, never as a cue. A partial set
    # of times also loses the ability to disambiguate repeated words.
    if expected == heard and all(s["start"] < s["end"] for s in stamps):
        return stamps
    similarity = SequenceMatcher(a=expected, b=heard, autojunk=False)
    if similarity.ratio() < .85:
        return []
    return [stamps[j] for _, start, n in similarity.get_matching_blocks() for j in range(start, start + n)
            if stamps[j]["start"] < stamps[j]["end"] and expected.count(heard[j]) == heard.count(heard[j]) == 1]
