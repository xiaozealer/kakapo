"""Export library and local file actions."""
import hashlib
import json
import os
import subprocess
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from kakapo import exports, marking
from kakapo.studio.books_api import cover_urls, require_book
from kakapo.tts import joining

IN_USE = "Another program has this file open. Stop playback or close it there, then try again."


class ExportReq(BaseModel):
    paths: list[str]
    voices: list[str] | None = None
    asked: list[float] | None = None  # dB per line asked for (Loudness slider + volume target): the lines are levelled, keeping these
    title: str | None = None  # given: the MP3 is kept under this title in studio/exports and listed under Exports (exports.py)
    kind: str = "chapter"  # "chapter" (a chapter's lines) or "edited" (Edit Audio's paragraphs)


class RenameReq(BaseModel):
    title: str


class RevealReq(BaseModel):
    id: str | None = None  # an export: shown selected in its folder
    book: str | None = None  # or a book: the folder of its exported chapters


def mount(app, engine, shelf, library, takes, url_of, in_workspace, levels):
    """Create, browse and manage the exports of this workspace."""
    P, CACHE = engine.root, engine.cache

    @app.post("/api/export")
    def export(r: ExportReq):
        files = [os.path.realpath(os.path.join(P, p)) for p in r.paths]
        if not files or any(not in_workspace(f) or not os.path.isfile(f) for f in files):
            raise HTTPException(400, "generate every line first")
        voices = r.voices if r.voices and len(r.voices) == len(files) else [""] * len(files)
        gaps = joining.line_gaps(voices, engine.pace)  # pause between lines: longer when the voice changes
        level = r.asked is not None and len(r.asked) == len(files)  # a chapter's lines; Edit Audio's paragraphs keep their own levels
        gains = joining.level_gains(files, r.asked) if level else None
        key = hashlib.sha1(json.dumps([files, gaps, gains]).encode()).hexdigest()[:12]
        out = os.path.join(CACHE, f"export_{key}.mp3")
        lst = joining.write_concat_list(files, gaps, os.path.join(CACHE, f"export_{key}.txt"), CACHE, gains)
        # levelled as a book's chapter is; Edit Audio's paragraphs, and lines the levelling fails on, as they are, at 32 kHz
        joining.join(lst, ["-ac", "1", "-b:a", "128k", *marking.ffmpeg_args(marking.of_files(files)), out],  # the AI mark (marking.py)
                     levels if level else None, plain_rate=32000)
        takes.kept([os.path.relpath(f, os.path.realpath(P)) for f in files], "page", r.kind, r.title)
        if r.title is None:  # a page from before the Exports view: the MP3 stays in the cache, as it did
            return {"url": url_of(out), "name": "audiobook_chapter.mp3"}
        out = library.keep(out, key, r.title, r.kind)
        return {"url": url_of(out), "name": os.path.basename(out)}


    def export_view(e):
        return {**e, "url": url_of(e["file"])}

    def export_or_404(eid):
        try:
            return library.find(eid)
        except KeyError as ex:
            raise HTTPException(404, "no such export") from ex

    @app.get("/api/exports")
    def list_exports():
        """Every export: per book its chapters in order (`stale`: lines changed since), per project its mixdowns, then
        the others; newest first."""
        shown = [{"book": {k: b["book"].get(k) for k in ("id", "title", "author")} | cover_urls(b["book"]), "folder": b["folder"],
                  "items": [export_view(e) for e in b["items"]]} for b in library.books()]
        other = library.other()
        projects = [{**g, "items": [export_view(e) for e in g["items"]]} for g in library.projects(other)]
        return {"books": shown, "projects": projects, "other": [export_view(e) for e in other if e["kind"] != "project"],
                "reveal": bool(exports.reveal_command(P))}

    @app.delete("/api/exports/{eid}")
    def delete_export(eid: str):
        """Remove an export's MP3. A chapter's lines and their audio stay; it can be exported again."""
        export_or_404(eid)
        try:
            library.delete(eid)
        except PermissionError as ex:
            raise HTTPException(409, IN_USE) from ex
        return {"ok": True}

    @app.post("/api/exports/{eid}/rename")
    def rename_export(eid: str, r: RenameReq):
        export_or_404(eid)
        try:
            return export_view(library.rename(eid, r.title))
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        except PermissionError as ex:
            raise HTTPException(409, IN_USE) from ex

    @app.get("/api/exports/{eid}/lines")
    def export_lines(eid: str):
        """Where each line starts in a chapter's export (null when it is not known)."""
        export_or_404(eid)
        return {"lines": library.lines(eid)}

    @app.get("/api/exports/book/{bid}/zip")
    def zip_exports(bid: str):
        """A book's exported chapters as one zip file, in chapter order."""
        b = require_book(shelf, bid)
        out = os.path.join(CACHE, f"exports_{uuid.uuid4().hex[:8]}.zip")
        try:
            library.zip(bid, out)
        except KeyError as ex:
            raise HTTPException(404, "this book has no exported chapters") from ex
        name = exports.safe_title(shelf.shown(b)["title"]) or "audiobook"
        return FileResponse(out, media_type="application/zip", filename=f"{name}.zip", background=BackgroundTask(os.remove, out))  # not kept here

    @app.post("/api/exports/reveal")
    def reveal_export(r: RevealReq, request: Request):
        """Show an export (or a book's export folder) in the file manager of the computer the studio runs on. Only a
        page opened on that computer may ask (403 otherwise; 501 when there is no file manager to ask)."""
        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "only on the computer the studio runs on")
        if r.id:
            path = export_or_404(r.id)["file"]
        else:
            require_book(shelf, r.book or "")
            path = shelf.path(r.book, "export")
            if not os.path.isdir(path):
                raise HTTPException(404, "this book has no exported chapters")
        cmd = exports.reveal_command(path)
        if not cmd:
            raise HTTPException(501, "no file manager to show it in")
        subprocess.run(cmd, check=False, timeout=15, capture_output=True)
        return {"ok": True}
