"""Read-only saved export history. Selection numbers are relative to one ordered snapshot."""
from __future__ import annotations

import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf
from pydantic import Field

from kakapo import exports
from kakapo.project.model import ProjectError
from kakapo.studio.timeline_plan import revision

from .context_pages import PageCount, detail_page
from .planning import Args, Operation, Patch
from .preview import wav


class Page(Args):
    first: int = Field(default=1, ge=1, description="First result number, most recent is 1")
    count: PageCount = 20


class Audition(Patch):
    number: int = Field(default=None, ge=1, description="One-based number from the newest-first export list. Omit when using title.")
    title: str = Field(default=None, min_length=1, max_length=255, description="Exact unique title instead of a number")
    start_s: float = Field(default=0., ge=0, le=86400, description="Offset in seconds from the start of the saved audio")
    duration_s: float = Field(default=15., ge=1, le=30, description="Excerpt length in seconds, default 15")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class _Entry:
    path: Path
    title: str
    identity: tuple


def _rows(library):
    # Library.books() checks publication progress, which can migrate an old
    # chapter. Merely browsing Actions must not change any saved project.
    root = Path(library.root).resolve()
    kept = root / exports.KEPT
    folders = [(kept, exports.AUDIO, False), (root / exports.MADE, (".mp3",), False)]
    if library.shelf:
        folders.extend((root / "studio/books" / bid / "export", (".mp3",), True) for bid in library.shelf.ids())
    for folder, suffixes, chapter in folders:
        if not folder.is_dir() or not folder.is_relative_to(root) or folder.resolve() != folder:
            continue
        index = {}
        if folder == kept:
            meta = kept / "index.json"
            if meta.is_file() and not meta.is_symlink():
                index = library._index()
        for path in folder.iterdir():
            if path.name.startswith(".") or path.suffix.lower() not in suffixes:
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                continue
            title = path.stem
            if folder == kept:
                item = index.get(path.name)
                if isinstance(item, dict) and isinstance(item.get("title"), str):
                    title = item["title"]
            elif chapter:
                match = re.fullmatch(r"\d{3} (.+)", title)
                if not match:
                    continue
                title = match[1]
            if title.strip() and title.isprintable() and "/" not in title and "\\" not in title:
                yield _Entry(path, title.strip(), _identity(info))


def _snapshot(library):
    try:
        rows = sorted(_rows(library), key=lambda e: (-e.identity[3], str(e.path)))
        token = revision([(str(e.path), e.title, e.identity) for e in rows])
        return token, rows
    except (OSError, ValueError, RuntimeError):
        raise ProjectError("The export list changed. Reopen Exports.") from None


def stamp(library):
    return _snapshot(library)[0]


def _list(chat, steps):
    t = chat.t
    token, rows = _snapshot(chat.studio.exports)
    first = steps[0]["first"]
    entries = ((n, f"{n} · {entry.title} · {entry.path.suffix[1:].upper()}")
               for n, entry in enumerate(rows, 1) if n >= first)
    return dict(action="list_exports", title=t("Saved exports", "已导出音频"),
                detail=t(f"{len(rows)} saved exports, newest first.", f"共 {len(rows)} 个导出文件，按时间倒序排列。"),
                state=dict(export_snapshot=token), **detail_page(entries, steps[0]["count"]))


def _match(chat, step, rows):
    t = chat.t
    title, number = step.get("title"), step.get("number")
    if bool(title) == bool(number):
        raise ProjectError.refused(t("Choose one number or one exact title.", "请选择一个编号或提供完整标题。"))
    if title:
        def key(label):
            return unicodedata.normalize("NFC", label).casefold()

        matches = [i for i, row in enumerate(rows, 1) if key(row.title) == key(title)]
        if len(matches) != 1:
            raise ProjectError.refused(t("Choose a unique export by number.", "请用编号指定唯一的导出项。"))
        number = matches[0]
    if not 1 <= number <= len(rows):
        raise ProjectError.refused(t("List the saved exports and choose an available item.", "请先查看已导出列表，再选择其中一项。"))
    return number, rows[number - 1]


def _excerpt(entry, step, t):
    # Bind the decoder to the opened descriptor. A concurrent re-export or
    # rename must not silently point an existing card at a different file.
    try:
        fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if _identity(os.fstat(fd)) != entry.identity:
                raise OSError
            with sf.SoundFile(fd, closefd=False) as audio:
                rate = audio.samplerate
                if not 8000 <= rate <= 96000 or audio.channels not in (1, 2):
                    raise OSError
                position = round(rate * step["start_s"])
                if position >= len(audio):
                    raise ProjectError.refused(t("Choose a start within this export.", "请选择导出音频范围内的起点。"))
                audio.seek(position)
                data = audio.read(round(rate * step["duration_s"]), dtype="float32", always_2d=True)
            if _identity(os.fstat(fd)) != entry.identity:
                raise OSError
        finally:
            os.close(fd)
    except (OSError, sf.SoundFileError, OverflowError):
        raise ProjectError(t("Reopen Exports and choose a playable WAV or MP3.", "请重新打开导出页并选择可播放的 WAV 或 MP3。")) from None
    return wav(data, rate), (position + len(data)) / rate


def _audition(chat, steps, offered):
    t, library, step = chat.t, chat.studio.exports, steps[0]
    token, rows = _snapshot(library)
    expected = getattr(chat, "action_revision", None) or (chat.previous or {}).get("export_snapshot")
    if (expected and expected != token) or (offered and offered != token):
        raise ProjectError(t("The export list changed. List exports again.", "导出列表已变化，请重新查看。"))
    number, entry = _match(chat, step, rows)
    sample, end = _excerpt(entry, step, t)
    if token != stamp(library):
        raise ProjectError(t("The export list changed. List exports again.", "导出列表已变化，请重新查看。"))
    return dict(action="audition_export", title=t("Audition saved export", "试听已导出音频"),
                detail=f"{number} · {entry.title} · {step['start_s']:g}–{end:g} s",
                audio=[chat.studio.listen(entry.title, sample)], state=dict(export_snapshot=token))


def catalog(chat):
    ctx = chat.ctx
    if (ctx.get("workspace") != "exports" or not getattr(chat.studio, "exports", None)
            or any(ctx.get(k) for k in ("project", "book", "clip", "voice", "direct", "dirty"))):
        return {}
    # A spoken request can wait for model inference while another export
    # finishes. The action form already carries its own selection revision.
    offered = stamp(chat.studio.exports) if hasattr(chat, "message") else None

    def audition(current, steps):
        return _audition(current, steps, offered)

    return {
        "list_exports": Operation("Read saved audio exports with list numbers, newest first.", Page, _list, read_only=True,
                                   label_zh="查看导出记录", external=False),
        "audition_export": Operation("Audition a short excerpt of one saved export by exact title or list number.", Audition, audition,
                                      label_zh="试听已导出音频", external=False),
    }
