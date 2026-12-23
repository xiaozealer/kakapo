"""Sample-based clip edits in the project timeline. Original takes remain immutable."""
from __future__ import annotations

import math
import secrets
import tempfile
from copy import deepcopy
from pathlib import Path

import soundfile as sf
from fastapi import HTTPException

from kakapo import book_project, budgets
from kakapo.project import mixdown
from kakapo.project.model import Clip, ProjectError, Track, anchor_of
from kakapo.project.store import LOCKED, _available_name, _gain, hidden, hidden_last, start_time
from kakapo.studio.timeline_plan import revision


def _selection(project, ids):
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids) or len(set(ids)) != len(ids):
        raise ProjectError("Choose distinct clips on one track.")
    clips = [project.clip(cid) for cid in ids]
    track = project.track(clips[0].track)
    if hidden(track) or track.extra.get(LOCKED) or track is book_project.narration_track(project):
        raise ProjectError("Choose an unlocked timeline track.")
    for c in clips:
        if c.track != track.id or c.id not in track.clips or c.extra.get(LOCKED) or c.kind == "video" or not c.take:
            raise ProjectError("Choose playable audio clips on the same unlocked track.")
    return track, clips


def _playable_timeline(store, project, track, clips):
    if track.layout != "anchored":
        raise ProjectError("Choose an unlocked timeline track.")
    for c in clips:
        if c.status != "ok":
            raise ProjectError("Choose playable audio clips on the same unlocked track.")
        try:
            if not store.recording_path(c.take).is_file():
                raise ProjectError("The selected recording is unavailable.")
        except KeyError:
            raise ProjectError("The selected recording is unavailable.") from None
    times = store.times(project)
    if any(times[c.id][1] <= 0 for c in clips):
        raise ProjectError("The clip has no playable audio.")
    return sorted(clips, key=lambda c: times[c.id][0]), times


def _split(store, project, track, c, times, at):
    start, length = times[c.id]
    if type(at) not in (float, int) or not start < at < start + length:
        raise ProjectError("Place the playhead inside the clip.")
    rate = sf.info(store.recording_path(c.take)).samplerate
    left = c.trim.get("start_s") or 0
    point = round((left + at - start) * rate) / rate
    if round(point * rate) <= round(left * rate) or round(point * rate) >= round((left + length) * rate):
        raise ProjectError("Place the playhead inside the clip.")
    if left + length - point < (c.trim.get("fade_out_s") or 0):
        raise ProjectError("Split before the final fade.")
    right = deepcopy(c)
    right.id = project.next_clip_id()
    right.name = _available_name(c.name or track.name, (other.name for other in project.clips.values()))
    right.placement = {"start_s": start + (point - left)}
    right.trim["start_s"] = c.trim["end_s"] = point
    c.trim.pop("fade_out_s", None)
    project.clips[right.id] = right
    track.clips.insert(track.clips.index(c.id) + 1, right.id)
    return right.id


def _merge(store, project, track, clips, times):
    ids = {c.id for c in clips}
    if any(anchor_of(c) in ids for c in project.clips.values()):
        raise ProjectError("Another clip is attached to this selection.")
    muted = {c.mute for c in clips}
    if len(muted) > 1:
        raise ProjectError("Mute or unmute all the selected clips before merging them.")
    first = clips[0]
    start = times[first.id][0]
    # Rejoin an unchanged split without resampling or losing alternative takes.
    if all(a.takes == b.takes and a.chosen == b.chosen and a.gain_db == b.gain_db and a.pan == b.pan
           and a.kind == b.kind and a.payload == b.payload and a.checks == b.checks and a.extra == b.extra and a.mute == b.mute
           and not a.trim.get("fade_out_s") and a.trim.get("end_s") == b.trim.get("start_s")
           and abs(sum(times[a.id]) - times[b.id][0]) < 0.5 / project.sample_rate for a, b in zip(clips, clips[1:])):
        first.trim = dict(clips[-1].trim, start_s=first.trim.get("start_s", 0))
    else:
        # Mix a local time span. Keep mute, solo, track gain and the master limiter live in the original project.
        part = deepcopy(project)
        lane = part.track(track.id)
        lane.mute, lane.solo, lane.gain_db = False, False, 0
        lane.clips = [cid for cid in track.clips if cid in ids]
        part.tracks = [lane]
        part.clips = {cid: part.clip(cid) for cid in lane.clips}
        for c in part.clips.values():
            c.mute = False  # muted clips merge into one muted clip that still holds their audio
            # Round in project coordinates so an off-grid selection cannot shift a clip by a frame.
            rate = project.sample_rate
            c.placement = {"start_s": (round(times[c.id][0] * rate) - round(start * rate)) / rate}
        frames = math.ceil(max(sum(times[c.id]) - start for c in clips) * project.sample_rate)
        budgets.require_disk(frames * project.channels * 4, store.artifacts.root)
        mix = mixdown.mix(part, store.artifacts, apply_limit=False)
        inputs = [c.take for c in clips]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "merged.wav"
            sf.write(path, mix.audio, mix.sample_rate, subtype="FLOAT")
            key = store.artifacts.put(path, name="Merged audio.wav", origin="made", op="merge", inputs=inputs, move=True)
        if store.artifacts.record(key).get("inputs") != inputs:
            raise ProjectError("This recording already exists with different source information.")
        project.clips[first.id] = Clip(first.id, track.id, name=first.name, takes=[key], placement={"start_s": start},
                                       mute=first.mute)
    for c in clips[1:]:
        del project.clips[c.id]
        track.clips.remove(c.id)
    return first.id


def _lane(project, track):
    """A track clips can be moved onto or off without changing anything else's timing."""
    if (hidden(track) or track.extra.get(LOCKED) or track is book_project.narration_track(project)
            or track.layout != "anchored"):
        raise ProjectError("Choose an unlocked timeline track.")
    return track


def _new_lane(project, after, name, like):
    """An anchored track named after its clips, placed right below `after`, with the controls of `like`."""
    lane = Track(project.next_track_id(), name=_available_name(name, (t.name for t in project.tracks)),
                 kind=like.kind, layout="anchored", gain_db=like.gain_db, mute=like.mute, solo=like.solo)
    project.tracks.insert(project.tracks.index(after) + 1, lane)
    hidden_last(project)
    return lane


def _relocate(track, dst, ids):
    """Move clip IDs between anchored tracks, keeping their order. Placements stay exactly as they are."""
    for cid in [cid for cid in track.clips if cid in ids]:
        track.clips.remove(cid)
        dst.clips.append(cid)


def _move(store, project, track, clips, body):
    if "track" not in body:
        raise ProjectError("Choose a track, or none to make a new one.")
    _lane(project, track)
    target, at = body.get("track"), body.get("start_s")
    if target is not None and not isinstance(target, str):
        raise ProjectError("Choose a track, or none to make a new one.")
    dst = _lane(project, project.track(target)) if target is not None else None
    if dst is track and at is None:
        raise ProjectError("The clips are already on this track.")
    times = store.times(project)
    if at is not None:
        if type(at) not in (float, int):
            raise ProjectError("A start time must be a number of seconds.")
        first = min(times[c.id][0] for c in clips)
        rate = project.sample_rate
        # Shift in whole project samples so clips moved together keep their spacing exactly.
        shift = round(start_time(at) * rate) - round(first * rate)
        starts = {c.id: start_time((round(times[c.id][0] * rate) + shift) / rate) for c in clips}
        for c in clips:
            c.placement = {"start_s": starts[c.id]}
    if dst is None:
        first = min(clips, key=lambda c: (times[c.id][0], track.clips.index(c.id)))
        dst = _new_lane(project, track, first.name or track.name, track)
    if dst is not track:
        for c in clips:
            c.track = dst.id
        _relocate(track, dst, {c.id for c in clips})
    return clips[0].id


def _families(project, track, times):
    """Clips that play one recording (split parts share takes) in track order, earliest first."""
    parent = {}

    def root(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner = {}
    for cid in track.clips:
        for key in project.clips[cid].takes:
            if key in owner:
                parent[root(cid)] = root(owner[key])
            owner.setdefault(key, cid)
    groups = {}
    for cid in track.clips:
        groups.setdefault(root(cid), []).append(cid)
    return sorted(groups.values(), key=lambda g: min((times[c][0], track.clips.index(c)) for c in g))


def _unstack(store, project, track, clips):
    _lane(project, track)
    if any(project.clips[cid].extra.get(LOCKED) for cid in track.clips):
        raise ProjectError("Unlock every clip on this track before unstacking it.")
    times = store.times(project)
    eps = 0.5 / project.sample_rate
    lanes = []  # [[clip ids]] in the order the tracks appear
    for family in _families(project, track, times):
        own = []  # lanes of this recording; parts that overlap each other cannot share one
        for cid in sorted(family, key=lambda c: (times[c][0], track.clips.index(c))):
            start = times[cid][0]
            lane = next((x for x in own if all(sum(times[o]) <= start + eps for o in x)), None)
            if lane is None:
                lane = []
                own.append(lane)
            lane.append(cid)
        lanes += own
    if len(lanes) < 2:
        raise ProjectError("This track has only one recording to unstack.")
    # The original track keeps its id, name and controls with the first recording; the rest go right below it.
    last = track
    for ids in lanes[1:]:
        name = project.clips[min(ids, key=track.clips.index)].name or track.name
        last = _new_lane(project, last, name, track)
        for cid in ids:
            project.clips[cid].track = last.id
        _relocate(track, last, set(ids))
    return clips[0].id


def _clip_mute(clips, mute):
    if type(mute) is not bool:
        raise ProjectError("Say whether to mute the clips.")
    for c in clips:
        c.mute = mute
    return clips[0].id


def _clip_gain(clips, gain_db):
    level = _gain(gain_db)  # the clip PATCH's own check and range
    for c in clips:
        c.gain_db = level
    return clips[0].id


class AudioEdits:
    """A bounded, session-local undo stack. Only restore an exact post-edit snapshot."""
    def __init__(self, store):
        self.store = store
        self.undo = {}

    def apply(self, pid, action, body):
        store = self.store
        with store.lock:
            project = store.load(pid)
            expected = revision(project.to_dict())
            if body.get("revision") != expected:
                raise HTTPException(409, "The project changed. Reload and try again.")
            if action == "undo":
                token = body.get("token")
                entry = self.undo.get(token) if isinstance(token, str) else None
                if not entry or entry[0] != expected:
                    raise HTTPException(409, "This edit can no longer be undone.")
                _, before, selected = entry
                restored = revision(before.to_dict())
                store.save(before)
                del self.undo[token]
                # Saving stamps a new time: keep the edit that led to this snapshot undoable next.
                current = revision(before.to_dict())
                for key, (after, snapshot, clip) in list(self.undo.items()):
                    if after == restored:
                        self.undo[key] = (current, snapshot, clip)
                return {"clip": selected, "revision": current}
        before = deepcopy(project)
        track, clips = _selection(project, body.get("clips"))
        if action == "move":
            selected = _move(store, project, track, clips, body)
        elif action == "unstack":
            selected = _unstack(store, project, track, clips)
        elif action == "clip-gain":
            selected = _clip_gain(clips, body.get("gain_db"))
        elif action == "clip-mute":
            selected = _clip_mute(clips, body.get("mute"))
        elif action == "remove-take":
            if len(clips) != 1:
                raise ProjectError("Choose one clip to remove a take.")
            store.detach_take(clips[0], body.get("take"))
            selected = clips[0].id
        else:
            clips, times = _playable_timeline(store, project, track, clips)
            if action == "solo-stems" and len(clips) == 1:
                selected = clips[0].id
                source = selected
                if not any(c.payload.get("stem") and c.payload.get("source") == selected for c in project.clips.values()):
                    source = clips[0].payload.get("source") if clips[0].payload.get("stem") else None
                if not isinstance(source, str):
                    raise ProjectError("This recording has no separated tracks.")
                store.solo_stems(project, [c.id for c in project.clips.values()
                                           if c.payload.get("source") == source and isinstance(c.payload.get("stem"), str)])
            elif action == "split" and len(clips) == 1:
                selected = _split(store, project, track, clips[0], times, body.get("at"))
            elif action == "merge" and len(clips) >= 2:
                selected = _merge(store, project, track, clips, times)
            else:
                raise ProjectError("Choose one clip to split or at least two clips to merge.")
        with store.lock:
            if revision(store.load(pid).to_dict()) != expected:
                raise HTTPException(409, "The project changed. Reload and try again.")
            store.save(project)
            token = secrets.token_hex(16)
            self.undo[token] = (revision(project.to_dict()), before, clips[0].id)
            if len(self.undo) > 12:
                del self.undo[next(iter(self.undo))]
            return {"clip": selected, "undo": token, "revision": self.undo[token][0]}
