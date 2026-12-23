"""The lowering for Fish Audio Drama 3: one speak/1 item -> the request the model's code takes, and the report of what
happened to each direction control. A pure function, kept apart from the model so it can be tested anywhere.

What the plugin knows of how Drama 3 is directed (the host knows none of it). Drama 3 reads its direction from the
text itself (drama3_text.py, compose):
- the voice is the first clip of voice.refs, with its words (Drama 3 needs them); the clips after it that have words go
  beside it, up to the `refs` setting in all (the studio's "Clips per line", 3 unless set);
- style_text becomes the style prefix "[words] line", with a paired tag for explicit short whole-line whispers;
- with no style text, a mood becomes words (mood_words: "slightly sad", "angry, a little afraid"); a mood the list does
  not know is written as it is ("calm");
- the strength is a degree in the words (tts/degree.py, soften);
- an event is a point tag after the prefix ("[sighs]"), one per line (drama3_text.POINT_TAGS);
- there is no input for an exemplar;
- take k is made with seed + 7919 k, as the host's take k is.
Long text is chunked by the model code (mlx-audio), with a direction kept in the chunk of its words.

The host still does what needs the voice bank or the book: which clips are the voice for a line, the book's lexicon,
gains and caching.
"""
from __future__ import annotations

import drama3_text  # beside this file (the worker's folder is on its path; tests put it there)

from kakapo.tts import degree

CONTROLS = ("style_text", "mood", "exemplar", "events", "strength", "takes")
MOOD_NAMES = {"fear": "fearful", "surprise": "surprised", "disgust": "disgusted"}  # speak/1's names -> the host's
MOODS = ("happy", "angry", "sad", "fearful", "disgusted", "melancholic", "surprised")
MOOD_STRENGTH = 0.7  # the host's default strength of a mood (tts/engine.py MOOD_STRENGTH)
EVENTS = tuple(drama3_text.POINT_TAGS)  # the director's markers that have a point tag
TAKE_SEED = 7919
DEFAULTS = {"refs": 3}  # clips per line (config.ref_clips)


def mood_words(mood, strength=MOOD_STRENGTH, mood2=None, mix=0.0):
    """A mood as words, or None (VoxCPM2's lowering has the same; a test keeps them equal)."""
    names = {"fearful": "afraid", "surprised": "surprised", "melancholic": "melancholy"}
    if mood not in MOODS and mood2 in MOODS and mix > 0:
        mood, mood2, mix = mood2, None, 0.0
    if mood not in MOODS or not strength or strength <= 0:
        return None
    s = float(strength)
    w = names.get(mood, mood)
    w = f"slightly {w}" if s < 0.45 else f"very {w}" if s > 0.85 else w
    if mood2 in MOODS and mood2 != mood and mix and mix > 0:
        w += f" and {names.get(mood2, mood2)}" if mix >= 0.4 else f", a little {names.get(mood2, mood2)}"
    return w


def mood_name(name):
    return MOOD_NAMES.get(name, name) if isinstance(name, str) else None


def lower(item: dict, settings: dict | None = None):
    """(request, report) for one speak/1 item. request is what adapter.speak takes (as SpeechRequest params), for the first take (no
    "out"); report is the result's `lowering` ({applied, approximated, dropped, native, why}) with `flags`.
    settings: refs, the most clips of the voice given for a line."""
    s = {**DEFAULTS, **(settings or {})}
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    refs = [r for r in (item.get("voice") or {}).get("refs") or [] if isinstance(r, dict) and r.get("audio")]
    if not refs:
        raise ValueError("Drama 3 needs a clip of the voice (voice.refs).")
    ref = refs[0]
    if not str(ref.get("text") or "").strip():
        raise ValueError("Drama 3 needs the words of the voice's clip: this clip has none (choose another under the voice's clips).")
    more = [r for r in refs[1:] if str(r.get("text") or "").strip()][:max(0, int(s["refs"]) - 1)]
    applied, approx, dropped, why = [], {}, [], {}

    def drop(name, reason):
        dropped.append(name)
        why[name] = reason

    if d.get("exemplar"):
        drop("exemplar", "Drama 3 has no input for a clip whose manner to follow")

    words = None
    style = " ".join(str(d.get("style_text") or "").split())
    if d.get("style_text"):
        if style:
            words = style
            applied.append("style_text")
        else:
            drop("style_text", "the style text has no words")
    mood = d.get("mood") if isinstance(d.get("mood"), dict) else ({"primary": d["mood"]} if isinstance(d.get("mood"), str) else None)
    if mood:
        primary, secondary = mood_name(mood.get("primary")), mood_name(mood.get("secondary"))
        intensity = mood.get("intensity")
        strength = MOOD_STRENGTH if intensity is None else float(intensity)
        mix = float(mood.get("mix") or 0.0)
        if words:
            drop("mood", "the style text already says how")
        else:
            words = mood_words(primary, strength, secondary, mix) or (
                primary if primary not in (None, "", "auto", "neutral") and primary not in MOODS else None)
            if words:
                approx["mood"] = f"in words: {words!r}"
                if secondary and secondary != primary and not (secondary in MOODS and mix > 0 and primary in MOODS):
                    drop("mood.secondary", "the second mood has no share (mix) or is not one the words can name")
            elif primary in (None, "", "auto", "neutral"):
                approx["mood"] = "neutral: no words are added"
            else:
                drop("mood", "the mood's intensity is 0")

    if d.get("strength") is not None:
        if words:
            lv = degree.level(d["strength"])
            words = degree.soften(words, d["strength"], degree.declared(__file__)) or None
            approx["strength"] = {"written": "the words as written", "less": "the degree in the words turned down one step",
                                  "light": "every phrase of the words made slight", "none": "no words at strength 0"}[lv]
        else:
            drop("strength", "there are no words to apply it to")

    sound = "none"
    events = [e for e in (d.get("events") or []) if isinstance(e, dict)]
    if d.get("events"):
        known = [e for e in events if e.get("kind") in EVENTS]
        if not known:
            drop("events", "none of the events has a sound in Drama 3 (" + ", ".join(EVENTS) + ")")
        else:
            first = known[0]
            sound = first["kind"]
            notes = []
            if first.get("at", "start") != "start":
                notes.append(f"{sound} put at the start of the line, not at {first.get('at')!r}")
            if len(events) > 1:
                notes.append(f"only {sound}: one sound per line")
            if notes:
                approx["events"] = "; ".join(notes)
            else:
                applied.append("events")

    takes = d.get("takes")
    n = max(1, int(takes)) if isinstance(takes, (int, float)) and not isinstance(takes, bool) else 1
    seed = int(item.get("seed") or 0)
    seeds = [seed + TAKE_SEED * k for k in range(n)]
    if takes is not None:
        applied.append("takes")

    for k, v in d.items():
        if k not in CONTROLS and v is not None:
            drop(k, "not a control Drama 3 has")

    text = str(item.get("text") or "")
    spoken = drama3_text.whole_whisper(text, style, sound) if words else None
    if spoken:
        # A paired tag has no intensity control. Report exactly what the renderer received.
        words = style
        if "strength" in approx:
            approx["strength"] = "whole-line whisper is on at any positive strength"
    else:
        spoken = drama3_text.compose(text, words, sound)
    req = {"text": spoken, "ref": ref["audio"], "ref_text": str(ref["text"]).strip(), "seed": seeds[0]}
    if more:
        req["more_refs"] = [{"ref": r["audio"], "ref_text": str(r["text"]).strip()} for r in more]
    native = {"text": spoken, "style": words, "tag": drama3_text.POINT_TAGS.get(sound), "refs": 1 + len(more), "seeds": seeds, "takes": n}
    return req, {"applied": applied, "approximated": approx, "dropped": dropped, "native": native, "why": why, "flags": []}
