"""HTTP contract for the bookshelf and chapters."""
import hashlib
import os
import re
import shutil
import uuid
from typing import Literal

from fastapi import File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from kakapo import books, ebook, templates
from kakapo.studio import book_snapshot, chapter_actions, chapter_review, memory_api, scene_copy, take_comparisons, take_repair, take_votes
from kakapo.studio.book_workflow import BookWorkflow, casting_of
from kakapo.studio.voice_jobs import breeze_ready


class BookPatch(BaseModel):
    title: str | None = None
    author: str | None = None
    simplify: bool | None = None  # read a Traditional Chinese book in Simplified characters
    chapters: list[dict] | None = None  # [{n, title?, include?}]
    characters: dict[str, str] | None = None  # character -> voice
    casting: str | None = None  # "recorded" | "fit" | "design" (books.py)


class NarrationTargets(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    words: float | None = Field(default=None, ge=1, le=1000)
    han: float | None = Field(default=None, ge=1, le=1000)


class ReviewScan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    changed_only: bool = False


class ReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    index: int = Field(ge=0)
    key: str = Field(min_length=1, max_length=256)
    path: str = Field(min_length=1, max_length=4096)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class SelectedRepairs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["preview", "apply", "undo"]
    items: list[ReviewItem] = Field(default_factory=list, max_length=12)
    narration_targets: NarrationTargets | None = None
    tickets: list[str] = Field(default_factory=list, max_length=12)
    undo: str = Field(default="", max_length=64)


class ListeningDecision(BaseModel):
    revision: str = ""
    index: int
    key: str
    path: str
    choice: str
    kind: str = "performance"
    note: str = ""
    ticket: str = ""
    rating: str = ""
    with_emotion: bool = False
    support_ref_id: str | None = None
    narration_targets: NarrationTargets | None = None


class LinesReq(BaseModel):
    lines: list[dict]  # the page's lines of a book chapter, each with its generation request `req` (and its audio `res` when made)
    text: str | None = None  # a chapter of your own's text as typed (books.OWN only: a book's text is its file's)


class ReviewedQueue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapters: list[int] = Field(min_length=1, max_length=100)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class WorkflowSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=160)
    brief: str = Field(default="", max_length=1000)
    preview: bool = False
    layers: list[str] = Field(min_length=1, max_length=3)
    lang: Literal["en", "zh"] = "en"


class BookRunReq(BaseModel):
    book: str
    chapters: list[StrictInt] | str  # chapter numbers, or "remaining": every chapter that is read and not finished
    steps: list[str] = ["split", "cast", "direct", "generate", "export"]
    default_refs: dict[str, str] = {}  # voice -> the clip the page uses for it when a line has none of its own
    # a character with fewer lines in the book than this gets the closest voice, never a designed one (the iPhone's jobs:
    # designing takes minutes a voice); None: as the book's casting says
    design_lines: int | None = None
    expected: ReviewedQueue | None = None
    workflow: WorkflowSelection | None = None


class OwnExportReq(BaseModel):
    mix: Literal["current", "narration"] = "current"
    title: str | None = None  # an older page's name for a chapter of your own's export: the chapter's own name is used now


class OwnChapterReq(BaseModel):
    title: str  # a chapter of your own's name; "": called by its first words


class TargetReq(BaseModel):
    target_s: float | None = None  # the length a chapter of your own should be, in seconds; None: no target


def cover_urls(b):
    bust = f"&v={int(b.get('added', 0))}"
    return {"cover": f"/api/books/{b['id']}/cover?{bust[1:]}" if b.get("cover") else None,
            "cover_square": f"/api/books/{b['id']}/cover?square=1{bust}" if b.get("cover") else None}


def require_book(shelf, bid, n=None):
    """A book, or the built-in one that keeps Your own chapter (books.OWN), made when first asked for."""
    try:
        book = shelf.own() if bid == books.OWN else shelf.get(bid)
    except (KeyError, FileNotFoundError) as ex:
        raise HTTPException(404, "no such book") from ex
    if n is not None and not any(c["n"] == n for c in book["chapters"]):
        raise HTTPException(404, "Unknown chapter.")
    return book


def mount(app, workflow: BookWorkflow, library, url_of, *, studio=None):
    """Books, personal chapters and templates in one workspace."""
    shelf, engine, plans = workflow.shelf, workflow.engine, workflow.plans
    P = engine.root
    book_jobs = workflow.runner
    line_checks = workflow.checks
    repairs = take_repair.TakeRepairs(workflow, url_of)
    votes = take_votes.TakeVotes(workflow)
    actions = chapter_actions.ReviewActions(workflow, repairs)


    def shelf_book_or_404(bid):
        """A book of the shelf's: your own chapters are kept as a book's chapters but are none to edit, merge, delete or run."""
        if bid == books.OWN:
            raise HTTPException(400, "Your own chapter is not a book.")
        return require_book(shelf, bid)

    forget_edit = memory_api.mount(app, workflow, shelf_book_or_404)
    scene_copy.mount(app, workflow)

    def own_or_400(bid, n=None):
        """Chapters of your own are added, renamed and deleted one by one; a book's come from its file."""
        if bid != books.OWN:
            raise HTTPException(400, "Only chapters of your own are added, renamed or deleted one by one.")
        if n is not None:
            try:
                shelf.chapter(shelf.own(), n)
            except KeyError as ex:
                raise HTTPException(404, "no such chapter") from ex

    @app.get("/api/templates")
    def list_templates():
        """The templates (templates/*.toml): ready starts beside opening a book, each in en and zh."""
        seen = {}  # kinds -> their rows: the templates share most of what they need

        def rows(kinds):
            if tuple(kinds) not in seen:
                seen[tuple(kinds)] = needs_rows(kinds)
            return seen[tuple(kinds)]
        return {"templates": [{**x, "needs": rows(x["needs"])} for x in templates.listing()]}

    def needs_rows(kinds):
        """plugins_api.needs_view for this studio: which of the kinds of model ("speech", "music", "sfx") are set up here,
        and the one to set up for each that is not. With no voice in the bank, the speech model offered is one that also
        makes the starter voices."""
        from kakapo.studio import plugins_api as pa

        return pa.needs_view(engine.speech.registry, P, kinds, quick=not engine.bank)

    @app.get("/api/needs")
    def get_needs(kinds: str = "speech"):
        """What the kinds of model asked for ("speech,music,sfx") need set up here: {"needs": [{kind, ready, id, short,
        name, download_mb}]}, so the page offers the one set-up a piece of work is missing."""
        return {"needs": needs_rows([k.strip() for k in kinds.split(",") if k.strip()])}

    @app.post("/api/templates/{tid}")
    def start_template(tid: str, lang: str = "en"):
        """Make what a template starts, filled in: a chapter of your own with its script ({"start": "script", "chapter": n,
        "chapters"}), or a project on the timeline ({"start": "timeline", "project": id})."""
        try:
            r = templates.start(tid, lang, shelf=shelf, store=plans.store)
        except templates.TemplateError as ex:
            raise HTTPException(ex.status, ex.message) from ex
        if r["start"] == "script":
            r["chapters"] = book_view(books.OWN)["chapters"]
        return r

    @app.post("/api/books/{bid}/chapters")
    def add_chapter(bid: str):
        """A new, empty chapter of your own: the built-in book (as GET /api/books/{bid} gives it) and the new one's number."""
        own_or_400(bid)
        n = shelf.own_add()
        return {**book_view(bid), "added": n}

    @app.patch("/api/books/{bid}/chapters/{n}")
    def rename_chapter(bid: str, n: int, r: OwnChapterReq):
        """Name a chapter of your own ("": it is called by its first words again)."""
        own_or_400(bid, n)
        shelf.own_rename(n, r.title)
        return book_view(bid)

    @app.put("/api/books/{bid}/chapters/{n}/target")
    def chapter_target(bid: str, n: int, r: TargetReq):
        """The length a chapter of your own should be (its timeline shows the reading against it); None: no target."""
        own_or_400(bid, n)
        if r.target_s is not None and not 1 <= r.target_s <= 3600:
            raise HTTPException(400, "A length target is 1 second to an hour.")
        return {"target_s": shelf.own_target(n, r.target_s)}

    @app.delete("/api/books/{bid}/chapters/{n}/todo/{i}")
    def todo_done(bid: str, n: int, i: int):
        """One of the music and sounds a template set up under a chapter of your own is made, or not wanted: it is no
        longer offered. Returns what is left ({"todo": [...]})."""
        own_or_400(bid, n)
        try:
            return {"todo": shelf.own_todo(n, done=i)}
        except IndexError:
            raise HTTPException(404, "That is no longer set up under this chapter.") from None

    @app.delete("/api/books/{bid}/chapters/{n}")
    def delete_chapter(bid: str, n: int, expected: str | None = None):
        """Delete a chapter of your own, with its lines and its Music and Sounds; exported files are kept. The last one
        deleted, an empty one takes its place."""
        own_or_400(bid, n)
        with shelf.lock, shelf.chapters.store.lock:
            book_snapshot.verify_deletion(workflow, expected, bid, n)
            shelf.own_delete(n)
        return book_view(bid)

    @app.get("/api/books")
    def list_books():
        """The books opened in the studio, newest first, with their totals (chapters read and finished, audio made)."""
        out = []
        for bid in shelf.ids():
            try:
                b = shelf.summary(bid)
            except Exception as ex:  # a damaged book folder must not hide the others
                print(f"book {bid}: {ex}", flush=True)
                continue
            out.append({k: b[k] for k in ("id", "title", "author", "format", "totals", "traditional", "simplify", "updated")} | cover_urls(b)
                       | {"chapters": len(b["chapters"])})
        return {"books": out, "accept": ebook.ACCEPT, "job": book_jobs.view(), "workflows": workflows()}

    @app.post("/api/books")
    async def add_book(file: UploadFile = File(...)):
        """Open an ebook (EPUB, TXT, Markdown, HTML, DOCX, FB2, RTF/DOC/ODT, PDF, MOBI/AZW3): its chapters, to review."""
        name = os.path.basename(file.filename or "book")
        tmp = os.path.join(shelf.dir, f".upload_{uuid.uuid4().hex[:8]}_" + re.sub(r"[^\w.-]", "_", name))
        with open(tmp, "wb") as out:
            shutil.copyfileobj(file.file, out)
        try:
            b = shelf.add(tmp, name)
        except ebook.BookError as ex:
            raise HTTPException(400, str(ex)) from ex
        finally:
            os.remove(tmp)
        return book_view(b["id"])

    def book_view(bid):
        # Read a single version even if another tab deletes this book.
        with shelf.lock:
            require_book(shelf, bid)
            b = shelf.summary(bid)
        for c in b["chapters"]:  # each chapter's MP3, as the chapter view gives it: the iPhone app plays the book from this list
            export = c["progress"]["exported"]
            c["export_url"] = url_of(os.path.join(shelf.path(bid, "export"), export)) if export else None
        return {**b, **cover_urls(b), "estimate_s_per_char": shelf.stats()["split_s_per_char"], "casting": casting_of(b), "can_design": breeze_ready()}

    @app.get("/api/books/workflows")
    def workflows():
        return [{"id": p.id, "title": {"en": p.name, "zh": item.title_zh}, "layers": item.layers,
                 "steps": item.steps, "preview_lines": item.preview_lines}
                for p in workflow.plans.registry.plugins() if (item := p.manifest.book_workflow)]

    @app.get("/api/books/job")
    def book_job():
        """The book job running, paused, finished or failed: its chapter, step, line and how far it got."""
        return book_jobs.view()

    @app.post("/api/books/job/pause")
    def pause_book_job(stop: bool = False):
        """Pause after the line being generated; stop=true also stops that line."""
        return book_jobs.pause(stop_line=stop)

    @app.post("/api/books/run")
    def run_book(r: BookRunReq):
        """Run steps on chapters of a book in the background ("remaining": every chapter that is read and not finished)."""
        if reason := workflow.voice_jobs.bank_busy():
            raise HTTPException(409, reason)
        try:
            if r.workflow and r.expected:
                raise ValueError("Review the workflow separately from the suggested chapter queue.")
            if r.expected is not None:
                from .conversation.chapter_queue_ops import verify_queue

                # Never resolve a reviewed selection via summary(), which can migrate
                # saved work, or silently filter out a chapter before verification.
                with shelf.lock, shelf.chapters.store.lock:
                    verify_queue(workflow, r)
                    return book_jobs.start(r.book, r.chapters, r.steps, r.default_refs, cancel_line=engine.cancel)
            b = shelf_book_or_404(r.book)
            if r.chapters == "remaining":
                s = shelf.summary(r.book)
                ns = [c["n"] for c in s["chapters"] if c["include"] and c["progress"]["state"] != "done"]
            elif isinstance(r.chapters, list):
                ns = [n for n in r.chapters if any(c["n"] == n for c in b["chapters"])]
            else:
                raise HTTPException(400, 'chapters must be a list of numbers or "remaining"')
            if r.workflow:
                from .book_production import Production

                if (r.chapters != ns or len(set(ns)) != len(ns) or (r.workflow.preview and len(ns) != 1)
                        or "steps" in r.model_fields_set):
                    raise ValueError("Choose chapters explicitly. Preview one chapter at a time.")
                if studio is None:
                    raise ValueError("Book workflows require Studio.")
                production = Production(studio(), r.workflow)
                return book_jobs.start(r.book, ns, production.steps, r.default_refs, cancel_line=engine.cancel, production=production)
            return book_jobs.start(r.book, ns, r.steps, r.default_refs, cancel_line=engine.cancel, design_lines=r.design_lines)
        except ValueError as ex:
            raise HTTPException(409 if "already" in str(ex) else 400, str(ex)) from ex

    @app.get("/api/books/{bid}")
    def get_book(bid: str):
        return book_view(bid)

    @app.get("/api/books/{bid}/comparisons")
    def saved_comparisons(bid: str):
        """List only the coordinates and versions needed to withdraw a choice."""
        with shelf.lock:
            shelf_book_or_404(bid)
            try:
                history = take_comparisons.history(shelf, bid)
            except (OSError, ValueError):
                raise HTTPException(400, "Could not use this comparison.") from None
            return JSONResponse({"history": history}, headers={"Cache-Control": "no-store"})

    def withdraw_comparison(bid, version):
        try:
            take_comparisons.withdraw(shelf, bid, None, version)
        except take_comparisons.Changed:
            raise HTTPException(409, "This comparison has changed.") from None
        except (OSError, ValueError):
            raise HTTPException(400, "Could not withdraw this comparison.") from None
        return {"withdrawn": True}

    @app.delete("/api/books/{bid}/comparisons/{version}")
    def withdraw_saved_comparison(bid: str, version: str):
        with shelf.lock:
            shelf_book_or_404(bid)
            return withdraw_comparison(bid, version)

    @app.patch("/api/books/{bid}")
    def patch_book(bid: str, r: BookPatch):
        shelf_book_or_404(bid)
        try:
            shelf.update(bid, r.title, r.author, r.simplify, r.chapters, r.characters, r.casting)
        except KeyError as ex:
            raise HTTPException(400, f"no chapter {ex}") from ex
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        return book_view(bid)

    @app.post("/api/books/{bid}/merge")
    def merge_chapters(bid: str, n: int):
        """Join chapter n and the next one (both start over)."""
        shelf_book_or_404(bid)
        if book_jobs.uses(bid, include_queue=True):
            raise HTTPException(409, "a job is running on this book; pause it first")
        try:
            shelf.merge(bid, n)
        except (KeyError, StopIteration, ValueError) as ex:
            raise HTTPException(400, str(ex) or "no such chapter") from ex
        return book_view(bid)

    @app.delete("/api/books/{bid}")
    def delete_book(bid: str, expected: str | None = None):
        shelf_book_or_404(bid)
        if book_jobs.uses(bid, include_queue=True):
            raise HTTPException(409, "a job is running on this book; pause it first")
        with shelf.lock, shelf.chapters.store.lock:
            book_snapshot.verify_deletion(workflow, expected, bid)
            shelf.delete(bid)
            forget_edit(bid)
        return {"ok": True}

    @app.get("/api/books/{bid}/cover")
    def book_cover(bid: str, square: bool = False, v: str = ""):
        b = require_book(shelf, bid)
        path = shelf.path(bid, "cover_square.jpg" if square else (b.get("cover") or "-"))
        if not b.get("cover") or not os.path.exists(path):
            raise HTTPException(404, "this book has no cover")
        return FileResponse(path, headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/books/{bid}/estimate")
    def book_estimate(bid: str, chapters: str = "remaining", steps: str = "split,cast,direct,generate,export"):
        """How long the steps should take on these chapters, from the speeds measured so far."""
        s = shelf.summary(bid) if require_book(shelf, bid) else None
        ns = [c["n"] for c in s["chapters"] if c["include"] and c["progress"]["state"] != "done"] if chapters == "remaining" \
            else [int(x) for x in chapters.split(",") if x.strip().isdigit()]
        return shelf.estimate(bid, ns, steps.split(","))

    def history_entry(entry):
        """An older take may have only a path, or a URL from another workspace."""
        if not isinstance(entry, dict) or not isinstance(entry.get("res"), dict):
            return entry
        res = dict(entry["res"])
        res.pop("url", None)
        path = res.get("path")
        if isinstance(path, str) and path and "\x00" not in path:
            full = os.path.realpath(os.path.join(P, path))
            if full.startswith(os.path.realpath(P) + os.sep) and os.path.isfile(full):
                res["url"] = url_of(path)
        return dict(entry, res=res)

    @app.get("/api/books/{bid}/chapters/{n}")
    def get_chapter(bid: str, n: int):
        """A chapter: its text, its lines with their audio, failures and checks, and its progress."""
        with shelf.lock:
            b = shelf.shown(require_book(shelf, bid))
            try:
                c = shelf.chapter(b, n)
            except KeyError as ex:
                raise HTTPException(404, "no such chapter") from ex
            lines, st = shelf.view(bid, n)
            offers = votes.offers(bid, n)
            progress = shelf.progress(bid, n)
            text = shelf.text(bid, n)
        zh = b.get("lang", "zh").startswith("zh") or not b.get("lang")
        c = {**c, "minutes": round(books.audio_minutes(c["chars"], zh), 1)}
        clip_text = {r["id"]: r.get("text", "") for refs in engine.bank.values() for r in refs}  # as the bank has them now
        for x in lines:
            if isinstance(x.get("takes"), list):
                x["takes"] = [history_entry(take) for take in x["takes"]]
            if x["res"]:
                x["res"] = {**x["res"], "url": url_of(x["res"]["path"])}
                if x["res"].get("ref_id") in clip_text:  # the clip's words as they are now (kept with the line when it was made)
                    x["res"]["ref_text"] = clip_text[x["res"]["ref_id"]]
        export = progress["exported"]
        return {"book": {k: b[k] for k in ("id", "title", "author")} | cover_urls(b), "chapter": c, "text": text, "lines": lines,
                "method": st.get("method"), "progress": progress,
                "take_choices": offers,
                "export_url": url_of(os.path.join(shelf.path(bid, "export"), export)) if export else None,
                "order": [x["n"] for x in b["chapters"]], "characters": b.get("characters", {}), "checking": workflow.checking(bid, n)}

    @app.get("/api/books/{bid}/chapters/{n}/checks")
    def get_chapter_checks(bid: str, n: int):
        """What speech recognition heard of the chapter's lines, by line key, and how many lines are still to be heard."""
        with shelf.lock:
            # A page may still be polling the old chapter after a merge.
            if not any(c["n"] == n for c in require_book(shelf, bid)["chapters"]):
                return {"checks": {}, "checking": 0}
            lines, _ = shelf.view(bid, n)
        return {"checks": {x["key"]: x["check"] for x in lines if x.get("key") and x["check"]}, "checking": line_checks.waiting(bid, n) if line_checks else 0}

    @app.post("/api/books/{bid}/chapters/{n}/review")
    def review_chapter(bid: str, n: int, r: ReviewScan | None = None):
        """Read a chapter snapshot. Model work runs after releasing the shelf lock."""
        with shelf.lock:
            require_book(shelf, bid, n)
            if book_jobs.uses(bid, n, include_queue=True):
                raise HTTPException(409, "Wait for the book job to finish before reviewing this chapter.")
            chapter, _ = shelf.view(bid, n)
            project = shelf.chapters.find(bid, n)
        return StreamingResponse(
            chapter_review.stream(workflow, bid, n, chapter, project, actions=actions, changed_only=bool(r and r.changed_only)),
            media_type="application/x-ndjson", headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/books/{bid}/chapters/{n}/review/repairs")
    def selected_repairs(bid: str, n: int, r: SelectedRepairs):
        """Prepare candidates without changing the saved chapter, or redeem one exact selection and its undo."""
        from kakapo.runtime import protocol
        from kakapo.tts.engine import Cancelled

        require_book(shelf, bid, n)
        if (bool(r.items) != (r.action == "preview") or bool(r.tickets) != (r.action == "apply")
                or bool(r.undo) != (r.action == "undo") or any(not 1 <= len(token) <= 64 for token in r.tickets)
                or (r.narration_targets is not None and r.action != "preview")):
            raise HTTPException(400, "Select 1–12 reviewed rows, approved candidates or the exact undo.")
        try:
            return actions.run(bid, n, r)
        except (Cancelled, protocol.Cancelled):
            raise HTTPException(409, "cancelled") from None
        except (KeyError, ValueError, OSError, RuntimeError, protocol.WorkerError):
            raise HTTPException(409, "The takes or checks changed. Review the current selection again.") from None

    @app.post("/api/books/{bid}/chapters/{n}/listen")
    def listen(bid: str, n: int, r: ListeningDecision):
        from kakapo import book_memory

        repair = r.choice in ("preview_repair", "select_repair")
        editorial = r.choice in ("ignore", "reopen", "approve")
        if (not repair and not editorial and r.choice not in ("accept", "reject", "correct", "notes", "review", "compare", "save_pair", "withdraw_pair")) or len(r.note) > 160:
            raise HTTPException(400, "Check the decision and note length.")
        with shelf.lock:
            # A standalone chapter has the same immutable takes and project
            # policy. It doesn't share book memory or opt-in listening votes.
            if bid == books.OWN and not repair and not editorial and r.choice != "review":
                raise HTTPException(400, "Only review and correction are available for standalone chapters.")
            book = require_book(shelf, bid, n)
            if r.choice == "withdraw_pair":
                return withdraw_comparison(bid, r.ticket)
            lines, _ = shelf.view(bid, n)
            line = lines[r.index] if 0 <= r.index < len(lines) else {}
            req = line.get("req") or {}
            if (not r.key or line.get("key") != r.key or not r.path or (line.get("res") or {}).get("path") != r.path
                    or any(k in req and k in line and req[k] != line[k] for k in ("text", "voice"))):
                raise HTTPException(409, "The recording changed. Listen to the current take first.")
            if editorial:
                try:
                    return actions.decide(bid, n, r)
                except (KeyError, ValueError, OSError):
                    raise HTTPException(409, "That recording changed. Reopen the current review.") from None
            if r.choice == "notes":
                return {"notes": book_memory.recall(book, n, [line])}
            if r.choice in ("compare", "save_pair"):
                try:
                    return take_comparisons.compare(shelf, bid, n, line, url_of, workflow.takes.on, vote=r if r.choice == "save_pair" else None)
                except take_comparisons.Changed:
                    raise HTTPException(409, "This comparison has changed.") from None
                except (OSError, ValueError):
                    raise HTTPException(400, "Could not use this comparison.") from None
            if r.choice == "correct":
                memory_api.require_idle(workflow, bid, n)
                try:
                    book_memory.remember(book, n, line.get("label") or line.get("voice"), r.kind, r.note, voice=line.get("voice"))
                except ValueError as ex:
                    raise HTTPException(400, str(ex)) from None
                shelf.save(book)
                forget_edit(bid)
                # Notes are author instructions. Clearing one must not leave its text in the take log.
                return {"logged": False, "remembered": True}
            if not repair and r.choice != "review":
                try:
                    return {**votes.record(bid, n, line, r), "remembered": False}
                except (take_votes.Changed, KeyError, OSError, ValueError):
                    raise HTTPException(409, "The recording changed. Listen to the current take first.") from None
        # Model work must not hold the shelf lock. The client checks the identity again before displaying it.
        from kakapo.runtime import protocol
        from kakapo.studio.listening import inspect_line, mood_target
        from kakapo.studio.narration import TakeChanged
        from kakapo.tts.engine import Cancelled

        try:
            address = (bid, n, r.index)
            if repair:
                return repairs.redeem(address, r.ticket, preview=r.choice == "preview_repair", support_ref_id=r.support_ref_id)
            cast = take_repair.context(engine, lines, r.index)
            original = take_repair.Take.capture(engine.root, line)
            project = shelf.chapters.find(bid, n)
            report = inspect_line(plans, engine, line, project, chapter=lines, include_emotion=r.with_emotion or mood_target(line) is not None)
            report.update(chapter_review.line_flags(project, line))
            targets = r.narration_targets.model_dump(exclude_none=True) if r.narration_targets else {}
            # An edit retains the generation key. Never change a take
            # shared by another line with the same generation request.
            if targets and sum(row.get("key") == r.key for row in lines) != 1:
                targets = {}
            if report.get("locked") or report.get("ignored"):
                with shelf.lock:
                    repairs._reviewed(address, original, cast)
            elif offer := repairs.offer(address, original, report, cast, targets):
                report["repair"] = offer
            return report
        except TakeChanged:
            raise HTTPException(409, "Reopen the current take and check the voice and model settings.") from None
        except (Cancelled, protocol.Cancelled):
            raise HTTPException(409, "cancelled") from None
        except (ValueError, OSError, protocol.WorkerError) as ex:
            raise HTTPException(400, "Unable to review this recording.") from ex

    @app.put("/api/books/{bid}/chapters/{n}/lines")
    def put_chapter_lines(bid: str, n: int, r: LinesReq):
        # A queued autosave must not resurrect a merged chapter or recast the book.
        with shelf.lock:
            require_book(shelf, bid, n)
            try:
                result = workflow.save_chapter(bid, n, r.lines, r.text)
                return {**result, "take_choices": votes.offers(bid, n)}
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

    @app.post("/api/books/{bid}/chapters/{n}/reset")
    def reset_chapter(bid: str, n: int):
        """Forget the chapter's lines, to split it again (audio already made stays in the cache)."""
        with shelf.lock:
            require_book(shelf, bid, n)
            if book_jobs.uses(bid, chapter=n):
                raise HTTPException(409, "a job is running on this chapter; pause it first")
            shelf.reset(bid, n)
        return {"ok": True}

    @app.post("/api/books/{bid}/chapters/{n}/export")
    def export_book_chapter(bid: str, n: int, r: OwnExportReq | None = None):
        """The chapter as one MP3 with the book's tags and cover, its own tracks mixed under the narration when they hold
        anything: {url, name, project (the one whose tracks are in it, or null)}. Every line must have its audio (409 says
        how many lack it); a track that may not be used under the project's licence setting refuses it (409 with the
        licence check's findings and report, as a project's export answers). A chapter of your own (books.OWN) is kept in
        the Exports view under what it is called, as its export was before it was kept by the studio."""
        from kakapo.studio.book_bridge import BridgeError

        require_book(shelf, bid)
        mix = r.mix if r else "current"
        try:
            out = workflow.export_chapter(bid, n, mix=mix)
        except BridgeError as ex:
            report = getattr(ex, "report", None)
            if report is not None:
                return JSONResponse(status_code=ex.status, content={"detail": str(ex), "findings": report["findings"], "report": report})
            raise HTTPException(ex.status, str(ex)) from None
        path = out["path"]
        if bid == books.OWN or mix == "narration":
            with open(path, "rb") as f:
                key = hashlib.sha1(f.read()).hexdigest()[:12]
            book = shelf.get(bid)
            title = shelf.chapter(book, n)["title"] or (r.title if r else None) or "Your own chapter"
            if mix == "narration":
                title = " · ".join(filter(None, ("Narration", book.get("title"), title)))
                key = f"narration-{bid}-{n}-{key}"
            path = library.keep(path, key, title, "chapter")
        return {"url": url_of(path), "name": os.path.basename(path), "project": out["project"], "mix": mix,
                "mix_revision": out.get("mix_revision")}

    return repairs, export_book_chapter
