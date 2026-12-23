"""Units and tunable controls declared on tool fields.

A schema opts into a unit. The model chooses the operation, field, direction and
sign; Studio checks the typed value against the field's bounds. The staged adapter
may show a model the measurements written in a request (hints), converted to the
field's unit, as input only.
"""
from __future__ import annotations

import re
import unicodedata
from enum import Enum
from typing import Annotated

from . import selection


class Unit(Enum):
    SECONDS = "seconds"
    DB = "dB"
    FRACTION = "fraction"
    HZ = "Hz"


Seconds = Annotated[float, Unit.SECONDS]
Control = float
Gain = Annotated[Control, Unit.DB]
TrackLevel = Annotated[float, Unit.DB]
Fraction = Annotated[float, Unit.FRACTION]
Pan = Fraction
Hertz = Annotated[int, Unit.HZ]

_UNITS = (
    (Unit.SECONDS, .001, r"milliseconds?|ms|毫秒"),
    (Unit.SECONDS, 1, r"seconds?|secs?|s|秒钟?"),
    (Unit.SECONDS, 60, r"minutes?|mins?|分钟"),
    (Unit.DB, 1, r"decibels?|db|分贝"),
    (Unit.FRACTION, .01, r"percent|%|百分比"),
    (Unit.HZ, 1000, r"khz|千赫兹?"),
    (Unit.HZ, 1, r"hz|赫兹?"),
)
_QUANTITY = re.compile(r"(?<![\d\.:])(?P<n>[+-]?(?:\d{1,9}(?:\.\d{1,8})?|\.\d{1,8}))\s*(?:"
                       + "|".join(f"(?P<u{i}>{pattern})" for i, (_, _, pattern) in enumerate(_UNITS))
                       + r")(?![a-z])")


def literals(message):
    """Measurements written in a message, outside quoted material. Input for a model, never a check."""
    text = unicodedata.normalize("NFKC", selection.LABEL.sub(" ", message)).casefold().replace("−", "-")
    for match in _QUANTITY.finditer(text):
        unit, scale, _ = _UNITS[int(match.lastgroup[1:])]
        yield unit, round(float(match["n"]) * scale, 10), match[0]


def units(op):
    return {key: item for key, field in op.fields.model_fields.items()
            for item in field.metadata if isinstance(item, Unit)}


def hints(op, message):
    """The chat decoder can copy converted values instead of doing arithmetic."""
    fields = units(op)
    if not fields:
        return {}
    found = {}
    for unit, value, _ in literals(message):
        if unit in fields.values():
            found.setdefault(unit.value, []).append(value)
    return found
