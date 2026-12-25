"""What the environments really take on disk, and sharing the files they have in common.

Each plugin has its own environment so that one model's packages cannot break another's. Many of those packages are
the same files (PyTorch, MLX, numpy). uv already installs a file by sharing it with its cache (a copy-on-write clone),
but only when both environments got it from the same download: a second Python version, a cache that was cleaned, or a
cache on another disk, and the same bytes are kept twice. This module measures that and puts it right.

    folders(workspace)            the environments the studio made in a workspace
    survey(folders, cache=None)   {shown, on_disk, twice, exact, folders: {path: {bytes, own}}}
    report(workspace, plugins)    the same for a workspace, with the plugins that run in each environment
    share(folders, only=None)     identical files become clones of one of them: {supported, files, bytes}
    can_share(folder)             whether the disk a folder is on has clones

How it works:
- two files share their disk space when they start at the same place on the disk (macOS F_LOG2PHYS, Linux FIEMAP) or
  are one file under two names. Where the disk cannot say, `exact` is false and only plain sizes are given.
- share() finds files of the same length and the same SHA-256 that do not share yet, and replaces all but one with a
  clone of that one (macOS clonefile, Linux FICLONE), keeping the replaced file's mode and times. A clone is the same
  bytes: nothing an environment reads changes, and a later write to one copy does not reach the others. Hard links are
  never made, since a write through one would change every environment.
- a disk without clones (ext4, NTFS) cannot share: share() says supported false and changes nothing.
- only files of MIN_BYTES and more are looked at: smaller ones are most of the files and almost none of the space.

The Linux half is written from the kernel's interface and has not been run on a Linux disk with clones yet.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import filecmp
import hashlib
import os
import stat
import struct
import sys
import tempfile
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: nothing is measured or cloned there, callers copy
    fcntl = None

MIN_BYTES = 64 * 1024
TMP = ".vs-share"  # ignore unpublished clones during a concurrent scan
F_LOG2PHYS = 49  # macOS: where a file's current offset is on the disk
FS_IOC_FIEMAP = 0xC020660B  # Linux: a file's extents
FICLONE = 0x40049409  # Linux: make a file share another's blocks


class Unsupported(OSError):
    """This disk cannot share files between two names without copying them."""


# ---------------- which folders
def folders(workspace) -> list:
    """The finished environments the studio made in a workspace: those of plugins under work/envs (a link to a shared
    one counts once), and, in the workspace in use, the studio's own that are inside it. An environment somewhere else
    (named by a KAKAPO_*_PYTHON setting) is the user's and is left out."""
    from kakapo import config, models

    ws = Path(workspace).resolve()
    out = []
    envs = ws / "work" / "envs"
    if envs.is_dir():
        out += [d for d in sorted(envs.iterdir()) if d.is_dir() and not d.is_symlink() and (d / models.DONE_MARK).exists()]
    if ws == config.workspace():
        for _version, python, *_ in models.envs().values():
            try:
                root = Path(python()).parents[1]
            except (IndexError, OSError):
                continue
            if (root / "pyvenv.cfg").is_file() and root.resolve().is_relative_to(ws):
                out.append(root)
    seen, uniq = set(), []
    for d in out:
        r = d.resolve()
        if r.is_relative_to(ws) and r not in seen:
            seen.add(r)
            uniq.append(d)
    return uniq


# ---------------- where a file is on the disk
def where(path) -> int | None:
    """Where the file's first block is on its disk, or None when that cannot be told (an empty file, another system)."""
    if fcntl is None:  # Windows does not say: opening every file to ask took minutes of each model's set-up
        return None
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        if sys.platform == "darwin":
            out = fcntl.fcntl(fd, F_LOG2PHYS, struct.pack("=Iqq", 0, 0, 0))
            off = struct.unpack("=Iqq", out)[2]
            return off if off > 0 else None
        if sys.platform.startswith("linux"):
            buf = bytearray(struct.pack("=QQIIII", 0, 0xFFFFFFFFFFFFFFFF, 0, 0, 1, 0) + bytes(56))
            fcntl.ioctl(fd, FS_IOC_FIEMAP, buf)
            if struct.unpack_from("=I", buf, 20)[0] < 1:
                return None
            phys = struct.unpack_from("=Q", buf, 40)[0]
            return phys if phys > 0 else None
        return None
    except OSError:
        return None
    finally:
        os.close(fd)


def _files(folder):
    for root, dirs, names in os.walk(folder):
        if os.name == "nt":
            dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(root, d))]
        dirs.sort()
        for name in sorted(names):
            p = os.path.join(root, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and not name.endswith(TMP):
                yield p, st


def _blocks(st) -> int:
    """Disk blocks of 512 bytes; Windows does not report them, so the length rounded up."""
    blocks = getattr(st, "st_blocks", None)
    return (st.st_size + 511) // 512 if blocks is None else blocks


class _File:
    __slots__ = ("path", "folder", "st", "ident", "exact")

    def __init__(self, path, folder, st):
        self.path, self.folder, self.st = path, folder, st
        off = where(path) if _blocks(st) else None
        self.exact = off is not None
        self.ident = (st.st_dev, "at", off) if off is not None else (st.st_dev, "inode", st.st_ino)


def _read(folder_list, cache=None, stop=None):
    """Every file of the folders (and of the cache, under the folder name None), once per name."""
    files = []
    for folder in [*folder_list, *([cache] if cache else [])]:
        key = None if cache is not None and folder is cache else str(folder)
        for p, st in _files(folder):
            if stop and stop():
                raise InterruptedError("stopped")
            files.append(_File(p, key, st))
    return files


def _digest(path) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def _twins(files, stop=None) -> list:
    """Groups of files of MIN_BYTES and more with the same bytes that do not all share one place on the disk:
    [[file, ...], ...], each group holding at least two places."""
    by_len = {}
    for f in files:
        if f.folder is not None and f.st.st_size >= MIN_BYTES:
            by_len.setdefault((f.st.st_dev, f.st.st_size), []).append(f)
    out = []
    for group in by_len.values():
        if len({f.ident for f in group}) < 2:
            continue
        by_hash, known = {}, {}
        for f in group:
            if stop and stop():
                raise InterruptedError("stopped")
            inode = (f.st.st_dev, f.st.st_ino)
            d = known.get(inode)
            if d is None:
                d = known[inode] = _digest(f.path)
            if d:
                by_hash.setdefault(d, []).append(f)
        out += [g for g in by_hash.values() if len({f.ident for f in g}) > 1]
    return out


def _size(f) -> int:
    return _blocks(f.st) * 512


# ---------------- measuring
def survey(folder_list, cache=None, twins=True, should_stop=None) -> dict:
    """What the environments take: {"shown": bytes as a file listing adds them up, "on_disk": bytes really used (each
    shared block once), "twice": bytes of identical files kept apart, which share() would give back (None when not
    looked for, or when the disk cannot tell what is shared or cannot share), "exact": whether the disk could tell, "folders": {path:
    {"bytes": shown, "own": bytes no other environment (nor the cache) shares: what deleting it frees}}}.
    cache: uv's cache folder; what it shares with an environment is not that environment's own."""
    folder_list = [Path(f) for f in folder_list]
    files = _read(folder_list, Path(cache) if cache else None, should_stop)
    mine = [f for f in files if f.folder is not None]
    exact = all(f.exact for f in mine if _blocks(f.st)) if mine else sys.platform == "darwin" or sys.platform.startswith("linux")
    holders, size = {}, {}
    for f in files:
        holders.setdefault(f.ident, set()).add(f.folder)
        size[f.ident] = max(size.get(f.ident, 0), _size(f))
    out = {}
    for d in folder_list:
        key = str(d)
        seen, shown = set(), 0
        for f in mine:
            if f.folder == key and (f.st.st_dev, f.st.st_ino) not in seen:
                seen.add((f.st.st_dev, f.st.st_ino))
                shown += _size(f)
        own = sum(size[i] for i, h in holders.items() if h == {key})
        out[key] = {"bytes": shown, "own": own}
    on_disk = sum(size[i] for i, h in holders.items() if h != {None})
    twice = None
    if twins and exact and folder_list and can_share(folder_list[0]):
        twice = 0
        for g in _twins(mine, should_stop):
            places = {}
            for f in g:
                places[f.ident] = _size(f)
            twice += sum(sorted(places.values())[:-1])
    return {"shown": sum(v["bytes"] for v in out.values()), "on_disk": on_disk, "twice": twice, "exact": exact, "folders": out}


def report(workspace, plugins=(), twins=True, should_stop=None) -> dict:
    """survey() of the workspace's environments as the Models sheet and `kakapo plugins disk` show it:
    {"exact", "shown", "on_disk", "twice", "environments": [{"path", "name", "bytes", "own", "plugins": [the ids of the
    plugins that run in it]}]}. plugins: the registry's."""
    from kakapo import config
    from kakapo.runtime import setup as su

    ws = Path(workspace).resolve()
    fs = folders(ws)
    cache = config.uv_cache_in_use() if ws == config.workspace() else None
    s = survey(fs, cache=cache if cache and cache.is_dir() else None, twins=twins, should_stop=should_stop)
    users = {}
    for p in plugins:
        d = su.env_root(p, ws)
        if d is not None:
            users.setdefault(str(d), []).append(p.id)
    envs = [{"path": str(f), "name": f.name, **s["folders"][str(f)], "plugins": users.get(str(f.resolve()), [])} for f in fs]
    return {"exact": s["exact"], "shown": s["shown"], "on_disk": s["on_disk"], "twice": s["twice"], "environments": envs}


# ---------------- sharing
_libc = None


def _clone(src, dst):
    """Make `dst` (not there yet) a copy-on-write clone of `src`. Unsupported when this disk has no clones."""
    global _libc
    if sys.platform == "darwin":
        if _libc is None:
            _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        if _libc.clonefile(os.fsencode(src), os.fsencode(dst), 0) != 0:
            e = ctypes.get_errno()
            if e in (errno.ENOTSUP, errno.EXDEV, errno.EINVAL):
                raise Unsupported(e, os.strerror(e))
            raise OSError(e, os.strerror(e), dst)
        return
    if sys.platform.startswith("linux"):
        with open(src, "rb") as a, open(dst, "xb") as b:
            try:
                fcntl.ioctl(b.fileno(), FICLONE, a.fileno())
            except OSError as ex:
                b.close()
                os.unlink(dst)
                if ex.errno in (errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL, errno.ENOTTY, errno.ENOSYS):
                    raise Unsupported(ex.errno, os.strerror(ex.errno)) from None
                raise
        return
    raise Unsupported(errno.ENOTSUP, "no clones on this system")


def can_share(folder) -> bool:
    """Whether the disk `folder` is on can make clones: tried with a small file in it, which is removed again."""
    folder = Path(folder)
    a, b = folder / f".probe-{os.getpid()}{TMP}", folder / f".probe-{os.getpid()}-2{TMP}"
    try:
        a.write_bytes(b"kakapo")
        _clone(str(a), str(b))
        return True
    except OSError:
        return False
    finally:
        for x in (a, b):
            try:
                x.unlink()
            except OSError:
                pass


def _replace(keep, f) -> bool:
    """Put a clone of `keep` in the place of `f`, with f's mode and times. False when f changed meanwhile (left alone)."""
    # Another setup or CLI process can share the same environment. Each clone belongs to one attempt.
    with tempfile.TemporaryDirectory(dir=os.path.dirname(f.path)) as staging:
        tmp = os.path.join(staging, "copy" + TMP)
        _clone(keep.path, tmp)
        # The source may have changed since it was hashed. Check the bytes that would actually replace f.
        if not filecmp.cmp(tmp, f.path, shallow=False):
            return False
        now = os.lstat(f.path)
        if (now.st_dev, now.st_ino, now.st_ctime_ns) != (f.st.st_dev, f.st.st_ino, f.st.st_ctime_ns):
            return False
        os.chmod(tmp, stat.S_IMODE(f.st.st_mode))
        os.utime(tmp, ns=(f.st.st_atime_ns, f.st.st_mtime_ns))
        os.replace(tmp, f.path)
        return True


def share(folder_list, only=None, should_stop=None, progress=None) -> dict:
    """Make identical files in the environments share their disk space. only: a folder; then only files inside it are
    replaced (by clones of files anywhere in folder_list), so no other environment is touched. Returns {"supported":
    whether this disk can share, "files": files replaced, "bytes": disk space given back}. A file that cannot be
    replaced (read-only folder, changed meanwhile) is skipped."""
    if fcntl is None:
        return {"supported": False, "files": 0, "bytes": 0}  # Windows: nothing to clone with, so nothing to look for
    folder_list = [Path(f) for f in folder_list]
    if only is not None and Path(only).resolve() not in [f.resolve() for f in folder_list]:
        folder_list.append(Path(only))
    real = {str(f): f.resolve() for f in folder_list}
    only = Path(only).resolve() if only is not None else None
    files = _read(folder_list, None, should_stop)
    if files and not any(f.exact for f in files if _blocks(f.st)):
        return {"supported": False, "files": 0, "bytes": 0}  # the disk cannot say what is shared already: nothing is done
    groups = _twins(files, should_stop)
    left = {}  # place -> how many names still hold it (among the files read)
    for f in files:
        left[f.ident] = left.get(f.ident, 0) + 1
    inside = (lambda f: real[f.folder] == only) if only is not None else (lambda f: True)
    done = saved = 0
    for n, g in enumerate(groups):
        if should_stop and should_stop():
            break
        if progress:
            progress(n / len(groups))
        outside = [f for f in g if not inside(f)]
        count = {}
        for f in (outside or g):
            count[f.ident] = count.get(f.ident, 0) + 1
        keep_ident = max(count, key=lambda i: (count[i], -min(len(f.path) for f in g if f.ident == i)))
        keep = next(f for f in (outside or g) if f.ident == keep_ident)
        for f in g:
            if f.ident == keep.ident or not inside(f):
                continue
            try:
                if not _replace(keep, f):
                    continue
            except Unsupported:
                return {"supported": False, "files": done, "bytes": saved}
            except OSError:
                continue
            done += 1
            left[f.ident] -= 1
            if left[f.ident] == 0:
                saved += _size(f)
    return {"supported": True, "files": done, "bytes": saved}
