"""Layer helpers shared by the mix tools: background loops and dialogue under a layer."""
from __future__ import annotations

import numpy as np
import soundfile as sf

from kakapo.cinematic.dsp import RATE
from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.reviewer import mix_stream

from .preview import audible, overlapping_dialogue, wav


def _dialogue(project, assets, cid, at, seconds):
    project = audible(project)
    times = mix_stream.placements(project, assets)
    ids = overlapping_dialogue(project, times, cid)
    if not ids:
        return None
    stream = mix_stream.Timeline(project, assets, ids, times=times)
    start, size = round(at * stream.rate), round(seconds * stream.rate)
    data = np.concatenate(list(stream.blocks(start=start, stop=start + size)))
    return mixdown.resample(mixdown.to_channels(data, 2), stream.rate, RATE)


def _repeat(audio, frames, sr):
    if len(audio) < sr / 10 or len(audio) >= frames or frames / len(audio) > 512:
        raise ProjectError("Choose a shorter, audible loop source and a longer scene.")
    cross = min(round(sr * .055), len(audio) // 5)
    weights = np.linspace(0, 1, cross, dtype=np.float32)[:, None]
    data = np.empty((frames, audio.shape[1]), np.float32)
    data[:len(audio)] = audio
    offset = len(audio)
    while offset < frames:
        data[offset - cross:offset] = data[offset - cross:offset] * (1 - weights) + audio[:cross] * weights
        span = min(len(audio) - cross, frames - offset)
        data[offset:offset + span] = audio[cross:cross + span]
        offset += span
    return mixdown.fade_out(data, sr, .04)


def loop_source(store, clip, seconds):
    """Fit the bed to the passage, not to the project end. Retain the original take and licence."""
    source = clip.take
    parent = store.artifacts.record(source)
    audio, rate = sf.read(store.recording_path(source), dtype="float32", always_2d=True)
    repeated = _repeat(audio, round(seconds * rate), rate)
    args = dict(seconds=seconds, training_allowed=False)
    if credit := parent.get("args", {}).get("credit"):
        args["credit"] = credit
    key = store.artifacts.put_bytes(wav(repeated, rate), "wav", name=clip.name, origin="made", op="loop",
                                    inputs=[source], args=args, licence=parent["licence"])
    record = store.artifacts.record(key)
    if (record.get("origin") != "made" or record.get("op") != "loop" or record.get("inputs") != [source]
            or record.get("licence") != parent["licence"] or record.get("args") != args):
        raise ProjectError("The loop no longer matches the approved recording.")
    clip.takes.append(key)
    clip.chosen = len(clip.takes) - 1
