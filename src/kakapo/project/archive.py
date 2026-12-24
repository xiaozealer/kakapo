"""A project as one file a person can hand on, back up and open again: a zip named <name>.vsproj.

    archive.json                     what the archive is (format 1): when and by what it was made, counts, bytes,
                                     which artifacts are included and which are only named, the plugins that made them
    project.json                     the project as saved, with absolute paths taken out of it
    artifacts/<aa>/<key>.<ext>       the audio (or reference video), stored as it is (no recompression)
    artifacts/<aa>/<key>.json        its record, with absolute paths taken out of it

write() includes every artifact the project refers to (clip takes and the reference) and, following `inputs`, every
artifact those were made from that is still in the store, so a take's history stays inspectable. An input that is no
longer in the store is only named (archive.json "artifacts" -> "named"). takes="chosen" keeps only each clip's chosen
take: such a clip is written with takes=[that key] and chosen=0, so it opens as a clip that has one take.

read() opens an archive as a new project (a new id) and refuses, with one plain sentence, anything it should not take;
when it refuses, nothing is left in the store. What the sender decided is not taken as the receiver's: the records'
`rights`, `attested` and `request_key` are dropped, the licence facts they carry are marked `verified: false`, each is
marked `received` (the model it names can only restrict it; its rights are stated again here), the project's
attestations are dropped and its `remote` is false. duplicate() copies a project in place, sharing its artifacts and
keeping all of that (it is the same person on the same computer).

Standard library only."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from kakapo import portable
from kakapo.project.artifacts import EXT_RE, ArtifactStore, now_iso
from kakapo.project.model import MAX_S, Project, ProjectError, duration, resolve
from kakapo.project.store import ProjectStore, migrate
from kakapo.storage import write_json

FORMAT = 1
SUFFIX = ".vsproj"
MAX_ENTRY = 8 << 30  # 8 GiB: about 12 hours of 44.1 kHz stereo 24-bit WAV in one file
MAX_TOTAL = 64 << 30  # 64 GiB unpacked in all
MAX_JSON = 64 << 20  # 64 MiB for archive.json, project.json or one record
MAX_ENTRIES = 200_000
NOT_ARCHIVE = "This file is not a Kakapo project archive."
ENTRY_RE = re.compile(r"^artifacts/([0-9a-f]{2})/([0-9a-f]{64})\.([a-z0-9]{1,8})$")
WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")


class ArchiveError(ProjectError):
    """An archive that cannot be written or opened; the message is one plain sentence."""


def _app_version() -> str:
    try:
        from kakapo import __version__
        return str(__version__)
    except Exception:
        return ""


# ---------------- taking paths out
def _is_abs_path(s: str) -> bool:
    return s.startswith(("/", "~")) or bool(WIN_ABS_RE.match(s)) or s.startswith("file:")


def _strip_paths(value, where: str, treated: set, roots=()):
    """`value` with every string that is an absolute path (POSIX, home-relative, Windows, file: URL) replaced by its
    last part, and every path under one of `roots` made relative to it. `where` names the field, added to `treated`
    when anything in it changed."""
    if isinstance(value, dict):
        return {k: _strip_paths(v, f"{where}.{k}", treated, roots) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_paths(v, f"{where}[]", treated, roots) for v in value]
    if isinstance(value, str) and value and _is_abs_path(value):
        for r in roots:
            r = str(r).rstrip("/\\")
            if r and (value == r or value.startswith(r + "/") or value.startswith(r + "\\")):
                treated.add(where)
                return value[len(r):].lstrip("/\\") or "."
        treated.add(where)
        return re.split(r"[\\/]", value.removeprefix("file:").rstrip("/\\"))[-1] or ""
    return value


# ---------------- writing
def _plugin_of(rec: dict) -> tuple[str, str | None] | None:
    plugin = rec.get("plugin")
    if not plugin or not isinstance(plugin, str):
        return None
    version = rec.get("plugin_version")
    if version is None and "@" in plugin:
        plugin, version = plugin.split("@", 1)
    return plugin, (str(version) if version is not None else None)


def write(project_id: str, store: ProjectStore, artifacts: ArtifactStore, out_path, takes: str = "all") -> dict:
    """Write project `project_id` as an archive at out_path (written whole, then moved into place). Returns the facts
    that are archive.json, plus "path"."""
    if takes not in ("all", "chosen"):
        raise ArchiveError("Takes must be all or chosen.")
    p = store.load(project_id)
    doc = p.to_dict()
    if takes == "chosen":
        for cid, c in doc["clips"].items():
            k = p.clips[cid].take
            c["takes"], c["chosen"] = ([k] if k else []), 0
            c.get("checks", {}).pop("transcript_history", None)

    refs = []
    ref = doc.get("reference")
    if isinstance(ref, dict) and ref.get("artifact"):
        refs.append(ref["artifact"])
    for c in doc["clips"].values():
        refs.extend(k for k in c.get("takes") or [] if k)
    refs = list(dict.fromkeys(refs))
    for k in refs:
        if not artifacts.exists(k):
            raise ArchiveError(f"This project refers to artifact {k}, which is not in the store, so it cannot be archived.")

    included, named, records = [], [], {}
    queue = list(refs)
    while queue:
        k = queue.pop(0)
        if k in records or k in named:
            continue
        if not artifacts.exists(k):
            named.append(k)
            continue
        try:
            records[k] = artifacts.record(k)
            artifacts.path(k)
        except KeyError:
            records.pop(k, None)
            named.append(k)
            continue
        included.append(k)
        queue.extend(i for i in records[k].get("inputs") or [] if isinstance(i, str))

    treated: set = set()
    roots = (str(store.workspace.resolve()), str(store.workspace))
    doc = _strip_paths(doc, "project", treated, roots)
    plugins: dict = {}
    total = 0
    clean = {}
    for k in included:
        rec = _strip_paths(records[k], "record", treated, roots)
        clean[k] = rec
        total += artifacts.path(k).stat().st_size
        pv = _plugin_of(rec)
        if pv:
            entry = plugins.setdefault(pv, {"id": pv[0], "version": pv[1], "licence": []})
            lic = rec.get("licence")
            if lic and lic not in entry["licence"]:
                entry["licence"].append(lic)

    facts = {"format": FORMAT, "made": now_iso(), "app": {"name": "Kakapo", "version": _app_version()},
             "takes": takes, "project": {"id": p.id, "name": p.name, "kind": p.kind},
             "counts": {"tracks": len(doc["tracks"]), "clips": len(doc["clips"]),
                        "takes": sum(len(c.get("takes") or []) for c in doc["clips"].values()),
                        "artifacts": len(included), "named": len(named)},
             "bytes": total, "artifacts": {"included": included, "named": named},
             "plugins": sorted(plugins.values(), key=lambda e: (e["id"], e["version"] or "")),
             "paths_treated": sorted(treated)}

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=f".{out.name}.", suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as z:
            def put_json(name, obj):
                z.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)),
                           json.dumps(obj, ensure_ascii=False, indent=1) + "\n", compress_type=zipfile.ZIP_DEFLATED)
            put_json("archive.json", facts)
            put_json("project.json", doc)
            for k in included:
                ext = clean[k].get("ext")
                z.write(artifacts.path(k), f"artifacts/{k[:2]}/{k}.{ext}", compress_type=zipfile.ZIP_STORED)
                put_json(f"artifacts/{k[:2]}/{k}.json", clean[k])
        portable.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return {**facts, "path": str(out)}


# ---------------- reading
def _safe_name(name: str) -> bool:
    if not name or "\\" in name or "\x00" in name or name.startswith("/") or WIN_ABS_RE.match(name):
        return False
    parts = PurePosixPath(name).parts
    return ".." not in parts and not (parts and ":" in parts[0])


def _read_json(z: zipfile.ZipFile, info: zipfile.ZipInfo):
    if info.file_size > MAX_JSON:
        raise ArchiveError(f"The archive entry {info.filename} is larger than the {MAX_JSON}-byte limit.")
    try:
        with z.open(info) as f:
            data = f.read(MAX_JSON + 1)
        if len(data) > MAX_JSON:
            raise ArchiveError(f"The archive entry {info.filename} is larger than the {MAX_JSON}-byte limit.")
        return json.loads(data.decode("utf-8"))
    except ArchiveError:
        raise
    except (ValueError, UnicodeDecodeError, zipfile.BadZipFile, OSError, EOFError):
        raise ArchiveError(f"The archive entry {info.filename} cannot be read.") from None


def _free_name(store: ProjectStore, name: str) -> str:
    used = {q.name for q in store.list()}
    if name not in used:
        return name
    n = 2
    while f"{name} {n}" in used:
        n += 1
    return f"{name} {n}"


def _new_project(store: ProjectStore, doc: dict, name: str) -> str:
    """Save `doc` as a new project with a new id, called `name` (or that with " 2", " 3" on a clash)."""
    with store.lock:
        fresh = store.create(_free_name(store, name), doc.get("kind") or "general")
        try:
            p = Project.from_dict({**doc, "id": fresh.id, "name": fresh.name, "created": fresh.created})
            store.save(p)
        except BaseException:
            store.delete(fresh.id)
            raise
        return p.id


def _check_length(proj: Project, records: dict):
    """ArchiveError when a clip is placed at a time that is not a number of seconds from 0 to MAX_S, or the project
    would be longer than MAX_S (24 hours)."""
    too_long = f"The project in this archive is longer than 24 hours ({MAX_S:g} seconds), more than a project may be."
    for c in proj.clips.values():
        for k in ("start_s", "gap_s"):
            v = c.placement.get(k)
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise ArchiveError(f"Clip {c.id} in this archive is placed at a time that is not a number of seconds.")
            if v > MAX_S:
                raise ArchiveError(too_long)

    def dur(k):
        d = (records.get(k) or {}).get("dur")
        return float(d) if isinstance(d, (int, float)) and not isinstance(d, bool) else None

    try:
        length = duration(resolve(proj, dur))
    except (TypeError, ValueError):
        raise ArchiveError("The project in this archive cannot be read.") from None
    if not math.isfinite(length) or length > MAX_S:
        raise ArchiveError(too_long)


def _received(rec: dict) -> dict:
    """An artifact record as it arrives in an archive: what someone else stated (rights, attestations) is dropped and
    the licence facts it carries count as not verified, so the receiver decides again. Nothing here can check what the
    record says made the audio, so it is marked `received`: a model it names can only restrict it (runtime/policy.py),
    and whose recording it is must still be stated here. Its origin is one the store knows (else imported), and its
    request key is dropped: it would make the sender's audio this studio's answer to that request (the cache)."""
    rec = {k: v for k, v in rec.items() if k not in ("rights", "attested", "request_key")}
    if isinstance(rec.get("licence"), dict):
        rec["licence"] = {**rec["licence"], "verified": False}
    if rec.get("origin") not in ("imported", "made", "legacy"):
        rec["origin"] = "imported"
    rec["received"] = True
    return rec


def read(path, store: ProjectStore, artifacts: ArtifactStore, name: str | None = None,
         max_entry: int = MAX_ENTRY, max_total: int = MAX_TOTAL) -> str:
    """Open the archive at `path` as a new project and return its id. Every artifact's bytes are checked against its
    key before it goes in; an artifact already stored keeps the store's record."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, EOFError):
        raise ArchiveError(NOT_ARCHIVE) from None
    with z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ArchiveError(f"The archive has more than {MAX_ENTRIES} entries, more than the limit.")
        seen, total = {}, 0
        for info in infos:
            if not _safe_name(info.filename):
                raise ArchiveError(f"The archive has an entry whose path leaves it: {info.filename}.")
            if info.filename in seen:
                raise ArchiveError(f"The archive holds {info.filename} twice.")
            seen[info.filename] = info
            if info.file_size > max_entry:
                raise ArchiveError(f"The archive entry {info.filename} is larger than the {max_entry}-byte limit.")
            total += info.file_size
            if total > max_total:
                raise ArchiveError(f"The archive unpacks to more than {max_total} bytes, more than the limit.")
        if "archive.json" not in seen or "project.json" not in seen:
            raise ArchiveError(NOT_ARCHIVE)
        try:
            facts = _read_json(z, seen["archive.json"])
        except ArchiveError:
            raise ArchiveError(NOT_ARCHIVE) from None
        fmt = facts.get("format") if isinstance(facts, dict) else None
        if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
            raise ArchiveError(NOT_ARCHIVE)
        if fmt > FORMAT:
            raise ArchiveError(f"This archive was made by a newer Kakapo (format {fmt}); update Kakapo to open it.")

        doc = _read_json(z, seen["project.json"])
        if not isinstance(doc, dict):
            raise ArchiveError("The project in this archive cannot be read.")
        doc = migrate(doc)
        try:
            proj = Project.from_dict(doc)
            doc = proj.to_dict()
        except (TypeError, ValueError, AttributeError, KeyError):
            raise ArchiveError("The project in this archive cannot be read.") from None
        # what the sender decided is not the receiver's decision: no step leaves this computer until they say so, and
        # their attestations stay with them
        doc["remote"] = False
        doc.pop("attested", None)

        files = {}  # key -> (audio info, record info)
        for nm, info in seen.items():
            m = ENTRY_RE.match(nm)
            if m and m.group(1) == m.group(2)[:2]:
                k, ext = m.group(2), m.group(3)
                if ext == "json":
                    files.setdefault(k, [None, None])[1] = info
                else:
                    if files.get(k, [None])[0] is not None:
                        raise ArchiveError(f"The archive holds artifact {k} twice.")
                    files.setdefault(k, [None, None])[0] = info

        needed = []
        if isinstance(proj.reference, dict) and proj.reference.get("artifact"):
            needed.append(proj.reference["artifact"])
        for c in proj.clips.values():
            needed.extend(c.takes)
        for k in dict.fromkeys(needed):
            if not ArtifactStore.valid_key(k) or k not in files or None in files[k]:
                raise ArchiveError(f"The project refers to artifact {k}, which the archive does not hold.")

        records = {}
        for k, (a, r) in files.items():
            if a is None or r is None:
                continue  # half an artifact, nothing refers to it (checked above): left out
            rec = _read_json(z, r)
            ext = a.filename.rsplit(".", 1)[1]
            if not isinstance(rec, dict) or not EXT_RE.match(ext):
                raise ArchiveError(f"The record of artifact {k} in this archive cannot be read.")
            records[k] = _received({**rec, "key": k, "ext": ext})

        _check_length(proj, records)

        tmp_root = store.workspace / "studio" / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        added = []
        with tempfile.TemporaryDirectory(dir=tmp_root) as d:
            # every artifact unpacked and checked before anything goes into the store
            staged = {}
            for k in records:
                a = files[k][0]
                dest = Path(d) / f"{k}.{records[k]['ext']}"
                h, n = hashlib.sha256(), 0
                try:
                    with z.open(a) as src, open(dest, "wb") as out:
                        for block in iter(lambda: src.read(1 << 20), b""):
                            n += len(block)
                            if n > max_entry:
                                raise ArchiveError(f"The archive entry {a.filename} is larger than the {max_entry}-byte limit.")
                            h.update(block)
                            out.write(block)
                except (zipfile.BadZipFile, OSError, EOFError):
                    raise ArchiveError(f"The audio of artifact {k} in this archive cannot be read.") from None
                if h.hexdigest() != k:
                    raise ArchiveError(f"The audio of artifact {k} does not match its key.")
                staged[k] = dest
            try:
                for k, src in staged.items():
                    if artifacts.exists(k):
                        continue  # the store's record stands
                    rec = records[k]
                    artifacts.put(src, ext=rec["ext"], name=rec.get("name"), move=True, origin=rec["origin"])
                    added.append(k)
                    write_json(artifacts.record_path(k), {**rec, "bytes": artifacts.path(k).stat().st_size})
                return _new_project(store, doc, name or proj.name)
            except BaseException:
                _take_out(artifacts, added)
                raise


def _take_out(artifacts: ArtifactStore, keys):
    """Remove artifacts this module just added (a refused or failed read leaves nothing behind)."""
    for k in keys:
        try:
            folder = artifacts.record_path(k).parent
        except KeyError:
            continue
        for f in folder.glob(f"{k}.*"):
            f.unlink(missing_ok=True)


# ---------------- duplicating
def duplicate(project_id: str, store: ProjectStore, name: str | None = None) -> str:
    """A copy of the project with a new id, sharing its artifacts (they are immutable) and nothing else."""
    p = store.load(project_id)
    return _new_project(store, p.to_dict(), name or p.name)


def archive_name(project_name: str) -> str:
    """The file name an archive of this project is offered under."""
    from kakapo.exports import safe_title

    return (safe_title(project_name) or "Project") + SUFFIX


__all__ = ["ArchiveError", "FORMAT", "MAX_ENTRY", "MAX_TOTAL", "archive_name", "duplicate", "read", "write"]
