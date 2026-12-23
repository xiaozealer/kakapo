"""Level a backing sound against the speech it plays under, by measurement.

One rule for every backing layer, whatever produced it: measure the speech,
measure the sound, and set the clip level so the sound sits a chosen distance
below the speech. The caller or the model chooses the distance. Nothing here
knows what kind of sound it is, and no source file is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

import numpy as np
import soundfile as sf

# The distance used when nobody chose one.
UNDER_DB = 17.
# The range a caller may choose from.
NEAREST_DB, FARTHEST_DB = 0., 40.
# A layer measured farther under the speech than this is reported as hard to hear.
FAINT_DB = 30.
# Clip levels the timeline accepts.
LOWEST_GAIN_DB, HIGHEST_GAIN_DB = -60., 24.
SILENT_DB = -75.
MEASURED_SECONDS = 60
MEASURED_CLIPS = 6


def active(samples):
    """The level of the louder moments, in dB. Pauses and tails do not pull it down."""
    x = np.asarray(samples).reshape(-1)
    if not len(x):
        return -100.
    window = min(len(x), 4096)
    windows = x[:len(x) // window * window].reshape(-1, window)
    return float(10 * np.log10(1e-10 + np.percentile((windows * windows).mean(axis=1), 90)))


def source(store, clip):
    """The level of a clip's own recording, before its clip level."""
    with sf.SoundFile(store.recording_path(clip.take)) as file:
        return active(file.read(min(len(file), file.samplerate * MEASURED_SECONDS), dtype="float32"))


def speech(store, project, clip):
    """The level of the speech heard while this clip plays, or None when nobody speaks there."""
    from . import mix

    at, seconds = store.times(project)[clip.id]
    heard = mix._dialogue(project, store.artifacts, clip.id, at, min(seconds, MEASURED_SECONDS))
    return None if heard is None else active(heard)


def gain(sound_db, speech_db, under_db=UNDER_DB):
    """The clip level that puts a sound `under_db` below the speech."""
    return float(np.clip(speech_db - under_db - sound_db, LOWEST_GAIN_DB, HIGHEST_GAIN_DB))


@dataclass(frozen=True)
class Measurement:
    """The audio stays fixed across level edits. Only the shared clip gain changes."""

    clip_id: str
    raw_under_db: float
    samples: int

    def reading(self, project):
        level = project.clip(self.clip_id).gain_db
        under = round(self.raw_under_db - level, 1)
        return dict(under_db=under, gain_db=level, sampled_clips=self.samples, faint=under > FAINT_DB)


def settle(store, project, clips, under_db=UNDER_DB, *, verify=None):
    """Give one group of new clips a single level against the measured speech.

    One level for the group keeps the differences between its clips, so a quiet
    moment stays quieter than a loud one and neighbouring clips do not step.
    Save the pre-gain measurement for later previews. Spread the sample
    across the entire layer, including the last clip. If none overlap
    speech, try the remaining clips until a usable reference is found.
    """
    clips = list(clips)
    count = min(len(clips), MEASURED_CLIPS)
    indices = np.linspace(0, len(clips) - 1, count).round().astype(int).tolist()
    sampled = set(indices)
    pairs = []
    for i in indices + [j for j in range(len(clips)) if j not in sampled]:
        if i not in sampled and pairs:
            break
        if verify:
            verify()
        clip = clips[i]
        sound_db = source(store, clip)
        speech_db = speech(store, project, clip) if sound_db > SILENT_DB else None
        if speech_db is not None and speech_db > SILENT_DB:
            pairs.append((sound_db, speech_db))
    if not pairs:
        return None
    sound_db, speech_db = median(p[0] for p in pairs), median(p[1] for p in pairs)
    level = round(gain(sound_db, speech_db, under_db), 1)
    for clip in clips:
        clip.gain_db = level
    return Measurement(clips[0].id, speech_db - sound_db, len(pairs))
