# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Zile Xiao
"""How strongly a line's direction is applied: the studio's one setting for every line (the engine's `direction`, 0-1;
config.direction(), 0.8 unless set).

IndexTTS takes numbers, so the setting multiplies them (the mood's strength, the delivery clip's share). VoxCPM2 and
Drama 3 take words and have no number for strength: there the setting changes the degree written in the words, in steps
(level()). The degree words are the model's own: its manifest declares them ([op.direction.vocabulary] degree, per
language; services/speak.facts gives them as "vocabulary"), and a model that declares none gets its words as written.
The bundled manifests carry the words chosen on 2026-11-30 ("slightly", "very"; "稍微", "非常": director.WORDS_FORM);
they have not been judged by ear or measured on the models.

A degree vocabulary for one language: slight (words that already mean a little), very (intensifiers left out a step
down), calm (phrases with nothing to turn down), slight_prefix (what makes a phrase slight). Optional: very_short
(one-character intensifiers, left out only right after a head), heads (a phrase's head: the slight word goes after it,
slight_after_head), with and slight_with (a "with" opening replaced by its slight form).

Kept free of the models so it can be tested anywhere.
"""
import re
from functools import lru_cache

AS_WRITTEN, LIGHT = 0.9, 0.5  # from AS_WRITTEN up the words stay; under LIGHT every phrase is slight; between: level "less"

SEP = re.compile(r"([，,；;]\s*)")
HAN = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff]")


def _any(words, latin):
    """A pattern for any of these words; whole words where they are written in Latin letters."""
    words = sorted(words or (), key=len, reverse=True)
    if not words:
        return None
    alternation = "|".join(map(re.escape, words))
    return re.compile(r"\b(" + alternation + r")\b" if latin else "(" + alternation + ")", re.I)


@lru_cache(maxsize=32)
def _rules(frozen):
    """The patterns of one language's degree vocabulary (frozen: its items, hashable)."""
    v = {k: tuple(x) if isinstance(x, tuple) else x for k, x in frozen}
    latin = not any(HAN.search(w) for w in v.get("slight", ()) + v.get("very", ()))
    heads = "|".join(map(re.escape, v.get("heads", ())))
    very = "|".join(map(re.escape, sorted(v.get("very", ()), key=len, reverse=True)))
    return dict(
        slight=_any(v.get("slight"), latin), calm=_any(v.get("calm"), latin),
        very=re.compile(r"\b(" + very + r")\s+", re.I) if very and latin else re.compile(very) if very else None,
        very_short=re.compile(r"(^|" + heads + ")(" + "|".join(map(re.escape, v["very_short"])) + ")") if v.get("very_short") else None,
        head=re.compile("^(" + heads + ")(?=.)") if heads else None,
        with_=re.compile("^(" + "|".join(map(re.escape, sorted(v.get("with", ()), key=len, reverse=True))) + ")") if v.get("with") else None,
        slight_prefix=v.get("slight_prefix", ""), slight_after_head=v.get("slight_after_head", ""), slight_with=v.get("slight_with", ""),
    )


@lru_cache(maxsize=16)
def declared(plugin_dir, contract="speak/1"):
    """The vocabulary a plugin's own manifest declares for an operation ([op.direction.vocabulary]); {} when none.
    For a plugin's lowering, which runs beside its plugin.toml."""
    import tomllib
    from pathlib import Path

    path = Path(plugin_dir)
    path = path.parent / "plugin.toml" if path.is_file() else path / "plugin.toml"
    try:
        ops = tomllib.loads(path.read_text(encoding="utf-8")).get("op", [])
    except (OSError, ValueError):
        return {}
    return next((o.get("direction", {}).get("vocabulary", {}) for o in ops if o.get("contract") == contract), {})


def _language(vocabulary, phrase):
    """The rules for the language a phrase is written in, or None when the model declared no degree words for it."""
    degree = (vocabulary or {}).get("degree") or {}
    v = degree.get("zh" if HAN.search(phrase) else "en")
    if not isinstance(v, dict) or not v.get("slight_prefix"):
        return None
    return _rules(tuple(sorted((k, tuple(x) if isinstance(x, list) else x) for k, x in v.items())))


def level(strength):
    """The step a strength is for words: "none" (0: no direction), "light" (every phrase slight), "less" (no "very", the
    feeling slight), "written" (the words as they are)."""
    s = float(strength)
    return "none" if s <= 0 else "light" if s < LIGHT else "less" if s < AS_WRITTEN else "written"


def _degree(p, rules):
    """(0 slight, 1 plain, 2 very; None when there is nothing to turn down), the phrase without its "very"."""
    if rules["calm"] and rules["calm"].search(p):
        return None, p
    if rules["slight"] and rules["slight"].search(p):
        return 0, p
    plain = rules["very"].sub("", p) if rules["very"] else p
    plain = rules["very_short"].sub(r"\1", plain) if rules["very_short"] else plain
    return (2, plain) if plain != p and plain.strip() else (1, p)


def _slight(p, rules):
    if rules["with_"] and rules["slight_with"] and rules["with_"].search(p):
        return rules["with_"].sub(rules["slight_with"], p, count=1)
    if rules["head"] and rules["slight_after_head"] and rules["head"].search(p):
        return rules["head"].sub(lambda m: m[1] + rules["slight_after_head"], p, count=1)
    return rules["slight_prefix"] + p


def soften(words, strength, vocabulary=None):
    """A line's direction in words at a strength (level()): the same phrases with their degree turned down, or "" for none.
    "less": a "very" is left out, and the feeling (the first phrase that can be turned down) goes one degree down
    (very -> plain -> slight); "light": every phrase is slight. Calm phrases and phrases already slight are kept.
    vocabulary: the speech model's declared words (facts()["vocabulary"]); a phrase in a language it has no degree
    words for is kept as written."""
    words = " ".join(str(words or "").split())
    lv = level(strength)
    if not words or lv == "written":
        return words
    if lv == "none":
        return ""
    parts, first = SEP.split(words), True
    for i in range(0, len(parts), 2):
        p = parts[i].strip()
        rules = _language(vocabulary, p) if p else None
        if not rules:
            continue
        d, plain = _degree(p, rules)
        if d is None:
            continue
        feeling, first = first, False
        parts[i] = _slight(plain, rules) if d and (lv == "light" or feeling and d == 1) else plain
    return "".join(parts).strip()
