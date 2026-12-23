"""A seekable, in-memory WAV header over a lazily mixed chapter."""
from __future__ import annotations

import re
import struct

import numpy as np
from starlette.responses import Response, StreamingResponse

from kakapo.project.model import ProjectError
from kakapo.reviewer.mix_stream import Timeline


def _interval(value, size):
    """Translate a single HTTP byte range to a half-open interval."""
    if value is None:
        return 0, size
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value.strip(), re.I)
    if not match:
        return None
    left, right = match.groups()
    if left:
        first = int(left)
        stop = min(size, int(right) + 1) if right else size
    else:
        first, stop = max(0, size - int(right or 0)), size
    return (first, stop) if first < stop else None


class Track:
    """The caller supplies a frozen, already audible project for this handle."""

    def __init__(self, project, artifacts, *, selected=None):
        try:
            self._timeline = timeline = Timeline(project, artifacts, selected)
        except (KeyError, OSError, RuntimeError) as exc:
            raise ProjectError("This mix contains missing or unreadable audio.") from exc
        self.duration = timeline.frames / timeline.rate
        self._width = 2 * timeline.channels
        length = self._width * timeline.frames
        if 36 + length >= 2**32:
            raise ProjectError("This mix is too large for a single WAV. Choose a shorter section.")
        # PCM16 has a fixed header. Both lengths are known before any audio is read.
        self._header = struct.pack("<4sI8sIHHIIHH4sI", b"RIFF", 36 + length, b"WAVEfmt ", 16, 1,
                                   timeline.channels, timeline.rate, timeline.rate * self._width,
                                   self._width, 16, b"data", length)
        self._size = len(self._header) + length

    def response(self, byte_range: str | None) -> Response:
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
        interval = _interval(byte_range, self._size)
        if interval is None:
            headers["Content-Range"] = f"bytes */{self._size}"
            return Response(status_code=416, headers=headers)
        if not self._timeline.current():
            return Response(status_code=410, headers=headers)
        start, stop = interval
        headers["Content-Length"] = str(stop - start)
        if byte_range is not None:
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{self._size}"
        status = 206 if byte_range is not None else 200
        if stop <= len(self._header):
            return Response(self._header[start:stop], status, headers, media_type="audio/wav")
        return StreamingResponse(self._bytes(start, stop), status, headers, media_type="audio/wav")

    def _bytes(self, start, stop):
        if start < len(self._header):
            yield self._header[start:]
        start = max(0, start - len(self._header))
        stop -= len(self._header)
        first = start // self._width
        last = (stop + self._width - 1) // self._width
        position = first * self._width
        for block in self._timeline.limited_blocks(start=first, stop=last):
            # Match libsndfile's float-to-PCM16 conversion after the peak limiter.
            data = np.floor(block * 32768).clip(-32768, 32767).astype("<i2").tobytes()
            yield data[max(0, start - position):stop - position]
            position += len(data)
