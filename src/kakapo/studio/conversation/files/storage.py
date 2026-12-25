"""Read approved regular files, keep previews private and publish copies without overwriting."""
from __future__ import annotations

import errno
import os
import secrets
import shutil
import stat
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from kakapo.project.model import Clip

from .intent import Problem

CHUNK = 1024 * 1024
SPACE_FLOOR = 256 * CHUNK


def supported():
    """Whether this system can hold a chosen folder open and publish into it by name, never through a link. Native
    Windows cannot (no dir_fd, no O_NOFOLLOW), so editing files outside the workspace stays off there."""
    return hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd


class Cancelled(Exception):
    pass


def checkpoint(stop):
    if stop.is_set():
        raise Cancelled()


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def stamp(path: Path):
    try:
        info = path.lstat()
        if path.is_absolute() and stat.S_ISREG(info.st_mode):
            return _stamp(info)
    except (OSError, ValueError):
        pass
    return None


def unchanged(path, expected):
    if expected is None or stamp(path) != expected:
        raise Problem("The file changed or disappeared. Preview it again.", "文件已更改或已移除。请重新预览。")


def _copy(source, sink, stop, expected):
    count = 0
    while True:
        checkpoint(stop)
        block = source.read(CHUNK)
        if not block:
            break
        count += len(block)
        if count > expected:
            break
        sink.write(block)
    if count != expected:
        raise Problem("The file changed during copying. Preview it again.", "复制期间文件已更改。请重新预览。")


def snapshot(path, expected, dest, stop):
    """Give the decoder only a private, extension-controlled snapshot of a regular file."""
    if not expected:
        raise Problem("Select an available local recording or video. Links and folders are unsupported.",
                      "请选择可用的本地录音或视频。暂不支持链接和文件夹。")
    unchanged(path, expected)
    size = expected[2]
    if size == 0:
        raise Problem("This file is empty.", "文件为空。")
    if size + SPACE_FLOOR > shutil.disk_usage(dest.parent).free:
        raise Problem("Free up space for a temporary preview.", "请腾出空间以创建临时预览。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source, dest.open("xb") as sink:
        if _stamp(os.fstat(fd)) != expected:
            raise Problem("The selected file changed. Preview it again.", "所选文件已更改。请重新预览。")
        _copy(source, sink, stop, size)
    unchanged(path, expected)


def _directory(info):
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class Destination:
    folder: Path
    name: str | None
    identity: tuple[int, int]

    def check(self, fd=None):
        try:
            info = self.folder.lstat()
            if (self.folder.is_absolute() and stat.S_ISDIR(info.st_mode) and _directory(info) == self.identity
                    and (fd is None or _directory(os.fstat(fd)) == self.identity)):
                return
        except OSError:
            pass
        raise Problem("The chosen folder changed or is unavailable. Choose a destination again.",
                      "所选文件夹已更改或不可用，请重新选择保存位置。")


def approved_destination(request):
    """Bind both older native clients and explicit Save panel identities before the worker queue."""
    path = Path(request.path) if request.path else None
    folder = path.parent if path else Path(request.directory)
    try:
        actual = _directory(folder.lstat())
    except OSError:
        raise Problem("Cannot access the selected folder.", "无法访问所选文件夹。") from None
    expected = request.directory_device, request.directory_inode
    result = Destination(folder, path.name if path else None, actual if expected == (None, None) else expected)
    result.check()
    return result


def _publish(directory, temp, name):
    """Return true if the staging name was consumed. Never replace an existing entry."""
    try:
        os.link(temp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        return False
    except OSError as exc:
        if sys.platform != "darwin" or exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS}:
            raise
    # External volumes may allow exclusive renames but not hard links. A prior existence
    # check followed by a plain rename would let a competing save overwrite the first one.
    import ctypes

    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    rename_excl = 0x00000004  # Darwin <sys/stdio.h>, RENAME_EXCL
    if rename(directory, os.fsencode(temp), directory, os.fsencode(name), rename_excl) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return True


def _publish_copy(directory, temp, stem, suffix, *, automatic):
    name = stem + suffix
    try:
        return name, _publish(directory, temp, name)
    except OSError as error:
        if error.errno != errno.ENAMETOOLONG:
            raise
    if not automatic:
        raise Problem("Choose a shorter filename for the copy.", "请为副本选择较短的文件名。")
    # Prefer the complete source stem on volumes that support it. On byte-limited
    # volumes preserve the extension, edit marker and collision number as a unit.
    limit = os.fpathconf(directory, "PC_NAME_MAX")
    budget = (limit if limit > 0 else 255) - len(suffix.encode())
    prefix = stem.encode()[:max(budget, 0)].decode(errors="ignore")
    if not prefix:
        raise Problem("Choose a shorter filename for the copy.", "请为副本选择较短的文件名。")
    name = prefix + suffix
    return name, _publish(directory, temp, name)


def save(item, target: Destination, stop):
    """Publish one complete copy into the selected directory. Even a concurrent save cannot clobber a file."""
    audio = item.render.output
    dest = target.folder / (target.name if target.name is not None else item.path.stem + " - Edited" + audio.suffix)
    if not dest.is_absolute() or not dest.name or dest.name in (".", ".."):
        raise Problem("Choose an absolute destination for the copy.", "请选择副本的绝对路径。")
    if not dest.suffix:
        dest = dest.with_suffix(audio.suffix)
    if dest.suffix.lower() != audio.suffix:
        raise Problem("The filename must match the preview format.", "文件名后缀必须与预览格式一致。")
    target.check()
    directory = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp = ".kakapo-" + secrets.token_hex(16)
    try:
        target.check(directory)
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        moved = False
        try:
            with os.fdopen(out, "wb") as sink, audio.open("rb") as source:
                _copy(source, sink, stop, audio.stat().st_size)
                sink.flush()
                os.fsync(out)
            item.check()
            automatic = target.name is None
            stem = item.path.stem if automatic else dest.stem
            marker = " - Edited" if automatic else ""
            for index in range(1, 10001):
                checkpoint(stop)
                target.check(directory)
                number = "" if index == 1 else f" ({index})"
                try:
                    name, moved = _publish_copy(directory, temp, stem, marker + number + dest.suffix, automatic=automatic)
                    return str(dest.with_name(name))
                except FileExistsError:
                    continue
            raise Problem("Choose a different destination.", "请选择其他保存位置。")
        finally:
            if not moved:
                os.unlink(temp, dir_fd=directory)
    finally:
        os.close(directory)


def open_project(store, item, edit, stop):
    """Publish one project revision with two ordinary, switchable takes. No preview creates a project."""
    render = item.render
    title = item.path.stem.strip()[:175] or "Recording"
    video = None
    if render.video:
        video = store.artifacts.put(render.source, name=item.path.name, origin="imported")
    checkpoint(stop)
    before = store.artifacts.put(render.before, name=title + ".wav", origin="imported", inputs=[video] if video else [])
    checkpoint(stop)
    after = store.artifacts.put(render.after, name=title + " - Edited.wav", origin="made", op="enhance/1",
                                args={"local_file_edit": asdict(edit), "training_allowed": False}, inputs=[before])
    with store.lock:
        checkpoint(stop)
        item.check()
        project = store._new_project(title + " - Edited", "general", render.rate, render.channels, "personal")
        if video:
            project.reference = {"artifact": video, "kind": "video", "name": item.path.name}
        track = store._new_track(project, title, "reference" if video else "dialogue", "anchored")
        takes = list(dict.fromkeys([before, after]))
        clip = Clip(id=project.next_clip_id(), track=track.id, name=title, takes=takes, chosen=len(takes) - 1)
        store._insert(project, track, clip, 0.0, 0.0)
        return store.save(project).id
