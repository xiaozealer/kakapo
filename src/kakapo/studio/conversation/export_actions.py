"""One saved export at a time, addressed only through the reviewed library snapshot."""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import Field

from kakapo import exports, portable
from kakapo.project.model import ProjectError
from kakapo.project.store import ID_RE
from kakapo.storage import read_json

from . import export_request, history_ops, library
from .planning import Operation, Patch


class Target(Patch):
    number: int = Field(default=None, ge=1, description="One-based number from the latest saved export list. Omit when using title.")
    title: str = Field(default=None, min_length=1, max_length=255, description="Exact unique saved export title. Omit when using number.")


class Open(Target):
    mode: Literal["source", "reveal"] = Field(description="source opens the linked project or chapter. reveal shows the saved file in its folder.")


class Rename(Target):
    new_title: str = Field(min_length=1, max_length=exports.TITLE_MAX, description="Unused title for the saved copy, without a path or file extension.")


def _state(paths):
    """Do not follow links or replace a file changed since the proposal or receipt."""
    result = {}
    for path in paths:
        if path.parent.resolve() != path.parent:
            raise ProjectError("Reopen the original export folder.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            result[path] = None
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ProjectError("Use a local, unlinked export and its original metadata.")
        result[path] = history_ops._identity(info)
    return result


def _metadata(library, entry):
    path = entry.path
    if path.parent == Path(library.kept).resolve():
        selected = [Path(library.index_path).absolute(), path.with_name(path.name + exports.SIDE)]
    elif path.parent.name == "export":
        selected = [path.with_name(f".{int(path.name[:3])}.json")]
    else:
        return []
    _state(selected)
    for file in selected:
        if not isinstance(read_json(file, {}), dict):
            raise ProjectError("Check this export's metadata before making edits.")
    return selected


def _entry(lib, entry):
    # Resolve against Studio's own id map. A title alone cannot authorize
    # editing a specific file once a second copy exists.
    try:
        if entry.path.parent.name == "export":
            bid = entry.path.parent.parent.name
            pool = lib._book(bid)
        else:
            pool = lib.other()
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        raise ProjectError("Check the export library and its metadata before making edits.") from None
    matches = [x for x in pool if Path(x["file"]).absolute() == entry.path]
    if len(matches) != 1 or sum(x["id"] == matches[0]["id"] for x in pool) != 1:
        raise ProjectError("Reopen Exports and select one saved item.")
    return matches[0]


def _edit(chat, step, lib, entry, item, paths):
    t, op, eid = chat.t, step["op"], item["id"]
    detail = entry.title + " · " + entry.path.suffix[1:].upper()
    if op == "rename_export":
        title = step["new_title"]
        if (not item["rename"] or not title.isprintable() or title != exports.safe_title(title)
                or title.lower().endswith(exports.AUDIO) or title == entry.title):
            raise ProjectError.refused(t("Give this kept export a different title without a path or extension.",
                                 "请给已保存音频指定不同的标题，不要包含路径或扩展名。"))
        new = entry.path.with_name(title + entry.path.suffix.lower())
        extra = [new, new.with_name(new.name + exports.SIDE)]
        if any(_state(extra).values()):
            raise ProjectError.refused(t("Choose a title that is not already in use.", "请选择尚未使用的标题。"))
        paths += extra
        detail += " → " + title
        label = t("Rename export", "重命名导出文件")

        def run():
            lib.rename(eid, title)
    elif op == "delete_export":
        label = t("Delete saved file", "删除导出文件")
        detail += t(" · Removes the export and its note only. Original work stays.", " · 仅删除导出文件与附注，保留源作品。")

        def run():
            lib.delete(eid)
    else:
        if item["kind"] != "book" or not item["stale"] or not getattr(chat.studio, "export_chapter", None):
            raise ProjectError.refused(t("Choose an outdated book export. Export project mixes from their timelines.",
                                 "请选择已过期的章节音频，项目混音请从时间线导出。"))
        chapter = lib.shelf.chapter(lib.shelf.get(item["book"]), item["chapter"])
        new = entry.path.with_name(exports.chapter_filename(item["chapter"], chapter["title"]))
        if new != entry.path:
            if os.path.lexists(new):
                raise ProjectError.refused(t("This chapter has conflicting export names.", "此章节的导出文件名冲突。"))
            paths.append(new)
        ctx = dict(workspace="script", book=item["book"], chapter=item["chapter"], lang=chat.ctx["lang"])
        proposal = library.export(chat.studio, None, "", ctx, t, request=export_request.Export("mp3"))
        run = proposal["execute"]
        label = t("Replace outdated chapter MP3", "替换过期章节 MP3")
        detail += " · " + proposal["scope"] + " · " + proposal["detail"]

    def current():
        keys = set(paths)
        if op == "reexport_chapter":
            # The chapter exporter replaces all earlier titles for one ordinal.
            keys.update(entry.path.parent.glob(f"{item['chapter']:03d} *"))
        return _state(keys)

    before = current()
    if before[entry.path] != entry.identity or len(before) != len(paths):
        raise ProjectError.refused(t("Check the original export before proceeding.", "请先检查原导出文件。"))

    def apply():
        with lib.shelf.lock:
            if current() != before:
                raise ProjectError(t("This export changed. Review it again.", "导出文件已变化，请重新检查。"))
            backup = tempfile.TemporaryDirectory(prefix=".export-undo-", dir=entry.path.parent)
            copies = {}
            for i, (path, identity) in enumerate(before.items()):
                if identity:
                    copies[path] = Path(shutil.copy2(path, Path(backup.name) / str(i)))
            if current() != before:
                raise ProjectError(t("This export changed.", "导出文件已变化。"))

            def restore():
                for path, copy in copies.items():
                    portable.replace(copy, path)
                for path, identity in before.items():
                    if identity is None:
                        path.unlink(missing_ok=True)
                backup.cleanup()

            try:
                result = run()
            except Exception:
                # The encoder may remove a previous chapter MP3 before failing.
                if current() != before:
                    restore()
                raise
            after = current()

        def undo():
            with lib.shelf.lock:
                if current() != after:
                    raise ProjectError(t("The export changed. Undo would replace new work.",
                                         "导出文件已变化，撤销将覆盖新的修改。"))
                restore()
            return dict(action="undo", title=t("Export restored", "导出文件已恢复"), detail=entry.title, refresh="exports")

        return dict(action=op, title=t("Exports updated", "已更新导出记录"), detail=detail, refresh="exports",
                    audio=(result or {}).get("audio", []), undo=undo)

    return dict(action=op, title=label, detail=detail, confirm=label, execute=apply, effects=["export"])


def _prepare(chat, steps, offered):
    [step] = steps
    t, lib = chat.t, chat.studio.exports
    token, rows = history_ops._snapshot(lib)
    expected = getattr(chat, "action_revision", None) or (chat.previous or {}).get("export_snapshot")
    if any(version and version != token for version in (offered, expected)):
        raise ProjectError(t("List the exports again. The ordering changed.", "导出列表已变化，请重新查看。"))
    number, entry = history_ops._match(chat, step, rows)
    paths = [entry.path, *_metadata(lib, entry)]
    item = _entry(lib, entry)
    if step["op"] == "open_export":
        if step["mode"] == "source" and item["kind"] not in ("project", "book"):
            raise ProjectError.refused(t("There is no linked source. Reveal the saved file instead.", "无关联源项目，可显示已保存文件。"))
        args = dict(mode=step["mode"], id=item["id"], made=item["made"], bytes=item["bytes"])
        if step["mode"] == "source" and item["kind"] == "project":
            if not ID_RE.fullmatch(item["project"]):
                raise ProjectError.refused(t("Check the linked project in Exports.", "请在导出记录中核对关联项目。"))
            args["source"] = item["project"]
        return dict(action=step["op"], title=t("Saved export", "已导出音频"), detail=f"{number} · {entry.title}",
                    command="export_handoff", commandArgs=args)
    return _edit(chat, step, lib, entry, item, paths)


def catalog(chat):
    ctx = chat.ctx
    if (ctx.get("workspace") != "exports" or not getattr(chat.studio, "exports", None)
            or any(ctx.get(k) for k in ("project", "book", "clip", "voice", "direct", "dirty"))):
        return {}
    offered = history_ops.stamp(chat.studio.exports) if hasattr(chat, "message") else None

    def prepare(current, steps):
        return _prepare(current, steps, offered)

    return {
        "open_export": Operation("Navigate from one saved export to its source or folder without playing audio.", Open, prepare,
                                  external=False, label_zh="打开导出来源或显示文件"),
        "rename_export": Operation("Rename one kept export and its licence note without changing the source title.", Rename, prepare,
                                    external=False, label_zh="重命名导出文件"),
        "delete_export": Operation("Delete one saved export and its note. The original work stays intact.", Target, prepare,
                                    external=False, label_zh="删除导出文件"),
        "reexport_chapter": Operation("Replace a stale audiobook chapter MP3 with its current mix.", Target, prepare,
                                       external=False, label_zh="重新导出过期章节"),
    }
