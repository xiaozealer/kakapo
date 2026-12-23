"""Local, bounded observations of successful inference. Only hashes and elapsed seconds are stored."""
from __future__ import annotations

import hashlib
import json
import math
import platform
import statistics
import threading
from pathlib import Path

from kakapo.runtime.progress import number
from kakapo.storage import read_json, write_json

_LOCK = threading.Lock()


def bucket(item):
    """Group comparable requests by duration, recording length or text size, without recording content."""
    if not isinstance(item, dict):
        return None
    seconds = item.get("duration_s") or item.get("duration")
    if number(seconds) and seconds:
        return ("duration", round(math.log(seconds, 1.25)))
    audio = item.get("audio")
    if isinstance(audio, str) and Path(audio).is_absolute():
        try:
            import soundfile

            if not Path(audio).is_file():
                return None
            seconds = soundfile.info(audio).duration
            if seconds > 0:
                return ("audio", round(math.log(seconds, 1.25)))
        except (ImportError, OSError, RuntimeError, ValueError):
            return None
    text = item.get("text")
    if isinstance(text, str) and text:
        return ("text", round(math.log(len(text), 1.25)))
    return None


class Timings:
    def __init__(self, workspace):
        self.path = Path(workspace) / "work" / "progress-times.json"
        self.machine = (platform.system(), platform.machine(), platform.node())

    def key(self, model, op, items, options, cold):
        if not items or len(items) > 32:
            return None
        sizes = [bucket(i) for i in items]
        if None in sizes:
            return None
        data = json.dumps([self.machine, model, op, sizes, options, cold], sort_keys=True, default=str)
        return hashlib.sha256(data.encode()).hexdigest()

    def _read(self):
        try:
            data = read_json(self.path, {})
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def expected(self, key):
        if not key:
            return None
        samples = self._read().get(key)
        if not isinstance(samples, list) or len(samples) < 3 or not all(number(s) and 0 < s < 86400 for s in samples):
            return None
        median = statistics.median(samples)
        if median >= 1 and sum(abs(s - median) <= median * .35 for s in samples) >= len(samples) * .75:
            return median
        return None

    def record(self, key, elapsed):
        if not key or not number(elapsed) or not .001 <= elapsed < 86400:
            return
        with _LOCK:
            data = self._read()
            samples = data.pop(key, [])
            series = [s for s in samples if number(s) and 0 < s < 86400] if isinstance(samples, list) else []
            data[key] = series[-8:] + [round(elapsed, 3)]
            try:
                write_json(self.path, dict(list(data.items())[-256:]), sync=False)
            except (OSError, ValueError):
                pass  # A read-only workspace must never break inference.
