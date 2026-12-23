"""Turn a spotting plan into native, independently editable timeline clips."""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import asdict
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.model import Clip, ProjectError, Track, resolve
from kakapo.reviewer import Review, masking, mastering, music_break, timeline

from . import foley, music
from .dsp import RATE, fade, frames, pressure, ramp
from .plan import plan

MAX_DURATION = 120
MAX_LINES = 32
OP = "scene_score"
SYNTH = "Kakapo · original procedural sound"
INSTRUMENTS = "VSCO 2 Community Edition · Versilian Studios and Ivy Audio · CC0 / FreePats Upright Piano KW · CC0"


def _gate(size, breaks, layer, *, solo=None):
    """Mute only the requested backing layers, including preceding ring-out."""
    control = np.ones(size, dtype=np.float32)
    for br in breaks:
        # Isolating one gesture must also remove the ringing tail of an
        # earlier effect, even when the two clips use the same instrument.
        other = layer == "effects" and br.get("effect") and (br["line"], br["effect"]) != solo
        if layer not in br["muted"] and not other:
            continue
        a, b = frames(br["start_s"]), frames(br["end_s"])
        control[a:b] = 0
        before = min(a, frames(.28))
        after = min(size - b, frames(.38))
        control[a - before:a] *= ramp(before)[::-1]
        control[b:b + after] *= ramp(after)
    return control


def _place(spot, line, dialogue):
    """Only nudge estimated cues. Look for a nearby trough at the end of a syllable."""
    at = frames(spot.at_s)
    if spot.source == "aligned":
        return at
    width = frames(.06)
    width_s = .09 if any("\u4e00" <= c <= "\u9fff" for c in line.text) else .22
    options = range(max(frames(line.start_s), at - frames(width_s)), min(frames(line.end_s), at + frames(width_s)), frames(.02))
    # Compare relative energy so the chapter's final master trim cannot
    # move an estimated cue when the project is reopened for a new preview.
    energy = {i: float(np.mean(dialogue[i:i + width] ** 2)) for i in options}
    loudest = max(max(energy.values(), default=0.), 1e-12)
    return min(energy, key=lambda i: round(energy[i] / loudest, 6) + .08 * abs(i - at) / frames(.1), default=at)


def _underscoring(sidechain, cues):
    """Make room for the story's actual signal instead of turning up a prop."""
    reduction = np.zeros_like(sidechain)
    for cue, at in cues:
        duration, db = {"bell": (1.74, 9), "whistle": (1.64, 8), "thunder": (1.88, 5),
                        "clock": (2.1, 5), "keys": (.58, 4)}.get(cue.effect, (0, 0))
        if db:
            start, stop = max(0, at - frames(.06)), min(len(sidechain), at + frames(duration))
            before, after = min(start, frames(.4)), min(len(sidechain) - stop, frames(.82))
            region = reduction[start - before:stop + after]
            curve = np.r_[ramp(before), np.ones(stop - start, np.float32), ramp(after)[::-1]]
            np.maximum(region, curve * db, out=region)
    return sidechain + reduction


def protect(project, artifacts, info):
    """One pass on actual speech-band conflicts. Leave all other passages alone."""
    draft = Review("drama", {})
    masking.inspect(draft, project, artifacts)
    repairs = []
    times = resolve(project, lambda key: artifacts.record(key)["dur"])
    size = frames(max(s + d for s, d in times.values()))
    curve = np.ones(size, np.float32)
    for issue in draft.findings:
        if issue["code"] != "masked_dialogue":
            continue
        start, end = frames(issue["at_s"]), frames(issue["end_s"])
        db = min(18, masking.MARGIN_DB + 1.5 - issue["evidence"]["sustained_margin_db"])
        depth = 1 - 10 ** (-db / 20)
        before, after = min(start, frames(.47)), min(size - end, frames(.57))
        gain = 1 - depth * np.r_[ramp(before), np.ones(end - start, np.float32), ramp(after)[::-1]]
        window = curve[start - before:end + after]
        np.minimum(window, gain, out=window)
        repairs.append(dict(start_s=start / RATE, end_s=end / RATE, reduction_db=round(db, 2)))
    if repairs:
        for tid in info["layers"]:
            for cid in project.track(tid).clips:
                clip = project.clip(cid)
                rec = artifacts.record(clip.take)
                start = frames(times[cid][0])
                segment = curve[start:start + frames(times[cid][1])]
                if segment.min() < 1:
                    data, _ = sf.read(artifacts.path(clip.take), dtype="float32", always_2d=True)
                    clip.takes = [_put(artifacts, data * segment[:, None], clip.name, rec["args"])]
    info["ducking"] = repairs


def _put(artifacts, sound, name, args):
    with tempfile.TemporaryDirectory(prefix="scene-layer-") as tmp:
        path = Path(tmp) / "layer.wav"
        sf.write(path, sound, RATE, subtype="PCM_24")
        return artifacts.put(path, name=name + ".wav", origin="made", op=OP, args=args, move=True)


def arrange(project, artifacts, lines, *, mood, setting, chapter, instruments=None, tail_s=0, resolved=(), performance=None,
            layers=("ambience", "effects", "music"), highlights=None, occupied_effects=()):
    """The caller supplies an isolated project with just the dialogue playing."""
    if not 1 <= len(lines) <= MAX_LINES or project.channels != 2 or project.sample_rate != RATE:
        raise ProjectError("Choose a short stereo scene at 44.1 kHz with up to 32 lines.")
    dry = mixdown.mix(project, artifacts, apply_limit=False).audio
    if not len(dry) or len(dry) > MAX_DURATION * RATE or not np.isfinite(dry).all() or np.abs(dry).max() < 1e-5:
        raise ProjectError("Choose an audible scene of at most two minutes.")
    if tail_s:
        dry = np.pad(dry, ((0, frames(tail_s)), (0, 0)))
    size = len(dry)
    events = plan(lines, size / RATE, mood, setting, resolved=resolved)
    if len(events.effects) > MAX_LINES:
        raise ProjectError("Reduce the number of sound cues.")
    rows = {r.id: r for r in lines}
    sidechain = pressure(dry)
    cues = [(spot, _place(spot, rows[spot.line], dry)) for spot in events.effects if "effects" in layers]
    backing = _underscoring(sidechain, cues)
    effects_gate = _gate(size, events.breaks, "effects")
    solos = {(br["line"], br["effect"]): br["end_s"] for br in events.breaks if br.get("effect")}
    tracks = {}
    info = dict(mood=mood, setting=setting, music=[], effects=[], breaks=events.breaks, rain=events.rain)

    def add(layer, name, start, sound, source, *, credit=SYNTH):
        if np.max(abs(sound), initial=0) < 1e-7:
            return None
        if not np.isfinite(sound).all() or np.abs(sound).max() >= 1:
            raise ProjectError("The score produced an invalid peak.")
        if layer not in tracks:
            kind = "music" if layer == "music" else "effects"
            track = Track(project.next_track_id(), layer.capitalize(), kind, "anchored")
            track.extra["layer"] = layer
            project.tracks.append(track)
            tracks[layer] = track
        track = tracks[layer]
        seconds = start / RATE
        placement = dict(start_s=seconds, anchor=source.id, offset_s=seconds - source.start_s)
        args = dict(credit=credit, training_allowed=False, layer=layer, cue=name)
        # An independent score contains no speech or voice embedding.
        key = _put(artifacts, sound, name, args)
        clip = Clip(project.next_clip_id(), track.id, name=name, placement=placement, takes=[key])
        project.clips[clip.id] = clip
        track.clips.append(clip.id)
        return clip.id

    for part in events.music:
        if "music" not in layers or (highlights is not None and part.line not in highlights):
            continue
        start = frames(part.start_s)
        tone = music.play(part, chapter, instruments, performance=performance)
        tone *= (10 ** (-backing[start:start + len(tone)] / 20))[:, None]
        cid = add("music", part.mood.capitalize(), start, tone, rows[part.line], credit=INSTRUMENTS if instruments else SYNTH)
        if cid:
            info["music"].append(dict(clip=cid, **asdict(part)))

    if "ambience" in layers:
        air = foley.ambience(events, size, chapter * 1021)
        air *= (_gate(size, events.breaks, "ambience") * 10 ** (-sidechain * .6 / 20))[:, None]
        add("ambience", "Rain" if events.rain else setting.capitalize(), 0, air, lines[0])

    for i, (spot, start) in enumerate(cues):
        line = rows[spot.line]
        key = (spot.line, spot.effect)
        sustain = max(0., solos.get(key, 0.) - start / RATE)
        sound, hits = foley.effect(spot, line, seed=chapter * 4021 + i, dialogue=dry[start:frames(line.end_s + .22)], sustain=sustain)
        sound = sound[:size - start]
        end = start + len(sound)
        if any(start < frames(b) and end > frames(a) for a, b in occupied_effects):
            info["overlaps"] = info.get("overlaps", 0) + 1
            continue
        gate = _gate(size, events.breaks, "effects", solo=key) if key in solos else effects_gate
        sound *= (gate[start:end] * 10 ** (-sidechain[start:end] * .63 / 20))[:, None]
        cid = add("effects", spot.effect.capitalize(), start, fade(sound, .001, .055), line)
        if not cid:
            continue
        heard = [start / RATE + h for h in hits if frames(h) < len(sound) and gate[start + frames(h)] > 0]
        info["effects"].append(dict(clip=cid, start_s=start / RATE, hits_s=heard, **asdict(spot)))
    info["layers"] = [track.id for track in tracks.values()]
    return info


def _sync(review, project, artifacts, info, times):
    """Report acoustic onsets on the saved assets. Text estimates remain uncertain."""
    hits = []
    for spot in info["effects"]:
        cid = spot["clip"]
        if not cid:
            review.require("sync", "cue_in_silence")
            continue
        path = artifacts.path(project.clip(cid).take)
        x, rate = sf.read(path, dtype="float32", always_2d=True)
        amplitude = np.max(np.abs(x), axis=1)
        # A cue is audible when its energy has come within 26 dB of its maximum.
        at = times[cid][0] + int(np.argmax(amplitude >= amplitude.max() * .05)) / rate
        delta = at - spot["at_s"]
        hits.append(dict(clip=cid, cue=spot["effect"], onset_s=at, delta_s=delta, source=spot["source"]))
        if spot["source"] != "aligned":
            review.uncertain["sync"] = "estimated_word_position"
        elif abs(delta) > .08:
            review.flag("off_cue", "sync", "Check the effect against the aligned action.", at=at, clip=cid, delta_s=delta)
    if len(hits) == len(info["effects"]):
        review.checked("sync", hits)


def review_mix(project, artifacts, info, export, *, target=None):
    """Check the exact timeline and the export heard by the listener."""
    review = Review("drama", dict(project=project.id, mix=True))
    review.uncertain.update(scene="listen_in_context", acting="listen_in_context", spatial_continuity="listen_in_context")
    times = resolve(project, lambda key: artifacts.record(key)["dur"])
    mastering.inspect(review, export, target)
    timeline.stereo(review, export, None)
    masking.inspect(review, project, artifacts)
    _sync(review, project, artifacts, info, times)
    measurements = []
    for br in info["breaks"]:
        if "music" not in br["muted"]:
            continue
        check = Review("drama", {})
        music_break.inspect(check, project, artifacts, times, br["line"])
        review.findings.extend(check.findings)
        review.missing.update(check.missing)
        measurements.append(check.evidence.get("music_break"))
    review.checked("breaks", measurements)
    review.checked("duration", dict(seconds=sf.info(export).duration))
    return review.result()


def audio_digest(audio):
    return hashlib.sha256(np.ascontiguousarray(audio, dtype="<f4").tobytes()).hexdigest()
