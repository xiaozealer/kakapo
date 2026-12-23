"""Progress is scoped to the named stage. The legacy request fraction is never evidence of measured work."""
from __future__ import annotations

import math
import time


def number(value):
    return type(value) in (float, int) and 0 <= value < math.inf


def snapshot(stage, *, completed=None, total=None, unit=None, elapsed_seconds=None, estimated_remaining_seconds=None, bytes_per_second=None):
    """Only a valid numerator and denominator in the same unit can drive a measured bar."""
    out = {"stage": stage or "", "source": "unknown"}
    if number(elapsed_seconds):
        out["elapsed_seconds"] = round(elapsed_seconds, 2)
    if number(completed) and isinstance(unit, str) and unit:
        out.update(completed=completed, unit=unit)
        if number(total) and total > 0 and completed <= total:
            out.update(source="measured", total=total, fraction=completed / total)
    if unit == "bytes" and number(bytes_per_second) and bytes_per_second > 0:
        out["bytes_per_second"] = bytes_per_second
    if number(estimated_remaining_seconds):
        out["estimated_remaining_seconds"] = round(estimated_remaining_seconds, 1)
    return out


def current(live, now=None):
    """A late estimate expires, rather than parking the bar at 95% or announcing success."""
    now = time.time() if now is None else now
    elapsed = max(0, now - live.get("started", now))
    work = live.get("work") or {}
    out = snapshot(live.get("stage"), completed=work.get("completed"), total=work.get("total"), unit=work.get("unit"), elapsed_seconds=elapsed)
    expected = live.get("expected_s")
    if out["source"] == "unknown" and not work and number(expected) and expected > elapsed:
        out.update(source="estimated", fraction=elapsed / expected, estimated_remaining_seconds=round(expected - elapsed, 1))
    return out
