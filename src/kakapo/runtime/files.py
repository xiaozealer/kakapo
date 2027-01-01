"""Weights published as plain files: a weights entry with source = "url" names each file by its web address, its
SHA-256 and where it goes inside the entry's folder (manifest.File). Set-up fetches them here, the way models.py's
downloader fetches a Hugging Face repo: in a child process (`python -m kakapo.runtime.files <folder> <files>`),
stoppable, a stopped download resumed next time.

    ready(folder, files)        every file is there and was checked against its sha256
    problem(folder, files)      why not, in one sentence ("" when ready)
    fetch(folder, files, ...)   fetch what is not ready; each file is checked before it is kept
    tree_hash(folder)           the sha256 of an unpacked folder's content (an `unpack` entry's sha256)
    targets(folder, files)      the paths remove() deletes: each file (or unpacked folder) and its note
    on_disk(folder, files)      bytes of the files and of their half-fetched parts (set-up's progress)

Each file kept is noted beside it, in `.<name>.sha256` (its sha256 and size): ready() reads the notes and the sizes,
never hashing a file again, so asking is cheap. A file or unpacked folder already at its path with no note (put there
by the library itself, torch.hub for one, before the studio could) is adopted: ready() hashes it once and, when it
matches, it is ready and noted (or, in a folder the studio cannot write, remembered for this process), and nothing is
downloaded. A file with `unpack = "zip"` (or "tar.gz") is an archive, unpacked into its path (an archive with one top folder gives
that folder's contents), and the archive goes; its sha256 pins the unpacked content, not the archive (a zipball made
again by the forge has other bytes), as tree_hash() says. Nothing is ever written outside the folder.

    python -m kakapo.runtime.files --tree-hash <folder>   the sha256 to write for an `unpack` entry
    python -m kakapo.runtime.files --file-hash <file>     the sha256 to write for a plain file

The folder is the entry's own (<models>/plugins/<id>/<name>/) or, with store = "torch_hub", PyTorch's hub cache
(config.torch_dir()/hub), where torch.hub (in the quality plugin's worker) finds the same files. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PART = ".part"  # a file on its way: resumed from where it stopped
CHUNK = 1 << 20


class FilesError(RuntimeError):
    """A file could not be fetched or did not match; the message is one plain sentence."""


class Stopped(FilesError):
    """should_stop() turned true."""


def hub_dir() -> Path:
    """PyTorch's hub cache for the studio (store = "torch_hub"): config.torch_dir()/hub, where torch.hub keeps code and checkpoints."""
    from kakapo import config

    return Path(config.torch_dir()) / "hub"


def _note(target: Path) -> Path:
    return target.with_name(f".{target.name}.sha256")


def _read_note(target: Path) -> dict:
    try:
        note = json.loads(_note(target).read_text())
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def _write_note(target: Path, f, size) -> bool:
    """Note a checked file beside it; False when the folder cannot be written (the answer is then remembered instead)."""
    try:
        _note(target).write_text(json.dumps({"sha256": f.sha256, "bytes": size, "url": f.url}))
        return True
    except OSError:
        return False


IGNORED_DIRS = ("__pycache__",)
IGNORED_FILES = (".DS_Store",)
IGNORED_SUFFIXES = (".pyc",)
ATTRIBUTES_PREFIX = "._"  # macOS's attribute files on a disk that cannot store attributes (exFAT)


def _ignored(name: str) -> bool:
    return name in IGNORED_FILES or name.startswith(ATTRIBUTES_PREFIX) or name.endswith(IGNORED_SUFFIXES) or (name.startswith(".") and name.endswith(".sha256"))


def tree_files(folder) -> list:
    """The files tree_hash() reads: (relative POSIX path, absolute path), sorted by the path's UTF-8 bytes."""
    root = Path(folder)
    out = []
    for dirpath, dirnames, names in os.walk(root, followlinks=True):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for n in names:
            if not _ignored(n):
                full = Path(dirpath) / n
                out.append((full.relative_to(root).as_posix(), full))
    return sorted(out, key=lambda x: x[0].encode("utf-8"))


def tree_hash(folder, should_stop=None) -> str:
    """The sha256 of a folder's content, what an `unpack` entry's sha256 pins. One sha256 is fed, for each file in the
    order of its relative POSIX path (sorted by its UTF-8 bytes): the path in UTF-8, a NUL byte, the file's size in
    bytes as decimal ASCII digits, a NUL byte, then the file's bytes. Folders themselves (empty ones included), file
    times and modes do not count; `__pycache__` folders, `*.pyc` files, `.DS_Store`, `._*` files and the studio's
    `.<name>.sha256` notes are left out. A symlink counts as what it points to."""
    h = hashlib.sha256()
    for rel, full in tree_files(folder):
        h.update(rel.encode("utf-8") + b"\0" + str(full.stat().st_size).encode("ascii") + b"\0")
        with open(full, "rb") as fh:
            for block in iter(lambda: fh.read(CHUNK), b""):
                if should_stop and should_stop():
                    raise Stopped("The download was stopped.")
                h.update(block)
    return h.hexdigest()


def _stamp(target: Path, unpack: bool):
    """What must stay the same for a remembered answer to hold: the file's size and time (a folder: its files')."""
    try:
        if unpack:
            return tuple((rel, full.stat().st_size, full.stat().st_mtime_ns) for rel, full in tree_files(target))
        st = target.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


_checked: dict = {}  # (target, sha256) -> (stamp, sentence): hashed in this process, asked again without hashing


def _adopt(folder, f, should_stop=None) -> str:
    """A file (or unpacked folder) at its path with no note: hashed once against the manifest; "" when it matches (it is
    then noted, or remembered when the folder cannot be written), else the sentence saying why it is not ready."""
    target = Path(folder) / f.path
    if not (target.is_dir() if f.unpack else target.is_file()):
        return f"{f.path} is not there yet."
    key = (str(target), f.sha256)
    stamp = _stamp(target, bool(f.unpack))
    seen = _checked.get(key)
    if seen and seen[0] == stamp:
        return seen[1]
    got = tree_hash(target, should_stop) if f.unpack else sha256_of(target, should_stop)
    if got == f.sha256:
        said = ""
        if _write_note(target, f, None if f.unpack else target.stat().st_size):
            _checked.pop(key, None)
            return said
    else:
        kind = "folder's content" if f.unpack else "file"
        said = f"{target} is not the {kind} the manifest names: its sha256 is {got}, the manifest says {f.sha256}."
    _checked[key] = (stamp, said)
    return said


def _noted(folder, f) -> bool:
    target = Path(folder) / f.path
    note = _read_note(target)
    if note.get("sha256") != f.sha256:
        return False
    if f.unpack:
        return target.is_dir()
    try:
        return target.is_file() and target.stat().st_size == note.get("bytes")
    except OSError:
        return False


def file_problem(folder, f) -> str:
    """"" when one file is ready: noted with its sha256 at the size it had when it was checked (an unpacked archive: its
    folder), or at its path with no note and matching when hashed (once); else why not, in one sentence."""
    if _noted(folder, f):
        return ""
    return _adopt(folder, f)


def file_ready(folder, f) -> bool:
    return not file_problem(folder, f)


def problem(folder, files) -> str:
    """Why the files are not ready, in one sentence (the first file that is not); "" when they are."""
    if not files:
        return "No files are named."
    for f in files:
        said = file_problem(folder, f)
        if said:
            return said
    return ""


def ready(folder, files) -> bool:
    return not problem(folder, files)


def targets(folder, files) -> list:
    """Where the files are kept: each file or unpacked folder, its note and a half-fetched part, those that exist."""
    out = []
    for f in files:
        t = Path(folder) / f.path
        out += [str(p) for p in (t, _note(t), t.with_name(t.name + PART)) if os.path.lexists(p)]
    return out


def on_disk(folder, files) -> int:
    total = 0
    for f in files:
        t = Path(folder) / f.path
        for p in (t, t.with_name(t.name + PART)):
            try:
                if p.is_dir():
                    total += sum(os.path.getsize(os.path.join(r, n)) for r, _, ns in os.walk(p) for n in ns)
                elif p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
    return total


def sha256_of(path, should_stop=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            if should_stop and should_stop():
                raise Stopped("The download was stopped.")
            h.update(block)
    return h.hexdigest()


def _download(url, part: Path, should_stop=None, opener=None):
    """Fetch `url` into `part`, going on from what `part` already has when the server can (a Range request)."""
    have = part.stat().st_size if part.exists() else 0
    req = urllib.request.Request(url, headers={"User-Agent": "kakapo"} | ({"Range": f"bytes={have}-"} if have else {}))
    try:
        r = (opener or urllib.request.urlopen)(req, timeout=60)
    except urllib.error.HTTPError as ex:
        if ex.code == 416 and have:  # nothing more to send: the part is whole (its hash says whether it is right)
            return
        raise
    with r:
        status = getattr(r, "status", None) or r.getcode()
        mode = "ab" if have and status == 206 else "wb"  # a server that ignores Range sends it all again
        with open(part, mode) as out:
            for block in iter(lambda: r.read(CHUNK), b""):
                if should_stop and should_stop():
                    raise Stopped("The download was stopped.")
                out.write(block)


def _unpack(archive: Path, target: Path, sha256: str = "", should_stop=None, kind="zip"):
    """Unpack a zip (or tar.gz) archive into `target`: the contents of its one top folder when it has one, else all of
    it. With `sha256`, the unpacked content must have that tree_hash() before it replaces what `target` held. A tar.gz
    may hold only files and folders, none named outside it; its files keep their modes (a program stays runnable)."""
    tmp = Path(tempfile.mkdtemp(prefix=".unpack-", dir=target.parent))
    try:
        if kind == "tar.gz":
            with tarfile.open(archive, "r:gz") as t:
                for m in t.getmembers():
                    p = Path(m.name)
                    if p.is_absolute() or ".." in p.parts or m.name.startswith(("/", "\\")):
                        raise FilesError(f"{archive.name} names a file outside its folder ({m.name}).")
                    if not (m.isfile() or m.isdir()):
                        raise FilesError(f"{archive.name} holds a link or a device ({m.name}), which the studio does not unpack.")
                for m in t.getmembers():
                    if should_stop and should_stop():
                        raise Stopped("The download was stopped.")
                    out = tmp / m.name
                    if m.isdir():
                        out.mkdir(parents=True, exist_ok=True)
                        continue
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with t.extractfile(m) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
                    os.chmod(out, 0o755 if m.mode & 0o111 else 0o644)
        else:
            with zipfile.ZipFile(archive) as z:
                for name in z.namelist():
                    p = Path(name)
                    if p.is_absolute() or ".." in p.parts or name.startswith(("/", "\\")):
                        raise FilesError(f"{archive.name} names a file outside its folder ({name}).")
                z.extractall(tmp)
        top = [p for p in tmp.iterdir() if p.name != "__MACOSX" and not p.name.startswith(ATTRIBUTES_PREFIX)]
        src = top[0] if len(top) == 1 and top[0].is_dir() else tmp
        if sha256:
            got = tree_hash(src, should_stop)
            if got != sha256:
                raise FilesError(f"What {target.name}'s archive unpacks to is not what the manifest names: its tree hash "
                                 f"is {got}, the manifest says {sha256}.")
        if target.exists() or target.is_symlink():
            shutil.rmtree(target) if target.is_dir() and not target.is_symlink() else target.unlink()
        os.replace(src, target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch_file(folder, f, should_stop=None, opener=None, log=None) -> str:
    """Make one file ready. Returns what was done: "ready" (it was), "found" (it was at its path and matched), "fetched"."""
    folder = Path(folder)
    target = folder / f.path
    if _noted(folder, f):
        return "ready"
    target.parent.mkdir(parents=True, exist_ok=True)
    if (target.is_dir() if f.unpack else target.is_file()) and not _adopt(folder, f, should_stop):
        return "found"  # put there by the library itself, and it is the one asked for
    part = target.with_name(target.name + PART)
    if log:
        log(f"fetching {f.url}")
    try:
        _download(f.url, part, should_stop, opener)
    except Stopped:
        raise
    except FilesError:
        raise
    except Exception as ex:  # noqa: BLE001 - the network's errors, said in one sentence
        raise FilesError(f"{f.path} could not be fetched from {f.url}: {str(ex).strip() or type(ex).__name__}") from None
    if f.unpack:  # the archive's own bytes are not pinned (a forge may zip it again): what it unpacks to is
        try:
            _unpack(part, target, f.sha256, should_stop, f.unpack)
        except Stopped:
            raise  # the whole archive is kept, to be unpacked next time
        except (zipfile.BadZipFile, tarfile.TarError, EOFError):
            part.unlink(missing_ok=True)
            raise FilesError(f"{f.path} from {f.url} is not a {f.unpack} archive.") from None
        except FilesError:
            part.unlink(missing_ok=True)  # never kept, never resumed: the next try starts again
            raise
        part.unlink(missing_ok=True)
        size = None
    else:
        got = sha256_of(part, should_stop)
        if got != f.sha256:
            part.unlink(missing_ok=True)  # never kept, never resumed: the next try starts again
            raise FilesError(f"{f.path} from {f.url} is not the file asked for: its sha256 is {got}, the manifest says {f.sha256}.")
        os.replace(part, target)
        size = target.stat().st_size
    _write_note(target, f, size)
    return "fetched"


def fetch(folder, files, should_stop=None, opener=None, log=None) -> dict:
    """Make every file ready, in order. {path: what was done}. Raises Stopped or FilesError."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    return {f.path: fetch_file(folder, f, should_stop, opener, log) for f in files}


def spec(files) -> str:
    """The files as the child process takes them (JSON)."""
    return json.dumps([{"path": f.path, "url": f.url, "sha256": f.sha256, "size_mb": f.size_mb, "unpack": f.unpack} for f in files])


def command(folder, files) -> list:
    """The command that fetches `files` into `folder` (models.download_command of a "files" entry): this module, run by
    the studio's own Python (it needs nothing but the standard library)."""
    return [sys.executable, "-m", "kakapo.runtime.files", str(folder), spec(files)]


def main(argv=None):
    from kakapo.runtime.manifest import File

    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("--tree-hash", "--file-hash"):
        tree = argv[0] == "--tree-hash"
        if len(argv) != 2:
            raise SystemExit(f"usage: python -m kakapo.runtime.files {argv[0]} <{'folder' if tree else 'file'}>")
        path = Path(argv[1])
        if not (path.is_dir() if tree else path.is_file()):
            raise SystemExit(f"{path} is not a {'folder' if tree else 'file'}.")
        print(tree_hash(path) if tree else sha256_of(path), flush=True)
        return
    folder, files = argv[0], [File(**x) for x in json.loads(argv[1])]
    t0 = time.time()
    try:
        done = fetch(folder, files, log=lambda line: print(line, flush=True))
    except FilesError as ex:
        print(str(ex), flush=True)
        raise SystemExit(1) from None
    print(f"{len(done)} file(s) ready in {folder} ({time.time() - t0:.1f} s)", flush=True)


if __name__ == "__main__":
    main()
