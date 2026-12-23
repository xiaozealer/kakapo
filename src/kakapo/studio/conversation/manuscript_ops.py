"""Book source editing and native actions. No paths, grants or approvals in tool arguments."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import ConfigDict, Field

from kakapo import books, ebook
from kakapo.project.model import ProjectError
from kakapo.studio import backing, book_snapshot, chapter_strip, take_comparisons
from kakapo.studio.timeline_plan import revision

from . import chapter_ops, resplit_ops
from .planning import Args, Operation, Patch


class Source(Patch):
    model_config = ConfigDict(str_strip_whitespace=False)
    text: str = Field(min_length=1, max_length=200_000, description="New chapter text or, with replace, just the replacement text")
    replace: str = Field(default=None, min_length=1, max_length=4000, description="Unique old phrase. Omit to replace the entire chapter source.")


class Backing(Patch):
    layer: Literal["music", "effects"] = Field(description="Destination track type for the local file")
    line: int = Field(default=None, ge=1, description="One-based start line. Defaults to the selection or chapter start.")


@contextmanager
def _locked(chat):
    shelf = chat.studio.workflow.shelf
    try:
        with shelf.lock, shelf.chapters.store.lock:
            yield shelf
    except ProjectError:
        raise
    except (ValueError, OSError, KeyError, TypeError, AttributeError, HTTPException):
        raise ProjectError.refused(chat.t("Check the saved book and try again.", "请检查已保存的书籍后再试。")) from None


def _delete(chat, steps):
    bid, n, t = chat.ctx["book"], chat.ctx["chapter"], chat.t
    own = bid == books.OWN
    with _locked(chat) as shelf:
        book = shelf.get(bid)
        chapter = shelf.chapter(book, n)
        stamp = book_snapshot.deletion(chat.studio.workflow, bid, n if own else None)
    if own:
        title = t("Review deletion of this personal chapter", "确认删除当前个人章节")
        detail = chapter["title"] or t(f"Chapter {n}", f"第 {n} 章")
        warning = t("Deletes this chapter, its takes and backing. Exported files remain. This cannot be undone.",
                    "将删除本章、录音和背景音。已导出的文件保留。此操作不可撤销。")
    else:
        title = t("Review deletion of the entire book", "确认删除整本书")
        detail = book["title"] + " · " + t(f"{len(book['chapters'])} chapters", f"{len(book['chapters'])} 章")
        warning = t("Deletes every chapter, exported MP3s, notes and comparisons. Cached audio remains. This cannot be undone.",
                    "将删除全部章节、导出的 MP3、笔记和比较记录。缓存音频保留。此操作不可撤销。")
    return dict(action=steps[0]["op"], title=title, detail=detail, warning=warning,
                command="confirm_book_removal", commandArgs={"editorRevision": stamp})


def _import(chat, steps):
    t = chat.t
    return dict(action="import_manuscript", title=t("Import manuscript", "导入书稿"), detail=ebook.ACCEPT,
                warning=t("Choose a local file. Review the detected chapters before you start production.",
                          "请在本机选择文件。开始制作前请核对识别出的章节。"),
                command="import_book", commandArgs={})


def _backing(chat, steps):
    step, t, ctx = steps[0], chat.t, chat.ctx
    first, last = ctx.get("line") or ctx.get("startLine"), ctx.get("line") or ctx.get("endLine")
    line = step.get("line", first or 1)
    if first and (not last or not first <= line <= last):
        raise ProjectError.refused(t("Choose a line within the selection.", "请选择范围内的行。"))
    b = chapter_ops._bind(chat, step)
    if b.numbers != [ctx["chapter"]] or line > len(b.chapters[0].lines):
        raise ProjectError.refused(t("Choose a line in the current chapter.", "请选择当前章节中的一行。"))
    ch = b.chapters[0]
    tracks = chapter_strip.shown(ch.project)
    layer = step["layer"]
    track = backing.empty(ch.project, layer, layer)
    if track is None:
        track = next((x for x in tracks if x.kind == layer and x.extra.get("layer", layer) == layer), None)
    if ch.locked(line - 1) or track and (track.extra.get("locked") or track.extra.get("approved")
                                     or track.mute or track.solo or track.layout != "anchored"):
        raise ProjectError.refused(t("The line or backing track is protected.", "台词或背景音轨已受保护。"))
    layout = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
    start = layout["lines"][line - 1]["start_s"]
    kind = t("Music", "配乐") if step["layer"] == "music" else t("Sound effects", "音效")
    if track:
        kind += " · " + (track.name or track.id)
    label = t(f"Line {line}", f"第 {line} 行")
    if layout["estimated"]:
        label += t(" (estimated)", "（预估）")
    # abEnsure may create empty Music and Sounds tracks after the native picker.
    # Ignore only empty tracks for that one transition. The actual import is
    # still checked against the complete new project revision under its lock.
    source = ch.project.to_dict()
    source.pop("updated", None)
    source["tracks"] = [tr for tr in source["tracks"] if tr.get("clips")]
    stamp = revision([source, b.book, b.engine.pace, start, line, step["layer"]])
    return dict(action=step["op"], title=t("Import backing audio", "导入背景音频"),
                detail=f"{kind} · {label} · {start:.2f} s",
                warning=t("Choose the local recording to add. Narration stays intact.", "请选择本机录音，不会替换旁白。"),
                command="pick_backing_audio", commandArgs=dict(layerKind=step["layer"], line=line, start=start,
                                                              editorRevision=stamp, track=track.id if track else None,
                                                              projectRevision=revision(ch.project.to_dict())))


def _history(chat, steps):
    bid, t = chat.ctx["book"], chat.t
    with _locked(chat) as shelf:
        book = shelf.get(bid)
        first = shelf.path(bid, "comparisons.json")
        if Path(first).is_symlink():
            raise ProjectError(book_snapshot.CHANGED)
        rows = take_comparisons.history(shelf, bid)
    detail = t(f"{len(rows)} saved comparisons", f"共 {len(rows)} 条比较记录")
    details = [t(f"Chapter {r['chapter']} · line {r['position']}", f"第 {r['chapter']} 章 · 第 {r['position']} 行")
               for r in rows[-60:][::-1]]
    if len(rows) > 60:
        detail += t(" · latest 60 shown", " · 显示最近 60 条")
    return dict(action="comparison_history", title=book["title"], detail=detail, details=details,
                warning=t("Use Chapters to withdraw a comparison. These choices do not grant training rights.",
                          "请在章节管理中撤回比较记录。这些选择并不代表授权训练。"))


def _source(chat, steps):
    step, n, t = steps[0], chat.ctx["chapter"], chat.t
    before, after = step.get("replace"), step["text"].replace("\r\n", "\n").replace("\r", "\n")
    if not after.strip() or "\x00" in after:
        raise ProjectError.refused(t("Provide the exact text to insert and any phrase to replace.", "请写明插入的原文和需要替换的内容。"))

    def snapshot(shelf):
        book, chapter, project = book_snapshot.editable(chat.studio.workflow, books.OWN, n)
        if not project and shelf.chapters.find(books.OWN, n):
            raise ProjectError(book_snapshot.CHANGED)
        raw = shelf.raw(books.OWN, n)
        return raw, chapter, revision([book, raw, project.to_dict() if project else None])

    with _locked(chat) as shelf:
        raw, chapter, stamp = snapshot(shelf)
    if before and (before not in raw or raw.find(before) != raw.rfind(before)):
        raise ProjectError.refused(t("The phrase must occur exactly once.", "待替换的文字必须只出现一次。"))
    changed = raw.replace(before, after, 1) if before else after
    if changed == raw or len(changed) > 200_000:
        raise ProjectError.refused(t("No change or too much text.", "没有变化或文本过长。"))

    def execute():
        with _locked(chat) as shelf:
            if snapshot(shelf)[2] != stamp:
                raise ProjectError(book_snapshot.CHANGED)
            with book_snapshot.edit_sources(shelf, books.OWN, [n]):
                shelf.own_text(n, changed)
                _, _, saved = snapshot(shelf)

        def undo():
            with _locked(chat) as shelf:
                if snapshot(shelf)[2] != saved:
                    raise ProjectError(book_snapshot.CHANGED)
                with book_snapshot.edit_sources(shelf, books.OWN, [n]):
                    shelf.own_text(n, raw, chapter["title"])
            return dict(action="undo", title=t("Source restored", "已恢复原文"), detail=chapter["title"], refresh="book")
        return dict(action=step["op"], title=t("Source changed", "原文已更新"), detail=chapter["title"], refresh="book", undo=undo)

    return dict(action=step["op"], title=t("Edit personal chapter source", "编辑个人章节原文"),
                detail=t(f"{len(raw)} → {len(changed)} characters", f"{len(raw)} → {len(changed)} 字"),
                details=[before or raw, after], warning=t("Only the source changes. Saved lines and audio stay unchanged.",
                                                         "仅修改原文，已保存的台词和音频保持不变。"),
                confirm=t("Apply text", "应用文本"), execute=execute)


def _merge(chat, steps):
    bid, n, t = chat.ctx["book"], chat.ctx["chapter"], chat.t
    workflow = chat.studio.workflow

    def check(shelf, ns):
        for i in ns:
            state = Path(shelf.path(bid, "state", f"{i}.json"))
            if (state.exists() or state.is_symlink()
                    or Path(shelf.path(bid, "text", f"{i}.txt")).is_symlink()
                    or shelf.chapters.find(bid, i)):
                raise ProjectError.refused(t("Only unsplit chapters can be joined here.", "此处只可合并尚未拆分的章节。"))
            folder = Path(shelf.path(bid, "export"))
            if folder.is_symlink() or any(folder.glob(f"{i:03d} *")) or (folder / f".{i}.json").exists():
                raise ProjectError.refused(t("An export already exists. Review these chapters in Script.", "已有导出，请在脚本中检查这些章节。"))
        book = shelf.get(bid)
        for row in book["chapters"]:
            if row["n"] in ns:
                book_snapshot.editable(workflow, bid, row["n"])
        return book

    with _locked(chat) as shelf:
        book = shelf.get(bid)
        nums = [c["n"] for c in book["chapters"]]
        if len(set(nums)) != len(nums) or any(type(k) is not int or k < 1 for k in nums):
            raise ProjectError(book_snapshot.CHANGED)
        i = nums.index(n)
        if i + 1 >= len(nums):
            raise ProjectError.refused(t("Open the first of two neighboring chapters.", "请打开相邻两章中的第一章。"))
        ns = nums[i:i + 2]
        nxt = ns[1]
        check(shelf, ns)
        original = [shelf.raw(bid, j) for j in ns]
        details = [f"{c['n']} · {c['title']}" for c in book["chapters"][i:i + 2]]
    title = t("Join this chapter with the next", "将本章与下一章合并")

    def execute():
        with _locked(chat) as shelf:
            if check(shelf, ns) != book or [shelf.raw(bid, j) for j in ns] != original:
                raise ProjectError(book_snapshot.CHANGED)
            with book_snapshot.edit_sources(shelf, bid, ns):
                joined = shelf.merge(bid, n)

        def undo():
            with _locked(chat) as shelf:
                next_path = Path(shelf.path(bid, "text", f"{nxt}.txt"))
                if check(shelf, ns) != joined or next_path.exists() or shelf.raw(bid, n) != "\n".join(original):
                    raise ProjectError(book_snapshot.CHANGED)
                with book_snapshot.edit_sources(shelf, bid, ns):
                    with next_path.open("x", encoding="utf-8") as out:
                        out.write(original[1])
                    Path(shelf.path(bid, "text", f"{n}.txt")).write_text(original[0], encoding="utf-8")
                    shelf.save(book)
            return dict(action="undo", title=t("Chapters restored", "已恢复章节"), detail=book["title"], refresh="book")

        return dict(action="merge_chapters", title=t("Chapters joined", "章节已合并"), detail=book["title"], refresh="book", undo=undo)

    return dict(action="merge_chapters", title=title, detail=book["title"], details=details,
                warning=t("Keeps the first title. Undo remains available until either chapter is edited or split.",
                          "保留首章标题。在修改或拆分章节前可撤销。"), confirm=t("Join chapters", "合并章节"), execute=execute)


def catalog(chat):
    ctx = chat.ctx
    if ctx.get("workspace") != "script" or ctx.get("project"):
        return {}
    tools = {}
    if not ctx.get("line") and not ctx.get("startLine") and ctx.get("enhance") in (None, "auto"):
        tools["import_manuscript"] = Operation("Open the local file picker to import a manuscript and review detected chapters.",
                                               Args, _import, navigation=True, external=False, label_zh="导入书稿")
    if not ctx.get("book") or not ctx.get("chapter"):
        return tools
    if ctx.get("enhance") != "book":
        tools["import_backing_audio"] = Operation("Ask the user to choose an existing audio file to place at a chapter line. No sound is generated.",
                                                  Backing, _backing, external=False, label_zh="导入背景音频")
    if ctx.get("line") or ctx.get("startLine") or ctx.get("enhance") == "scene":
        return tools
    if ctx["book"] == books.OWN:
        if ctx.get("enhance") != "book":
            tools["delete_personal_chapter"] = Operation("Request native confirmation to delete just the open personal chapter.",
                                                          Args, _delete, external=False, label_zh="核对个人章节删除")
            tools["edit_chapter_source"] = Operation("Replace the source text or a unique phrase in this personal chapter. Script lines and recordings stay unchanged.",
                                                     Source, _source, external=False, label_zh="修改个人章节原文")
    else:
        if ctx.get("enhance") != "book":
            tools["resplit_chapter"] = Operation("Preview splitting the whole saved chapter into speaker lines again. Only matching performances carry over.",
                                                  Args, resplit_ops.propose, external=False, label_zh="重新拆分章节")
        tools["comparison_history"] = Operation("List the latest 60 take comparisons by chapter and line.", Args, _history, read_only=True,
                                                external=False, label_zh="查看比较记录")
        if ctx.get("enhance") != "chapter":
            tools["delete_book"] = Operation("Request native confirmation to delete the entire imported book, including all chapters.",
                                              Args, _delete, external=False, label_zh="核对书籍删除")
            if ctx.get("enhance") != "book":
                tools["merge_chapters"] = Operation("Join this unsplit chapter with the next unsplit chapter, keeping the first title.",
                                                     Args, _merge, external=False, label_zh="合并相邻章节")
    return tools
