"""Observable areas outside project and book records: where an approved action's effects can land.

An area is a folder or file whose changes a user can see: exports, settings (studio/custom), the voice library,
installed plugins and models. It is registered once with `area(kind, locate)`, where `locate(workspace)` gives the
owner's own paths, so what is declared, written and observed is one list. A location may serve several kinds
(studio/custom holds settings and the default voice bank). Caches and content-addressed audio are not areas.

Two uses, both through commits.py:
- `locate(workspace, path)` names every (kind, entry) a published file belongs to, so a publication is attributed
  to the job that made it (commits.py owns attribution).
- `fingerprint(workspace, kinds)` walks the areas of the declared kinds, whole, up to MAX_ENTRIES entries per kind:
  names, and sizes with modification times (a small file by a digest of its bytes, which never leaves this
  process). A folder it could not read, or did not reach within the budget, is a gap. Nothing under a gap is
  inferred added or removed, a kind with a gap is incomplete, and an incomplete kind never shows that nothing
  changed.
"""
from __future__ import annotations

import hashlib
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path

from kakapo import exports
from kakapo.tts import banks

MAX_ENTRIES = 25000  # per kind (a 20,000-clip voice library scans in about 0.3 s); what lies beyond is a gap
SMALL = 64 * 1024  # a file this size or smaller is fingerprinted by content: rewriting the same bytes is no effect


@dataclass(frozen=True)
class Area:
    kind: str
    locate: object  # locate(workspace) -> a path or a list of paths, absolute or relative to the workspace


_AREAS: dict[str, list[Area]] = {}
_LOCK = threading.Lock()


def area(kind, locate):
    """Register an observable area: `locate(workspace)` returns the folders and files it is stored in."""
    with _LOCK:
        _AREAS.setdefault(str(kind)[:32], []).append(Area(str(kind)[:32], locate))


def kinds():
    with _LOCK:
        return tuple(_AREAS)


def _signature(path, st):
    # A directory entry's lstat describes the link itself. Never open its target as a small file.
    if stat.S_ISLNK(st.st_mode):
        return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()[:20]
    if stat.S_ISREG(st.st_mode) and st.st_size <= SMALL:
        try:
            with Path(path).open("rb") as stream:
                data = stream.read(SMALL)  # keep the bound even if the file grew since stat
            return hashlib.sha256(data).hexdigest()[:20]
        except OSError:
            pass
    return f"{st.st_size}:{st.st_mtime_ns}"


@dataclass(frozen=True)
class Scan:
    """What a walk saw, per kind: {name: signature} (a folder's name ends with a separator), and the gaps, names
    of folders or files it could not see whole. Names are relative to the workspace."""
    entries: dict
    gaps: dict
    scanned: frozenset = frozenset()  # kinds that have at least one area

    @property
    def complete(self):
        return frozenset(k for k in self.scanned if not self.gaps.get(k))

    def incomplete(self, kinds):
        return tuple(k for k in kinds if k not in self.complete)


EMPTY = Scan({}, {})


def _under(name, gaps):
    name = name.rstrip(os.sep)
    return any(name == gap or name.startswith(gap + os.sep) for gap in gaps)


def _walk(root, label, out, gaps):
    """Add name -> signature for a file or a whole folder tree, within MAX_ENTRIES; add what it could not see to gaps."""
    try:
        info = os.stat(root)
    except FileNotFoundError:
        return  # an absent area is an empty one: nothing is there to see
    except OSError:
        gaps.add(label)
        return
    if not os.path.isdir(root):
        out[label] = _signature(root, info)
        return
    stack = [(root, label)]
    while stack:
        folder, name = stack.pop()
        if len(out) >= MAX_ENTRIES:
            gaps.update(n for _, n in [(folder, name), *stack])
            return
        try:
            with os.scandir(folder) as it:
                listed = list(it)
        except OSError:
            gaps.add(name)
            continue
        for entry in listed:
            if entry.name.startswith(".") or entry.name.endswith(".lock"):
                continue  # an in-progress write is not published yet, and a lock is no effect
            if len(out) >= MAX_ENTRIES:
                gaps.add(name)  # this folder was listed only in part
                gaps.update(n for _, n in stack)
                return
            rel = os.path.join(name, entry.name)
            try:
                st = entry.stat(follow_symlinks=False)
                if entry.is_dir(follow_symlinks=False):
                    out[rel + os.sep] = str(st.st_mtime_ns)
                    stack.append((entry.path, rel))
                else:
                    out[rel] = _signature(entry.path, st)
            except OSError:
                gaps.add(rel)


def _label(workspace, path):
    """The name of an area's root in scans and effects: relative to the workspace when inside it."""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(workspace))
    return path.name if rel == os.pardir or rel.startswith(os.pardir + os.sep) else rel


def _roots(workspace, kinds=None):
    """(kind, absolute path or None) of each registered location of these kinds (all kinds when None)."""
    # Owners may return a workspace-relative path or build a path from the workspace they receive.
    workspace = Path(workspace).absolute()
    with _LOCK:
        areas = [a for kind, group in _AREAS.items() if kinds is None or kind in kinds for a in group]
    for item in areas:
        try:
            found = item.locate(workspace)
            paths = [found] if isinstance(found, (str, os.PathLike)) else list(found)
        except Exception:  # noqa: BLE001 - an area that cannot be located is a gap
            yield item.kind, None
            continue
        for path in map(Path, paths):
            yield item.kind, workspace / path


def fingerprint(workspace, kinds):
    """A Scan of the areas of these kinds. A kind nothing registered cannot be observed, so it is never complete."""
    entries, gaps = {}, {}
    for kind, path in _roots(workspace, kinds):
        found, missing = entries.setdefault(kind, {}), gaps.setdefault(kind, set())
        if path is None:
            missing.add(kind)
        else:
            _walk(str(path), _label(workspace, path), found, missing)
    return Scan(entries, {k: frozenset(v) for k, v in gaps.items()}, frozenset(entries))


def locate(workspace, path):
    """Every (kind, name) a file belongs to, named the way `fingerprint` names it."""
    real = os.path.realpath(path)
    out = []
    for kind, root in _roots(workspace):
        if root is None:
            continue
        rel = os.path.relpath(real, os.path.realpath(root))
        if rel == os.curdir:
            out.append((kind, _label(workspace, root)))
        elif rel != os.pardir and not rel.startswith(os.pardir + os.sep):
            out.append((kind, os.path.join(_label(workspace, root), rel)))
    return out


def digests(scan):
    """One digest per kind for the logged receipt; None for a kind whose scan was incomplete."""
    return {kind: hashlib.sha256("\n".join(f"{k}={v}" for k, v in sorted(found.items())).encode()).hexdigest()[:20]
            if kind in scan.complete else None for kind, found in scan.entries.items()}


def diff(before, after):
    """(kind, name, change) for what the two scans show changed, and nothing they cannot show.

    An entry is updated when both scans saw it and its signature differs. It is added or removed only when the
    scan without it saw where it would be: under a gap, absence is no evidence. A folder is a change of its own
    only when nothing under it is listed in either scan; otherwise its contents say what happened.
    """
    out = []
    for kind in dict.fromkeys((*before.entries, *after.entries)):
        old, new = before.entries.get(kind, {}), after.entries.get(kind, {})
        old_gaps, new_gaps = before.gaps.get(kind, ()), after.gaps.get(kind, ())
        names = sorted({*old, *new})
        for index, name in enumerate(names):
            if old.get(name) == new.get(name):
                continue
            folder = name.endswith(os.sep)
            if name in old and name in new:
                if folder:
                    continue  # a folder's own time changes with its entries, which are listed themselves
                change = "updated"
            elif name in new:
                if _under(name, old_gaps):
                    continue
                change = "added"
            else:
                if _under(name, new_gaps):
                    continue
                change = "removed"
            if folder and index + 1 < len(names) and names[index + 1].startswith(name):
                continue  # what is under it is listed, and says what happened
            out.append((kind, name.rstrip(os.sep), change))
    return out


def _models(workspace):
    env = os.environ.get("KAKAPO_MODELS")
    return Path(env).expanduser() if env else Path(workspace) / "work" / "models"


# The core areas, from their owners' own paths.
area("export", lambda ws: exports.KEPT)
# Studio's own bookkeeping (the worker pool's remembered settings, caches) is not an effect a user sees.
area("setting", lambda ws: "studio/custom")
area("voice", banks.locations)
area("model", lambda ws: "work/plugins")
area("model", _models)
