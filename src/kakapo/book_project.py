"""A book's chapter as a project: its lines are the speech clips of the project's Narration track, and what the book
keeps of a chapter (books.Shelf.state) is read from them and written to them.

The chapter's project is an ordinary project (kind KIND) whose extra LINK ({"book", "chapter"}) names the chapter; the
page keeps the chapter's Music and Sounds tracks there too (studio/chapter_strip.py). Its Narration track (extra
NARRATION; locked and hidden from the page, project/store.py) holds one speech clip per line, in order:

- the clip is the line. It is found by the line's `id` (LINE_ID: given when the line is first stored, kept through every
  edit, re-take and move, while the line's request `key` changes with them). payload["line"] is the line as the book
  has it, with its text, language, speaker, voice and direction beside it for the project's own use;
- its takes are every audio made for the line, each put into the artifact store as a clone (put(share=True), so it
  takes no more room on disk) under the request it was made for (the store's request index). extra["made"] keeps, by
  take, that request key, the result the book had for it and the file it came from ([path, size, mtime_ns]). The
  line's result is its newest take made for its current request; its path is that file while the file is still the
  take (the speech cache's: marking and the line editor read the model from its name), else the take's own file, so a
  cleared cache loses no audio;
- a line without a take for its request is "stale" when it has other takes, else "pending"; "failed" when its
  generation failed (extra["error"]: {key, message});
- what speech recognition heard of a take against a line's words is in the project's extra["heard"], by take and
  request (heard_key: two lines can have the same audio), so it stays when lines are split again.

Audio for a request no line asks for now (a chapter split again keeps its results; a line removed) is kept by the
project, by that request (extra["kept"]: {key: {take, ...made}}, which the artifact store counts as used): a line of
the chapter asking for it again (split again the same) is given it as its take. Another chapter's lines never are.

The rest of a chapter's state (split, method, directed, updated) is the project's extra["chapter"]. Shelf writes the
state to state/<n>.json too, as before, for an older studio; the project notes that file's size and time (extra
["mirror"]), and a file it did not write last (an older studio, or a hand) is read in again first."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from pathlib import Path

from kakapo import marking
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import PLACEHOLDER, Clip, Project, ProjectError, Track
from kakapo.project.store import ANCHOR_TRACK, HIDDEN, LOCKED, ProjectStore, hidden, hidden_last

KIND = "chapter"  # a chapter's project
LINK = "link"  # in its extra: the chapter it is, {"book": id, "chapter": n}
NARRATION = "narration"  # in the Narration track's extra: true
NARRATION_NAME = "Narration"
NARRATION_LOCKED = "This track is the chapter's lines; change them in the book."
OWN = "000000000000"  # the built-in book that keeps Your own chapter (books.py)
OWN_LOCKED = "This track is the chapter's lines; change them in Your own chapter."
LINE_ID = "id"  # a line's lasting identity, in the line
VOICE_PAN = "voice_pan"  # in a chapter project's extra: each line's stereo position, by its clip
MADE, HEARD, CHAPTER, MIRROR, KEPT = "made", "heard", "chapter", "mirror", "kept"
FOLLOW = "follow"  # in a project's extra before clips were anchored: notes no longer kept
STATE_KEYS = ("lines", "results", "failures", "checks", "project")  # what is not kept as extra["chapter"]
VIEW_KEYS = ("res", "failed", "check")  # what Shelf.view adds to a line: never stored with it
EMPTY = {"lines": [], "results": {}, "failures": {}, "checks": {}, "split": None}
ART_RE = re.compile(r"(?:^|/)studio/artifacts/[0-9a-f]{2}/([0-9a-f]{64})\.[a-z0-9]{1,8}$")
DEFAULT_SR = 44100
MIN_EST_S = 0.5  # the shortest a line without audio is expected to last

# what the book (or the page) holds about how a line is said: copied to a clip's payload.direction when present
DIRECTION = ("mood", "mood2", "mood_mix", "mood_strength", "delivery_id", "delivery_text", "delivery_strength", "words", "sound",
             "sheet", "dhow", "manner", "speed", "pitch", "volume", "gain", "gain_db", "hold", "mix", "dstr", "mstr")
NEUTRAL = {"mood": "auto", "sound": "none", "speed": 1, "gain": 0, "gain_db": 0, "hold": 1, "mood_mix": 0}  # left out: they ask nothing


def direction(line) -> dict:
    req = line.get("req") if isinstance(line.get("req"), dict) else {}
    out = {}
    for k in DIRECTION:
        v = line.get(k, req.get(k))
        if v not in (None, "") and not (k in NEUTRAL and v == NEUTRAL[k]):
            out[k] = v
    return out


def lang_of(text: str, given: str | None) -> str:
    if given:
        return given
    letters = re.sub(r"[\W\d_]", "", text or "")
    han = sum(1 for ch in letters if "一" <= ch <= "鿿" or "㐀" <= ch <= "䶿")
    return "zh" if letters and han >= 0.5 * len(letters) else "en" if letters else ""


def record_of(line, res) -> tuple[str | None, dict]:
    """(plugin, args) for a take's record: the model, voice and seed the book kept for the line, where it kept them."""
    req = dict(line.get("req")) if isinstance(line.get("req"), dict) else {}
    plugin = res.get("model") or res.get("plugin") or req.get("model") or line.get("model") or None
    args = {"voice": req.get("voice") or line.get("voice") or ""}
    for k in ("ref_id", "support_ref_id", "seed", "take"):
        v = res.get(k) if res.get(k) is not None else req.get(k, line.get(k))
        if v is not None:
            args[k] = v
    if req:
        args["request"] = req
    return plugin, args


def heard_key(take, request_key) -> str:
    """What extra["heard"] keeps a check by: the audio, and the line's request (its words) it was heard against."""
    return f"{take} {request_key}"


def estimate_s(text: str, lang: str | None) -> float:
    """Seconds a line without audio is expected to last: the studio's estimate from its characters (books.audio_minutes)."""
    from kakapo import books

    chars = len(re.sub(r"\s", "", text or ""))
    zh = (lang or lang_of(text, None) or "zh").startswith("zh")
    return max(MIN_EST_S, books.audio_minutes(chars, zh) * 60)


def new_line_id() -> str:
    return "l" + secrets.token_hex(5)


def give_ids(lines) -> None:
    """Every line gets an id when it has none, or one an earlier line has (a line copied in the page): in place."""
    seen = set()
    for x in lines:
        i = x.get(LINE_ID)
        if not isinstance(i, str) or not i or i in seen:
            i = x[LINE_ID] = new_line_id()
        seen.add(i)


def linked(p, book_id, chapter=None) -> bool:
    link = p.extra.get(LINK)
    return isinstance(link, dict) and link.get("book") == book_id and (chapter is None or link.get("chapter") == int(chapter))


def narration_track(p) -> Track | None:
    return next((t for t in p.tracks if t.extra.get(NARRATION)), None) if p else None


def narration_clips(p) -> list:
    t = narration_track(p)
    return [p.clips[cid] for cid in t.clips if cid in p.clips] if t else []


def voice_positions(p):
    """Saved placements used by the chapter player, export and export status."""
    speech = narration_track(p)
    positions = p.extra.get("voice_pan") if speech and not speech.solo else None
    if not isinstance(positions, dict):
        return {}
    return {cid: float(value) for cid, value in positions.items()
            if type(value) in (int, float) and value and -1 <= value <= 1}


def mix_revision(p):
    """Fingerprint the audio settings of a saved chapter using project metadata only."""
    from kakapo.project.mixdown import playing_tracks

    speech = narration_track(p)
    if not speech:
        return None
    pans = voice_positions(p)
    lines = [(c.take, c.placement.get("gap_s", 0.), c.gain_db, pans.get(c.id)) for c in narration_clips(p)]
    backing = {}
    for track in ([] if speech.solo else playing_tracks(p)):
        if hidden(track):
            continue
        for index, cid in enumerate(track.clips):
            c = p.clips.get(cid)
            if not c or c.mute or not c.take:
                continue
            # ProjectStore.settle records the resolved start of each anchored
            # clip. Flow positions depend on the order and gaps on that track.
            at = ((track.id, index, c.placement.get("gap_s", 0.)) if track.layout == "flow"
                  else c.placement.get("start_s", 0.))
            backing[cid] = (c.take, at, c.trim, c.gain_db + track.gain_db, c.pan)
    data = json.dumps([lines, backing], sort_keys=True, separators=(",", ":"))
    return "mix/1:" + hashlib.sha256(data.encode()).hexdigest()


def forget_takes(project, gone):
    """Drop withdrawn takes from the chapter's history, including results kept across a re-split."""
    if project.kind != KIND:
        return False
    changed = False
    for key, m in list(project.extra.get(KEPT, {}).items()):
        if m.get("take") in gone:
            del project.extra[KEPT][key]
            changed = True
    for key in list(project.extra.get(HEARD, {})):
        if key.split(" ", 1)[0] in gone:
            del project.extra[HEARD][key]
            changed = True
    for clip in narration_clips(project):
        made = clip.extra.get(MADE, {})
        for key in gone.intersection(made):
            del made[key]
            changed = True
    return changed


class Chapters:
    """The chapter projects of a workspace's books."""

    _ids: dict = {}  # (workspace, book, chapter) -> the project's id, once found

    def __init__(self, workspace, store: ProjectStore | None = None):
        self.ws = Path(workspace).resolve()
        self.store = store or ProjectStore(self.ws, ArtifactStore(self.ws))
        self.arts = self.store.artifacts

    # ---------------- finding
    def find(self, book_id, chapter, hint=None) -> Project | None:
        """The chapter's project, or None. hint: a callable giving the project's id when it may know it."""
        key = (str(self.ws), book_id, int(chapter))
        for pid in (self._ids.get(key), hint):
            pid = pid() if callable(pid) else pid
            if not pid:
                continue
            try:
                p = self.store.load(pid)
            except ProjectError:
                continue
            if linked(p, book_id, chapter):
                self._ids[key] = p.id
                return p
        for p in self.store.list():
            if p.kind == KIND and linked(p, book_id, chapter):
                self._ids[key] = p.id
                return p
        return None

    def create(self, book_id, chapter, name: str, sample_rate: int) -> Project:
        p = self.store.create(name, kind=KIND, sample_rate=sample_rate, channels=2)
        p.extra[LINK] = {"book": book_id, "chapter": int(chapter)}
        self.store.save(p)
        self._ids[(str(self.ws), book_id, int(chapter))] = p.id
        return p

    def delete(self, book_id, chapter=None):
        """Every chapter project of a book (the book is deleted), or one chapter's (a chapter of your own is)."""
        with self.store.lock:
            for p in self.store.list():
                if p.kind == KIND and linked(p, book_id, chapter):
                    self.store.delete(p.id)
            for k in [k for k in self._ids if k[:2] == (str(self.ws), book_id) and (chapter is None or k[2] == int(chapter))]:
                self._ids.pop(k, None)

    # ---------------- reading
    def read(self, p: Project) -> tuple[dict, bool]:
        """(the chapter's state as Shelf has it, whether a line's result was found only in the request index: then it is
        not yet the line's take, and writing the state makes it so)."""
        st = {**EMPTY, "results": {}, "failures": {}, "checks": {}, "lines": [], **(p.extra.get(CHAPTER) or {})}
        heard = p.extra.get(HEARD) or {}
        kept = p.extra.get(KEPT) or {}
        loose = []
        for c in narration_clips(p):
            line = dict(c.payload.get("line") or {})
            st["lines"].append(line)
            k = line.get("key")
            if not k:
                continue
            made = c.extra.get(MADE) or {}
            # the take in use when it is the line's (a line back on earlier audio has two for its request), else its newest
            take = next((a for a in (c.take, *reversed(c.takes)) if a and (made.get(a) or {}).get("key") == k and self.arts.exists(a)), None)
            res = self._result(take, made.get(take)) if take else None
            if res is None:
                loose.append((c, k))
                continue
            st["results"][k] = res
            if heard_key(take, k) in heard:
                st["checks"][k] = heard[heard_key(take, k)]
        for c, k in loose:
            m = kept.get(k) or {}
            take = m.get("take") if self.arts.exists(m.get("take") or "") else None
            res = self._result(take, m) if take else None
            if res is not None:
                st["results"][k] = res
                if heard_key(take, k) in heard:
                    st["checks"][k] = heard[heard_key(take, k)]
                continue
            err = c.extra.get("error")
            if isinstance(err, dict) and err.get("key") == k:
                st["failures"][k] = err.get("message")
        return st, any(k in st["results"] for _, k in loose)

    def _result(self, take, made) -> dict | None:
        try:
            own = str(self.arts.path(take).relative_to(self.ws))
        except (KeyError, ValueError):
            return None
        f = made.get("file")
        return {**(made.get("res") or {}), "path": f[0] if f and self._same(f) else own}

    def _same(self, f) -> bool:
        try:
            s = os.stat(self.ws / f[0])
        except OSError:
            return False
        return [s.st_size, s.st_mtime_ns] == list(f[1:])

    # ---------------- writing
    def write(self, book_id, chapter, st: dict, name, save_mirror, lang=None) -> Project:
        """The chapter's state (as Shelf has it) into its project, made the first time (name(): its name). Lines without
        an id get one (in st). save_mirror(project id) writes state/<n>.json and returns [size, mtime_ns] of it. lang:
        the book's language, for how long a line without audio is expected to last."""
        lines = st.get("lines") or []
        give_ids(lines)
        results = st.get("results") or {}
        with self.store.lock:
            p = self.find(book_id, chapter)
            if p is None:
                p = self.create(book_id, chapter, name(), self._rate(results))
            t = narration_track(p)
            if t is None:
                t = Track(id=p.next_track_id(), name=NARRATION_NAME, kind="dialogue", layout="flow",
                          extra={NARRATION: True, HIDDEN: True, LOCKED: NARRATION_LOCKED})
                p.tracks.append(t)
            hidden_last(p)
            t.extra[LOCKED] = OWN_LOCKED if book_id == OWN else NARRATION_LOCKED  # where its lines are changed
            p.extra[ANCHOR_TRACK] = t.id  # what the chapter's other tracks hold stays with the line it was placed under
            p.extra.pop(FOLLOW, None)  # how they were kept with their lines before (chapter_strip.follow): settled by position now
            old, marks = {}, {}  # clips by their line's id; every take the chapter has, by the file it came from
            for c in narration_clips(p):
                lid = (c.payload.get("line") or {}).get(LINE_ID)
                if lid and lid not in old:
                    old[lid] = c
                for a, m in (c.extra.get(MADE) or {}).items():
                    if m.get("file"):
                        marks[tuple(m["file"])] = a
            stored = {}  # request key -> (take, what extra["made"] keeps of it)
            by_key = {x.get("key"): x for x in lines if x.get("key")}
            for k, res in results.items():
                got = self._store(k, res, marks, by_key.get(k) or {})
                if got:
                    stored[k] = got
            self.arts.index_requests([(k, a) for k, (a, _) in stored.items()])
            kept = dict(p.extra.get(KEPT) or {})
            for x in lines:  # a line asking for audio the chapter keeps for no line: it is the line's again
                k = x.get("key")
                m = kept.get(k) if k and k not in stored else None
                if m and self.arts.exists(m.get("take") or ""):
                    stored[k] = (m["take"], {y: v for y, v in m.items() if y != "take"})
            heard = dict(p.extra.get(HEARD) or {})
            for k, check in (st.get("checks") or {}).items():
                if k in stored and isinstance(check, dict):
                    heard[heard_key(stored[k][0], k)] = check
            failures = st.get("failures") or {}
            order = []
            for i, line in enumerate(lines, 1):
                c = old.pop(line[LINE_ID], None)
                if c is None:
                    c = Clip(id=p.next_clip_id(), track=t.id, kind="speech")
                    p.clips[c.id] = c  # at once: the next new clip's id is another
                self._line(c, i, line, book_id, chapter, stored, failures, heard, lang)
                order.append(c.id)
            stray = [c for c in p.clips.values() if c.track == t.id and c.id not in order and c.id not in t.clips]
            for c in [*old.values(), *stray]:  # lines no longer in the chapter (or an earlier build's clips of none): their audio is kept by its request
                for a, m in (c.extra.get(MADE) or {}).items():
                    if m.get("key"):
                        kept[m["key"]] = {"take": a, **m}
                p.clips.pop(c.id, None)
            asked = {x.get("key") for x in lines}
            for k, (a, m) in stored.items():
                if k not in asked:  # results for requests no line has (a chapter split again keeps its results)
                    kept[k] = {"take": a, **m}
            for k in asked:
                kept.pop(k, None)  # its line has it as a take
            t.clips = order
            p.relink_flow(t)
            p.extra[KEPT] = kept
            p.extra[HEARD] = heard
            p.extra[CHAPTER] = {k: v for k, v in st.items() if k not in STATE_KEYS}
            p.extra[MIRROR] = save_mirror(p.id)  # the file first: should the project not be saved now, it is read in again
            self.store.save(p)
            return p

    def _line(self, c: Clip, i, line, book_id, chapter, stored, failures, heard, lang=None):
        k = line.get("key")
        made = dict(c.extra.get(MADE) or {})
        if k in stored:
            take, m = stored[k]
            if take not in c.takes:
                c.takes.append(take)
            if m["file"] is None and (made.get(take) or {}).get("key") == k:
                m = {**m, "file": made[take].get("file")}  # read back as the take's own file: it came from that file still
            made[take] = m
        c.extra[MADE] = {a: made[a] for a in c.takes if a in made}
        now = c.takes.index(stored[k][0]) if k in stored else None  # the take the book has for the line now, new or not
        if now is None:
            now = next((j for j in range(len(c.takes) - 1, -1, -1) if k and (made.get(c.takes[j]) or {}).get("key") == k), None)
        if now is not None:
            c.chosen, c.status = now, "ok"
            c.extra.pop("error", None)
        else:
            c.chosen = min(c.chosen, max(0, len(c.takes) - 1))
            if k and failures.get(k):
                c.status, c.extra["error"] = "failed", {"key": k, "message": str(failures[k])}
            else:
                c.status = "stale" if c.takes else "pending"
                c.extra.pop("error", None)
        text = line.get("text") or (line.get("req") or {}).get("text") or ""
        c.kind, c.name = "speech", f"{i}. {text[:40]}"
        c.payload = {"line": {x: v for x, v in line.items() if x not in VIEW_KEYS}, "text": text, "lang": lang_of(text, line.get("lang")),
                     "speaker": line.get("label") or line.get("voice") or "", "voice": {"name": line.get("voice") or "", "refs": []},
                     "direction": direction(line), "source": {"book": book_id, "chapter": int(chapter), "line": i, LINE_ID: line[LINE_ID], "key": k}}
        c.checks = dict(heard.get(heard_key(c.take, k)) or {}) if c.status == "ok" else {}
        if c.status == "ok":
            c.extra.pop(PLACEHOLDER, None)
        else:  # as long as the strip draws it, so what is placed under the lines after it is where the strip has it
            c.extra[PLACEHOLDER] = round(estimate_s(text, line.get("lang") or lang), 6)

    def _store(self, k, res, marks, line):
        """(take, made entry) for a result: its artifact when the result is one already, the take noted for its file when
        the file is as it was then, else the file put into the artifact store now (recorded with what the book kept of how
        its line was made, record_of). None when its file is not there."""
        if not isinstance(res, dict) or not isinstance(res.get("path"), str) or not res["path"]:
            return None
        rel = res["path"]
        clean = {x: v for x, v in res.items() if x != "path"}
        m = ART_RE.search(rel.replace(os.sep, "/"))
        if m and self.arts.exists(m.group(1)):
            return m.group(1), {"key": k, "res": clean, "file": None}
        full = (self.ws / rel).resolve()
        if not full.is_relative_to(self.ws) or not full.is_file():
            return None
        s = full.stat()
        f = [rel, s.st_size, s.st_mtime_ns]
        take = marks.get(tuple(f))
        if take is None or not self.arts.exists(take):
            plugin, args = record_of(line, res)
            speech = full.name.startswith("sp_") and full.parent == self.ws / "studio/cache"
            rec = marking.speech_record(full) if speech else {}
            model = (rec.get("plugin") or "unknown") if speech else marking.model_of(full)
            take = self.arts.put(full, name=full.name, origin="legacy", plugin=model or plugin, request_key=k,
                                 args={**args, "res": clean}, inputs=rec.get("inputs"),
                                 secs=res.get("secs"), share=True)
            marks[tuple(f)] = take
        return take, {"key": k, "res": clean, "file": f}

    def _rate(self, results) -> int:
        """The sample rate of the chapter's audio (its first result's), as the export joins at."""
        import soundfile as sf

        for res in results.values():
            try:
                return int(sf.info(str(self.ws / res["path"])).samplerate)
            except Exception:
                continue
        return DEFAULT_SR
