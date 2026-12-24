"""The exported audio in one place: what the studio's Exports view lists and manages.

An export is an MP3 someone asked for, in one of three places of the workspace:
- studio/books/<id>/export/<nnn> <title>.mp3: a book's chapter (studio/chapter_strip.py export_chapter), with `.<n>.json` beside
  it: the line audio it was made from, and from 2026-11-30 where each line starts in it;
- studio/exports/<title> <date>.mp3: a chapter pasted into the studio, or (until 2026-12-07) Edit Audio's paragraphs (keep()); until then
  these were written to the line cache under a hash and could not be found again. index.json says what each is;
- studio/exports/<project> <date>.wav|.mp3: a project's mixdown (studio/projects_api.py), with `<file>.licence.json` beside it,
  which names its project: listed per project (projects());
- deliverables/<name>.mp3: made by `kakapo speak` or `kakapo render`.

Every entry has an id the routes take; an id is only ever resolved by listing, so no path comes from a request.
Kept free of the models and of the web server so it can be tested anywhere.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from kakapo import portable
from kakapo.storage import write_json

KEPT, MADE = "studio/exports", "deliverables"
KINDS = ("chapter", "edited")  # what keep() takes: a chapter's lines; "edited" names the exports Edit Audio made
AUDIO = (".mp3", ".wav")  # a project is mixed down to either
SIDE = ".licence.json"  # beside a project's mixdown: its models and recordings, and its project
TITLE_MAX = 60
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])", re.IGNORECASE)


def safe_title(title):
    """A title as a file name: one line, no characters a file system refuses, at most TITLE_MAX characters ("" for none)."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", " ".join(str(title or "").split())).strip(" .")
    if DEVICE.fullmatch(s.split(".")[0].rstrip()):  # con, nul, com1, ...: Windows opens a device, whatever the extension
        s = "_" + s
    return s[:TITLE_MAX].rstrip(" .")


def chapter_filename(n, title):
    return f"{n:03d} " + re.sub(r'[\\/:*?"<>|\n]', "_", title)[:TITLE_MAX] + ".mp3"


def chapter_mp3(out_dir, n, title):
    """The file name of a book's chapter MP3 in out_dir (<nnn> <title>.mp3); the chapter's earlier MP3s there are removed,
    so a chapter has one whichever export made it (the narration alone, or with its tracks mixed under it)."""
    name = chapter_filename(n, title)
    for old in os.listdir(out_dir):
        if old.startswith(f"{n:03d} "):
            os.remove(os.path.join(out_dir, old))
    return name


def chapter_tags(book, chapter, n, cover=None):
    """ffmpeg's arguments, after the audio input, for a chapter MP3's cover (when the book has one) and its tags: the
    chapter's title, the book's title and author, its place among the chapters read, genre Audiobook."""
    read = [x["n"] for x in book["chapters"] if x["include"]]
    args = []
    if cover and os.path.exists(cover):
        args += ["-i", cover, "-map", "0:a", "-map", "1:v", "-c:v", "mjpeg", "-disposition:v", "attached_pic",
                 "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    tags = {"title": chapter["title"], "album": book["title"], "artist": book.get("author") or "", "album_artist": book.get("author") or "",
            "track": f"{read.index(n) + 1 if n in read else n}/{len(read)}", "genre": "Audiobook"}
    for k, v in tags.items():
        args += ["-metadata", f"{k}={v}"]
    return args


def reveal_command(path, platform=None, which=shutil.which):
    """The command that shows a file (selected in its folder) or a folder in the system's file manager, or None when
    there is none: Finder on macOS; Explorer on Windows and from WSL; elsewhere the folder with xdg-open."""
    platform = platform or sys.platform
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if platform == "darwin":
        return ["open", path] if os.path.isdir(path) else ["open", "-R", path]
    if platform == "win32":
        tool = which("explorer.exe")
        return [tool, path] if tool and os.path.isdir(path) else [tool, "/select,", path] if tool else None
    if which("wslpath") and which("explorer.exe"):
        return ["sh", "-c", 'explorer.exe "$(wslpath -w "$1")"', "reveal", folder]
    return ["xdg-open", folder] if which("xdg-open") else None


class Library:
    def __init__(self, root, shelf, gaps=None):
        """shelf: books.Shelf. gaps(voices) -> the pauses between joined lines (the engine's), for the line starts of a
        chapter exported before they were saved."""
        self.root, self.shelf, self.gaps = str(root), shelf, gaps
        self.kept = os.path.join(self.root, KEPT)
        self.index_path = os.path.join(self.kept, "index.json")

    # ---------------- listing
    def _index(self):
        try:
            with open(self.index_path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_index(self, index):
        write_json(self.index_path, index)

    def _entry(self, eid, kind, title, path, **more):
        st = os.stat(path)
        return {"id": eid, "kind": kind, "title": title, "name": os.path.basename(path), "path": os.path.relpath(path, self.root),
                "file": path, "bytes": st.st_size, "made": st.st_mtime, "stale": False, "rename": kind in KINDS + ("project",), "lines": False, **more}

    def _book(self, bid):
        """A book's exported chapters in chapter order. A chapter whose lines changed since is `stale`."""
        folder = self.shelf.path(bid, "export")
        out = []
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            m = re.fullmatch(r"(\d{3}) (.*)\.mp3", name)
            if not m:
                continue
            n = int(m[1])
            try:
                stale = self.shelf.progress(bid, n)["exported"] is None
            except Exception:  # the chapter is gone from the book (merged, or its state is damaged): the MP3 stays listed
                stale = True
            meta = self._meta(bid, n)
            out.append(self._entry(f"b-{bid}-{n}", "book", m[2], os.path.join(folder, name), book=bid, chapter=n, stale=stale,
                                   lines=bool(meta.get("lines")) or not stale and self.gaps is not None))
        return out

    def _meta(self, bid, n):
        try:
            with open(self.shelf.path(bid, "export", f".{n}.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _folder(self, folder, prefix, kind_of, ends=(".mp3",)):
        d = os.path.join(self.root, folder)
        files = [f for f in os.listdir(d) if f.lower().endswith(ends) and not f.startswith(".")] if os.path.isdir(d) else []
        out = [self._entry(prefix + hashlib.sha1(f.encode()).hexdigest()[:12], *kind_of(f), os.path.join(d, f)) for f in files]
        return sorted(out, key=lambda e: -e["made"])

    def _project_of(self, name):
        """{project, project_name} of a project's mixdown, read from the note beside it; {} for any other file."""
        try:
            with open(os.path.join(self.kept, name + SIDE), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {}
        return {"project": d["project"], "project_name": d.get("name") or ""} if isinstance(d, dict) and isinstance(d.get("project"), str) else {}

    def other(self):
        """The exports that belong to no book, newest first: the kept ones (a project's mixdown among them, kind
        "project"), then the commands' own."""
        index = self._index()

        def kind_of(f):
            e = index.get(f, {})
            return ("project" if self._project_of(f) else e.get("kind") if e.get("kind") in KINDS else "chapter",
                    e.get("title") or os.path.splitext(f)[0])
        kept = [{**e, **self._project_of(e["name"])} for e in self._folder(KEPT, "x-", kind_of, AUDIO)]
        return kept + self._folder(MADE, "d-", lambda f: ("speak", os.path.splitext(f)[0]))

    def projects(self, exports=None):
        """[{project: {id, name}, items}] for every project with a mixdown kept, its newest first, the project whose
        export is newest first. The name is the one the project had at its newest export. exports: other(), when it is
        already listed."""
        out = {}
        for e in exports if exports is not None else self.other():
            if e["kind"] == "project":
                out.setdefault(e["project"], {"project": {"id": e["project"], "name": e["project_name"]}, "items": []})["items"].append(e)
        return sorted(out.values(), key=lambda g: -g["items"][0]["made"])

    def books(self):
        """[{book (as the shelf shows it), folder, items}] for every book with an export, the newest export first."""
        out = []
        for bid in self.shelf.ids():
            try:
                items = self._book(bid)
                if items:
                    out.append({"book": self.shelf.shown(self.shelf.get(bid)), "folder": self.shelf.path(bid, "export"), "items": items})
            except Exception as ex:  # a damaged book folder must not hide the others
                print(f"exports: book {bid}: {ex}", flush=True)
        return sorted(out, key=lambda b: -max(e["made"] for e in b["items"]))

    def find(self, eid):
        """The entry with this id (KeyError when there is none)."""
        m = re.fullmatch(r"b-([0-9a-f]{12})-(\d+)", str(eid))
        pool = self._book(m[1]) if m and os.path.isdir(os.path.join(self.shelf.dir, m[1])) else [] if m else self.other()
        for e in pool:
            if e["id"] == eid:
                return e
        raise KeyError(eid)

    # ---------------- keeping, renaming, deleting
    def keep(self, src, key, title, kind="chapter", now=None):
        """Move a freshly made MP3 into studio/exports as "<title> <date>.mp3" and return its path. `key` names the audio
        it was made from: the same audio exported again takes the place of its earlier file instead of adding one."""
        kind = kind if kind in KINDS else "chapter"
        title = safe_title(title) or ("Edited audio" if kind == "edited" else "Chapter")
        index = self._index()
        os.makedirs(self.kept, exist_ok=True)
        name = next((f for f, e in index.items() if e.get("key") == key and os.path.isfile(os.path.join(self.kept, f))), None)
        if name is None:
            stem = f"{title} {time.strftime('%Y-%m-%d', time.localtime(now))}"
            name, k = stem + ".mp3", 1
            while os.path.exists(os.path.join(self.kept, name)):
                k += 1
                name = f"{stem} ({k}).mp3"
            index[name] = {"key": key, "title": title, "kind": kind}
        shutil.move(src, os.path.join(self.kept, name))
        self._save_index({f: e for f, e in index.items() if os.path.isfile(os.path.join(self.kept, f))})  # entries of files removed by hand go
        return os.path.join(self.kept, name)

    def rename(self, eid, title):
        """Give a kept export another title (its file takes the name). ValueError for an empty title or an export that
        keeps its name: a book chapter's file is named after the chapter, a command's after its run."""
        e = self.find(eid)
        title = safe_title(title)
        if not e["rename"]:
            raise ValueError("this export keeps its name")
        if not title:
            raise ValueError("a title is needed")
        index, ext = self._index(), os.path.splitext(e["name"])[1].lower()
        name, k = title + ext, 1
        while name != e["name"] and os.path.exists(os.path.join(self.kept, name)):
            k += 1
            name = f"{title} ({k}){ext}"
        portable.replace(e["file"], os.path.join(self.kept, name))
        side = os.path.join(self.kept, e["name"] + SIDE)
        if e["kind"] == "project" and os.path.exists(side):  # the note goes with its file, and says its new name
            with open(side, encoding="utf-8") as f:
                note = json.load(f)
            with open(os.path.join(self.kept, name + SIDE), "w", encoding="utf-8") as f:
                json.dump({**note, "file": name}, f, ensure_ascii=False, indent=1)
            if name != e["name"]:
                os.remove(side)
        index[name] = {**index.pop(e["name"], {"kind": e["kind"]}), "title": title}
        self._save_index(index)
        return self.find("x-" + hashlib.sha1(name.encode()).hexdigest()[:12])

    def delete(self, eid):
        """Remove an export's file (and what the studio noted about it). The chapter, its lines and their audio stay."""
        e = self.find(eid)
        portable.remove(e["file"])
        if e["kind"] == "book":
            note = self.shelf.path(e["book"], "export", f".{e['chapter']}.json")
            if os.path.exists(note):
                os.remove(note)
        elif e["kind"] in KINDS + ("project",):
            side = os.path.join(self.kept, e["name"] + SIDE)
            if e["kind"] == "project" and os.path.exists(side):
                os.remove(side)
            index = self._index()
            if index.pop(e["name"], None) is not None:
                self._save_index(index)
        return e

    def zip(self, bid, out):
        """A book's exported chapters in one zip file, in chapter order (stored as they are: MP3 does not compress), with
        the AI mark (marking.py) as the zip's comment. A chapter exported before the mark existed goes in as a copy with
        the mark added (the models from the lines it was made from; composite when Music or Sounds were mixed under it)."""
        from kakapo import marking

        items = self._book(bid)
        if not items:
            raise KeyError(bid)
        models, composite = set(), False
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z, tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(out))) as d:
            for e in items:
                mark, src = marking.read(e["file"]), e["file"]
                if mark is None:
                    meta = self._meta(bid, e["chapter"])
                    f = marking.of_files([os.path.join(self.root, x) for x in meta.get("files", [])], composite=bool(meta.get("mix")))
                    src = os.path.join(d, "chapter.mp3")
                    shutil.copyfile(e["file"], src)
                    try:
                        marking.tag(src, f)
                        mark = marking.parse(f["comment"])
                    except (OSError, subprocess.CalledProcessError) as ex:  # a damaged MP3 goes in as it is; the zip's comment still says it
                        print(f"exports: could not mark {e['name']}: {ex}", flush=True)
                        src, mark = e["file"], marking.parse(f["comment"])
                models.update(mark.get("models") or [])
                composite = composite or bool(mark.get("composite"))
                z.write(src, e["name"])
            z.comment = marking.fields(models, composite)["comment"].encode("utf-8")
        return out

    # ---------------- where each line is in a chapter's export
    def lines(self, eid):
        """[{start, voice, text}] of a book chapter's export, in order, or None when it is not known: saved with the
        export (export_chapter), or worked out from the chapter as it is now while the export is still up to date."""
        e = self.find(eid)
        if e["kind"] != "book":
            return None
        meta = self._meta(e["book"], e["chapter"])
        if meta.get("lines"):
            return meta["lines"]
        if e["stale"] or self.gaps is None:
            return None
        lines = [x for x in self.shelf.view(e["book"], e["chapter"])[0] if x.get("res")]
        try:
            return line_starts([os.path.join(self.root, x["res"]["path"]) for x in lines], self.gaps([x["voice"] for x in lines]), lines)
        except Exception as ex:  # a line's audio is gone from the cache: the positions cannot be worked out
            print(f"exports: no line positions for {eid}: {ex}", flush=True)
            return None


def line_starts(files, gaps, lines):
    """Where each line starts in the joined audio (seconds), with who says it and its words: the files' own lengths and
    the pauses between them (levelling changes no length)."""
    import soundfile as sf

    out, t = [], 0.0
    for i, (f, x) in enumerate(zip(files, lines)):
        out.append({"start": round(t, 2), "voice": x.get("label") or x.get("voice") or "", "text": x.get("text") or ""})
        t += sf.info(f).duration + (gaps[i] if i < len(gaps) else 0.0)
    return out
