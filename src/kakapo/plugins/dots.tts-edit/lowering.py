"""dots.tts.edit's own instruction language: the edits of edit_speech/1 (CONTRACTS.md section 8) turned into the
tagged instructions the model reads, in passes. Standard library only; the worker (worker.py) lowers every item with
it, and the studio's line editor loads this file to check edits and show the instructions before anything is made.

dots.tts.edit (studio-dots-ai, Apache-2.0) changes an existing recording as an instruction says: the transcript with
XML-style tags around the words they change. Every operation the model was trained on is offered, with the limits of
the makers' own playground (apps/edit_playground/editing.py in their repository):

  span edits (over words)   emotion   <emo type="happy|angry|sad|afraid|disgusted|melancholic|surprised|calm" level="1-3">
                                      or <emo desc="a few words of how it sounds">
                            pitch     <pitch, semitones=-9|-7|-5|5|7|9>
                            rate      <rate, factor=0.55-0.99 | 1.01-1.95> (0.01 steps)
                            replace   <sub targ="new words">old words</sub>
                            delete    <del>words</del>
  point edits (between)     insert    <ins>new words</ins>
                            pause     <pause act="ins|red" level="1-3"/>   (add a pause, or shorten one)
  whole recording           enhance   <enhance>...</enhance>               (clean up noise and room)

One instruction never nests or overlaps tags (the model was not trained on nested tags): a point edit may sit at the
edge of a span edit but not inside it, and two point edits cannot share a place. Edits that do overlap (a line made
slower and sad, a pause inside a sad sentence) are made in passes, each on the result of the one before
(plan_passes): edits of how words are said go first, in the order they were added, and edits of the words themselves
(replace, insert, delete) last, so every pass still reads the line's original words. Two edits of the same kind cannot
cover the same words, nor two word edits the same words. Positions are offsets in Unicode code points into the line's
text. parse_instruction reads an instruction written by hand back into edits; compile_code runs instructions written
by hand (one per pass) exactly as written.

options() checks the model's settings (the run's options in edit_speech/1, declared in plugin.toml's [op.options]).
"""
import html
import re

EMOTIONS = ("happy", "angry", "sad", "afraid", "disgusted", "melancholic", "surprised", "calm")
EMOTION_LEVELS = (1, 2, 3)
PITCH_SEMITONES = (-9, -7, -5, 5, 7, 9)
PAUSE_ACTIONS = ("ins", "red")
PAUSE_LEVELS = (1, 2, 3)
RATE_MIN, RATE_MAX = 0.55, 1.95
SPAN_KINDS = ("emotion", "pitch", "rate", "replace", "delete")
SAY_KINDS = ("emotion", "pitch", "rate")  # what new words can be given (a pass after the word edit)
SAY_KEYS = ("type", "level", "desc", "semitones", "factor")
POINT_KINDS = ("insert", "pause")
TEXT_KINDS = ("replace", "delete", "insert")
DESC_MAX = 120  # characters of a described emotion (the model's descriptions are 3-8 words / 4-16 characters)
# the model's options, with the makers' defaults (playground: 32 steps, guidance 1.0, speaker guidance 1.5, Euler). Speaker
# guidance is on for every edit here: with the makers' "auto" an emotion-only edit runs without it, and on line 3 of the
# sample chapter that moved the voice as far from the original as another character's (CAM++ similarity 0.47-0.50,
# against 0.75-0.79 with it on and 0.58 for the voice's own other lines; work/voice_check)
OPTIONS = {"num_steps": (1, 32, 32), "guidance_scale": (0.0, 3.0, 1.0), "speaker_scale": (0.0, 3.0, 1.5)}
ODE_METHODS = ("euler", "midpoint", "rk4")
DEFAULT_SEED = 20260414
# tags the model reads: literal text containing one would be read as an edit
_TAG = re.compile(r"</?\s*(sub|ins|del|emo|pitch|rate|pause|enhance|bg|spk_transfer)\b", re.I)


class EditError(ValueError):
    pass


def _literal(text, label):
    if not isinstance(text, str) or not text.strip():
        raise EditError(f"{label} is empty")
    if _TAG.search(text):
        raise EditError(f"{label} contains markup the model would read as an edit")
    return text


def _int(v, label):
    if isinstance(v, bool):
        raise EditError(f"{label} must be a whole number")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise EditError(f"{label} must be a whole number") from None
    if f != int(f):
        raise EditError(f"{label} must be a whole number")
    return int(f)


# How long a slowed line comes out against the factor the model is given (MLX editor, Best quality): mean length over
# 6 lines (4 English voices, 1 Mandarin, 2 seeds each) of what 0.9, 0.85, 0.8, 0.7 and 0.6 made, e.g. 0.7 -> 1.29x as long
# (1.24-1.34), 0.6 -> 1.45x (1.44-1.53); 0.55 extrapolated. The model reaches about 65% of the slowing it is asked for.
SLOW_CURVE = [(1.0, 1.0), (0.9, 1.04), (0.85, 1.11), (0.8, 1.15), (0.7, 1.29), (0.6, 1.45), (0.55, 1.53)]


def model_rate(f):
    """The factor to give the model so that a slowed line comes out as slow as `f` asks (1/f as long), from SLOW_CURVE;
    as slow as the model goes (RATE_MIN) when it cannot reach it. Faster factors are given as they are (not measured)."""
    if f >= 1.0:
        return f
    want = 1.0 / f
    for (f1, l1), (f2, l2) in zip(SLOW_CURVE, SLOW_CURVE[1:]):
        if l1 <= want <= l2:
            m = f1 + (f2 - f1) * (want - l1) / (l2 - l1)
            return min(0.99, max(RATE_MIN, round(m, 2)))
    return RATE_MIN


def user_rate(m):
    """The speed a model factor reaches (the inverse of model_rate): what the visual view shows for a written tag."""
    if m >= 1.0:
        return m
    for (f1, l1), (f2, l2) in zip(SLOW_CURVE, SLOW_CURVE[1:]):
        if f2 <= m <= f1:
            reached = l1 + (l2 - l1) * (f1 - m) / (f1 - f2)
            return min(0.99, round(1.0 / reached, 2))
    return round(1.0 / SLOW_CURVE[-1][1], 2)


def rate_factor(v):
    """A rate factor as the model takes it: 0.55-0.99 or 1.01-1.95 in steps of 0.01."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise EditError("speed must be a number") from None
    if abs(f * 100 - round(f * 100)) > 1e-6:
        raise EditError("speed must use steps of 0.01")
    f = round(f, 2)
    if not RATE_MIN <= f <= RATE_MAX or f == 1.0:
        raise EditError("speed must be 0.55-0.99 (slower) or 1.01-1.95 (faster)")
    return f


def clean_op(op, n):
    """One operation from the page, checked: {"kind", "start", "end", ...its parameters}. n: length of the line."""
    if not isinstance(op, dict):
        raise EditError("an edit must be an object")
    kind = op.get("kind")
    if kind not in SPAN_KINDS + POINT_KINDS:
        raise EditError(f"unknown edit {kind!r}")
    start = _int(op.get("start"), "start")
    end = _int(op.get("end", start), "end")
    if kind in POINT_KINDS:
        if start != end or not 0 <= start <= n:
            raise EditError(f"{kind}: a place between words is needed")
    elif not 0 <= start < end <= n:
        raise EditError(f"{kind}: choose the words it applies to")
    out = {"kind": kind, "start": start, "end": end}
    if kind == "emotion":
        desc = op.get("desc")
        if desc not in (None, ""):
            desc = _literal(str(desc), "the description").strip()
            if len(desc) > DESC_MAX:
                raise EditError(f"the description is longer than {DESC_MAX} characters")
            out["desc"] = desc
        else:
            if op.get("type") not in EMOTIONS:
                raise EditError(f"unknown emotion {op.get('type')!r}")
            level = _int(op.get("level", 2), "emotion level")
            if level not in EMOTION_LEVELS:
                raise EditError("emotion level must be 1, 2 or 3")
            out.update(type=op["type"], level=level)
    elif kind == "pitch":
        st = _int(op.get("semitones"), "pitch")
        if st not in PITCH_SEMITONES:
            raise EditError("pitch must be -9, -7, -5, +5, +7 or +9 semitones")
        out["semitones"] = st
    elif kind == "rate":
        out["factor"] = rate_factor(op.get("factor"))
    elif kind == "replace":
        out["text"] = _literal(op.get("text"), "the new words")
    elif kind == "insert":
        out["text"] = _literal(op.get("text"), "the inserted words")
    say = op.get("say") or ({"kind": "emotion", **op["emo"]} if isinstance(op.get("emo"), dict) else op.get("emo"))
    if kind in ("replace", "insert") and say:  # how the new words are said: an edit on them, in a pass after
        if not isinstance(say, dict) or say.get("kind") not in SAY_KINDS:
            raise EditError("how the new words are said: an emotion, a description, a pitch or a speed")
        e = clean_op({**{k: v for k, v in say.items() if k in SAY_KEYS}, "kind": say["kind"], "start": 0, "end": 1}, 1)
        out["say"] = {k: e[k] for k in ("kind",) + SAY_KEYS if k in e}
    elif kind == "pause":
        if op.get("act") not in PAUSE_ACTIONS:
            raise EditError("pause: add (ins) or shorten (red)")
        level = _int(op.get("level", 2), "pause level")
        if level not in PAUSE_LEVELS:
            raise EditError("pause level must be 1, 2 or 3")
        out.update(act=op["act"], level=level)
    return out


def check(text, ops):
    """The operations, checked against the line and each other, in the order they appear in the line."""
    if not isinstance(text, str) or not text.strip():
        raise EditError("the line has no text")
    if _TAG.search(text):
        raise EditError("the line's text contains markup the model would read as an edit")
    n = len(text)
    ops = [clean_op(o, n) for o in (ops or [])]
    spans = sorted((o for o in ops if o["kind"] in SPAN_KINDS), key=lambda o: o["start"])
    for a, b in zip(spans, spans[1:]):
        if b["start"] < a["end"]:
            raise EditError(f"two edits overlap ({a['kind']} and {b['kind']} on “{text[b['start']:min(a['end'], b['end'])]}”); edits cannot be inside each other")
    points = [o for o in ops if o["kind"] in POINT_KINDS]
    seen = set()
    for p in points:
        if p["start"] in seen:
            raise EditError("two edits at the same place between words")
        seen.add(p["start"])
        for s in spans:
            if s["start"] < p["start"] < s["end"]:
                raise EditError(f"a {p['kind']} cannot be inside the words of a {s['kind']} edit")
    # in the line's order; a point edit at the start of a span comes before it
    return sorted(ops, key=lambda o: (o["start"], o["kind"] in SPAN_KINDS))


def _tag(o, sel):
    e = lambda s: html.escape(s, quote=True)
    k = o["kind"]
    if k == "emotion":
        head = f'<emo desc="{e(o["desc"])}">' if "desc" in o else f'<emo type="{o["type"]}" level="{o["level"]}">'
        return f"{head}{e(sel)}</emo>"
    if k == "pitch":
        return f"<pitch, semitones={o['semitones']}>{e(sel)}</pitch>"
    if k == "rate":
        return f"<rate, factor={format(model_rate(o['factor']), '.2f').rstrip('0').rstrip('.')}>{e(sel)}</rate>"
    if k == "replace":
        return f'<sub targ="{e(o["text"])}">{e(sel)}</sub>'
    if k == "delete":
        return f"<del>{e(sel)}</del>"
    if k == "insert":
        return f"<ins>{e(o['text'])}</ins>"
    return f'<pause act="{o["act"]}" level="{o["level"]}"/>'


_WORDISH = re.compile(r"[A-Za-z0-9'’\-]")


def _join_at(parts):
    """The words after the text edits, spaced as written (a space between two Latin words, none next to Chinese), and
    where each part starts in them (None for an empty part)."""
    out, at = "", []
    for p in (x.strip() for x in parts):
        if not p:
            at.append(None)
            continue
        if out and (_WORDISH.match(p[0]) or p[0] in "([“\"") and (_WORDISH.match(out[-1]) or out[-1] in ",.;:!?)]”\"…"):
            out += " "
        at.append(len(out))
        out += p
    return out, at


def _join(parts):
    return _join_at(parts)[0]


MAX_PASSES = 3  # each pass is a whole edit of the recording: more would wear the voice down


def _compile_pass(text, ops, enhance):
    """One instruction from edits that do not conflict (check): {"instruction", "target_text", "ops"}."""
    ops = check(text, ops)
    e = lambda s: html.escape(s, quote=True)
    parts, words, kept, cur, new_at = [], [], [], 0, []
    for o in ops:
        if o["start"] > cur:
            parts.append(e(text[cur:o["start"]]))
            kept.append(text[cur:o["start"]])
        sel = text[o["start"]:o["end"]]
        parts.append(_tag(o, sel))
        if o["kind"] in TEXT_KINDS:
            words.append("".join(kept))
            kept = []
            if o["kind"] != "delete":
                new_at.append((o, len(words)))
                words.append(o["text"])
        else:
            kept.append(sel)
        cur = max(cur, o["end"])
    parts.append(e(text[cur:]))
    kept.append(text[cur:])
    words.append("".join(kept))
    ins = "".join(parts)
    if enhance:
        ins = f"<enhance>{ins}</enhance>"
    changed = any(o["kind"] in TEXT_KINDS for o in ops)
    target, at = _join_at(words) if changed else (text, [])
    spans = [(o, at[k], at[k] + len(o["text"].strip())) for o, k in new_at if at[k] is not None]  # the new words, in `target`
    return {"instruction": ins, "target_text": target, "ops": ops, "text": text, "new_words": spans}


def _covers(a, b):
    """Do two edits claim the same words (or the same place)?"""
    if a["kind"] in POINT_KINDS and b["kind"] in POINT_KINDS:
        return a["start"] == b["start"]
    if a["kind"] in POINT_KINDS or b["kind"] in POINT_KINDS:
        p, sp = (a, b) if a["kind"] in POINT_KINDS else (b, a)
        return sp["start"] < p["start"] < sp["end"]
    return a["start"] < b["end"] and b["start"] < a["end"]


def _split_around(ops):
    """A span edit with a pause, an insert or a deletion inside it is cut in two around it, the same edit on both sides
    (as the makers' data writes it: <emo …>…</emo><pause …/><emo …>…</emo>), so they fit one pass. Nothing is lost:
    a point has no words, deleted words are gone. Edits that share words (slower and sad) still need passes."""
    inner = [o for o in ops if o["kind"] in POINT_KINDS or o["kind"] == "delete"]
    out = []
    for o in ops:
        if o["kind"] not in ("emotion", "pitch", "rate"):
            out.append(o)
            continue
        pieces = [(o["start"], o["end"])]
        for x in inner:
            nxt = []
            for a, b in pieces:
                if x["kind"] == "delete" and x["start"] < b and a < x["end"]:
                    nxt += [r for r in ((a, x["start"]), (x["end"], b)) if r[1] > r[0]]
                elif x["kind"] in POINT_KINDS and a < x["start"] < b:
                    nxt += [(a, x["start"]), (x["start"], b)]
                else:
                    nxt.append((a, b))
            pieces = nxt
        out += [{**o, "start": a, "end": b, "_of": id(o)} for a, b in pieces]
    return out


def _rejoin(p):
    """Pieces of one span edit that landed in the same pass with nothing between them become one span again."""
    p = sorted(p, key=lambda o: (o["start"], o["kind"] in SPAN_KINDS))
    out = []
    for o in p:
        last = next((x for x in reversed(out) if x.get("_of") is not None and x.get("_of") == o.get("_of")), None)
        between = last is not None and any(x is not last and last["end"] <= x["start"] <= o["start"] and x["kind"] in POINT_KINDS + ("delete",) for x in out + p)
        if last is not None and last["end"] == o["start"] and not between:
            last["end"] = o["end"]
        else:
            out.append(dict(o))
    return [{k: v for k, v in o.items() if k != "_of"} for o in out]


def plan_passes(text, ops):
    """The edits, checked, as passes of non-conflicting edits: [[op, ...], ...]. Edits of how words are said go, by where
    they start in the line (in the order given where they start together), to the first pass they fit in: that needs
    the fewest passes there can be, as many as the most edits stacked on one word. Edits of the words go last, in one pass. EditError when two edits
    of the same kind (or two word edits) claim the same words, or more than MAX_PASSES passes would be needed."""
    if not isinstance(text, str) or not text.strip():
        raise EditError("the line has no text")
    ops = [clean_op(o, len(text)) for o in (ops or [])]
    for k, a in enumerate(ops):
        for b in ops[:k]:
            same = a["kind"] == b["kind"] or (a["kind"] in TEXT_KINDS and b["kind"] in TEXT_KINDS)
            if same and _covers(a, b):
                what = "word" if a["kind"] in TEXT_KINDS else a["kind"]
                raise EditError(f"two {what} edits on the same words (“{text[a['start']:a['end']] or text[a['start']:a['start'] + 6]}”): change the first one instead")
    ops = _split_around(ops)
    passes = []
    for o in sorted((x for x in ops if x["kind"] not in TEXT_KINDS), key=lambda x: x["start"]):  # stable: the given order where equal
        for p in passes:
            if not any(_covers(o, x) for x in p):
                p.append(o)
                break
        else:
            passes.append([o])
    words = [x for x in ops if x["kind"] in TEXT_KINDS]
    if words:
        if passes and not any(_covers(w, x) for w in words for x in passes[-1]):
            passes[-1].extend(words)
        else:
            passes.append(words)
    passes = [_rejoin(p) for p in passes]
    if len(passes) > MAX_PASSES:
        raise EditError(f"these edits need {len(passes)} passes over the recording; at most {MAX_PASSES} keep the voice (fewer edits on the same words)")
    return passes


def compile_edit(text, ops, enhance=False):
    """{"passes": [{"instruction", "target_text", "ops"}, ...] (one per pass), "instruction": the passes' instructions,
    one per line, "target_text": the words the last pass says, "ops": the checked edits}. Clean-up (enhance) goes with
    the last pass. (The worker hands the model no target text: its own parser derives it from the instruction.)"""
    passes = plan_passes(text, ops)
    if not passes and not enhance:
        raise EditError("no edits yet")
    passes = passes or [[]]
    out = [_compile_pass(text, p, enhance and k == len(passes) - 1) for k, p in enumerate(passes)]
    after = [{**o["say"], "start": a, "end": b} for x in out for o, a, b in x["new_words"] if o.get("say") and b > a]
    if after:  # how the new words are said: they exist only after the word pass, so a pass on the new words follows it
        out = _absorb(text, out, after)  # a whole earlier pass that fits beside it goes into it: one pass fewer
        if len(out) >= MAX_PASSES:
            raise EditError(f"how the new words are said needs one more pass; at most {MAX_PASSES} keep the voice (fewer edits on the same words)")
        out.append(_compile_pass(out[-1]["target_text"], after, False))
    for x in out:
        x.pop("new_words", None)
    return {"passes": out, "instruction": "\n".join(x["instruction"] for x in out), "target_text": out[-1]["target_text"],
            "ops": [o for x in out[:len(passes)] for o in x["ops"]]}


def _absorb(text, out, after):
    """Moves whole passes before the word pass into the pass on the new words (`after`, extended in place) when every
    edit of the pass is on words the word edits leave as they are (found again in the new text, at most 3 characters
    from where the changes before them put it) and nothing collides. Returns the passes left."""
    words_pass = out[-1]
    textops = [o for o in words_pass["ops"] if o["kind"] in TEXT_KINDS]
    target = words_pass["target_text"]
    if not textops:
        return out

    def moved(o):
        if any(_covers(o, t) or (o["kind"] in POINT_KINDS and o["start"] in (t["start"], t["end"])) for t in textops):
            return None
        shift = sum(len(t.get("text", "").strip()) - (t["end"] - t["start"]) for t in textops if t["end"] <= o["start"] and t["start"] < o["start"] or t["end"] < o["start"])
        if o["kind"] in POINT_KINDS:  # a place: after the words before it
            left = text[max(0, o["start"] - 4):o["start"]]
            k = target.find(left, max(0, o["start"] + shift - len(left) - 3)) if left else 0
            return None if k < 0 or abs(k + len(left) - (o["start"] + shift)) > 3 else {**o, "start": k + len(left), "end": k + len(left)}
        w = text[o["start"]:o["end"]]
        k = target.find(w, max(0, o["start"] + shift - 3))
        return None if k < 0 or abs(k - (o["start"] + shift)) > 3 else {**o, "start": k, "end": k + len(w)}

    keep = []
    for x in out[:-1]:
        if any(o["kind"] in TEXT_KINDS for o in x["ops"]):
            keep.append(x)
            continue
        m = [moved(o) for o in x["ops"]]
        try:
            ok = all(m) and bool(check(target, after + m))
        except EditError:
            ok = False
        if ok:
            after.extend(m)
        else:
            keep.append(x)
    return keep + [words_pass]


# ---------------- an instruction written by hand -> edits
_TOKEN = re.compile(
    r'<emo\s+type="(?P<etype>[a-z]+)"\s+level="(?P<elevel>\d)"\s*>(?P<ebody>.*?)</emo>'
    r'|<emo\s+desc="(?P<edesc>[^"]*)"\s*>(?P<dbody>.*?)</emo>'
    r'|<pitch,\s*semitones=(?P<st>[+-]?\d+)\s*>(?P<pbody>.*?)</pitch>'
    r'|<rate,\s*factor=(?P<factor>[0-9.]+)\s*>(?P<rbody>.*?)</rate>'
    r'|<sub\s+targ="(?P<targ>[^"]*)"\s*>(?P<sbody>.*?)</sub>'
    r'|<del>(?P<delbody>.*?)</del>'
    r'|<ins>(?P<insbody>.*?)</ins>'
    r'|<pause\s+act="(?P<act>[a-z]+)"\s+level="(?P<plevel>\d)"\s*/>', re.S)


def parse_instruction(text, instruction):
    """An instruction in the model's tags -> {"ops", "enhance"}: the edits it makes on the line `text`. The words outside
    and inside the tags must be the line's own words (to change words: <sub targ="new">old</sub>, <ins>new</ins>,
    <del>old</del>). EditError with the reason when it is not something the model reads, or not this line."""
    ins = (instruction or "").strip()
    enhance = False
    m = re.fullmatch(r"<enhance>(.*)</enhance>", ins, re.S)
    if m:
        ins, enhance = m.group(1), True
    ops, words, pos, cur = [], [], 0, 0
    u = html.unescape
    for t in _TOKEN.finditer(ins):
        plain = ins[cur:t.start()]
        if "<" in plain or ">" in plain:
            bad = re.search(r"<[^>]*>?", plain).group(0)
            raise EditError(f"not a tag the model reads: {bad}")
        words.append(u(plain))
        pos += len(u(plain))
        g = t.groupdict()
        body = next((g[k] for k in ("ebody", "dbody", "pbody", "rbody", "sbody", "delbody") if g[k] is not None), None)
        if body is not None and ("<" in body or ">" in body):
            raise EditError("tags cannot be inside other tags: one instruction never nests (stack edits as passes, one per line)")
        start = pos
        if body is not None:
            words.append(u(body))
            pos += len(u(body))
        if g["etype"] is not None:
            ops.append({"kind": "emotion", "start": start, "end": pos, "type": g["etype"], "level": int(g["elevel"])})
        elif g["edesc"] is not None:
            ops.append({"kind": "emotion", "start": start, "end": pos, "desc": u(g["edesc"])})
        elif g["st"] is not None:
            ops.append({"kind": "pitch", "start": start, "end": pos, "semitones": int(g["st"])})
        elif g["factor"] is not None:
            ops.append({"kind": "rate", "start": start, "end": pos, "factor": user_rate(float(g["factor"]))})  # the speed it reaches
        elif g["targ"] is not None:
            ops.append({"kind": "replace", "start": start, "end": pos, "text": u(g["targ"])})
        elif g["delbody"] is not None:
            ops.append({"kind": "delete", "start": start, "end": pos})
        elif g["insbody"] is not None:
            ops.append({"kind": "insert", "start": pos, "end": pos, "text": u(g["insbody"])})
        else:
            ops.append({"kind": "pause", "start": pos, "end": pos, "act": g["act"], "level": int(g["plevel"])})
        cur = t.end()
    rest = ins[cur:]
    if "<" in rest or ">" in rest:
        raise EditError(f"not a tag the model reads: {re.search(r'<[^>]*>?', rest).group(0)}")
    words.append(u(rest))
    if "".join(words).strip() != text.strip():
        raise EditError("the words outside the tags must be the line's own words; to change words use <sub targ=\"new\">old</sub>, <ins>new</ins> or <del>old</del>")
    lead = len("".join(words)) - len("".join(words).lstrip())
    for o in ops:  # positions in the line's own text (the instruction may differ only in leading space)
        o["start"] -= lead
        o["end"] -= lead
    return {"ops": check(text, ops), "enhance": enhance}


def compile_code(text, instructions):
    """Instructions written by hand, one per pass -> the same as compile_edit, run exactly as written. Each line reads the
    words the lines above it leave: after a line that changes words, the next lines are written on the new words.
    "ops" are the edits on the line's own words for the visual view; one emotion, pitch or speed exactly on a word edit's
    new words comes back as how those words are said, and "visual" is False when a line has anything else the visual
    view cannot show."""
    lines = [x.strip() for x in (instructions or []) if x and x.strip()]
    if not lines:
        raise EditError("no instruction yet")
    if len(lines) > MAX_PASSES:
        raise EditError(f"at most {MAX_PASSES} passes (one instruction per line)")
    out, ui_ops, visual, cur, news = [], [], True, text, None
    for k, line in enumerate(lines):
        try:
            p = parse_instruction(cur, line)
        except EditError as ex:
            raise EditError(f"line {k + 1}: {ex}{' (this line reads the new words of the line above)' if cur != text else ''}") from None
        c = _compile_pass(cur, p["ops"], p["enhance"])
        c["instruction"] = line
        if cur == text:
            ui_ops += c["ops"]
        else:  # on new words: an emotion exactly on a word edit's new words is how they are said
            for o in c["ops"]:
                hit = next((w for w, a, b in news or [] if o["kind"] in SAY_KINDS and (o["start"], o["end"]) == (a, b) and not w.get("say")), None)
                if hit is not None:
                    hit["say"] = {x: o[x] for x in ("kind",) + SAY_KEYS if x in o}
                else:
                    visual = False
        if any(o["kind"] in TEXT_KINDS for o in c["ops"]):
            if cur != text:
                visual = False
            cur, news = c["target_text"], c["new_words"]
        c.pop("new_words", None)
        out.append(c)
    return {"passes": out, "instruction": "\n".join(lines), "target_text": out[-1]["target_text"], "ops": ui_ops,
            "enhance": any(x["instruction"].startswith("<enhance>") for x in out), "visual": visual}


def options(o):
    """The model's settings from the page, checked, with the makers' defaults for what is not given."""
    o = dict(o or {})
    out = {}
    for k, (lo, hi, default) in OPTIONS.items():
        v = o.get(k, default)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise EditError(f"{k} must be a number") from None
        if not lo <= v <= hi:
            raise EditError(f"{k} must be {lo:g}-{hi:g}")
        if k == "num_steps" and v != int(v):
            raise EditError("num_steps must be a whole number")
        out[k] = int(v) if k == "num_steps" else round(v, 3)
    xv = o.get("use_xvector", True)  # on by default: off (the makers' "auto" for emotion-only edits) lost the voice
    if xv not in ("auto", True, False):
        raise EditError('speaker guidance must be "auto", true or false')
    out["use_xvector"] = xv
    m = o.get("ode_method", "euler")
    if m not in ODE_METHODS:
        raise EditError(f"solver must be one of {', '.join(ODE_METHODS)}")
    out["ode_method"] = m
    out["seed"] = _int(o.get("seed", DEFAULT_SEED), "seed") % 2**31
    return out
