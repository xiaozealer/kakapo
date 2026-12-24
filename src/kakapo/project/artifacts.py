"""The artifact store: every piece of audio (and every reference video) a project uses, kept once, named by the SHA-256
of its bytes, with a JSON record beside it (CONTRACTS.md section 5).

    studio/artifacts/<aa>/<key>.<ext>     the file (aa = the first two hex digits of the key)
    studio/artifacts/<aa>/<key>.json      its record
    studio/artifacts/index.json           request key -> artifact keys, so a request already made is a hit

Artifacts are immutable. Nothing here deletes an artifact a project file lists, except forget_inputs, which is what
withdrawing a voice has to mean: everything made from its clips goes, wherever it is used."""
import ctypes
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from kakapo import budgets, portable
from kakapo.storage import atomic_write as atomic_write
from kakapo.storage import write_json

KEY_RE = re.compile(r"^[0-9a-f]{64}$")
EXT_RE = re.compile(r"^[a-z0-9]{1,8}$")
ORIGINS = ("imported", "made", "legacy")
DEFAULT_LICENCE = {"outputs": "unrestricted", "commercial_use": "yes"}


_LOCKS: dict = {}  # one lock per folder, for every store of it in this process
_LOCKS_LOCK = threading.Lock()


def lock_for(folder, kind: str):
    """The lock every store of `folder` shares (of this kind): two stores of one workspace never change it at once."""
    key = (kind, os.path.realpath(str(folder)))
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(key, threading.RLock())


def now_iso():
    return _dt.datetime.now(_dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def measure(path):
    """(sample_rate, channels, duration in seconds) of an audio file, or (None, None, None) when soundfile cannot read it.
    A video is measured with ffprobe when there is one, for its duration only."""
    import soundfile as sf

    try:
        info = sf.info(str(path))
        return int(info.samplerate), int(info.channels), float(info.frames) / float(info.samplerate)
    except Exception:
        pass
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                                 capture_output=True, text=True, timeout=60)
            dur = float(json.loads(out.stdout)["format"]["duration"])
            return None, None, dur
        except Exception:
            pass
    return None, None, None


def clone(src, dest) -> bool:
    """Make `dest` (which must not exist) a copy of `src` that shares its blocks on disk until either is written: an APFS
    clone on a Mac, a reflink where Linux's file system has them. False when the file system cannot (dest is not made)."""
    try:
        if sys.platform == "darwin":
            fn = getattr(ctypes.CDLL(None, use_errno=True), "clonefile", None)
            return fn is not None and fn(os.fsencode(str(src)), os.fsencode(str(dest)), 0) == 0
        if sys.platform.startswith("linux"):
            import fcntl

            with open(src, "rb") as s, open(dest, "xb") as d:
                try:
                    fcntl.ioctl(d.fileno(), 0x40049409, s.fileno())  # FICLONE
                    return True
                except OSError:
                    pass
            Path(dest).unlink(missing_ok=True)
    except (OSError, AttributeError):
        Path(dest).unlink(missing_ok=True)
    return False


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# The record publishes the artifact. Reuse its extension only while that same record is on disk.
_EXTS: dict[Path, tuple[int, int, str]] = {}


class ArtifactStore:
    """Content-addressed files with records, under <workspace>/studio/artifacts."""

    def __init__(self, workspace):
        self.workspace = Path(workspace)
        self.root = self.workspace / "studio" / "artifacts"
        self.projects_dir = self.workspace / "studio" / "projects"
        self.index_path = self.root / "index.json"
        self._lock = lock_for(self.root, "artifacts")

    # ---------------- paths and records
    @staticmethod
    def valid_key(key):
        return isinstance(key, str) and bool(KEY_RE.match(key))

    def _dir(self, key):
        return self.root / key[:2]

    def record_path(self, key):
        if not self.valid_key(key):
            raise KeyError(key)
        return self._dir(key) / f"{key}.json"

    def exists(self, key):
        return self.valid_key(key) and self.record_path(key).is_file()

    def record(self, key):
        """The record of an artifact; KeyError when there is none."""
        try:
            with open(self.record_path(key), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError) as ex:
            raise KeyError(key) from ex

    @contextmanager
    def locked_record(self, key):
        """Check an existing record and keep it stable through a dependent put.

        Take the project lock first when saving a project in this scope.
        """
        with self._lock:
            yield self.record(key) if self.exists(key) else None

    def path(self, key):
        """The file of an artifact; KeyError when there is none."""
        record = self.record_path(key)
        try:
            stat = record.stat()
        except OSError as ex:
            raise KeyError(key) from ex
        cached = _EXTS.get(record)
        if cached and cached[:2] == (stat.st_ino, stat.st_mtime_ns):
            ext = cached[2]
        else:
            ext = self.record(key)["ext"]
            if len(_EXTS) >= 50_000:
                _EXTS.clear()
            _EXTS[record] = (stat.st_ino, stat.st_mtime_ns, ext)
        p = record.with_suffix(f".{ext}")
        if not p.is_file():
            raise KeyError(key)
        return p

    def keys(self):
        if not self.root.is_dir():
            return []
        return sorted(p.stem for d in self.root.iterdir() if d.is_dir() for p in d.glob("*.json") if self.valid_key(p.stem))

    def records(self):
        out = []
        for k in self.keys():
            try:
                out.append(self.record(k))
            except KeyError:
                pass
        return out

    def size(self, key):
        """Bytes on disk for an artifact: its file, its record and any cached drawings of it."""
        return sum(p.stat().st_size for p in self._dir(key).glob(f"{key}.*") if p.is_file())

    def total_bytes(self):
        return sum(self.size(k) for k in self.keys())

    # ---------------- putting files in
    def put(self, src, *, ext=None, name=None, origin="imported", op=None, plugin=None, variant=None, weights=None,
            request_key=None, args=None, inputs=None, lowering=None, licence=None, secs=None, move=False, share=False):
        """Store the file at `src` and return its key. The same bytes twice is a no-op returning the same key (a request
        key given the second time is still added to the index). move=True moves the file in instead of copying;
        share=True clones it (clone()), so a file kept elsewhere too takes no more room on disk, and copies it where the
        file system cannot clone. A clone is a file of its own: writing over `src` later leaves the artifact as it was."""
        src = Path(src)
        ext = (ext or src.suffix.lstrip(".") or "bin").lower()
        if not EXT_RE.match(ext):
            raise ValueError(f"not a usable file extension: {ext!r}")
        if origin not in ORIGINS:
            raise ValueError(f"origin must be one of {', '.join(ORIGINS)}")
        key = sha256_file(src)
        with self._lock:
            if self.exists(key):
                if move:
                    src.unlink(missing_ok=True)
                if request_key:
                    self._index_add(request_key, key)
                return key
            d = self._dir(key)
            # The assistant's budgets: free disk always, draft storage for unapproved work (kakapo/budgets.py).
            budgets.require_disk(src.stat().st_size, self.root)
            d.mkdir(parents=True, exist_ok=True)
            dest = d / f"{key}.{ext}"
            fd, tmp = tempfile.mkstemp(dir=d, prefix=f".{key}.", suffix=".tmp")
            os.close(fd)
            try:
                if move:
                    shutil.move(str(src), tmp)
                elif share:
                    twin = d / f".{key}.{secrets.token_hex(4)}.clone"
                    if clone(src, twin):
                        os.replace(twin, tmp)
                    else:
                        shutil.copyfile(src, tmp)
                else:
                    shutil.copyfile(src, tmp)
                portable.replace(tmp, dest)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            sr, ch, dur = measure(dest)
            rec = {"key": key, "ext": ext, "sample_rate": sr, "channels": ch, "dur": dur, "bytes": dest.stat().st_size,
                   "origin": origin, "op": op, "plugin": plugin, "variant": variant, "weights": weights,
                   "request_key": request_key, "args": dict(args or {}), "inputs": list(inputs or []),
                   "lowering": lowering, "licence": dict(licence or DEFAULT_LICENCE), "made": now_iso(), "secs": secs,
                   "name": name or src.name}
            write_json(self.record_path(key), rec)  # the record last: an artifact exists once its record does
            if request_key:
                self._index_add(request_key, key)
        budgets.charge("storage_bytes", rec["bytes"])
        if origin == "made" and dur:
            budgets.charge("audio_s", dur)
        return key

    def put_bytes(self, data: bytes, ext, **record):
        fd, tmp = tempfile.mkstemp(suffix=f".{ext}")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            return self.put(tmp, ext=ext, move=True, **record)
        finally:
            Path(tmp).unlink(missing_ok=True)

    # ---------------- request key index
    def _index(self):
        try:
            with open(self.index_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return self.rebuild_index() if self.root.is_dir() else {}

    def _index_add(self, request_key, key):
        idx = self._index()
        keys = idx.setdefault(request_key, [])
        if key not in keys:
            keys.append(key)
            write_json(self.index_path, idx)

    def rebuild_index(self):
        """The index from the records (it is a cache of them)."""
        with self._lock:
            idx = {}
            for rec in self.records():
                if rec.get("request_key"):
                    idx.setdefault(rec["request_key"], []).append(rec["key"])
            self.root.mkdir(parents=True, exist_ok=True)
            write_json(self.index_path, idx)
            return idx

    def index_requests(self, pairs):
        """Note artifacts (already stored) as made for request keys: [(request_key, key)]; one write for all of them."""
        with self._lock:
            idx, changed = self._index(), False
            for rk, k in pairs:
                if rk and self.exists(k) and k not in idx.get(rk, []):
                    idx.setdefault(rk, []).append(k)
                    changed = True
            if changed:
                self.root.mkdir(parents=True, exist_ok=True)
                write_json(self.index_path, idx)

    def lookup(self, request_key):
        """Artifact keys already made for this request key (oldest first), only those still stored."""
        with self._lock:
            return [k for k in self._index().get(request_key, []) if self.exists(k)]

    # ---------------- references, collection, forgetting
    def references(self, extra=()):
        """How many times each artifact key is listed by the project files (takes of clips, artifact keys in their
        payloads such as voice references, a project's reference media), plus `extra` keys the caller holds (an
        output being made, until its clip lists it: the store cannot see that one by itself)."""
        refs = Counter(k for k in extra if k)
        if self.projects_dir.is_dir():
            for pj in self.projects_dir.glob("*/project.json"):
                try:
                    with open(pj, encoding="utf-8") as f:
                        data = json.load(f)
                except (OSError, ValueError):
                    continue
                refs.update(referenced_by(data))
        return refs

    def _remove(self, key):
        # The record last: a recording Windows will not delete while it plays stays a whole artifact.
        for p in sorted(self._dir(key).glob(f"{key}.*"), key=lambda p: p.name == f"{key}.json"):
            portable.remove(p, missing_ok=True)

    def _drop_from_index(self, removed):
        if not removed or not self.index_path.exists():
            return
        idx = self._index()
        gone = set(removed)
        idx = {rk: [k for k in ks if k not in gone] for rk, ks in idx.items()}
        write_json(self.index_path, {rk: ks for rk, ks in idx.items() if ks})

    def collect(self, cap_bytes=0, keep=()):
        """Remove artifacts nothing references, oldest first, until the store is at most cap_bytes (0: remove every
        unreferenced one). Referenced artifacts are never touched, even if the store stays above the cap. Returns the
        removed keys."""
        # A project may be checking its takes just before publishing their references.
        with lock_for(self.projects_dir, "projects"), self._lock:
            refs = self.references(keep)
            recs = self.records()
            total = sum(self.size(r["key"]) for r in recs)
            free = sorted((r for r in recs if refs.get(r["key"], 0) == 0), key=lambda r: (r.get("made") or "", r["key"]))
            removed = []
            for rec in free:
                if total <= cap_bytes and cap_bytes > 0:
                    break
                total -= self.size(rec["key"])
                self._remove(rec["key"])
                removed.append(rec["key"])
            self._drop_from_index(removed)
            return removed

    def forget_inputs(self, keys, *, cache_prefixes=()):
        """Remove every artifact that has any of `keys` among its inputs, then everything made from those, and so on,
        whether or not a project lists it (removing a voice must remove what was made from its clips). The keys
        themselves are not removed. Older takes have only their speech cache name as provenance.
        Returns the removed keys, in the order removed."""
        with self._lock:
            recs = {r["key"]: r for r in self.records()}
            frontier = set(keys)
            removed = []
            if cache_prefixes:
                lengths = {len(p) for p in cache_prefixes}
                for k, record in list(recs.items()):
                    name = record.get("name") or ""
                    if record.get("origin") == "legacy" and any(name[:n] in cache_prefixes for n in lengths):
                        self._remove(k)
                        removed.append(k)
                        frontier.add(k)
                        del recs[k]
            while frontier:
                hit = [k for k, r in recs.items() if frontier.intersection(r.get("inputs") or [])]
                for k in sorted(hit):
                    self._remove(k)
                    removed.append(k)
                    del recs[k]
                frontier = set(hit)
            self._drop_from_index(removed)
            return removed


def _keys_in(value, out):
    """Every artifact key found anywhere in `value` (a clip's payload: voice references and the like)."""
    if isinstance(value, dict):
        for v in value.values():
            _keys_in(v, out)
    elif isinstance(value, list):
        for v in value:
            _keys_in(v, out)
    elif isinstance(value, str) and ArtifactStore.valid_key(value):
        out.append(value)


def referenced_by(project_data):
    """The artifact keys a project's JSON lists (with repeats): its reference media, every clip's takes, every
    artifact key in a clip's payload (a speech clip's voice references, say), and those its extra["kept"] holds (audio a
    project keeps for no clip yet)."""
    out = []
    _keys_in((project_data.get("extra") or {}).get("kept"), out)
    ref = project_data.get("reference")
    if isinstance(ref, dict) and ref.get("artifact"):
        out.append(ref["artifact"])
    for c in (project_data.get("clips") or {}).values():
        if not isinstance(c, dict):
            continue
        out.extend(k for k in (c.get("takes") or []) if k)
        _keys_in(c.get("payload"), out)
    return out
