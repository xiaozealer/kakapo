"""A plugin folder or a .zip of one, sent by the Models sheet's Add Plugin, written into a staging folder of its own under
<workspace>/work/tmp/plugin_uploads/<token>/ (studio/plugins_api.py's /api/plugins/add routes).

Only regular files are written, each at a relative path that stays inside the staging folder: an absolute path, a `..`,
a zip entry that is a link or anything else than a file or a folder, and an upload over MAX_BYTES or MAX_FILES are
refused (a zip is measured as it expands, not by what it says of itself). What `add` never copies in (.git,
__pycache__, .venv, node_modules, .DS_Store, *.pyc) is skipped. Nothing written is run or imported.

    stage = Staging(workspace)
    token, folder = stage.new()
    write_files(folder, [(relpath, fileobj), ...])   or   write_zip(folder, fileobj)
    root = plugin_root(folder)                         # the folder holding plugin.toml (or one level down)
"""
from __future__ import annotations

import re
import shutil
import stat
import threading
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from kakapo.runtime import manifest as mf
from kakapo.runtime import plugins_cli

MAX_BYTES = 50 * 1000 * 1000   # what an upload may hold, as files (a zip: as it expands)
MAX_FILES = 2000               # files in one upload
STALE_SECONDS = 3600           # a staged upload not confirmed or cancelled in this long is swept when another arrives
TOKEN = re.compile(r"^[0-9a-f]{32}$")
CHUNK = 1 << 16


class UploadRefused(ValueError):
    """An upload that is not staged; the message is one plain sentence. status: the HTTP status to answer with."""

    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def _size(n) -> str:
    return f"{n / 1e6:.0f} MB"


def too_large(n=None) -> str:
    return f"The plugin is larger than {_size(n or MAX_BYTES)}; nothing was added. Leave out its weights: set-up downloads them."


def too_many(n=None) -> str:
    return f"The plugin holds more than {n or MAX_FILES} files; nothing was added."


def skipped(rel: str) -> bool:
    """Whether a path in an upload is one add never copies in: under .git, __pycache__, .venv*, node_modules, or a
    .DS_Store or .pyc file; and the __MACOSX folder the Finder adds to a zip."""
    parts = PurePosixPath(rel).parts
    return parts[0] == "__MACOSX" or any(p in plugins_cli.SKIP_DIRS or p.startswith(".venv") for p in parts[:-1]) or parts[-1] in plugins_cli.SKIP_FILES \
        or parts[-1].endswith(".pyc") or parts[-1] in plugins_cli.SKIP_DIRS


def clean(rel: str) -> str:
    """`rel` as a path inside the staging folder, or UploadRefused when it would leave it (absolute, `..`, a drive, a
    backslash, an empty part)."""
    rel = str(rel or "")
    parts = rel.split("/")
    if not rel or "\\" in rel or not mf.inside(rel) or any(p in ("", ".") for p in parts[:-1]) or parts[-1] in ("", "."):
        raise UploadRefused(f"The upload names a path that leads out of the plugin folder ({rel[:80]}); nothing was added.")
    return "/".join(parts)


class _Budget:
    """The bytes and files written so far, against MAX_BYTES and MAX_FILES."""

    def __init__(self, max_bytes, max_files):
        self.max_bytes, self.max_files, self.bytes, self.files = max_bytes, max_files, 0, 0

    def file(self):
        self.files += 1
        if self.files > self.max_files:
            raise UploadRefused(too_many(self.max_files), 413)

    def add(self, n):
        self.bytes += n
        if self.bytes > self.max_bytes:
            raise UploadRefused(too_large(self.max_bytes), 413)


def _write(folder: Path, rel: str, src, budget: _Budget):
    dest = folder / rel
    root = folder.resolve()
    if not dest.parent.resolve().is_relative_to(root) or dest.is_symlink():
        raise UploadRefused(f"The upload names a path that leads out of the plugin folder ({rel[:80]}); nothing was added.")
    if dest.exists():
        raise UploadRefused(f"The upload names {rel[:80]} twice; nothing was added.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    budget.file()
    with open(dest, "xb") as out:
        while True:
            b = src.read(CHUNK)
            if not b:
                break
            budget.add(len(b))
            out.write(b)


def write_files(folder, files, max_bytes=None, max_files=None) -> int:
    """Write [(relative path, readable file)] into `folder` (a picked folder: the browser gives each file's path in it).
    Returns the number of files written; skipped ones are not written."""
    folder = Path(folder)
    budget = _Budget(max_bytes or MAX_BYTES, max_files or MAX_FILES)
    for rel, f in files:
        rel = clean(rel)
        if not skipped(rel):
            _write(folder, rel, f, budget)
    return budget.files


def write_zip(folder, fileobj, max_bytes=None, max_files=None) -> int:
    """Expand a .zip into `folder`: regular files and folders only, every path inside it, at most max_bytes as it
    expands. Returns the number of files written."""
    folder = Path(folder)
    budget = _Budget(max_bytes or MAX_BYTES, max_files or MAX_FILES)
    try:
        z = zipfile.ZipFile(fileobj)
    except (zipfile.BadZipFile, OSError):
        raise UploadRefused("The file is not a .zip that can be read; nothing was added.") from None
    with z:
        infos = z.infolist()
        if len(infos) > 4 * budget.max_files:
            raise UploadRefused(too_many(budget.max_files), 413)
        for info in infos:  # every entry is checked before anything is written
            mode = info.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
                what = "a link" if kind == stat.S_IFLNK else "not a file or a folder"
                raise UploadRefused(f"The .zip holds {info.filename[:80]}, which is {what}; nothing was added. Zip the files themselves.")
            clean(info.filename.rstrip("/") if info.is_dir() else info.filename)
            if info.flag_bits & 0x1:
                raise UploadRefused("The .zip is encrypted; nothing was added.")
        for info in infos:
            if info.is_dir():
                continue
            rel = clean(info.filename)
            if skipped(rel):
                continue
            try:
                with z.open(info) as src:
                    _write(folder, rel, src, budget)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as e:
                raise UploadRefused(f"The .zip could not be read ({e}); nothing was added.") from None
    return budget.files


def plugin_root(folder) -> Path:
    """The folder of the upload that holds plugin.toml: the upload itself, or the one folder in it (a zip of the folder,
    or a picked folder). UploadRefused when there is none."""
    folder = Path(folder)
    if (folder / "plugin.toml").is_file():
        return folder
    inner = [p for p in folder.iterdir() if not p.name.startswith(".")]
    if len(inner) == 1 and inner[0].is_dir() and not inner[0].is_symlink() and (inner[0] / "plugin.toml").is_file():
        return inner[0]
    raise UploadRefused("There is no plugin.toml in the folder or the .zip, nor in the one folder inside it; choose the plugin's own folder.")


class Staging:
    """The staged uploads of one workspace: token -> {folder, root, id, time}, in <workspace>/work/tmp/plugin_uploads/."""

    def __init__(self, workspace, stale=None):
        self.dir = Path(workspace) / "work" / "tmp" / "plugin_uploads"
        self.stale = stale
        self.items: dict[str, dict] = {}
        self.lock = threading.Lock()

    def _stale(self):
        return STALE_SECONDS if self.stale is None else self.stale

    def sweep(self, now=None):
        """Remove the staged uploads older than STALE_SECONDS, and any folder here no upload is waiting in."""
        now = time.time() if now is None else now
        with self.lock:
            for tok in [t for t, x in self.items.items() if now - x["time"] > self._stale()]:
                self.discard(tok, locked=True)
            if self.dir.is_dir():
                for p in self.dir.iterdir():
                    if p.name in self.items:
                        continue
                    try:
                        old = now - p.lstat().st_mtime > self._stale()
                    except OSError:
                        continue
                    if old:
                        _rm(p)

    def new(self) -> tuple:
        """(token, an empty folder to write the upload into)."""
        self.sweep()
        tok = uuid.uuid4().hex
        folder = self.dir / tok
        folder.mkdir(parents=True)
        return tok, folder

    def keep(self, tok, folder, root, pid, *, local_only=False):
        with self.lock:
            self.items[tok] = {"folder": Path(folder), "root": Path(root), "id": pid, "time": time.time(), "local_only": local_only}

    def take(self, tok) -> dict | None:
        """The staged upload of `tok`, no longer waiting (a second take answers None); None when unknown or stale."""
        if not TOKEN.match(tok or ""):
            return None
        with self.lock:
            x = self.items.pop(tok, None)
        if x is not None and time.time() - x["time"] > self._stale():
            _rm(x["folder"])
            return None
        return x

    def put_back(self, tok, x):
        with self.lock:
            self.items[tok] = x

    def discard(self, tok, locked=False) -> bool:
        """Remove a staged upload; whether there was one."""
        if not TOKEN.match(tok or ""):
            return False
        if locked:
            x = self.items.pop(tok, None)
        else:
            with self.lock:
                x = self.items.pop(tok, None)
        _rm(self.dir / tok)
        return x is not None


def _rm(p):
    p = Path(p)
    if p.is_symlink() or p.is_file():
        p.unlink(missing_ok=True)
    else:
        shutil.rmtree(p, ignore_errors=True)
