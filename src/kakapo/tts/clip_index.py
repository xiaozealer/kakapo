"""Dependencies of cached speech and saved takes on the original recordings."""
import json
import os
from contextlib import contextmanager
from pathlib import Path

from kakapo.project.artifacts import sha256_file
from kakapo.storage import atomic_write, locked_update


def _encode(rows):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


class ClipIndex:
    """Keep the append-only fast path for narration. Rebuild the index on deletion.

    Each bank may outlive another bank's edits, including a complete cache clear.
    Inspect the file under the writer lock before trusting a cached set of rows.
    """

    def __init__(self, root, cache):
        self.root = root
        self.path = Path(cache) / "clips.jsonl"
        self._rows = set()
        self._stamp = None

    def _clip(self, audio):
        return os.path.realpath(os.path.join(self.root, audio))

    def _version(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns

    def _refresh(self):
        version = self._version()
        if version != self._stamp:
            if version is None:
                self._rows = set()
            else:
                with self.path.open(encoding="utf-8") as f:
                    self._rows = {tuple(json.loads(line)) for line in f if line.strip()}
            self._stamp = version

    def remember(self, name, clips):
        rows = {(name, self._clip(c)) for c in clips if c}
        if not rows:
            return
        with locked_update(self.path):
            self._refresh()
            self._append(rows)

    def _append(self, rows):
        new = rows - self._rows
        if new:
            with self.path.open("ab") as f:
                f.write(_encode(sorted(new)))
            self._rows.update(new)
            self._stamp = self._version()

    @contextmanager
    def publishing(self, references):
        """Commit an audition only if every planned clip is still attached and unchanged."""
        with locked_update(self.path):
            self._refresh()
            for name, clip, digest in references:
                path = self._clip(clip)
                if (name, path) not in self._rows or sha256_file(path) != digest:
                    raise FileNotFoundError(clip)
            yield

    @contextmanager
    def derivative(self, source, name, clips=()):
        """Publish a copy under the same withdrawal lock as its parent.

        Inherit every dependency, even for gain variants or references no
        longer selected in the bank. Explicit clips cover older unindexed takes.
        If withdrawal won the race the parent is gone and nothing is published.
        """
        with locked_update(self.path):
            self._refresh()
            if source.parent != self.path.parent or source.is_symlink() or not source.is_file():
                raise FileNotFoundError(source)
            paths = {path for prefix, path in self._rows if prefix and source.name.startswith(prefix)}
            paths.update(self._clip(c) for c in clips if c)
            self._append({(name, path) for path in paths})
            yield

    def forget(self, clips):
        from kakapo.book_project import forget_takes
        from kakapo.project.store import ProjectStore

        gone = {self._clip(c) for c in clips}
        store = ProjectStore(self.root)
        # Hash while the originals still exist. Saved takes may outlive the local cache.
        with store.lock, locked_update(self.path):
            self._refresh()
            names = {n for n, c in self._rows if c in gone and n}
            keys = {sha256_file(path) for path in gone if os.path.isfile(path)}
            store.forget_inputs(keys, cache_prefixes=names, prune_extra=forget_takes)
            deleted = 0
            prefixes = tuple(names)
            for path in self.path.parent.iterdir():
                if path.name.startswith(prefixes) and path.is_file():
                    path.unlink()
                    deleted += 1
            remaining = {row for row in self._rows if row[0] not in names}
            atomic_write(self.path, _encode(sorted(remaining)))
            self._rows, self._stamp = remaining, self._version()
            return deleted
