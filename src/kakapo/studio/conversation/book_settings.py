"""Book-shelf metadata and chapter navigation, bound to one open book.

The ordinary editor owns these changes. Never call Shelf.update(simplify=...)
when it would reset a saved script, even from an otherwise valid approval.
"""
from __future__ import annotations

import os
from typing import Literal

from pydantic import Field

from kakapo import book_project, books
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio import book_workflow, edit_subjects

from .context_pages import PageCount, detail_page
from .planning import Args, Operation, Patch
from .quantities import Seconds


class BookSettings(Patch):
    title: str = Field(default=None, min_length=1, max_length=200, description="New book title for review")
    author: str = Field(default=None, max_length=200, description="New author credit exactly as requested")
    casting: Literal[books.Shelf.CASTINGS] = Field(default=None, description="Casting policy for future casting jobs")


class TraditionalSettings(BookSettings):
    simplify: bool = Field(default=None, description="Read Traditional text in Simplified Chinese before splitting")


class PersonalTitle(Args):
    title: str = Field(min_length=1, max_length=120, description="New personal chapter title for review")


class Duration(Args):
    target_s: Seconds = Field(ge=0, le=3600, description="Target length from 1 to 3600 seconds. Use 0 to clear.")


class ChapterSettings(Patch):
    title: str = Field(default=None, min_length=1, max_length=120, description="New chapter title for review")
    include: bool = Field(default=None, description="Include this chapter in book production")


class OpenChapter(Args):
    number: int = Field(ge=1, description="Chapter number from this book's table of contents")


class Contents(Args):
    first: int = Field(default=1, ge=1, description="Start at this chapter number or the next available one")
    count: PageCount = 60


def _read(chat):
    try:
        return chat.studio.workflow.shelf.get(chat.ctx["book"])
    except KeyError:
        raise ProjectError(chat.t("Reopen the book.", "请重新打开这本书。")) from None


def _chapter(book, n, t):
    try:
        return next(c for c in book["chapters"] if c["n"] == n)
    except StopIteration:
        raise ProjectError.refused(t("Select a chapter in this book.", "请选择本书中的章节。")) from None


def _label(chapter, t):
    n = chapter["n"]
    return t(f"Chapter {n}", f"第 {n} 章") + " · " + (chapter["title"] or t("Untitled", "未命名"))


def _contents(chat, steps):
    t, first = chat.t, steps[0]["first"]
    book = _read(chat)
    rows = ((c["n"], _label(c, t) + ("" if c["include"] else t(" (excluded)", "（已排除）")))
            for c in book["chapters"] if c["n"] >= first)
    page = detail_page(rows, steps[0]["count"])
    if n := page["next_first"]:
        page["warning"] = t(f"Continue from chapter {n}.", f"请从第 {n} 章继续查看。")
    return dict(action="list_chapters", title=t("Chapters", "章节"), detail=book["title"] or t("My chapters", "我的章节"),
                **page)


def _open(chat, steps):
    t, n = chat.t, steps[0]["number"]
    original = _read(chat)
    detail = _label(_chapter(original, n, t), t)
    title = t("Open chapter", "打开章节")

    def execute():
        if _read(chat) != original:
            raise ProjectError(t("The chapter list changed. Ask again.", "章节列表已变更，请重试。"))
        return dict(action="open_chapter", title=title, detail=detail, refresh="book", openChapter=n)

    return dict(action="open_chapter", title=title, detail=detail, confirm=title, execute=execute)


def _unsplit(shelf, book):
    return book.get("traditional") and not any(
        c.get("locked") or os.path.exists(shelf.path(book["id"], "state", f"{c['n']}.json"))
        for c in book["chapters"])


def _protected(item):
    return item.get("locked") or item.get("approved")


def _check(chat, book, changes, *, applying):
    t, workflow = chat.t, chat.studio.workflow
    shelf, bid, n = workflow.shelf, book["id"], chat.ctx.get("chapter")
    if _protected(book) or (n and _protected(_chapter(book, n, t))):
        raise ProjectError.refused(t("This book or chapter is locked.", "书籍或章节已锁定。"))
    if workflow.runner.uses(bid, include_queue=True):
        raise ProjectError.refused(t("Wait for the queued book job to finish.", "请等待书籍任务完成。"))
    if n and (project := shelf.chapters.find(bid, n)):
        track = book_project.narration_track(project)
        if (_protected(project.extra) or (track and (track.extra.get("approved") or track.extra.get(LOCKED) not in (
                None, book_project.OWN_LOCKED, book_project.NARRATION_LOCKED)))):
            raise ProjectError.refused(t("The chapter is locked.", "章节已锁定。"))
    if "simplify" in changes and (not _unsplit(shelf, book) or any(
            book_project.linked(p, bid) for p in shelf.chapters.store.list())):
        raise ProjectError.refused(t("Changing the reading script would reset saved work. Review this in Chapters.",
                             "更改简繁设置会重置已有内容，请在章节管理中检查。"))
    if applying and changes.get("casting") in ("fit", "design") and not book_workflow.breeze_ready():
        raise ProjectError.refused(t("Design-based casting requires a local voice designer. Use recorded voices or check Models.",
                             "此选角方式需要本地音色设计模型。请使用已有录音或检查模型设置。"))


def _changes(chat, current, step, personal):
    t = chat.t
    if "target_s" in step:
        seconds = step["target_s"]
        if not personal or 0 < seconds < 1:
            raise ProjectError.refused(t("Use 1–3600 seconds, or 0 to clear the target.", "请设为 1 至 3600 秒，或设为 0 以清除目标。"))
        old = current.get("target_s")
        new = round(seconds, 1) or None
        if old == new:
            raise ProjectError.refused(t("This target is already set.", "当前已使用此目标时长。"))

        def duration(value):
            return t(f"{value:g} s", f"{value:g} 秒") if value else t("No target", "无目标")

        return {"target_s": new}, [f"{duration(old)} → {duration(new)}"]
    changes, rows = {}, []
    labels = {"title": t("Title", "标题"), "author": t("Author", "作者"), "casting": t("Future casting", "后续选角"),
              "include": t("Include in book", "纳入书籍制作"), "simplify": t("Read in Simplified Chinese", "使用简体朗读")}

    def shown(value):
        if isinstance(value, bool):
            return t("Yes", "是") if value else t("No", "否")
        return value or "—"

    for key, value in step.items():
        if key == "op":
            continue
        if key in ("title", "author"):
            # The typed value is the authority; the card shows it before approval.
            if not value.strip() or not value.isprintable():
                raise ProjectError.refused(t("Give a printable title or author name.", "请提供可显示的标题或作者名称。"))
            if personal:
                value = " ".join(value.split())
        old = current.get(key)
        if value != old or (personal and not current.get("named")):
            changes[key] = value
            original = t("Automatic", "自动") if key == "casting" and not old else shown(old)
            rows.append(f"{labels[key]} · {original} → {shown(value)}")
    if not changes:
        raise ProjectError.refused(t("Choose a different setting.", "请选择不同的设置。"))
    return changes, rows


def _prepare(chat, steps):
    t, step = chat.t, steps[0]
    shelf, bid = chat.studio.workflow.shelf, chat.ctx["book"]
    n = None if step["op"] == "book_settings" else chat.ctx.get("chapter")
    personal = bid == books.OWN
    with shelf.lock, shelf.chapters.store.lock:
        before = _read(chat)
        current = _chapter(before, n, t) if n else before
        changes, rows = _changes(chat, current, step, personal)
        _check(chat, before, changes, applying=True)
    title = t("Chapter settings", "章节设置") if n else t("Book settings", "书籍设置")
    if "target_s" in changes:
        title = t("Chapter duration target", "章节目标时长")
    detail = _label(current, t) if n else before["title"]

    def verify(expected, applying):
        if _read(chat) != expected:
            raise ProjectError(t("The book changed. Review its settings again.", "书籍已变更，请重新检查设置。"))
        _check(chat, expected, changes, applying=applying)

    def execute():
        with shelf.lock, shelf.chapters.store.lock:
            verify(before, True)
            if "target_s" in changes:
                shelf.own_target(n, changes["target_s"])
            elif personal:
                shelf.own_rename(n, changes["title"])
            elif n:
                shelf.update(bid, chapters=[dict(n=n, **changes)])
            else:
                shelf.update(bid, **changes)
            after = _read(chat)

        def undo():
            with shelf.lock, shelf.chapters.store.lock:
                verify(after, False)
                # Exactly the same metadata is still on disk. Restore even an absent
                # casting policy or an automatically named personal chapter.
                shelf.save(before)
            return dict(action=step["op"], title=t("Settings restored", "已恢复设置"), detail=detail, refresh="book")

        return dict(action=step["op"], title=t("Settings updated", "已更新设置"), detail=detail,
                    details=rows, refresh="book", undo=undo)

    item = edit_subjects.subject("chapter" if n else "book", n or bid, current.get("title"), chapter=n)
    card = dict(action=step["op"], title=title, detail=detail, details=rows, subjects=[item],
                confirm=t("Apply", "应用"), execute=execute)
    if "target_s" in changes:
        card["warning"] = t("Updates the target only. Narration speed, existing takes and music stay unchanged.",
                            "仅更新目标时长。旁白语速、现有录音和音乐均保持不变。")
    if changes.get("casting") in ("fit", "design"):
        card["warning"] = t("Future casting may use a research-only voice designer. Existing assignments stay unchanged.",
                            "后续选角可能使用仅限研究的音色设计模型。现有角色分配保持不变。")
    return card


def catalog(chat):
    ctx = chat.ctx
    if not ctx.get("book") or ctx.get("dirty") or ctx.get("direct") or chat.project:
        return {}
    tools = {
        "list_chapters": Operation("Read chapter numbers, titles and exclusions in this book.", Contents, _contents,
                                   label="List chapters", label_zh="列出章节", read_only=True, external=False),
        "open_chapter": Operation("Switch the visible chapter. To read the open script, request an excerpt.", OpenChapter, _open, navigation=True,
                                  label="Open chapter", label_zh="打开章节"),
    }
    if ctx.get("line") or ctx.get("enhance") == "scene" or ctx.get("startLine") or ctx.get("endLine"):
        return tools
    book = _read(chat)
    if _protected(book) or any(c["n"] == ctx.get("chapter") and _protected(c) for c in book["chapters"]):
        return tools
    personal = ctx["book"] == books.OWN
    if not personal and ctx.get("_fixed_selection") in (None, "book"):
        fields = TraditionalSettings if _unsplit(chat.studio.workflow.shelf, book) else BookSettings
        tools["book_settings"] = Operation("Change the open book's metadata or future casting and reading settings.",
                                           fields, _prepare, label="Book settings", label_zh="书籍设置")
    if ctx.get("chapter") and ctx.get("enhance") != "book":
        if personal:
            tools["set_chapter_duration"] = Operation(
                "Save or clear a duration goal for this personal chapter. Fitting the narration to it is a separate step.",
                Duration, _prepare, label="Set chapter duration target", label_zh="设置章节目标时长")
        tools["chapter_settings"] = Operation("Rename this chapter or set production inclusion where available.",
                                              PersonalTitle if personal else ChapterSettings, _prepare,
                                              label="Chapter settings", label_zh="章节设置")
    return tools
