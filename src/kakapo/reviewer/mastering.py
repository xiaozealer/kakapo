"""Measure an exported mix locally. No normalization, resampling on disk or playback."""

from __future__ import annotations

import math
import re
import subprocess
from collections import deque
from pathlib import Path
from threading import Thread

from kakapo.project import mixdown

from .report import Review


def bus(review, peak, project):
    """Peak reduction is a lower bound. The limiter can dip further around adjacent peaks."""
    level = 20 * math.log10(peak.amplitude) if peak.amplitude else None
    reduction = max(0.0, 20 * math.log10(peak.amplitude / mixdown.CEILING)) if peak.amplitude else 0.0
    review.checked("mix", dict(peak_before_limit=peak.amplitude, peak_before_limit_db=level,
                               minimum_reduction_db=reduction, channels=project.channels))
    # Ordinary transient limiting is expected. A gain cut of at least half
    # the original amplitude deserves a listen even when true peak is safe.
    if reduction >= 6:
        review.uncertain["mix"] = "listen_in_context"
        review.flag("heavy_limiting", "mix", "The limiter reduced a loud peak. Listen for pumping or distortion.",
                    at=peak.frame / project.sample_rate, minimum_reduction_db=reduction)


def _summary(path):
    # Verbose frame logs are suppressed. Keep only the final summary, even if
    # malformed inputs generate pages of warnings or carry large metadata.
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror",
        "-protocol_whitelist", "file", "-format_whitelist", "wav,aiff,flac,ogg,mp3,aac,mov,matroska,caf,wavpack",
        "-threads", "1", "-i", str(path), "-map", "0:a:0", "-filter_threads", "1",
        "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-",
    ]
    tail = deque(maxlen=2)
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
        reader = Thread(target=tail.extend, args=(iter(lambda: process.stderr.read(4096), b""),), daemon=True)
        reader.start()
        try:
            process.wait(timeout=180)
        finally:
            if process.poll() is None:
                process.kill()
            reader.join()
        if process.returncode:
            return None
    return b"".join(tail).rpartition(b"Summary:")[2].decode("utf-8", errors="replace")


def _metric(text, name, unit):
    match = re.search(rf"^\s*{name}:\s+([-+.\d]+) {unit}\s*$", text, re.MULTILINE)
    if match and math.isfinite(value := float(match[1])):
        return value
    return None


def inspect(review: Review, path, target_lufs: float | None = None):
    """Check true peak on every mix, and integrated level only against a requested target."""
    try:
        source = Path(path).absolute()
        if not source.is_file():
            return review.require("loudness", "file_unavailable")
        summary = _summary(source)
        if not summary:
            return review.require("loudness", "measurement_failed")
        integrated = _metric(summary, "I", "LUFS")
        loudness_range = _metric(summary, "LRA", "LU")
        peak = _metric(summary, "Peak", "dBFS")
    except FileNotFoundError:
        return review.require("loudness", "ffmpeg_unavailable")
    except subprocess.TimeoutExpired:
        return review.require("loudness", "measurement_timeout")
    except (OSError, ValueError, TypeError):
        return review.require("loudness", "measurement_failed")

    # The R128 filter reports the absolute gate if it has no valid 400 ms block.
    if integrated is not None and integrated <= -70:
        return review.require("loudness", "too_short_or_quiet")
    if None in (integrated, loudness_range, peak):
        return review.require("loudness", "measurement_failed")
    review.checked("loudness", dict(integrated_lufs=integrated, range_lu=loudness_range, true_peak_dbtp=peak))
    if peak >= 0:
        review.flag("true_peak", "loudness", "Lower the output level to leave room for peaks.",
                    action="repair", true_peak_dbtp=peak)
    if target_lufs is not None and abs(integrated - target_lufs) > 1:
        review.flag("loudness_target", "loudness", "Adjust the mix to the requested loudness and check the peaks again.",
                    action="repair", integrated_lufs=integrated, target_lufs=target_lufs)
