"""Publication of local workspace files. Readers never open an in-progress write.

Atomic replacement protects readers. A caller that edits an existing document must
also serialize the entire read/change/write operation with locked_update or its own lock.
"""
import json
import os
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path

from kakapo import portable


@contextmanager
def locked_update(path):
    """Serialize writers across independent Studio and CLI processes."""
    path = Path(path)
    # Lock a stable sibling. The data file itself changes identity on every save.
    # Closing the descriptor releases the process lock even if serialization fails.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_json(path, default):
    """Only an absent file means 'use the default'. Never silently discard damaged data."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


_LISTENERS = []


def on_publish(listener):
    """Call listener(path) after each file published here, in the publishing thread. Returns a remover.

    The assistant's commit receipts use this to tell their own writes from another writer's.
    A listener must be quick and must not raise.
    """
    _LISTENERS.append(listener)
    return lambda: _LISTENERS.remove(listener) if listener in _LISTENERS else None


@contextmanager
def atomic_output(path, *, suffix=None):
    """Give a path-based writer its own sibling, then publish the finished file.

    Some encoders infer the output format from the extension. A failed writer
    leaves the old destination intact, even when another writer is active.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".writing-", suffix=suffix or path.suffix)
    os.close(fd)
    try:
        yield tmp
        portable.replace(tmp, path)
        for listener in list(_LISTENERS):
            with suppress(Exception):
                listener(str(path))
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp)


@contextmanager
def _replacement(path, *, binary, sync):
    with atomic_output(path, suffix=".tmp") as tmp:
        with open(tmp, "wb" if binary else "w", encoding=None if binary else "utf-8") as f:
            yield f
            if sync:
                f.flush()
                os.fsync(f.fileno())


def atomic_write(path, data: bytes):
    """Replace a file with complete bytes, creating its parent directories if needed."""
    with _replacement(path, binary=True, sync=True) as f:
        f.write(data)


def write_json(path, obj, *, sync=True):
    """Publish UTF-8 JSON in one rename. Regenerable snapshots can skip the disk flush."""
    with _replacement(path, binary=False, sync=sync) as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")  # dumps runs the C encoder; dump writes piece by piece in Python (5x slower)
