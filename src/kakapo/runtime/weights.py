"""Weights a plugin asks for that are already on this computer are used, not downloaded again (docs/PLUGINS.md,
"Installing a plugin").

A plugin's weights entry names a Hugging Face repo. Before set-up downloads it into the plugin's own folder
(<models>/plugins/<id>/<name>/), places(repo) says where that repo already is:

  - another plugin's weights folder of the same repo, finished (its completion mark names the repo), unless set-up
    converted its files to another layout (the mark names a converter: runtime/setup.py);
  - a folder the Models sheet downloaded the repo into, finished;
  - the studio's Hugging Face cache, finished there by the studio (models.py's record);
  - the Hugging Face cache every program shares (~/.cache/huggingface/hub), which says nothing about being whole.

A complete download must match the requested file selection. For a partial cache, seed() copies just the requested
files and the downloader checks what is missing or different.

A file comes over as a copy-on-write clone where the disk has them (the same bytes, no more disk; APFS, btrfs, XFS),
else as a plain copy. Never a hard link or a link into the cache: the downloader writes small files in place, and the
plugin's folder must outlive the place it was filled from. Nothing is ever written to the place a file comes from.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

from kakapo import config, models
from kakapo.runtime import share
from kakapo.storage import atomic_write

TMP = ".vs-seed"  # a file on its way into a weights folder
SKIP_DIRS = {".cache", ".git", "__pycache__"}  # the downloader's own notes, never weights
CONVERTED = "converted"  # the mark's key naming the converter a folder's files went through: no longer the repo's files


def identity(repo, revision="", only=(), skip=()):
    """A repo may publish many models at one commit. Old marks without filters cannot establish coverage."""
    return {"repo": repo, "revision": revision or "", "only": sorted(only), "skip": sorted(skip)}


def missing_files(folder, only, skip):
    """Literal filenames that the requested selection should have downloaded."""
    return [f for f in only if not any(c in f for c in "*?[") and not f.endswith("/")
            and not any(fnmatch.fnmatchcase(f, pattern) for pattern in skip) and not (folder / f).is_file()]


def matches(folder, note, wanted):
    """Check the recorded selection and, for packages listing exact filenames, the files on disk."""
    if not note or any(note.get(k) != v for k, v in wanted.items()):
        return False
    if note.get(CONVERTED):  # the converter may have removed the inputs
        return True
    return not missing_files(folder, wanted["only"], wanted["skip"])


def mark(folder, w, source=None, *, verified_revision=None) -> None:
    """The completion mark of a plugin's weights folder: models.DONE_MARK, saying which repo is in it (and where it came
    from when it was not downloaded), so that another plugin asking for the same repo finds it."""
    note = identity(w.repo, w.revision, w.only, w.skip)
    if source:
        note["from"] = str(source)
    if verified_revision:
        note["verified_revision"] = verified_revision
    atomic_write(Path(folder, models.DONE_MARK), json.dumps(note).encode() if w.repo else b"")


def marked(folder) -> dict | None:
    """What a finished weights folder's mark says ({} for a mark that says nothing); None when the folder is not finished."""
    try:
        text = Path(folder, models.DONE_MARK).read_text()
    except (OSError, UnicodeError):
        return None
    try:
        note = json.loads(text) if text.strip() else {}
    except ValueError:
        return {}
    return note if isinstance(note, dict) else {}


def _repo_info(repo, revision):
    from huggingface_hub import HfApi

    return HfApi().model_info(repo, revision=revision or "main", files_metadata=True, timeout=20)


def matches_file(path, item, should_stop):
    """Match a regular file to the publisher's LFS checksum or Git blob ID."""
    size = path.stat().st_size
    if size != item.size:
        return False
    if item.lfs is None:
        digest, expected = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False), item.blob_id
    else:
        digest, expected = hashlib.sha256(), item.lfs.sha256
    with path.open("rb") as src:
        while block := src.read(4 * 1024 * 1024):
            if should_stop and should_stop():
                return False
            digest.update(block)
    return digest.hexdigest() == expected


def _payload(folder):
    """Snapshot ordinary files without following links or silently skipping unreadable subtrees."""
    files, pending = {}, [folder]
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            name = path.relative_to(folder).as_posix()
            if stat.S_ISDIR(info.st_mode):
                if name != ".cache":  # the Hub keeps its own receipts here
                    pending.append(path)
            elif not stat.S_ISREG(info.st_mode):
                raise ValueError("not a regular file")
            elif name != models.DONE_MARK:
                files[name] = (info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
    return files


def verified_legacy_copy(folder, w, should_stop=None):
    """An old mark without filters is never proof that a download finished. On explicit setup,
    check every file against a single Hub commit. Only whole repos and literal selections qualify.
    Leave other layouts, mismatches and incomplete inventories to the regular downloader.
    """
    folder = Path(folder)
    if w.source != "huggingface" or not w.repo or w.skip:
        return None
    if any(any(c in name for c in "*?[") or name.endswith("/") for name in w.only):
        return None
    if folder.is_symlink() or (folder / models.DONE_MARK).is_symlink():
        return None
    note = marked(folder) or {}
    if note.get("repo") != w.repo or note.get("revision") != w.revision or any(k in note for k in ("only", "skip", CONVERTED)):
        return None
    if should_stop and should_stop():
        return None
    try:
        info = _repo_info(w.repo, w.revision)
    except Exception:  # An offline or inaccessible publisher cannot certify the old files.
        return None
    try:
        if info.id != w.repo or not re.fullmatch("[a-f0-9]{40}", info.sha):
            return None
        if re.fullmatch("[a-fA-F0-9]{7,40}", w.revision) and not info.sha.startswith(w.revision.lower()):
            return None
        inventory = {item.rfilename: item for item in info.siblings}
        wanted = set(w.only) if w.only else set(inventory)
        if not wanted or not wanted <= inventory.keys() or len(inventory) != len(info.siblings):
            return None
        files = _payload(folder)
        if files.keys() != wanted:
            return None
        for name in files:
            if not matches_file(folder / name, inventory[name], should_stop):
                return None
        if _payload(folder) != files or marked(folder) != note:
            return None  # a file changed during verification
    except (OSError, TypeError, ValueError, AttributeError):
        return None
    return {"where": "plugin", "from": str(folder), "complete": True, "files": len(files),
            "bytes": sum(vals[0] for vals in files.values()), "cloned": 0, "revision": info.sha, "source": note.get("from")}


def snapshot(cache, repo, revision="") -> Path | None:
    """The folder of a repo's files in a Hugging Face cache: the revision asked for (a commit, or a branch or tag the
    cache has a ref for), else what main was when it was fetched, else its newest snapshot. None when there is none."""
    f = Path(cache) / ("models--" + repo.replace("/", "--"))
    snaps = f / "snapshots"
    if not snaps.is_dir():
        return None

    def ref(name):
        try:
            rev = (f / "refs" / name).read_text().strip()
        except (OSError, ValueError):
            return None
        return snaps / rev if rev and (snaps / rev).is_dir() else None

    if revision:
        return snaps / revision if (snaps / revision).is_dir() else ref(revision)
    found = ref("main")
    if found is None:
        every = sorted((s for s in snaps.iterdir() if s.is_dir()), key=lambda s: s.stat().st_mtime)
        found = every[-1] if every else None
    return found


def _half_written(cache, repo) -> bool:
    f = Path(cache) / ("models--" + repo.replace("/", "--")) / "blobs"
    return f.is_dir() and any(f.glob("*.incomplete"))


def places(repo, revision="", models_dir=None, skip=None, *, only=(), ignore=()) -> list:
    """Where a Hugging Face repo already is on this computer: [{"path", "where", "complete"}], the complete ones first.
    `where`: plugin | models | cache | shared. `skip`: a folder never named (the one being filled).
    A revision is matched by the plugin folders (their mark names it) and the caches (their snapshot is it); a folder
    of the Models sheet does not say which revision it holds, so it is offered only when none is asked for."""
    if not repo:
        return []
    out, seen = [], set()
    skip = os.path.realpath(skip) if skip else None

    def add(path, where, complete):
        real = os.path.realpath(path)
        if real == skip or real in seen or not os.path.isdir(real):
            return
        seen.add(real)
        out.append({"path": str(path), "where": where, "complete": bool(complete)})

    wanted = identity(repo, revision, only, ignore)
    root = Path(models_dir or config.models_dir()) / "plugins"
    if root.is_dir():
        for folder in sorted(root.glob("*/*")):
            note = marked(folder)
            if matches(folder, note, wanted) and not note.get(CONVERTED):
                add(folder, "plugin", True)
    if not revision:
        for m in models.CATALOGUE:
            kind, name, *rest = m.get("weights") or ("", "")
            if kind == "dir" and name == repo and rest:
                try:
                    folder = Path(rest[0]())
                except Exception:  # noqa: BLE001 - a folder function that cannot answer here names no place
                    continue
                saved = identity(repo, "", rest[2] if len(rest) > 2 else (), rest[1] if len(rest) > 1 else ())
                if (folder / models.DONE_MARK).exists() and matches(folder, saved, wanted):
                    add(folder, "models", True)
    own = snapshot(models.hf_cache(), repo, revision)
    if own is not None:
        done = not (revision or only or ignore) and repo in models._record().get("done", []) and not _half_written(models.hf_cache(), repo)
        add(own, "cache", done)
    shared = snapshot(models.shared_hf_cache(), repo, revision)
    if shared is not None and not _half_written(models.shared_hf_cache(), repo):
        add(shared, "shared", False)
    return sorted(out, key=lambda p: not p["complete"])


def _files(src):
    """(path relative to src, the real file) of every file under src; (rel, None) for a link whose file is gone."""
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name == models.DONE_MARK or name == ".DS_Store" or name.endswith((".incomplete", ".lock", TMP)):
                continue
            path = os.path.join(root, name)
            real = os.path.realpath(path)
            yield os.path.relpath(path, src), (real if os.path.isfile(real) else None)


def seed(src, dst, should_stop=None, *, only=(), ignore=()) -> dict:
    """Fill the folder `dst` with the files of `src` it does not have yet: clones where the disk has them, else copies.
    Returns {"files", "bytes", "cloned", "kept", "differ", "missing"}: what came over, how many of them as clones, the
    files `dst` already had (left as they are), how many of those are another size than `src`'s (the downloader judges
    them), and the files `src` names without having them. Nothing in `src` is touched. A file half-way is removed when it stops or fails."""
    src, dst = Path(src), Path(dst)
    out = {"files": 0, "bytes": 0, "cloned": 0, "kept": 0, "differ": 0, "missing": 0}
    clones = True
    only, ignore = ([p + "*" if p.endswith("/") else p for p in patterns] for patterns in (only, ignore))
    for rel, real in _files(src):
        if should_stop and should_stop():
            break
        path = Path(rel).as_posix()
        if only and not any(fnmatch.fnmatchcase(path, pattern) for pattern in only):
            continue
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in ignore):
            continue
        if real is None:
            out["missing"] += 1
            continue
        target = dst / rel
        if target.exists():
            out["kept"] += 1
            out["differ"] += target.stat().st_size != os.path.getsize(real)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + TMP)
        try:
            if tmp.exists() or tmp.is_symlink():
                tmp.unlink()
            cloned = False
            if clones:
                try:
                    share._clone(real, str(tmp))
                    cloned = True
                except share.Unsupported:
                    clones = False  # this disk, or these two disks: plain copies from here on
            if not cloned:
                shutil.copyfile(real, tmp)
            os.replace(tmp, target)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        out["files"] += 1
        out["cloned"] += cloned
        out["bytes"] += os.path.getsize(target)
    return out


def adopt(w, folder, models_dir=None, should_stop=None) -> dict | None:
    """Fill a plugin's weights folder from a copy of its repo already on this computer. Returns None when there is
    none, else {"from", "where", "complete", "files", "bytes", "cloned", "kept", "differ", "missing"}: `complete` says
    nothing more is needed (the place was a finished download and the folder now has every file it names, at its
    size); otherwise the downloader is still to run on the folder."""
    if getattr(w, "source", "") != "huggingface" or not w.repo:
        return None
    for place in places(w.repo, w.revision, models_dir, skip=folder, only=w.only, ignore=w.skip):
        got = seed(place["path"], folder, should_stop, only=w.only, ignore=w.skip)
        if not (got["files"] or got["kept"]):
            continue  # an empty place: the next one
        stopped = bool(should_stop and should_stop())
        # A pre-existing file of the same size might belong to a different revision. Let the downloader check it.
        complete = place["complete"] and not (got["missing"] or got["kept"] or stopped)
        return {"from": place["path"], "where": place["where"], "complete": complete, **got}
    return None
