"""Templates: ready starts for what people make, beside opening a book (an audiobook). The page lists them under New ›
Start from a Template…, and one press makes the thing, filled in, so there is something to work on straight away.

    listing()                         # every template here, for the page: id, title, about, icon, start, next
    start("podcast", "en", shelf=shelf, store=store)    # makes it: {"start": "script", "chapter": n} or {"start": "timeline", "project": pid}

A template is data: one TOML file per template in this folder (a new template is a new file). A file says:

    id    = "podcast"                       # lower-case letters, digits and "-"
    order = 10                              # where it is listed (smaller first)
    icon  = "mic"                           # one of ICONS, the page's own icons
    title = {en = "Podcast", zh = "播客"}
    about = {en = "…", zh = "…"}            # one sentence: what it is for
    next  = {en = "…", zh = "…"}            # one sentence, shown once it is made: what to do first
    start = "script" | "timeline"

`script`: a chapter of your own (the screen an audiobook's chapter has: split into lines, give the speakers voices,
generate, add music and sounds under it), its text the template's `script.en` and `script.zh` (multi-line strings), named
by its title. A script written as "Name: what they say", one speech per line, is split by those names (script.py
script_lines); prose is split like a book.

A script template may set up the music and sounds that go under it ([[make]]), each an Add task (recipes/add.toml) made
ready with its description and length, offered on the chapter's timeline until it is made or removed:

    [[make]]
    task   = "add-music" | "add-effect"
    at     = "start"      # under the first line
           | "end"        # after the last line
           | "under"      # under the whole piece, as long as it is (at least dur_s)
           | "cues"       # one for each direction of the script ("[Three slow knocks.]"), its words the description,
                          # under the line after it (after the last line when none follows)
    prompt = {en = "…", zh = "…"}           # what it sounds like (not for "cues")
    dur_s  = 12                             # seconds

A script template may also say who its speakers are ([[cast]]), so they are cast as soon as the script is split, with
no LLM: each gets a free voice of the bank whose voice card fits their gender and age (casting/cast.py by_profile), and
one no voice fits is read by the narrator until given one:

    [[cast]]
    name   = {en = "Maya", zh = "小雨"}     # as the script names them
    gender = "female" | "male"
    age    = "child" | "young" | "middle-aged" | "old"

The chapter keeps them as its "cast" ({name: {gender, age}}, books.Shelf.own_cast) in the language it was made in.

A script template may give the length the piece should be (target_s = 30, seconds, 5 to 600): the chapter keeps it
(books.Shelf.own_target), the timeline shows the reading's length against it and offers to fit the lines' speed to it,
and music set up "under" the whole piece is made that long.

The chapter keeps what is set up as its "todo" (books.Shelf.own_todo): [{task, at, prompt, dur_s, line?, quote?}] in the
language it was made in; a cue's `line` is the line the split by names puts after it, and `quote` that line's first
words, so the page finds it again after the script is changed.

`timeline`: a project on the timeline, named by its title, with the template's tracks ([[track]]: name {en, zh}, kind
dialogue | music | effects, layout anchored | flow), which may be none: importing a file makes its own track. The
project says which template it came from (its "template": {id, next}), so the empty timeline says what to do first.

Every text is given in English and Chinese, the two languages of the page; load() checks all of it."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
LANGS = ("en", "zh")
STARTS = ("script", "timeline")
ICONS = ("mic", "people", "speaker", "wave", "tracks", "doc", "sparkles", "ear", "book", "person")
TRACK_KINDS = ("dialogue", "music", "effects")
LAYOUTS = ("anchored", "flow")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
TITLE_MAX, SENTENCE_MAX, SCRIPT_MAX = 40, 300, 20_000
TASKS = ("add-music", "add-effect")
ATS = ("start", "end", "under", "cues")
DUR_MOST = 600  # seconds: the longest an Add task is asked for here
CUE_S = 4       # a cue's length when the template gives none
QUOTE = 24      # characters of a line kept to find it again
TARGET_MOST = 600  # seconds: a length target is for a short piece
GENDERS = ("female", "male")
AGES = ("child", "young", "middle-aged", "old")


class TemplateError(ValueError):
    """A template that cannot be loaded or made; the message is one plain sentence, status the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def _words(t, key, d, most):
    v = d.get(key)
    if not isinstance(v, dict) or any(not isinstance(v.get(lang), str) or not v[lang].strip() for lang in LANGS):
        raise TemplateError(f"Template {t}: {key} must give en and zh.")
    if any(len(v[lang]) > most for lang in LANGS):
        raise TemplateError(f"Template {t}: {key} is longer than {most} characters.")
    return {lang: v[lang].strip() for lang in LANGS}


def _check(d, where):
    t = d.get("id")
    if not isinstance(t, str) or not ID_RE.match(t):
        raise TemplateError(f"{where}: id must be lower-case letters, digits and '-'.")
    if d.get("start") not in STARTS:
        raise TemplateError(f"Template {t}: start must be one of {', '.join(STARTS)}.")
    if d.get("icon") not in ICONS:
        raise TemplateError(f"Template {t}: icon must be one of {', '.join(ICONS)}.")
    out = {"id": t, "order": int(d.get("order", 100)), "icon": d["icon"], "start": d["start"],
           "title": _words(t, "title", d, TITLE_MAX), "about": _words(t, "about", d, SENTENCE_MAX), "next": _words(t, "next", d, SENTENCE_MAX)}
    if d["start"] == "script":
        out["script"] = _words(t, "script", d, SCRIPT_MAX)
        if d.get("track"):
            raise TemplateError(f"Template {t}: a script template has no tracks (its chapter has its own Music and Sounds).")
        out["make"] = [_make(t, m) for m in d.get("make") or []]
        out["cast"] = [_cast(t, c) for c in d.get("cast") or []]
        out["target_s"] = None
        if "target_s" in d:
            s = d["target_s"]
            if isinstance(s, bool) or not isinstance(s, (int, float)) or not 5 <= s <= TARGET_MOST:
                raise TemplateError(f"Template {t}: target_s is the length the piece should be, 5 to {TARGET_MOST} seconds.")
            out["target_s"] = float(s)
        for lang in LANGS:
            names = [c["name"][lang] for c in out["cast"]]
            if len(set(names)) != len(names):
                raise TemplateError(f"Template {t}: a speaker is described twice.")
            missing = [n for n in names if not re.search(rf"^\s*{re.escape(n)}\s*[:：]", out["script"][lang], re.M)]
            if missing:
                raise TemplateError(f"Template {t}: the {lang} script has no lines of {', '.join(missing)}.")
    else:
        if "script" in d or "make" in d or "cast" in d or "target_s" in d:
            raise TemplateError(f"Template {t}: a timeline template has no script, nor music and sounds set up under one.")
        tracks = []
        for x in d.get("track") or []:
            if x.get("kind") not in TRACK_KINDS:
                raise TemplateError(f"Template {t}: a track's kind must be one of {', '.join(TRACK_KINDS)}.")
            if x.get("layout", "anchored") not in LAYOUTS:
                raise TemplateError(f"Template {t}: a track's layout must be one of {', '.join(LAYOUTS)}.")
            tracks.append({"name": _words(t, "name", x, TITLE_MAX), "kind": x["kind"], "layout": x.get("layout", "anchored")})
        out["tracks"] = tracks
    return out


def _make(t, m):
    if not isinstance(m, dict) or m.get("task") not in TASKS:
        raise TemplateError(f"Template {t}: what it sets up is one of the tasks {', '.join(TASKS)}.")
    if m.get("at") not in ATS:
        raise TemplateError(f"Template {t}: where a {m['task']} goes (at) is one of {', '.join(ATS)}.")
    dur = m.get("dur_s", CUE_S if m["at"] == "cues" else None)
    if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not 0 < dur <= DUR_MOST:
        raise TemplateError(f"Template {t}: dur_s of a {m['task']} is a number of seconds up to {DUR_MOST}.")
    x = {"task": m["task"], "at": m["at"], "dur_s": dur}
    if m["at"] == "cues":
        if "prompt" in m:
            raise TemplateError(f"Template {t}: a cue's own words are its description; it has no prompt.")
    else:
        x["prompt"] = _words(t, "prompt", m, SENTENCE_MAX)
    return x


def _cast(t, c):
    if not isinstance(c, dict):
        raise TemplateError(f"Template {t}: a speaker is a table with name, gender and age.")
    if c.get("gender") not in GENDERS or c.get("age") not in AGES:
        raise TemplateError(f"Template {t}: a speaker's gender is one of {', '.join(GENDERS)} and age one of {', '.join(AGES)}.")
    return {"name": _words(t, "name", c, TITLE_MAX), "gender": c["gender"], "age": c["age"]}


def cast(x, lang):
    """Who template x's speakers are, in lang, as a chapter keeps them (its "cast"): {name: {gender, age}}."""
    return {c["name"][lang]: {"gender": c["gender"], "age": c["age"]} for c in x.get("cast", [])}


def cues(text):
    """The directions of a script and where they go: [(words, line, after)], line the index of the line the split by
    names (script.script_split) puts after the direction, after=True when none follows (then the last line). [] for
    prose (not a script) or a script without directions."""
    from kakapo import script

    if script.script_lines(text) is None:
        return []
    found, n, waiting = [], 0, []
    for row in str(text).splitlines():
        if not row.strip():
            continue
        if script.DIRECTION_RE.match(row):
            waiting.append(re.sub(r"^\s*[\[(（【]\s*|\s*[\])）】]\s*$", "", row).strip())
            continue
        m = script.SPEECH_RE.match(row)
        made = len(script.script_split([(m.group(1).strip(), m.group(2)) if m else ("NARRATOR", row.strip())], []))
        found += [(w, n, False) for w in waiting if w]
        waiting, n = [], n + made
    found += [(w, max(0, n - 1), True) for w in waiting if w]
    return found


def todo(x, lang):
    """What template x sets up, in lang, as a chapter keeps it (its "todo")."""
    from kakapo import script

    out, text = [], x.get("script", {}).get(lang, "")
    lines = None
    for m in x.get("make", []):
        if m["at"] != "cues":
            out.append({"task": m["task"], "at": m["at"], "prompt": m["prompt"][lang], "dur_s": m["dur_s"]})
            continue
        if lines is None:
            rows = script.script_lines(text) or []
            lines = [y["text"] for y in script.script_split(rows, [])]
        for words, n, after in cues(text):
            out.append({"task": m["task"], "at": "after" if after else "line", "prompt": words, "dur_s": m["dur_s"], "line": n,
                        "quote": lines[n][:QUOTE] if n < len(lines) else ""})
    return out


def load(folder=FOLDER):
    """Every template of the folder's *.toml files, in their order; a broken file is a TemplateError naming it."""
    found = {}
    for f in sorted(Path(folder).glob("*.toml")):
        try:
            d = tomllib.loads(f.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as ex:
            raise TemplateError(f"{f.name} cannot be read: {ex}") from ex
        x = _check(d, f.name)
        if x["id"] in found:
            raise TemplateError(f"{f.name}: template {x['id']} is given twice.")
        found[x["id"]] = x
    return sorted(found.values(), key=lambda x: (x["order"], x["id"]))


NEEDS = {"add-music": "music", "add-effect": "sfx"}  # a task a template sets up -> the kind of model that makes it


def needs(x) -> list:
    """The kinds of model template x's work needs, in the order they are used: "speech" for a script (its lines are
    spoken), then "music" and "sfx" for what it sets up. A timeline template starts from the user's own file and needs
    none until a task is chosen there."""
    kinds = ["speech"] if x["start"] == "script" else []
    for m in x.get("make", []):
        k = NEEDS.get(m["task"])
        if k and k not in kinds:
            kinds.append(k)
    return kinds


def listing(folder=FOLDER):
    """The templates as the page shows them (no script text: it is made on the server); `needs`, the kinds of model
    each one's work needs (needs())."""
    return [{**{k: x[k] for k in ("id", "icon", "start", "title", "about", "next")}, "needs": needs(x)} for x in load(folder)]


def start(tid, lang, shelf=None, store=None, folder=FOLDER):
    """Make what template tid starts, in lang ("zh" or else English). shelf: books.Shelf (for a script template), store:
    the project store (for a timeline template); one that is missing makes that kind of template a 400."""
    x = next((y for y in load(folder) if y["id"] == tid), None)
    if x is None:
        raise TemplateError("There is no such template.", 404)
    lang = "zh" if lang == "zh" else "en"
    if x["start"] == "script":
        if shelf is None:
            raise TemplateError("This studio does not keep chapters of your own.")
        n = shelf.own_add()
        shelf.own_text(n, x["script"][lang] + "\n")
        shelf.own_rename(n, x["title"][lang])
        if x["make"]:
            shelf.own_todo(n, todo(x, lang))
        if x["cast"]:
            shelf.own_cast(n, cast(x, lang))
        if x["target_s"]:
            shelf.own_target(n, x["target_s"])
        return {"start": "script", "template": tid, "chapter": n}
    if store is None:
        raise TemplateError("This studio has no projects.")
    p = store.create(x["title"][lang])
    for tr in x["tracks"]:
        p, _ = store.add_track(p.id, tr["name"][lang], tr["kind"], tr["layout"])
    with store.lock:
        p = store.load(p.id)
        p.extra["template"] = {"id": tid, "next": x["next"]}
        store.save(p)
    return {"start": "timeline", "template": tid, "project": p.id}
