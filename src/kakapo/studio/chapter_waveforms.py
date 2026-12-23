"""Lazy, read-only chapter peaks for the timeline. Clients send opaque ids, never file paths."""

from __future__ import annotations

import hashlib
import secrets
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import ProjectError

MAX_BATCH = 16
MAX_HANDLES = 8192
BINS = 256
AUDIO = {".wav", ".flac", ".mp3", ".aiff", ".aif", ".ogg", ".opus"}


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


@lru_cache(maxsize=512)
def _read(path, stamp):
    # The layout has already opened the audio. Check limits again in case a
    # line was replaced between producing the layout and scrolling it onscreen.
    info = sf.info(path)
    if info.channels not in (1, 2) or info.frames > 6_000_000 or info.duration > 120:
        return None
    peaks = mixdown.peaks(path, BINS, cache=False)["peaks"]
    return [round(255 * min(1, max(abs(a), abs(b)))) for a, b in peaks]


class ChapterWaves:
    def __init__(self, workspace):
        self.workspace = Path(workspace).resolve()
        self.secret = secrets.token_bytes(16)
        self.files = OrderedDict()
        self.lock = threading.Lock()

    def offer(self, layout):
        """Only already validated, playable lines from this workspace can be requested."""
        found = {}
        for line in layout["lines"]:
            if not line.get("audio") or not line.get("path") or line["dur_s"] > 120:
                continue
            try:
                path = (self.workspace / line["path"]).resolve(strict=True)
                if path.suffix.lower() not in AUDIO or not path.is_relative_to(self.workspace) or not path.is_file():
                    continue
                source = path, _stamp(path)
            except (OSError, ValueError, RuntimeError):
                continue
            key = hashlib.blake2s(repr(source).encode(), key=self.secret, digest_size=16).hexdigest()
            line["wave"] = key
            found[key] = source
        with self.lock:
            for key, source in found.items():
                self.files[key] = source
                self.files.move_to_end(key)
            while len(self.files) > MAX_HANDLES:
                self.files.popitem(last=False)
        return layout

    def read(self, ids):
        if not isinstance(ids, list) or len(ids) > MAX_BATCH or not all(isinstance(k, str) and len(k) == 32 for k in ids):
            raise ProjectError("Choose up to 16 chapter waveforms.")
        with self.lock:
            files = {k: self.files[k] for k in ids if k in self.files}
        out = {}
        for key, (path, stamp) in files.items():
            try:
                if path.resolve(strict=True) != path or _stamp(path) != stamp:
                    continue
                values = _read(path, stamp)
                if values and _stamp(path) == stamp:
                    out[key] = values
            except (OSError, ValueError, RuntimeError):
                continue
        return out
