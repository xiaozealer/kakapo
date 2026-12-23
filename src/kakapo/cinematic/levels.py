"""Scene level measurements shared by batch production and interactive auditions."""

import math

import numpy as np
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.reviewer import Review, mastering

from .dsp import RATE

TARGET = -19.0


def dialogue_gain(y, rate, pan, quiet):
    """Level active speech while keeping dynamic contrasts and the original take."""
    peak = float(abs(y).max()) * math.sqrt(1 + abs(pan))
    block = round(.06 * rate)
    power = np.pad(y, ((0, -len(y) % block), (0, 0))).reshape(-1, block, y.shape[1])
    energy = np.mean(power ** 2, axis=(1, 2))
    active = energy[energy > energy.max() * .003]
    target = -22.75 - (2.4 if quiet else 0)
    db = min(target - 10 * math.log10(float(active.mean())), -3.4 - 20 * math.log10(peak))
    return float(np.clip(db, -24, 22))


def master_gain(project, assets, path):
    """A common trim preserves the scene's balance and avoids limiter pumping."""
    draft = mixdown.mix(project, assets, apply_limit=False)
    sf.write(path, draft.audio, RATE, subtype="FLOAT")
    meter = Review("mastering", {})
    mastering.inspect(meter, path)
    stats = meter.evidence.get("loudness")
    if not 0 < draft.peak_before_limit < math.inf:
        raise ProjectError("One of the clips contains invalid audio.")
    room = -2.2 - 20 * math.log10(draft.peak_before_limit)
    if stats:
        adjustment = min(room, -2.2 - stats["true_peak_dbtp"], TARGET - stats["integrated_lufs"])
    else:
        adjustment = min(0, room)
    return round(float(np.clip(adjustment, -24, 5)), 3)
