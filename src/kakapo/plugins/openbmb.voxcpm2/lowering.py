"""The lowering for VoxCPM2: one speak/1 item -> the request the model's code takes, and the report of what happened to
each direction control. A pure function, kept apart from the model so it can be tested anywhere.

What the plugin knows of how VoxCPM2 is directed (the host knows none of it):
- the voice is the first clip of voice.refs;
- style_text is given to the model as words in brackets ("instruct"), without the brackets it may already have;
- an exemplar (a clip with its words, not the voice's own clip) is continued from (prompt_wav, prompt_text); continuing
  from a clip, the model reads words in brackets aloud (docs/VERIFIED.md, 2026-12-07), so style_text, a mood and the
  strength are then dropped;
- with no words and no exemplar, a mood becomes words (mood_words: "slightly sad", "angry, a little afraid");
- the strength is a degree in the words (tts/degree.py, soften);
- an event is one of the model's own markers put at the start of the text ("[sigh]...");
- with no words and no exemplar, a voice clip of 3 to 15 s whose words end a sentence is continued from itself (the
  makers' "Hi-Fi" cloning);
- take k is made with seed + 7919 k, as the host's take k is;
- a long text is spoken a piece at a time by the model code (voxcpm_text.pieces); flagged here as split_long_line.

The host still does what needs the voice bank or the book: which clip is the voice for a line (a clip of the line's mood),
the book's lexicon, gains and caching.
"""
from __future__ import annotations

import re

import voxcpm_text  # beside this file (the worker's folder is on its path; tests put it there)

from kakapo.tts import degree

CONTROLS = ("style_text", "mood", "exemplar", "events", "strength", "takes")
# speak/1's mood names -> the names the words use; the voice bank's own names are taken as they are
MOOD_NAMES = {"fear": "fearful", "surprise": "surprised", "disgust": "disgusted"}
MOODS = ("happy", "angry", "sad", "fearful", "disgusted", "melancholic", "surprised")  # those the words can name
MOOD_STRENGTH = 0.7  # the host's default strength of a mood (tts/engine.py MOOD_STRENGTH)
# the model's own sound markers (director.SOUND_TAGS); a test keeps the two lists equal
EVENTS = ("laughing", "sigh", "Uhm", "Shh", "Surprise-wa", "Surprise-yo", "Dissatisfaction-hnn", "Question-ah", "Question-ei",
          "Question-en", "Question-oh")
TAKE_SEED = 7919  # the host's step between the seeds of a line's takes
DEFAULTS = {"steps": 10, "cfg": 2.0}  # the makers' defaults


def mood_words(mood, strength=MOOD_STRENGTH, mood2=None, mix=0.0):
    """A mood as words, or None (Drama 3's lowering has the same; a test keeps them equal)."""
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


def ends_sentence(text):
    return bool(re.search(r"[。！？!?.…][”」\"')）]*$", str(text or "").strip()))


def lower(item: dict, settings: dict | None = None, ref_dur: float | None = None):
    """(request, report) for one speak/1 item. request is what a take is made from (adapter.generate on MLX, worker.py's _CudaModel.speak), for the first take (no
    "out"); report is the result's `lowering` ({applied, approximated, dropped, native, why}) with `flags`.
    settings: steps and cfg. ref_dur: the voice clip's length in seconds, when known (for continuing from it)."""
    s = {**DEFAULTS, **(settings or {})}
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    refs = (item.get("voice") or {}).get("refs") or []
    if not refs or not refs[0].get("audio"):
        raise ValueError("VoxCPM2 needs a clip of the voice (voice.refs).")
    ref = refs[0]
    applied, approx, dropped, why = [], {}, [], {}

    def drop(name, reason):
        dropped.append(name)
        why[name] = reason

    # exemplar: a clip to continue from, with its words
    emo = None
    ex = d.get("exemplar")
    if ex:
        if not isinstance(ex, dict) or not ex.get("audio"):
            drop("exemplar", "the exemplar names no clip")
        elif ex["audio"] == ref["audio"]:
            drop("exemplar", "the exemplar is the voice's own clip")
        elif not str(ex.get("text") or "").strip():
            drop("exemplar", "continuing from a clip needs its words, and the exemplar has none")
        else:
            emo = ex
            applied.append("exemplar")

    # words: the style text, else the mood
    words = None
    style = " ".join(str(d.get("style_text") or "").split()).strip("()（） ")
    if d.get("style_text"):
        if emo is not None:
            drop("style_text", "continuing from the exemplar, the model ignores words")
        elif style:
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
        if emo is not None:
            drop("mood", "continuing from the exemplar, the model ignores words")
        elif words:
            drop("mood", "the style text already says how")
        elif primary in (None, "", "neutral") and not (secondary in MOODS and mix > 0):
            approx["mood"] = "neutral: no words are added"
        else:
            words = mood_words(primary, strength, secondary, mix)
            if words:
                approx["mood"] = f"in words: {words!r}"
                if primary in MOODS and secondary and secondary != primary and not (secondary in MOODS and mix > 0):
                    drop("mood.secondary", "the second mood has no share (mix) or is not one the words can name")
            else:
                drop("mood", f"{mood.get('primary')!r} is not a mood the words can name" if primary not in MOODS else "the mood's intensity is 0")

    # strength: a degree in the words
    if d.get("strength") is not None:
        if words:
            lv = degree.level(d["strength"])
            words = degree.soften(words, d["strength"], degree.declared(__file__)) or None
            approx["strength"] = {"written": "the words as written", "less": "the degree in the words turned down one step",
                                  "light": "every phrase of the words made slight", "none": "no words at strength 0"}[lv]
        else:
            drop("strength", "there are no words to apply it to" if emo is None else "continuing from the exemplar, there are no words")

    # events: one marker at the start of the text
    text = str(item.get("text") or "")
    events = [e for e in (d.get("events") or []) if isinstance(e, dict)]
    if d.get("events"):
        known = [e for e in events if e.get("kind") in EVENTS]
        if not known:
            drop("events", "none of the events is one of the model's sounds (" + ", ".join(EVENTS) + ")")
        else:
            first = known[0]
            text = f"[{first['kind']}]{text}"
            notes = []
            if first.get("at", "start") != "start":
                notes.append(f"{first['kind']} put at the start of the line, not at {first.get('at')!r}")
            if len(events) > 1:
                notes.append(f"only {first['kind']}: one sound per line")
            if notes:
                approx["events"] = "; ".join(notes)
            else:
                applied.append("events")

    # continuing: from the exemplar, else (no words) from the voice clip itself
    cont, cont_from = emo, "exemplar" if emo is not None else None
    if not words and emo is None and ends_sentence(ref.get("text")) and ref_dur is not None and 3.0 <= ref_dur <= 15.0:
        cont, cont_from = ref, "voice clip"

    # takes: another seed each
    takes = d.get("takes")
    n = max(1, int(takes)) if isinstance(takes, (int, float)) and not isinstance(takes, bool) else 1
    seed = int(item.get("seed") or 0)
    seeds = [seed + TAKE_SEED * k for k in range(n)]
    if takes is not None:
        applied.append("takes")

    for k, v in d.items():  # anything else asked for is not a control of this model
        if k not in CONTROLS and v is not None:
            drop(k, "not a control VoxCPM2 has")

    req = {"text": text, "ref": ref["audio"], "seed": seeds[0], "steps": int(s["steps"]), "cfg": float(s["cfg"])}
    if words:
        req["instruct"] = words
    if cont is not None:
        req.update(prompt_wav=cont["audio"], prompt_text=str(cont.get("text") or "").strip())
    pieces = voxcpm_text.pieces(text)
    native = {"text": text, "instruct": words, "style": words, "continue_from": cont_from, "seeds": seeds, "takes": n, "steps": req["steps"], "cfg": req["cfg"],
              "pieces": len(pieces)}
    report = {"applied": applied, "approximated": approx, "dropped": dropped, "native": native, "why": why,
              "flags": ["split_long_line"] if len(pieces) > 1 else []}
    return req, report


def description(item):
    """design_voice/1: (the words that design the voice, the style text joined to them or ""): who speaks, then how this
    take is said. ValueError when the item describes no voice."""
    d = item.get("direction") if isinstance(item.get("direction"), dict) else {}
    who = str(item.get("description") or "").strip().strip("()（）").strip()
    how = str(d.get("style_text") or "").strip().strip("()（）").strip()
    if not who:
        raise ValueError("A voice is designed from a description of it: the item has none.")
    if not how:
        return who, ""
    zh = bool(re.search(r"[\u3400-\u9fff]", who))
    return who.rstrip(".。,， ") + ("，" if zh else ", ") + how, how
