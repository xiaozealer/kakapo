"""Advisory cast evidence from local CAM++ similarities. No names or vectors retained."""

from __future__ import annotations

import math
from itertools import islice

from . import calibration

_FIT = calibration.model("identity")
MODEL_ID = "kakapo.cast-evidence-v1" if _FIT else "kakapo.cast-margin-v1"
EMBEDDER = "funasr.paraformer-zh"
DIMENSION = 192


def _clear_lead(best, gap, count, whisper):
    if _FIT is None:
        # A whispered line needs a wider lead. Do not treat the closest
        # reference as a reliable identification when the voice is absent.
        return (best >= .60 and gap >= .20) if whisper else (best >= .70 and gap >= .10)
    bias, weights, cutoff = _FIT
    x = (best, gap, math.log(count), int(whisper))
    return gap >= .05 and bias + sum(w * v for w, v in zip(weights, x, strict=True)) > cutoff


def describe(similarity, competitors, *, whisper=False):
    """Describe how clearly one of 2–9 references leads. Missing inputs yield no evidence.

    'supported' means the assigned reference leads. 'rival' means another
    reference leads. Neither proves identity. Never let a score recast a
    voice, clear a warning or settle a listening choice.
    """
    if competitors is None or type(whisper) is not bool:
        return None
    try:
        cast = [similarity, *islice(competitors, 9)]
    except TypeError:
        return None
    if not 2 <= len(cast) <= 9 or any(type(v) not in (float, int) or not -1.000001 <= v <= 1.000001 for v in cast):
        return None
    cast = [min(1.0, max(-1.0, x)) for x in cast]
    assigned, other = cast[0], max(cast[1:])
    best, second = sorted(cast, reverse=True)[:2]
    gap = best - second
    state = "uncertain"
    if _clear_lead(best, gap, len(cast), whisper):
        state = "supported" if assigned > other else "rival"
    return dict(state=state, primary=assigned, alternative=other, margin=assigned - other, voices=len(cast), whisper=whisper)
