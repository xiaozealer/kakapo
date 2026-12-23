"""Optional local coefficients for the procedural speech checks. Loaded once at startup.

Only the process owner supplies the location. Project files, plugins and review
requests cannot choose or replace a calibration. A partial fit cannot silently
change one side of a comparison.
"""

from __future__ import annotations

import json
import math
import os
import warnings
from pathlib import Path

SCHEMA = "kakapo.review-calibration/1"
_FEATURES = {"click": 7, "hidden_clipping": 8, "click_fallback": 11, "whisper": 4, "identity": 4}


def parse(bundle):
    if not isinstance(bundle, dict) or set(bundle) != {"schema", "models"} or bundle["schema"] != SCHEMA:
        raise ValueError("Unknown Reviewer calibration.")
    values = bundle["models"]
    if not isinstance(values, dict) or values.keys() != _FEATURES.keys():
        raise ValueError("Incomplete Reviewer calibration.")
    result = {}
    for name, size in _FEATURES.items():
        row = values[name]
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[1], list) or len(row[1]) != size:
            raise ValueError(f"Invalid {name} fit dimensions.")
        bias, weights, threshold = row
        if not all(type(x) in (int, float) and -1000 <= x <= 1000 and math.isfinite(x) for x in [bias, *weights, threshold]):
            raise ValueError(f"Invalid {name} fit values.")
        result[name] = bias, tuple(weights), threshold
    return result


def _load(filename):
    if not filename:
        return {}
    try:
        path = Path(filename)
        if path.is_absolute() and path.is_file():
            with path.open("rb") as f:
                raw = f.read(16385)
            if len(raw) <= 16384:
                return parse(json.loads(raw))
    except (OSError, ValueError, RecursionError):
        pass
    warnings.warn("Reviewer calibration unavailable or invalid. Using signal checks.", RuntimeWarning, stacklevel=2)
    return {}


_configured = _load(os.environ.get("KAKAPO_REVIEW_CALIBRATION"))


def model(name):
    """Return a checked (intercept, coefficients, cutoff) tuple, or None for the signal-only mode."""
    if name not in _FEATURES:
        raise KeyError(name)
    return _configured.get(name)
