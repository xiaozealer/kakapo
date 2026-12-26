"""Books opened in the studio, the state of every chapter, and the background job that turns chapters into audio.

Storage (studio/books/<book id>/, the id from the book file's SHA-256, so opening the same file again keeps its work):
- book.json: title, author, format, whether to read it in Simplified Chinese, the chapters (number, title, length,
  kind, whether it is read) and the book's characters ({character: voice}, carried from chapter to chapter);
- text/<n>.txt: each chapter's text; cover.<ext> and cover_square.jpg (album art: the cover centred on a square of its
  own average colour);
- the chapter's state: its lines (each with a lasting `id`), the result of every generated line (keyed by its request,
  so a line whose text or voice changes is generated again and nothing else is), failed lines with their error, the
  automatic check of each generated line (what speech recognition heard), and a split that stopped halfway. Kept in
  the chapter's project, as the clips of its Narration track (book_project.py: a line's audio is its clip's take, so
  audio cleared from the speech cache is not lost), and written to state/<n>.json too, as before, for an older studio
  (one it writes there is read in again). Written after every line.
- export/<n> <title>.mp3: the chapter's audio with the book's tags and cover.
The original file is not kept.

Chapters of your own (text pasted in the page, made line by line there) are kept the same way, as the chapters of a
built-in book (OWN, made when first asked for: Shelf.own): their lines are their projects' Narration clips, their text
is text/<n>.txt as typed. They are added, renamed and deleted one by one (Shelf.own_add, own_rename, own_delete); a
deleted chapter's number is never given again (book.json's "next"), so nothing kept for it is taken for a new one's. One
not named is called by its first words. OWN is no book of the shelf's: Shelf.ids() leaves it out, so the Books list, a
book job and the Exports view's books never see it.

Runner: one job at a time, run in a thread of the studio (closing the page does not stop it). A job is a list of
chapters and the steps to run on each: split (LLM; resumes at the passage where it stopped), cast (a character who has
a voice in the book gets that voice; only characters new to the book are cast, and what they get becomes their voice
in the book; a character no voice fits gets a designed one, casting/design.py, when the book's casting allows it),
generate (every line without audio; a failed line is recorded and the rest go on), export. Pause stops after the line being generated; stop also cancels that line. After a
pause, a failure, a reload or a restart, running the job again continues where it stopped.

A book's casting (book.json "casting"): "recorded" casts from the bank's voices as they are; "fit" casts only voices
that fit the character (casting/cast.py) and designs a voice when none does; "design" designs a voice for every main
character. With design possible, a job of several chapters splits them all first, then casts all of them and designs
every voice it needs in one go (Breeze TTS 2 and the speech model take turns in memory), then directs, generates and
exports chapter by chapter: a character is known from the whole book before they are cast, and the speech model is
loaded once.
"""
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import traceback

from kakapo import book_memory, book_project, ebook, portable
from kakapo.storage import write_json

KINDS_READ = {"body"}
OWN = book_project.OWN  # the built-in book that keeps your own chapters (module text); no book file hashes to it in practice
OWN_NAME = 24  # the characters of its first words a chapter of your own not named is called by
CHECK_FLAG = 0.25  # a generated line whose recognised text differs from its text by more than this (character error rate) is flagged
EXTRA_FLAG = 6  # and so is one with this many syllables in a row that its text does not have (speech_models.extra_heard), however long the line


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def mark(check):
    """Whether a line's check ({cer, heard, extra}) asks for a listen: `flag`, and `why` ("extra": speech that is not in
    the text, a clip's words before the line or a passage said twice; "words": the words differ). The check, marked."""
    extra = (check.get("extra") or 0) >= EXTRA_FLAG
    check["flag"] = extra or check["cer"] > CHECK_FLAG
    check["why"] = "extra" if extra else "words" if check["flag"] else None
    return check


def line_key(req):
    """The identity of a line's audio: its whole generation request (text, voice, clip, mood, settings)."""
    return hashlib.sha1(json.dumps(req, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def audio_minutes(chars, zh=True):
    return chars / (4.3 if zh else 14.0) / 60  # Mandarin narration: about 4.3 characters a second


class Shelf:
    _locks: dict = {}  # one lock per workspace, for every Shelf of it in this process
    _locks_lock = threading.Lock()

    def __init__(self, root, store=None):
        self.root = str(root)
        self.dir = os.path.join(self.root, "studio/books")
        os.makedirs(self.dir, exist_ok=True)
        with Shelf._locks_lock:  # (taken before the project store's lock, never after it)
            self.lock = Shelf._locks.setdefault(os.path.realpath(self.dir), threading.RLock())
        self.stats_path = os.path.join(self.dir, "stats.json")
        self._store, self._chapters = store, None

    @property
    def chapters(self) -> book_project.Chapters:
        """The chapters' projects (made when first needed: a Shelf that only lists books opens no project store)."""
        if self._chapters is None:
            self._chapters = book_project.Chapters(self.root, self._store)
        return self._chapters

    # ---------------- books
    def path(self, bid, *rest):
        if not re.fullmatch(r"[0-9a-f]{12}", bid or ""):
            raise KeyError(bid)
        return os.path.join(self.dir, bid, *rest)

    @staticmethod
    def _save_cover(folder, data, ext):
        """Keep a book's cover in its folder (and the square copy for MP3 tags); returns the file's name."""
        cover = "cover" + (ext if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp") else ".jpg")
        with open(os.path.join(folder, cover), "wb") as f:
            f.write(data)
        square_cover(os.path.join(folder, cover), os.path.join(folder, "cover_square.jpg"))
        return cover

    def add(self, src, filename):
        """Read a book file and keep it; returns its book.json. The same file again returns the book as it was."""
        h = hashlib.sha256()
        with open(src, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        bid = h.hexdigest()[:12]
        if os.path.exists(self.path(bid, "book.json")):
            kept = self.get(bid)
            if not kept.get("cover"):  # opened before the reader could find its cover: look again (chapters and audio stay)
                found = ebook.read_book(src, filename).get("cover")
                if found:
                    kept["cover"] = self._save_cover(self.path(bid), *found)
                    write_json(self.path(bid, "book.json"), kept)
            return kept
        book = ebook.read_book(src, filename)
        d = self.path(bid)
        tmp = d + ".part"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(os.path.join(tmp, "text"))
        os.makedirs(os.path.join(tmp, "state"))
        chapters = []
        for n, c in enumerate(book["chapters"], 1):
            with open(os.path.join(tmp, "text", f"{n}.txt"), "w", encoding="utf-8") as f:
                f.write(c["text"])
            chapters.append({"n": n, "title": c["title"] or str(n), "chars": len(c["text"]), "kind": c["kind"], "include": c["kind"] in KINDS_READ})
        cover = self._save_cover(tmp, *book["cover"]) if book.get("cover") else None
        meta = {"id": bid, "title": book["title"], "author": book.get("author", ""), "format": book["format"], "lang": book.get("lang", ""),
                "file": os.path.basename(filename), "sha256": h.hexdigest(), "added": time.time(), "traditional": bool(book.get("traditional")),
                "simplify": bool(book.get("traditional")), "cover": cover, "chapters": chapters, "characters": {}}
        write_json(os.path.join(tmp, "book.json"), meta)
        portable.replace(tmp, d)
        return meta

    def get(self, bid):
        b = _read(self.path(bid, "book.json"), None)
        if b is None:
            raise KeyError(bid)
        return b

    def shown(self, book):
        """The book as the page shows it: in Simplified characters (title, author, chapter titles) when it is read so."""
        if not book.get("simplify"):
            return book
        b = {**book, "title": ebook.to_simplified(book["title"]), "author": ebook.to_simplified(book.get("author", ""))}
        b["chapters"] = [{**c, "title": ebook.to_simplified(c["title"])} for c in book["chapters"]]
        return b

    def save(self, book):
        with self.lock:
            write_json(self.path(book["id"], "book.json"), book)

    def character_counts(self, bid):
        """{character: lines} in every chapter of the book split so far."""

        n = collections.Counter()
        for c in self.get(bid)["chapters"]:
            n.update(x.get("label") for x in self.state(bid, c["n"]).get("lines") or [])
        return n

    def ids(self):
        """The books opened, newest first (not OWN: it is no book of the shelf's)."""
        return sorted((d for d in os.listdir(self.dir) if re.fullmatch(r"[0-9a-f]{12}", d) and d != OWN and os.path.exists(os.path.join(self.dir, d, "book.json"))),
                      key=lambda d: -os.path.getmtime(os.path.join(self.dir, d, "book.json")))

    @staticmethod
    def own_name(text) -> str:
        """What a chapter of your own not named is called: its first words."""
        t = " ".join(str(text or "").split())
        end = re.search(r"[.!?。！？…]", t[:OWN_NAME + 1])  # its first sentence, when that is short
        if end and end.start() >= 6:
            t = t[:end.start()]
        if len(t) > OWN_NAME:
            cut = t[:OWN_NAME + 1].rsplit(" ", 1)[0]  # whole words, when there are spaces
            t = cut if len(cut) >= OWN_NAME // 2 else t[:OWN_NAME]
        return t.rstrip(" ,.;:!?，。；：！？、…")

    def own(self):
        """The built-in book that keeps your own chapters (OWN), made the first time with one empty chapter; it always has
        one. A book kept by a studio that had one such chapter (titled, not named) is brought up to date once."""
        with self.lock:
            try:
                b = self.get(OWN)
            except KeyError:
                os.makedirs(self.path(OWN, "text"), exist_ok=True)
                os.makedirs(self.path(OWN, "state"), exist_ok=True)
                b = {"id": OWN, "own": True, "title": "", "author": "", "format": "txt", "lang": "", "file": "", "sha256": "",
                     "added": time.time(), "traditional": False, "simplify": False, "cover": None, "characters": {},
                     "chapters": [], "next": 1}
            changed = not os.path.exists(self.path(OWN, "book.json"))
            if "next" not in b:  # one chapter, "Your own chapter" or its last export's title: called by its first words now
                b["next"] = max((c["n"] for c in b["chapters"]), default=0) + 1
                for c in b["chapters"]:
                    c["named"] = False
                    c["title"] = self.own_name(self.raw(OWN, c["n"]) if os.path.exists(self.path(OWN, "text", f"{c['n']}.txt")) else "")
                changed = True
            if not b["chapters"]:
                self._own_add(b)
                changed = True
            if changed:
                write_json(self.path(OWN, "book.json"), b)
            return b

    def _own_add(self, b):
        n = int(b.get("next") or 1)
        b["next"] = n + 1
        with open(self.path(OWN, "text", f"{n}.txt"), "w", encoding="utf-8") as f:
            f.write("")
        b["chapters"].append({"n": n, "title": "", "named": False, "chars": 0, "kind": "body", "include": True})
        return n

    def own_add(self) -> int:
        """A new, empty chapter of your own, after the others: its number."""
        with self.lock:
            b = self.own()
            n = self._own_add(b)
            self.save(b)
            return n

    def own_text(self, n, text=None, first_line=""):
        """Keep a chapter of your own's text as typed; one not named is called by its first words (of its first line
        when it has no text)."""
        with self.lock:
            b = self.own()
            c = self.chapter(b, n)
            if text is not None:
                text = str(text)
                with open(self.path(OWN, "text", f"{n}.txt"), "w", encoding="utf-8") as f:
                    f.write(text)
                c["chars"] = len(text)
                if not c.get("named"):
                    c["title"] = self.own_name(text) or self.own_name(first_line)
            self.save(b)
            return c

    def own_rename(self, n, title):
        """Name a chapter of your own; an empty name: called by its first words again."""
        with self.lock:
            b = self.own()
            c = self.chapter(b, n)
            title = " ".join(str(title or "").split())[:120]
            c["named"] = bool(title)
            c["title"] = title or self.own_name(self.raw(OWN, n))
            self.save(b)
            return c

    def own_todo(self, n, items=None, done=None):
        """The music and sounds a template set up under a chapter of your own (templates.todo), not made yet: given
        items, they replace what it had; given done (an index), that one is removed. Returns what is left."""
        with self.lock:
            b = self.own()
            c = self.chapter(b, n)
            if items is not None:
                c["todo"] = [dict(x) for x in items]
            if done is not None:
                left = list(c.get("todo") or [])
                if not 0 <= done < len(left):
                    raise IndexError(done)
                del left[done]
                c["todo"] = left
            if not c.get("todo"):
                c.pop("todo", None)
            self.save(b)
            return list(c.get("todo") or [])

    def own_cast(self, n, profiles):
        """Who the speakers of a chapter of your own are, as its template says ({name: {gender, age}}; templates.cast), so
        they are cast with no LLM (POST /api/cast, profiles); {} forgets them."""
        with self.lock:
            b = self.own()
            c = self.chapter(b, n)
            if profiles:
                c["cast"] = {str(k): {"gender": v.get("gender"), "age": v.get("age")} for k, v in profiles.items()}
            else:
                c.pop("cast", None)
            self.save(b)
            return dict(c.get("cast") or {})

    def own_target(self, n, seconds):
        """The length a chapter of your own should be, in seconds (a template's target_s, or the one typed on its
        timeline); None or 0 forgets it. Returns it."""
        with self.lock:
            b = self.own()
            c = self.chapter(b, n)
            if seconds:
                c["target_s"] = round(float(seconds), 1)
            else:
                c.pop("target_s", None)
            self.save(b)
            return c.get("target_s")

    def own_delete(self, n):
        """Delete a chapter of your own: its text, lines and project (its Music and Sounds with them); the audio stays in
        the cache and what was exported stays in Exports. The last one deleted, an empty one takes its place."""
        with self.lock:
            b = self.own()
            self.chapter(b, n)
            b["chapters"] = [c for c in b["chapters"] if c["n"] != n]
            self.chapters.delete(OWN, n)
            for f in (self.path(OWN, "text", f"{n}.txt"), self.path(OWN, "state", f"{n}.json"), self.path(OWN, "comparisons", f"{n}.json")):
                if os.path.exists(f):
                    os.remove(f)
            if not b["chapters"]:
                self._own_add(b)
            self.save(b)
            return b

    def delete(self, bid):
        with self.lock:
            self.path(bid)  # (a valid id)
            self.chapters.delete(bid)
            shutil.rmtree(self.path(bid), ignore_errors=False)

    def chapter(self, book, n):
        c = next((c for c in book["chapters"] if c["n"] == n), None)
        if c is None:
            raise KeyError(n)
        return c

    def text(self, bid, n):
        book = self.get(bid)
        self.chapter(book, n)
        with open(self.path(bid, "text", f"{n}.txt"), encoding="utf-8") as f:
            t = f.read()
        if book.get("own"):  # as it was typed
            return t
        t = ebook.quotes(t)
        return ebook.to_simplified(t) if book.get("simplify") else t

    def text_before(self, bid, n, chars=1500):
        """The end of the chapter before chapter n when that one is read too (whole paragraphs, at most `chars`
        characters), "" otherwise: what the split is shown as the text before a chapter, which may open in the middle of
        a conversation."""
        cs = self.get(bid)["chapters"]
        i = next((i for i, c in enumerate(cs) if c["n"] == n), 0)
        if i == 0 or not cs[i - 1]["include"]:
            return ""
        t = self.text(bid, cs[i - 1]["n"])
        return t if len(t) <= chars else t[-chars:].split("\n", 1)[-1]

    CASTINGS = ("recorded", "fit", "design")

    def update(self, bid, title=None, author=None, simplify=None, chapters=None, characters=None, casting=None):
        """Edit a book: its title, author, Simplified reading, chapter titles and which chapters are read, characters,
        casting (CASTINGS; module text)."""
        with self.lock:
            b = self.get(bid)
            if title is not None and title.strip():
                b["title"] = title.strip()[:200]
            if author is not None:
                b["author"] = author.strip()[:200]
            if simplify is not None and bool(simplify) != b.get("simplify"):
                b["simplify"] = bool(simplify)
                for c in b["chapters"]:  # the text changed: lines split from the other script are split again
                    self.reset(bid, c["n"])
            for x in chapters or []:
                c = self.chapter(b, int(x["n"]))
                if x.get("title") is not None and str(x["title"]).strip():
                    c["title"] = str(x["title"]).strip()[:120]
                if x.get("include") is not None:
                    c["include"] = bool(x["include"])
            if characters:
                b["characters"].update({str(k): str(v) for k, v in characters.items() if k and v})
            if casting is not None:
                if casting not in self.CASTINGS:
                    raise ValueError(f"casting must be one of {', '.join(self.CASTINGS)}")
                b["casting"] = casting
            self.save(b)
            return b

    def merge(self, bid, n):
        """Join chapter n and the chapter after it (the table of contents split one chapter in two); both start over."""
        with self.lock:
            b = self.get(bid)
            cs = b["chapters"]
            i = next(k for k, c in enumerate(cs) if c["n"] == n)
            if i + 1 >= len(cs):
                raise ValueError("the last chapter has no next chapter to join")
            nxt = cs[i + 1]
            text = self.raw(bid, n) + "\n" + self.raw(bid, nxt["n"])
            with open(self.path(bid, "text", f"{n}.txt"), "w", encoding="utf-8") as f:
                f.write(text)
            cs[i]["chars"] = len(text)
            cs[i]["include"] = cs[i]["include"] or nxt["include"]
            if cs[i]["kind"] != "body" and nxt["kind"] == "body":
                cs[i]["kind"] = "body"
            del cs[i + 1]
            book_memory.joined(b, n, nxt["n"])
            for m in (n, nxt["n"]):
                self.reset(bid, m)
            os.remove(self.path(bid, "text", f"{nxt['n']}.txt"))
            self.save(b)
            return b

    def raw(self, bid, n):
        with open(self.path(bid, "text", f"{n}.txt"), encoding="utf-8") as f:
            return f.read()

    # ---------------- chapter state
    def state(self, bid, n):
        """The chapter's state, from its project (book_project.py); a state/<n>.json the project did not write last is
        read in first. {"lines", "results", "failures", "checks", "split", ...}"""
        return self._state_and_project(bid, n)[0]

    def _state_and_project(self, bid, n):
        """Read one snapshot so the export check sees the same backing and narration."""
        with self.lock:
            path = self.path(bid, "state", f"{n}.json")
            try:
                s = os.stat(path)
            except FileNotFoundError:
                return {**book_project.EMPTY, "lines": [], "results": {}, "failures": {}, "checks": {}}, None
            p = self.chapters.find(bid, n, hint=lambda: (_read(path, None) or {}).get("project"))
            if p is None or p.extra.get(book_project.MIRROR) != [s.st_size, s.st_mtime_ns]:
                st = _read(path, None)
                if st is None:
                    return {**book_project.EMPTY, "lines": [], "results": {}, "failures": {}, "checks": {}}, None
                p = self._put(bid, n, {**book_project.EMPTY, **st})
            st, loose = self.chapters.read(p)
            if loose:  # audio found by its request only (the chapter was split again): made the line's take now
                p = self._put(bid, n, st)
                st, _ = self.chapters.read(p)
            return st, p

    def put_state(self, bid, n, st):
        """Keep the chapter's state (as state() gives it, changed): in its project and in state/<n>.json. Lines without
        an id get one (in st)."""
        with self.lock:
            st["updated"] = time.time()
            self._put(bid, n, st)

    def _put(self, bid, n, st):
        path = self.path(bid, "state", f"{n}.json")

        def mirror(pid):
            write_json(path, {**{k: v for k, v in st.items() if k != "project"}, "project": pid})
            s = os.stat(path)
            return [s.st_size, s.st_mtime_ns]

        def name():
            b = self.shown(self.get(bid))
            c = next((c for c in b["chapters"] if c["n"] == n), None)
            return " · ".join(x for x in (b["title"], c["title"] if c else str(n)) if x)[:200]  # Your own chapter's book has no title

        try:
            lang = self.get(bid).get("lang") or None
        except (KeyError, ValueError, OSError):
            lang = None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return self.chapters.write(bid, n, st, name, mirror, lang)

    def reset(self, bid, n):
        """Forget a chapter's lines (their audio stays, found again by its request, so lines that come out the same are
        not generated again)."""
        with self.lock:
            if os.path.exists(self.path(bid, "state", f"{n}.json")):
                st = self.state(bid, n)
                self.put_state(bid, n, {"lines": [], "failures": {}, "split": None, "results": st["results"], "checks": st["checks"]})

    def save_lines(self, bid, n, lines):
        """The page's lines of a chapter (each with its request `req` and `key`); a line's audio (`res`) goes to the results."""
        with self.lock:
            st = self.state(bid, n)
            out = []
            for line in lines:
                line = {k: v for k, v in line.items() if k not in ("busy", "pending", "job", "failed", "check", "_h", "directing")}
                res = line.pop("res", None)
                # a line's audio is a file of the workspace: one named elsewhere would be read into the chapter's export
                if isinstance(res, dict) and line.get("key") and isinstance(res.get("path"), str) and res["path"] \
                        and os.path.realpath(os.path.join(self.root, res["path"])).startswith(os.path.realpath(self.root) + os.sep):
                    st["results"][line["key"]] = res
                    st["failures"].pop(line["key"], None)
                out.append(line)
            st["lines"] = out
            self.put_state(bid, n, st)
            return st

    def view(self, bid, n):
        """A chapter's lines with their audio, failures and checks filled in (audio that is gone counts as none)."""
        st = self.state(bid, n)
        return self._lines(st), st

    def _lines(self, st):
        lines = []
        for line in st["lines"]:
            k = line.get("key")
            res = st["results"].get(k) if k else None
            if res and not os.path.exists(os.path.join(self.root, res["path"])):
                res = None
            lines.append({**line, "res": res, "failed": st["failures"].get(k) if k and not res else None, "check": st["checks"].get(k) if res else None})
        return lines

    def progress(self, bid, n, book=None, exports=None):
        """{state, lines, done, failed, flagged, audio_s}: state new | split | partial | done | failed. `exports`: the names
        in the book's export folder, when the caller has listed it once for every chapter."""
        st, project = self._state_and_project(bid, n)
        lines = self._lines(st)
        done = sum(1 for x in lines if x["res"])
        failed = sum(1 for x in lines if x["failed"])
        flagged = sum(1 for x in lines if x["check"] and x["check"].get("flag"))
        audio = sum(x["res"].get("dur") or 0 for x in lines if x["res"])
        state = "new" if not lines else "done" if done == len(lines) else "failed" if failed and done + failed == len(lines) else "partial" if done or failed else "split"
        if exports is None:
            exports = self._exports(bid)
        exported = next((f for f in exports if f.startswith(f"{n:03d} ")), None)
        made_from = _read(self.path(bid, "export", f".{n}.json"), None) if exported else None  # the line audio the MP3 was made from (chapter_strip.export_chapter)
        if exported and made_from is not None:
            if made_from.get("files") != [x["res"]["path"] for x in lines if x["res"]]:
                exported = None
            # Older chapter exports only recorded narration paths.
            elif "mix_revision" in made_from and made_from["mix_revision"] != book_project.mix_revision(project):
                exported = None
        return {"state": state, "lines": len(lines), "done": done, "failed": failed, "flagged": flagged, "audio_s": round(audio, 1),
                **({"export_revision": made_from["mix_revision"]} if exported and made_from and "mix_revision" in made_from else {}),
                "split_partial": bool(st.get("split")), "exported": exported, "directed": sum(1 for x in lines if x.get("sheet") or x.get("delivery_id") or x.get("words"))}

    def _exports(self, bid):
        try:
            return os.listdir(self.path(bid, "export"))
        except (FileNotFoundError, NotADirectoryError):
            return []

    def touched(self, bid) -> float:
        """When a book was last changed: its book.json, or a chapter's lines (state/ is written after every line)."""
        return max((os.path.getmtime(f) for f in (self.path(bid, "book.json"), self.path(bid, "state")) if os.path.exists(f)), default=0.0)

    def summary(self, bid):
        """A book with every chapter's progress and the totals of the chapters that are read, and when it was last
        changed (`updated`, seconds: the sidebar lists books and projects by it)."""
        b = self.shown(self.get(bid))
        # Notes belong to a chapter-aware view, never a library or export listing.
        b.pop("direction_notes", None)
        b["updated"] = self.touched(bid)
        zh = b.get("lang", "zh").startswith("zh") or not b.get("lang")
        total = done_s = 0.0
        finished = 0
        exports = self._exports(bid)
        for c in b["chapters"]:
            c["progress"] = self.progress(bid, c["n"], exports=exports)
            c["minutes"] = round(audio_minutes(c["chars"], zh), 1)
            if c["include"]:
                total += c["minutes"] * 60
                done_s += c["progress"]["audio_s"]
                finished += c["progress"]["state"] == "done"
        b["totals"] = {"chapters": sum(c["include"] for c in b["chapters"]), "done": finished, "audio_s": round(done_s), "est_s": round(total),
                       "chars": sum(c["chars"] for c in b["chapters"] if c["include"])}
        return b

    # ---------------- measured speeds, for the estimates before a long job
    def stats(self):
        return {"split_s_per_char": 0.03, "gen_s_per_audio_s": 0.5, "cast_s_per_character": 20.0, "direct_s_per_line": 0.4, **_read(self.stats_path, {})}

    def measured(self, key, value):
        with self.lock:
            s = _read(self.stats_path, {})
            s[key] = round(0.7 * s[key] + 0.3 * value, 5) if key in s else round(value, 5)
            write_json(self.stats_path, s)

    def estimate(self, bid, ns, steps):
        """Seconds each step should take for chapters ns, from the speeds measured so far (rough until a chapter has run)."""
        b, s = self.get(bid), self.stats()
        zh = b.get("lang", "zh").startswith("zh") or not b.get("lang")
        out = {"chapters": len(ns), "chars": 0, "lines": 0, "audio_s": 0.0, "split_s": 0.0, "direct_s": 0.0, "generate_s": 0.0,
               "measured": os.path.exists(self.stats_path)}
        for n in ns:
            c = self.chapter(b, n)
            lines, st = self.view(bid, n)
            out["chars"] += c["chars"]
            if not lines and "split" in steps:
                out["split_s"] += c["chars"] * s["split_s_per_char"]
            if "direct" in steps:  # every line of a chapter split now; of a split one, those the director has not done
                left = round(c["chars"] / 28) if not lines else 0 if st.get("directed") is None and any(directed(x) for x in lines) else len(lines) - (st.get("directed") or 0)
                out["direct_s"] += left * s["direct_s_per_line"]
            todo = [x for x in lines if not x["res"]]
            chars_left = sum(len(x.get("text", "")) for x in todo) if lines else c["chars"]
            out["lines"] += len(todo) if lines else round(c["chars"] / 28)
            a = audio_minutes(chars_left, zh) * 60
            out["audio_s"] += a
            if "generate" in steps:
                out["generate_s"] += a * s["gen_s_per_audio_s"]
        out["total_s"] = round(out["split_s"] + out["direct_s"] + out["generate_s"])
        return {k: round(v, 1) if isinstance(v, float) else v for k, v in out.items()}


def square_cover(src, out, size=1000):
    """A square image for album art: the cover centred on its own average colour (players expect square art)."""
    if not shutil.which("ffmpeg"):
        return None
    f = (f"[0:v]split[a][b];[a]scale=1:1,scale={size}:{size}[bg];"
         f"[b]scale={size}:{size}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuvj420p")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-filter_complex", f, "-frames:v", "1", out], capture_output=True)
    return out if r.returncode == 0 and os.path.exists(out) else None


def unvoiced(voice, voices, narrator):
    """True for a line no voice was chosen for: the narration voice reads it (or a voice the bank no longer has)."""
    return voice in (narrator, "", None) or voice not in voices


def directed(line):
    """True for a line with a direction (the page's test: a sheet, a clip or words)."""
    return bool(line.get("sheet") or line.get("delivery_id") or line.get("words"))


def direct_line(line, x):
    """A line takes the director's decision x (an /api/direct sheet), as the page's applyDirection does; False when x has
    none. Its request (if the page saved one) says so too, and its key goes: the line is generated with its direction."""
    if not x or not (x.get("delivery_id") or x.get("mood") or isinstance(x.get("words"), str)):
        return False
    line["sheet"], line["dhow"] = x.get("sheet"), x.get("reason") or ""
    line.pop("manner", None)
    for key in ("mix", "mstr", "mood2", "mood_mix", "mood_strength"):
        line.pop(key, None)
    if isinstance(x.get("words"), str):
        sound = x.get("sound") if x.get("sound") not in (None, "", "none") else ""
        line.update(words=x["words"], sound=sound, delivery_id=None, delivery_text=None, mood="auto")
        change = {"words": x["words"] or None, "sound": sound or "none", "delivery_id": None, "mood": "auto"}
    elif x.get("mood") and not x.get("delivery_id"):
        change = dict(mood=x["mood"], mood2=x.get("mood2"), mood_mix=x.get("mood_mix") or 0.,
                      mood_strength=x.get("mood_strength"), words=None, delivery_id=None, sound=x.get("sound") or "none")
        line.update(mood=change["mood"], mood2=change["mood2"], mix=change["mood_mix"], mstr=change["mood_strength"],
                    delivery_id=None, delivery_text=None, words=None, sound="" if change["sound"] == "none" else change["sound"])
    else:
        line.update(delivery_id=x["delivery_id"], delivery_text=x.get("delivery_text"))
        change = {"delivery_id": x["delivery_id"]}
    if isinstance(line.get("req"), dict):
        line["req"].update({"mood2": None, "mood_mix": 0., "mood_strength": None, **change})
    line.pop("key", None)
    return True


def chapter_voices(lines, voices, narrator):
    """{character: voice} of a chapter's lines, for the characters without a bank voice of their own: the voice most of
    their lines use, or None while the narrator reads them. voices: the bank's voices; narrator: its narration voice."""
    seen = {}
    for x in lines:
        lab = x.get("label")
        if lab and lab not in ("NARRATOR", "OTHER") and lab not in voices:
            c = seen.setdefault(lab, collections.Counter())
            if not unvoiced(x.get("voice"), voices, narrator):
                c[x["voice"]] += 1
    return {lab: c.most_common(1)[0][0] if c else None for lab, c in seen.items()}


class LineChecks:
    """Hears the lines of a chapter that have audio and no check yet, in a thread of its own, and saves what it heard
    with the chapter. A book job checks the lines it makes itself (Runner); these are the others: the lines the page
    made (Play, Play All, Regenerate), and the lines made before there was a check.
    check(path, text) -> {cer, heard, extra} or None (a line that cannot be checked), as Runner's."""

    def __init__(self, shelf, check, log=print):
        self.shelf, self.check, self.log = shelf, check, log
        self.lock, self.queue, self.thread = threading.Lock(), [], None
        self.closed = False
        self.seen = set()  # (book, chapter, key) waiting, being heard, or not to be asked again (cannot be checked, or the check failed)

    def ask(self, bid, n):
        """Queue the chapter's lines that have audio and no check; how many of the chapter's lines are waiting."""
        lines, _ = self.shelf.view(bid, n)
        with self.lock:
            if self.closed:
                return 0
            for x in lines:
                res, k = x["res"], x.get("key")
                if not res or x["check"] or res.get("edit") or (bid, n, k) in self.seen:  # an edited line says what its edit says
                    continue
                self.seen.add((bid, n, k))
                self.queue.append((bid, n, k, res["path"], (x.get("req") or x)["text"]))
            if self.queue and not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self._loop, daemon=True)
                self.thread.start()
        return self.waiting(bid, n)

    def waiting(self, bid, n):
        with self.lock:
            return sum(1 for x in self.queue if x[:2] == (bid, n))

    def close(self):
        """Finish the current line before the Studio releases its shared recogniser."""
        with self.lock:
            self.closed = True
            thread = self.thread
        if thread:
            thread.join()

    def _loop(self):
        while True:
            with self.lock:
                if self.closed:
                    self.queue.clear()
                if not self.queue:
                    return
                bid, n, k, path, text = self.queue[0]
            check = None
            try:
                check = self.check(path, text)
            except Exception as ex:
                self.log(f"line check failed: {ex}")
            sh = self.shelf
            with sh.lock:
                st = sh.state(bid, n) if check is not None and os.path.isdir(sh.path(bid)) else None  # (the book may be gone by now)
                if st is not None and (st["results"].get(k) or {}).get("path") == path:  # still the audio that was heard
                    st["checks"][k] = mark(check)
                    sh.put_state(bid, n, st)
            with self.lock:
                self.queue.pop(0)
                if check is not None:
                    self.seen.discard((bid, n, k))  # checked: found by its record from now on


class Paused(Exception):
    """The job was paused or stopped from the page; it continues where it stopped when it is run again."""


def _stopped(ex):
    """speak() was stopped (Cancelled) or cannot go on now (Paused, e.g. the GPU is busy): the job pauses."""
    if type(ex).__name__ in ("Cancelled", "Paused"):
        raise Paused("" if type(ex).__name__ == "Cancelled" else str(ex)) from ex


class IncompleteChapter(ValueError):
    """A local gap in the script or narration. Other chapters can still finish."""


class Runner:
    """Runs book jobs in a thread, one at a time. The work itself is given by the studio (and by stand-ins in the tests):
    split(text, known_names, partial, on_chunk, before) -> (lines, method)   lines: [{label, voice, text, mood}];
                                                                      before: the end of the chapter before ("" for none)
    cast(lines, names, have, book) -> {character: voice or request}   names: the characters new to the book; have: the voices
                                                                      of the chapter's other characters (may be None); a
                                                                      request ({design: "main" | "extra", profile, note}):
                                                                      no voice fits, one is to be designed
    design(book, requests, progress, should_stop) -> {character: voice}  designs the requested voices (may be None);
                                                                      progress(done, message)
    casting(book) -> "recorded" | "fit" | "design"                    the book's casting (default: its own, else "recorded")
    voices() -> the voices of the bank in use; narrator() -> its narration voice
    direct(lines, nums, should_stop) -> {line number: direction} or None  the director on one passage (lines: [{label, voice,
                                                                      text, words}] of the whole chapter); None: no chat model
    request(line, default_refs) -> the line's generation request (normalised, as the page would send it)
    speak(req, job) -> {path, dur, ...}                               raises an exception named Cancelled when stopped
    speak_many(reqs, job) -> [speak's result for each]                several lines in one go (may be None); batch() -> how
                                                                      many lines a chapter gives it at once (1: speak alone)
    check(path, text) -> {cer, heard} or None                         speech recognition of a generated line (may be None)
    export(book, n, files, voices) -> path of the chapter's MP3"""

    STEPS = ("split", "cast", "direct", "generate", "export")
    PASSAGE = 8  # lines directed in one request, as Direct All in the page does it (director.WORDS_PASSAGE)

    def __init__(self, shelf, split, speak, request, voices, narrator, cast=None, check=None, export=None, log=print, direct=None,
                 speak_many=None, batch=None, design=None, casting=None, direct_chapter=None):
        self.direct_chapter = direct_chapter
        self.shelf, self.split, self.speak, self.request, self.voices, self.narrator = shelf, split, speak, request, voices, narrator
        self.cast, self.check, self.export, self.log, self.direct = cast, check, export, log, direct
        self.design, self.casting = design, casting or (lambda book: book.get("casting") or "recorded")
        self.speak_many, self.batch = speak_many, batch
        self.queue, self.status, self.lock = [], {"state": "idle"}, threading.Lock()
        self.pause_flag, self.thread, self.cancel_line = threading.Event(), None, None

    def start(self, bid, chapters, steps, default_refs=None, cancel_line=None, design_lines=None, production=None):
        """Queue a job; returns its status. chapters: chapter numbers in order. design_lines: characters with fewer lines in
        the book get the closest voice, never a designed one (the cast step)."""
        steps = list(production.steps) if production else [s for s in self.STEPS if s in steps]
        if not steps or not chapters:
            raise ValueError("nothing to do: choose chapters and steps")
        job = {"id": f"{int(time.time() * 1000)}", "book": bid, "chapters": list(chapters), "steps": steps, "default_refs": default_refs or {},
               "design_lines": design_lines, "production": production}
        with self.lock:
            if any(j["book"] == bid and j["chapters"] == job["chapters"] for j in self.queue) or (
                    self.status.get("state") == "running" and self.status.get("book") == bid and self.status.get("chapters") == job["chapters"]):
                raise ValueError("this job is already running or waiting")
            self.queue.append(job)
            self.cancel_line = cancel_line or self.cancel_line
            if not (self.thread and self.thread.is_alive()):
                self.pause_flag.clear()
                self.status = {"state": "running", "job": job["id"], "book": bid, "chapters": job["chapters"], "steps": steps, "chapter": None,
                               "step": None, "done": 0, "total": 0, "line": None, "eta_s": None, "started": time.time(), "chapters_done": 0,
                               "error": None, "message": "starting"}
                self.thread = threading.Thread(target=self._loop, daemon=True)
                self.thread.start()
        return self.view()

    def pause(self, stop_line=False):
        """Stop after the line being generated (stop_line: stop that line too). Waiting jobs are dropped."""
        self.pause_flag.set()
        with self.lock:
            self.queue.clear()
        if stop_line and self.cancel_line:
            self.cancel_line()
        return self.view()

    def view(self):
        with self.lock:
            return {**self.status, "queue": [{"book": j["book"], "chapters": j["chapters"], "steps": j["steps"]} for j in self.queue]}

    def busy(self):
        return self.status.get("state") == "running"

    def uses(self, bid, chapter=None, *, include_queue=False):
        """Check one queue snapshot before a book or its current chapter is changed."""
        with self.lock:
            if self.busy() and self.status.get("book") == bid and (chapter is None or self.status.get("chapter") == chapter):
                return True
            return include_queue and any(job["book"] == bid for job in self.queue)

    def owns_current(self, bid, n):
        """Only this queue's worker may stage its own chapter while it is busy."""
        return threading.current_thread() is self.thread and self.uses(bid, n)

    def _set(self, **kw):
        with self.lock:
            self.status.update(kw)

    def _loop(self):
        while True:
            with self.lock:
                if not self.queue:
                    if self.status.get("state") == "running":
                        self.status["state"] = "done"
                    return
                job = self.queue.pop(0)
                self.status = {"state": "running", "job": job["id"], "book": job["book"], "chapters": job["chapters"], "steps": job["steps"],
                               "chapter": None, "step": None, "done": 0, "total": 0, "line": None, "eta_s": None, "started": time.time(),
                               "chapters_done": 0, "error": None, "message": ""}
            try:
                steps = job["steps"]
                if production := job.get("production"):
                    self._set(workflow=production.settings(), reports=[])
                    for n in job["chapters"]:
                        if self.pause_flag.is_set():
                            raise Paused()
                        production.check(job["book"], n)
                if self._design_first(job):  # every chapter split, then cast and designed together (module text)
                    for k, n in enumerate(job["chapters"]):
                        self._set(chapter=n, chapters_done=k)
                        self._chapter(job, n, ("split",))
                        if self.pause_flag.is_set():
                            raise Paused()
                    pending = {}
                    for n in job["chapters"]:
                        self._set(chapter=n)
                        self._cast(job, n, pending)
                    self._design(job, pending)
                    steps = [s for s in steps if s not in ("split", "cast")]
                incomplete = []
                for k, n in enumerate(job["chapters"]):
                    self._set(chapter=n, chapters_done=k)
                    try:
                        self._chapter(job, n, steps)
                    except IncompleteChapter as ex:
                        incomplete.append(n)
                        self._set(reports=[*self.status["reports"], {"chapter": n, "error": str(ex)}])
                    if self.pause_flag.is_set():
                        raise Paused()
                if incomplete:
                    self._set(chapter=incomplete[0], chapters_done=len(job["chapters"]) - len(incomplete), step=None, line=None)
                    raise ValueError("Check the script or missing audio in chapters " + ", ".join(map(str, incomplete)))
                self._set(state="done", chapters_done=len(job["chapters"]), step=None, line=None, message="finished")
            except Paused as ex:
                self._set(state="paused", line=None, message=str(ex) or "paused: run it again to continue")
                with self.lock:
                    self.queue.clear()
                self.pause_flag.clear()
                return
            except Exception as ex:  # a step that cannot go on (the LLM is gone, the disk is full): the job stops here
                self.log("book job failed: " + "".join(traceback.format_exception_only(type(ex), ex)).strip())
                self._set(state="failed", line=None, error=str(ex) or type(ex).__name__)
                with self.lock:
                    self.queue.clear()
                return

    def _design_first(self, job):
        return bool(self.design and self.cast and len(job["chapters"]) > 1 and "cast" in job["steps"]
                    and self.casting(self.shelf.get(job["book"])) != "recorded")

    def _chapter(self, job, n, steps=None):
        bid, sh = job["book"], self.shelf
        steps = job["steps"] if steps is None else steps
        production = job.get("production")
        if production:
            production.check(bid, n)
        book = sh.get(bid)
        lines, st = sh.view(bid, n)
        if "split" in steps and not lines:
            self._set(step="split", done=0, total=0, message="finding speakers and moods")
            text = sh.text(bid, n)
            t0 = time.time()
            partial = st.get("split") if st.get("split") and st["split"].get("sha") == hashlib.sha1(text.encode()).hexdigest() else None

            def on_chunk(done_labels, total):  # saved after every passage, so a stopped split continues where it was
                st2 = sh.state(bid, n)
                st2["split"] = {"sha": hashlib.sha1(text.encode()).hexdigest(), "labels": done_labels}
                sh.put_state(bid, n, st2)
                self._set(done=len(done_labels), total=total)
                if self.pause_flag.is_set():
                    raise Paused()

            new, method = self.split(text, list(book.get("characters", {})), partial["labels"] if partial else None, on_chunk, sh.text_before(bid, n))
            if not partial and len(text) > 500 and method == "llm":
                sh.measured("split_s_per_char", (time.time() - t0) / len(text))
            known, voices = sh.get(bid).get("characters", {}), set(self.voices())  # (as it is now: the split takes a while)
            for x in new:  # characters met in earlier chapters keep their voice
                if x["label"] in known and known[x["label"]] in voices:
                    x["voice"] = known[x["label"]]
            st = sh.state(bid, n)
            st["lines"], st["split"], st["method"] = new, None, method
            sh.put_state(bid, n, st)
            lines, st = sh.view(bid, n)
        if production and "score" in steps and not lines:
            raise IncompleteChapter("There are no lines to produce in this chapter.")
        if "cast" in steps and lines:
            pending = {}
            self._cast(job, n, pending)
            self._design(job, pending)
            lines, st = sh.view(bid, n)
        if "direct" in steps and lines and (self.direct or self.direct_chapter):
            self._direct(job, n)
        if "generate" in steps and lines:
            self._generate(job, n)
        if production and "score" in steps:
            if self.pause_flag.is_set():
                raise Paused()
            lines, _ = sh.view(bid, n)
            if any(not x["res"] for x in lines[:production.limit]):
                raise IncompleteChapter("Some lines have no audio. Check the failed lines and run the workflow again.")
            self._set(step="score", message="scoring the chapter", done=0, total=0, line=None, eta_s=None)
            report = production.score(bid, n, self.pause_flag, self._set)
            self._set(reports=[*self.status["reports"], report])
            if self.pause_flag.is_set():
                raise Paused()
            if production.preview:
                return
        if "export" in steps and self.export and lines:
            lines, _ = sh.view(bid, n)
            if all(x["res"] for x in lines):
                self._set(step="export", message="exporting the chapter")
                self.export(sh.get(bid), n, [x["res"]["path"] for x in lines], [x["voice"] for x in lines])

    def _cast(self, job, n, pending):
        """The cast step on chapter n: its characters with a voice in the book get it, those new to the book are cast. A
        character no voice fits is put in `pending` ({character: request}) to be designed (_design), and is not cast again
        in a later chapter of the job meanwhile."""
        bid, sh = job["book"], self.shelf
        lines, _ = sh.view(bid, n)
        if not lines or (job.get("production") and all(x.get("res") for x in lines)):
            return
        voices, narr = set(self.voices()), self.narrator()
        known = {c: v for c, v in sh.get(bid).get("characters", {}).items() if v in voices and v != narr}
        mine = chapter_voices(lines, voices, narr)
        give = {c: known[c] for c, v in mine.items() if v is None and c in known}  # split before they had a voice in the book
        todo = sorted(c for c, v in mine.items() if v is None and c not in known and c not in pending)  # new to the book
        if todo and self.cast:
            self._set(step="cast", done=0, total=len(todo), message="casting " + ", ".join(todo[:5]))
            have = {**known, **{c: v for c, v in mine.items() if v}}  # who already speaks here, and with which voice
            few = {"design_lines": job["design_lines"]} if job.get("design_lines") else {}
            got = self.cast([{k: x[k] for k in ("label", "voice", "text")} for x in lines], todo, have, book=bid, **few) or {}
            pending.update({c: v for c, v in got.items() if c in todo and isinstance(v, dict) and v.get("design")})
            chosen = {c: v for c, v in got.items() if c in todo and isinstance(v, str) and v in voices}
            if chosen:
                sh.update(bid, characters=chosen)
                give.update(chosen)
        self._give(bid, n, give, preserve=bool(job.get("production")))

    def _give(self, bid, n, give, *, preserve=False):
        """The chapter's lines of these characters that no voice reads yet get theirs ({character: voice})."""
        if not give:
            return
        sh, voices, narr = self.shelf, set(self.voices()), self.narrator()
        with sh.lock:
            st = sh.state(bid, n)
            changed = False
            for x in st.get("lines") or []:
                if preserve and x.get("key") in st["results"]:
                    continue
                if x.get("label") in give and unvoiced(x.get("voice"), voices, narr):
                    if x.get("voice") != give[x["label"]]:
                        for key in ("ref_id", "support_ref_id", "delivery_id"):
                            x.pop(key, None)
                    x["voice"] = give[x["label"]]
                    x.pop("req", None)
                    x.pop("key", None)
                    changed = True
            if changed:
                sh.put_state(bid, n, st)

    def _design(self, job, pending):
        """Design the voices of `pending` in one go; each designed voice becomes its character's in the book and is given
        to their lines in every chapter of the job."""
        if not pending or not self.design:
            return
        bid, names = job["book"], list(pending)
        self._set(step="design", done=0, total=len(names), message="designing voices for " + ", ".join(names[:5]))
        got = self.design(bid, dict(pending), lambda done, msg: self._set(done=done, message=msg), self.pause_flag.is_set) or {}
        pending.clear()
        voices = set(self.voices())
        chosen = {c: v for c, v in got.items() if c in names and v in voices}
        if chosen:
            self.shelf.update(bid, characters=chosen)
            for n in job["chapters"]:
                self._give(bid, n, chosen, preserve=bool(job.get("production")))
        if self.pause_flag.is_set():
            raise Paused()

    def _direct(self, job, n):
        """The director on the chapter, a passage at a time, each passage seeing the words decided before it (as Direct All
        in the page). The state's `directed` counts the lines done, so a paused job goes on from there. A chapter with a
        direction from the page and no such count was directed by hand: it is left as it is."""
        bid, sh = job["book"], self.shelf
        with sh.lock:
            st = sh.state(bid, n)
            L, start = st["lines"], st.get("directed")
        if not job.get("production") and start is None and any(directed(x) for x in L):
            return
        start = start or 0
        production = job.get("production")
        end = min(len(L), production.limit) if production and production.limit else len(L)
        if production and start and st.get("production_direction") not in (None, production.direction_key):
            raise ValueError("Resume with the same speech model and brief, or direct the chapter again first.")
        if start >= end:
            return

        def preserve(line, state):
            return (directed(line) or line.get("key") in state["results"]
                    or (line.get("req") and line.get("mood") not in (None, "", "auto", "neutral")))
        texts = [x["text"] for x in L]
        talk = [{"label": x.get("label") or x.get("voice"), "voice": x.get("voice"), "text": x["text"], "words": x.get("words") or ""} for x in L]
        t0, made = time.time(), 0
        for c in range(start, end, self.PASSAGE):
            if self.pause_flag.is_set():
                raise Paused()
            nums = list(range(c + 1, min(c + self.PASSAGE, end) + 1))
            if production:
                nums = [i for i in nums if not preserve(L[i - 1], st)]
                if not nums:
                    continue
            self._set(step="direct", done=c, total=end, line=None, message=f"directing lines {nums[0]}-{nums[-1]} of {end}")
            if self.direct_chapter:
                kwargs = {"brief": production.brief} if production else {}
                sheets = self.direct_chapter(talk, nums, self.pause_flag.is_set, bid, n, **kwargs)
            else:
                sheets = self.direct(talk, nums, self.pause_flag.is_set)
            if sheets is None:  # no chat model: the lines are generated as they are
                self.log("book: no chat model to direct with: the chapter is generated without direction")
                return
            stopped = self.pause_flag.is_set()  # the passage may be cut short: what was decided is kept, the passage done again
            with sh.lock:
                st = sh.state(bid, n)
                if [x["text"] for x in st["lines"]] != texts:  # split again or edited in the meantime: not these lines any more
                    return
                for k, x in (sheets or {}).items():
                    line = st["lines"][int(k) - 1]
                    if production and (int(k) not in nums or preserve(line, st)):
                        continue
                    if direct_line(line, x):
                        talk[int(k) - 1]["words"] = line.get("words") or ""
                if production:
                    st["production_direction"] = production.direction_key
                else:
                    st.pop("production_direction", None)
                st["directed"] = c if stopped else nums[-1]  # (a count even when stopped: the lines decided are not "by hand")
                sh.put_state(bid, n, st)
            made += len(nums)
            if stopped:
                raise Paused()
        if made >= 2 * self.PASSAGE:
            sh.measured("direct_s_per_line", (time.time() - t0) / made)

    def _keyed(self, job, n):
        """Give every line of the chapter its generation request and key (lines split here have none yet); the state."""
        sh = self.shelf
        with sh.lock:
            st = sh.state(job["book"], n)
            changed = False
            production = job.get("production")
            for x in st["lines"][:production.limit if production else None]:
                if production and (res := st["results"].get(x.get("key"))) and os.path.exists(os.path.join(sh.root, res["path"])):
                    continue
                req = self.request(x, job["default_refs"])
                k = line_key(req)
                if x.get("key") != k or x.get("req") != req:
                    x["req"], x["key"] = req, k
                    changed = True
            if changed:
                sh.put_state(job["book"], n, st)
            return st

    def _generate(self, job, n):
        """Every line without audio, in order, batch() lines at a time when there is a speak_many. The chapter is read
        again before each line (or batch), so changes the page saves meanwhile count; a line that fails is recorded and
        skipped for the rest of this run (lines that fail together are made again one at a time, to find which)."""
        bid, sh = job["book"], self.shelf
        has = lambda st, x: x["key"] in st["results"] and os.path.exists(os.path.join(sh.root, st["results"][x["key"]]["path"]))
        tried, audio, made_s, made = set(), 0.0, 0.0, 0
        while True:
            if self.pause_flag.is_set():
                raise Paused()
            st = self._keyed(job, n)
            lines = st["lines"]
            if production := job.get("production"):
                lines = lines[:production.limit]
            todo = [i for i, x in enumerate(lines) if not has(st, x) and x["key"] not in tried]
            done = sum(1 for x in lines if has(st, x))
            self._set(step="generate", done=done, total=len(lines), line=todo[0] if todo else None,
                      eta_s=round(made_s / made * len(todo)) if made else None, message=f"{len(todo)} lines to generate" if todo else "")
            if not todo:
                break
            at_once = max(1, int(self.batch())) if self.speak_many and self.batch else 1
            group = todo[:at_once]  # the next lines, made together when the speech model can (speak_many)
            for i in group:
                tried.add(lines[i]["key"])
            t1 = time.time()
            got = None
            if len(group) > 1:
                try:
                    got = self.speak_many([lines[i]["req"] for i in group], f"book_{job['id']}_{group[0]}")
                except Exception as ex:
                    _stopped(ex)
                    self.log(f"book {bid} chapter {n} lines {group[0] + 1}-{group[-1] + 1} failed together ({ex}): one at a time")
            if got is None:
                got = [self._speak_line(job, n, i, lines[i]) for i in group]
            secs = time.time() - t1
            for i, res in zip(group, got):
                if res is None:
                    continue
                self._keep(job, n, lines[i], res)
                if not res.get("cached"):
                    audio += res.get("dur") or 0
                    made_s += secs / len(group)
                    made += 1
        if audio > 20:
            sh.measured("gen_s_per_audio_s", made_s / audio)

    def _speak_line(self, job, n, i, x):
        """One line through speak(); a failure is recorded for the line (None)."""
        bid, sh = job["book"], self.shelf
        try:
            return self.speak(x["req"], f"book_{job['id']}_{i}")
        except Exception as ex:
            _stopped(ex)
            with sh.lock:
                st2 = sh.state(bid, n)
                st2["failures"][x["key"]] = str(ex)[:300] or type(ex).__name__
                sh.put_state(bid, n, st2)
            self.log(f"book {bid} chapter {n} line {i + 1} failed: {ex}")
            return None

    def _keep(self, job, n, x, res):
        """A made line: heard by the check (when there is one) and kept in the chapter's state."""
        bid, sh = job["book"], self.shelf
        check = None
        if self.check:
            try:
                check = self.check(res["path"], x["req"]["text"])
                if check is not None:
                    mark(check)
            except Exception as ex:
                self.log(f"line check failed: {ex}")
        with sh.lock:
            st2 = sh.state(bid, n)
            st2["results"][x["key"]] = res
            st2["failures"].pop(x["key"], None)
            if check is not None:
                st2["checks"][x["key"]] = check
            sh.put_state(bid, n, st2)
