"""Inspect saved narration and preselect an exact set in the chapter chooser.

The worker can recast and re-key existing takes, and rereads queued chapters
as it reaches them. Only untouched chapters can be handed off here. The
chooser owns final selection and the explicit Generate click.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException
from pydantic import Field, model_validator

from kakapo import book_project, books
from kakapo.project.model import ProjectError
from kakapo.studio import book_snapshot, book_workflow, chapter_review, scene_copy
from kakapo.studio.timeline_plan import revision

from .context import link
from .context_pages import PageCount, detail_page
from .planning import Args, Operation

LIMIT = 100
PAGE = 40


class Status(Args):
    first: int = Field(default=1, ge=1, description="Show progress starting at this chapter number")
    count: PageCount = PAGE


class Queue(Args):
    chapters: list[Annotated[int, Field(ge=1)]] = Field(default=None, min_length=1, max_length=LIMIT,
                                                       description="Distinct included chapter numbers in reading order. Omit for remaining.")
    remaining: bool = Field(default=False, description="All unfinished included chapters instead of a list")

    @model_validator(mode="after")
    def exact(self):
        if bool(self.chapters) == self.remaining or self.chapters and len(set(self.chapters)) != len(self.chapters):
            raise ValueError("Choose remaining or a set of distinct chapter numbers.")
        return self


@dataclass(frozen=True)
class _Row:
    number: int
    text: str
    done: bool = False
    blocked: bool = False
    unknown: bool = False


def _protected(item):
    return item.get("locked") or item.get("approved")


def _row(shelf, book, chapter, t):
    """Do not call Shelf.progress. Its migration path writes recovered takes."""
    n, bid = chapter["n"], book["id"]
    parts = [t(f"Chapter {n}", f"第 {n} 章"), chapter["title"][:100]]
    protected = _protected(book) or _protected(chapter)
    saved = done = False
    try:
        mirror = Path(shelf.path(bid, "state", f"{n}.json"))
        if not book_snapshot.local_files(shelf, bid, n):
            raise ValueError
        if mirror.exists():
            _, project, clips = scene_copy._saved(shelf, bid, n)
            state, loose = shelf.chapters.read(project)
            if loose or len(clips) != len(state["lines"]):
                raise ValueError
            track = book_project.narration_track(project)
            protected = (protected or _protected(project.extra) or track.extra.get("approved")
                         or track.extra.get("locked") != book_project.NARRATION_LOCKED or
                         any(chapter_review.disposition(project, clip, line)
                             for clip, line in zip(clips, state["lines"], strict=True)))
            saved = True
            lines = shelf._lines(state)
            total = len(lines)
            ready = sum(bool(x["res"]) for x in lines)
            failures = sum(bool(x["failed"]) for x in lines)
            done = total > 0 and ready == total
            if total:
                parts.append(t(f"{ready}/{total} lines recorded", f"已录制 {ready}/{total} 行"))
            if failures:
                parts.append(t(f"{failures} failed", f"{failures} 行失败"))
            if not done:
                parts.append(t("Saved work · review in Script", "已有内容，请在脚本中检查"))
        else:
            parts.append(t("Not started", "未开始"))
    except (HTTPException, ValueError, KeyError, OSError, TypeError, AttributeError):
        parts.append(t("Reopen to verify saved work", "请重新打开章节以核对已有内容"))
        return _Row(n, " · ".join(parts), blocked=True, unknown=True)
    if protected:
        parts.append(t("Protected", "已保护"))
    return _Row(n, " · ".join(parts), done, bool(protected or saved))


def _snapshot(chat, step):
    workflow, t = chat.studio.workflow, chat.t
    shelf, bid = workflow.shelf, chat.ctx["book"]
    book = shelf.get(bid)
    included = {c["n"]: c for c in book["chapters"] if c["include"]}
    if (book.get("own") or book["id"] != bid or not any(c["n"] == chat.ctx["chapter"] for c in book["chapters"])
            or len({c["n"] for c in book["chapters"]}) != len(book["chapters"])):
        raise ProjectError(t("Reopen this book in Script.", "请在脚本中重新打开本书。"))
    requested = step.get("chapters")
    if requested and [n for n in included if n in requested] != requested:
        raise ProjectError.refused(t("Choose included chapters in reading order.", "请按阅读顺序选择已包含的章节。"))
    rows = [_row(shelf, book, included[n], t) for n in requested or included]
    job = workflow.runner.view() if hasattr(workflow.runner, "view") else {}
    if step["op"] == "chapter_queue_status":
        return _status(book, rows, job, step["first"], t, step["count"])
    busy = job.get("state") == "running" or job.get("queue") or workflow.runner.uses(bid, include_queue=True)
    chosen = rows if requested else [row for row in rows if not row.done]
    return _plan(workflow, book, chosen, busy, t)


def _status(book, rows, job, first, t, count=PAGE):
    bid = book["id"]
    finished = sum(row.done for row in rows)
    unknown = sum(row.unknown for row in rows)
    left = len(rows) - finished - unknown
    skipped = len(book["chapters"]) - len(rows)
    summary = t(f"{finished} recorded · {left} unfinished · {unknown} unverified · {skipped} excluded",
                f"已录制 {finished} 章 · 未完成 {left} 章 · 待核对 {unknown} 章 · 已排除 {skipped} 章")
    details = []
    if job.get("state") == "running" and job.get("book") == bid:
        n = job.get("chapter")
        details.append(t(f"Running · chapter {n}", f"生成中 · 第 {n} 章") if n else t("Starting", "正在启动"))
        if batch := job.get("chapters"):
            shown = ", ".join(map(str, batch[:PAGE])) + ("…" if len(batch) > PAGE else "")
            details.append(t("Active batch", "当前批次") + " · " + shown)
    waiting = [n for item in job.get("queue", []) if item["book"] == bid for n in item["chapters"]]
    if waiting:
        details.append(t("Waiting", "排队中") + " · " + ", ".join(map(str, waiting[:PAGE])) + ("…" if len(waiting) > PAGE else ""))
    page = detail_page(((row.number, row.text) for row in rows if row.number >= first), count, prefix=details)
    if n := page["next_first"]:
        page["warning"] = t(f"Continue from chapter {n}.", f"请从第 {n} 章继续查看。")
    return dict(action="chapter_queue_status", title=t("Chapter recording status", "章节录制进度"), detail=summary, **page)


def _plan(workflow, book, chosen, busy, t):
    ns = [row.number for row in chosen]
    result = dict(action="chapter_queue_plan", title=t("Chapter queue preview", "章节队列预览"),
                  detail=t(f"{len(ns)} selected · Nothing queued.", f"已选 {len(ns)} 章 · 尚未加入队列。"),
                  details=[row.text for row in chosen[:LIMIT]])
    jobs = getattr(workflow, "voice_jobs", None)
    if not chosen:
        result["detail"] = t("No unfinished included chapters.", "已包含的章节均已录制完成。")
    elif len(ns) > LIMIT:
        result["warning"] = t("Showing the first 100. Choose at most 100 chapters at a time.",
                              "仅显示前 100 章，每次最多选择 100 章。")
    elif busy or (jobs and jobs.bank_busy()):
        result["warning"] = t("Wait for the active job to finish.", "请等待当前任务完成。")
    elif not workflow.engine.bank:
        result.update(warning=t("Add a narration voice first.", "请先添加旁白音色。"), links=[link(t, "voices")])
    elif any(row.blocked for row in chosen):
        result["warning"] = t("Only untouched chapters can be preselected. Choose those numbers or review saved work in Script.",
                              "只可预选未开始的章节。请选择对应章号，或在脚本中检查已有内容。")
    else:
        casting = book_workflow.casting_of(book)
        stamp = _untouched(workflow.shelf, book, ns, workflow.engine, casting, t)
        warning = t("Check the selection before Generate. This will split, cast, direct, record and export.",
                    "请核对选择后再点击生成。此操作会拆分、选角、导演、录制并导出。")
        if casting != "recorded":
            warning += t(" Casting may use a research-only voice designer.", "选角可能使用仅限研究的音色设计模型。")
        result.update(command="queue_book_chapters", chapters=ns, queueRevision=stamp, warning=warning)
    return result


def _untouched(shelf, book, ns, engine, casting, t):
    """A missing state mirror alone is insufficient evidence of a fresh chapter."""
    bid, numbers = book["id"], set(ns)
    conflict = t("Saved work or an export exists. Check the chapters in Script.", "已有保存内容或导出，请在脚本中核对章节。")
    if any(book_project.linked(p, bid) and p.extra[book_project.LINK]["chapter"] in numbers
           for p in shelf.chapters.store.list()):
        raise ProjectError(conflict)
    folder = Path(shelf.path(bid, "export"))
    if folder.is_symlink():
        raise ProjectError(conflict)
    if folder.is_dir():
        for path in folder.iterdir():
            match = re.match(r"^\.?([0-9]+)(?: |\.json$)", path.name)
            if match and int(match[1]) in numbers:
                raise ProjectError(conflict)
    versions = []
    for n in ns:
        raw = shelf.raw(bid, n)
        if not raw.strip():
            raise ProjectError.refused(t("Check the empty chapter in Script.", "请在脚本中检查空章节。"))
        versions.append(revision(raw))
    settings = [getattr(engine, name, None) for name in ("version", "pace", "direction", "ref_clips", "seed")]
    return revision([book, ns, versions, casting, engine.bank_name, engine.bank, engine.narrator(), settings])


def verify_queue(workflow, request):
    """After the chooser, under the shelf and store locks, recheck before starting any work."""
    bid, chosen, expected = request.book, request.chapters, request.expected
    try:
        shelf = workflow.shelf
        book = shelf.get(bid)
        ns = expected.chapters
        job = workflow.runner.view()
        if (not isinstance(chosen, list) or not chosen or chosen != [n for n in ns if n in chosen]
                or request.steps != list(books.Runner.STEPS) or request.design_lines is not None
                or book.get("own") or book["id"] != bid or job.get("state") == "running" or job.get("queue")
                or workflow.runner.uses(bid, include_queue=True)
                or not workflow.engine.bank or not workflow.engine.narrator()
                or ns != [c["n"] for c in book["chapters"] if c["include"] and c["n"] in ns]
                or len(set(ns)) != len(ns)):
            raise ValueError
        for n in ns:
            chapter = shelf.chapter(book, n)
            if _row(shelf, book, chapter, lambda en, zh: en).blocked:
                raise ValueError
        if _untouched(shelf, book, ns, workflow.engine, book_workflow.casting_of(book), lambda en, zh: en) == expected.revision:
            return
    except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException):
        pass
    raise HTTPException(409, "The chapter list changed. Review the queue again.")


def _prepare(chat, steps):
    shelf = chat.studio.workflow.shelf
    with shelf.lock, shelf.chapters.store.lock:
        try:
            return _snapshot(chat, steps[0])
        except ProjectError:
            raise
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            raise ProjectError(chat.t("Reopen the book and verify its chapters.", "请重新打开书籍并检查章节。")) from None


def catalog(chat):
    ctx = chat.ctx
    if (ctx.get("workspace") != "script" or not ctx.get("chapter") or ctx.get("book") == books.OWN
            or any(ctx.get(k) for k in ("line", "startLine", "endLine", "direct", "dirty", "clip"))
            or ctx.get("enhance") in {"scene", "chapter"}):
        return {}
    return {
        "chapter_queue_status": Operation("Read recording progress and failures for included chapters, plus current and queued jobs.",
                                          Status, _prepare, read_only=True, label_zh="查看章节录制进度", external=False),
        "plan_chapter_queue": Operation("Preview a recording queue without starting it. Only untouched chapters can be preselected.",
                                        Queue, _prepare, label_zh="预览章节生成队列", external=False),
    }
