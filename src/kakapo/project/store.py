"""Project files on disk (studio/projects/<id>/project.json) and the operations on them.

Every save is atomic and keeps the previous file as project.json.bak. A file with a newer schema than this code knows
is refused, never rewritten. Deleting a clip, a track or a project never deletes artifacts: collection does
(ArtifactStore.collect).

A track another part of the studio keeps (made from what that part holds, and written by it directly) says so in its
extra: LOCKED, the sentence that refuses every change to it or its clips here, and HIDDEN, which leaves it and its clips
out of view() (the page) and keeps it after every other track, so the page's track order is the project's.

A project whose extra names a flow track as ANCHOR_TRACK keeps every clip of its anchored tracks after a clip of that
track (model.py: placement anchor and offset_s): the one it starts under (the last to start at or before it, else the
first). So when the clips of that track get longer, shorter, or move, what was placed under them moves with them. Every
save settles this (settle): a clip placed or moved by hand is anchored under where it now is, one whose anchor is gone
under where it last was."""
from __future__ import annotations

import json
import math
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from kakapo.project import attestations
from kakapo.project.artifacts import ArtifactStore, lock_for, now_iso
from kakapo.project.model import (
    LAYOUTS,
    MAX_S,
    POLICIES,
    SCHEMA,
    STATUSES,
    TRACK_KINDS,
    Clip,
    Project,
    ProjectError,
    ProjectNotFound,
    Track,
    anchor_of,
    clip_duration,
    duration,
    resolve,
    stereo_position,
)
from kakapo.storage import write_json

ID_RE = re.compile(r"^p-[0-9a-z]{4,32}$")
LOCKED = "locked"  # in a track's extra: why it cannot be changed here (its keeper changes it)
HIDDEN = "hidden"  # in a track's extra: true when the page is not shown it
ANCHOR_TRACK = "anchor_track"  # in a project's extra: the flow track whose clips its anchored tracks' clips sit after
SAME_S = 1e-4  # two times closer than this are one time
MIGRATIONS = {}  # schema n -> function(dict) -> dict of schema n + 1; none yet


@dataclass
class NarrationClip:
    name: str
    take: str
    payload: dict
    gap_s: float
    gain_db: float


def migrate(data: dict) -> dict:
    """Bring a project's JSON to the current schema, or refuse it with a plain sentence."""
    n = data.get("schema")
    if not isinstance(n, int):
        raise ProjectError("This file is not a Kakapo project: it has no schema number.")
    if n > SCHEMA:
        raise ProjectError(f"This project was saved by a newer Kakapo (schema {n}); update Kakapo to open it.")
    while n < SCHEMA:
        if n not in MIGRATIONS:
            raise ProjectError(f"This project uses schema {n}, which this Kakapo cannot read.")
        data = MIGRATIONS[n](data)
        n = data["schema"]
    return data


def hidden(t: Track) -> bool:
    return bool(t.extra.get(HIDDEN))


def _available_name(name, used):
    """Disambiguate generated names only. User edits and saved IDs are authoritative."""
    taken = {n.casefold() for n in used}
    base = str(name).strip()[:200]
    candidate, n = base, 2
    while candidate.casefold() in taken:
        suffix = f" ({n})"
        candidate = base[:200 - len(suffix)] + suffix
        n += 1
    return candidate


def _open(t: Track):
    """Refuses a change to a locked track (or one of its clips) with the sentence it keeps."""
    if t.extra.get(LOCKED):
        raise ProjectError(str(t.extra[LOCKED]))


def hidden_last(p: Project):
    """Keep visible track indices stable when an editor inserts or reorders tracks."""
    p.tracks.sort(key=hidden)


def _discard_takes(c: Clip, gone: set[str], replacement=None):
    """Detach takes from this clip and keep its transcript paired with the selected audio."""
    current = c.take
    history = c.checks.get("transcript_history") or {}
    for key in gone.intersection(history):
        del history[key]
    if current in gone:
        c.checks = {"transcript_history": history}
    elif not history:
        c.checks.pop("transcript_history", None)
    c.takes = [k for k in c.takes if k not in gone]
    if current in c.takes:
        c.chosen = c.takes.index(current)
    else:
        _select(c, c.takes.index(replacement) if replacement in c.takes else 0)
    if not c.takes:
        c.status = "stale"


def _select(c: Clip, index: int, transcript=None):
    """Switch an audio take and its time-aligned transcript in the same save."""
    c.chosen = index
    previous = c.checks.get("transcript") or {}
    if transcript is None and "transcript_history" not in c.checks and not previous.get("take"):
        return
    history = c.checks.pop("transcript_history", {})
    c.checks.pop("transcript", None)
    if previous.get("take") in c.takes:
        history[previous["take"]] = previous
    restored = history.pop(c.take, None)
    if history:
        c.checks["transcript_history"] = history
    if transcript is not None:
        c.checks["transcript"] = dict(transcript, take=c.take)
    elif restored:
        c.checks["transcript"] = restored


class ProjectStore:
    """The projects of one workspace, with the artifact store their clips refer to."""

    def __init__(self, workspace, artifacts: ArtifactStore | None = None):
        self.workspace = Path(workspace)
        self.root = self.workspace / "studio" / "projects"
        self.artifacts = artifacts or ArtifactStore(self.workspace)
        self.lock = lock_for(self.root, "projects")  # one change at a time (every store of this workspace): load, change, save
        self._durs = {}  # artifact key -> its length in seconds

    # ---------------- files
    def _file(self, pid: str) -> Path:
        if not isinstance(pid, str) or not ID_RE.match(pid):
            raise ProjectNotFound(f"There is no project {pid}.")
        return self.root / pid / "project.json"

    def recording_path(self, key: str) -> Path:
        """Resolve a current or historical take only inside its artifact directory."""
        path = self.artifacts.path(key)
        if path.is_symlink() or path.resolve().parent != self.artifacts.root.resolve() / key[:2] or path.stem != key:
            raise ProjectError("The selected recording is unavailable.")
        return path

    def exists(self, pid: str) -> bool:
        try:
            f = self._file(pid)
        except ProjectError:
            return False
        return f.is_file() or f.with_suffix(".json.bak").is_file()

    def load(self, pid: str) -> Project:
        f = self._file(pid)
        bak = f.with_suffix(".json.bak")
        src = f if f.is_file() else bak  # a save interrupted between the backup and the swap leaves only the backup
        try:
            with open(src, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise ProjectNotFound(f"There is no project {pid}.") from None
        except ValueError:
            raise ProjectError(f"The project file of {pid} cannot be read.") from None
        return Project.from_dict(migrate(data))

    def save(self, p: Project) -> Project:
        f = self._file(p.id)
        f.parent.mkdir(parents=True, exist_ok=True)
        p.updated = now_iso()
        self.settle(p)
        if f.is_file():
            shutil.copy2(f, f.with_suffix(".json.bak"))
        write_json(f, p.to_dict())
        return p

    def list(self) -> list[Project]:
        out = []
        if self.root.is_dir():
            for d in sorted(self.root.iterdir()):
                if d.is_dir() and ID_RE.match(d.name):
                    try:
                        out.append(self.load(d.name))
                    except ProjectError:
                        continue
        return sorted(out, key=lambda p: p.updated, reverse=True)

    # ---------------- times
    def take_dur(self, key: str):
        dur = self._durs.get(key)  # an artifact never changes: its length is read once
        if dur is None:
            try:
                dur = self._durs[key] = self.artifacts.record(key).get("dur")
            except KeyError:
                return None
        return dur

    def times(self, p: Project) -> dict:
        return resolve(p, self.take_dur)

    def settle(self, p: Project) -> bool:
        """Anchors every clip of the project's anchored tracks after a clip of its ANCHOR_TRACK (see the module), and
        notes where each is now (placement start_s). Returns whether anything changed."""
        tid = p.extra.get(ANCHOR_TRACK)
        a = next((t for t in p.tracks if t.id == tid and t.layout == "flow"), None)
        if a is None:
            return False
        times = self.times(p)
        under = sorted((times[cid][0], i, cid) for i, cid in enumerate(a.clips) if cid in times)
        changed = False
        for t in p.tracks:
            if t is a or t.layout != "anchored":
                continue
            for cid in t.clips:
                c = p.clips.get(cid)
                if c is None or cid not in times:
                    continue
                start = times[cid][0]
                anchor = anchor_of(c)
                if anchor in p.clips and p.clips[anchor].track == a.id:
                    new = {**c.placement, "start_s": round(start, 6)}
                elif under:
                    s, _, anchor = max((x for x in under if x[0] <= start + SAME_S), default=under[0])
                    new = {"start_s": round(start, 6), "anchor": anchor, "offset_s": round(start - s, 6)}
                else:
                    new = {"start_s": round(start, 6)}
                if new != c.placement:
                    c.placement, changed = new, True
        return changed

    def view(self, p: Project, all_tracks: bool = False) -> dict:
        """The project as the page sees it: every clip with its resolved start_s and dur_s, and duration_s. A hidden
        track and its clips are left out, unless all_tracks (they say they are hidden, and locked)."""
        times = self.times(p)
        d = p.to_dict()
        gone = set() if all_tracks else {cid for t in p.tracks if hidden(t) for cid in t.clips}
        if not all_tracks and (gone or any(hidden(t) for t in p.tracks)):
            d["tracks"] = [x for x, t in zip(d["tracks"], p.tracks) if not hidden(t)]
            d["clips"] = {cid: c for cid, c in d["clips"].items() if cid not in gone}
            times = {cid: v for cid, v in times.items() if cid not in gone}
        for cid, c in d["clips"].items():
            # Inactive takes can contain hours of private transcript text. Only
            # send the active one to the editor without modifying the project.
            if "transcript_history" in c["checks"]:
                c["checks"] = {key: value for key, value in c["checks"].items() if key != "transcript_history"}
            c["start_s"], c["dur_s"] = (round(x, 6) for x in times.get(cid, (0.0, 0.0)))
            c["mute"] = c.get("mute") is True
        d["duration_s"] = round(duration(times), 6)
        return d

    def duration_s(self, p: Project) -> float:
        return duration(self.times(p))

    # ---------------- projects
    def create(self, name: str, kind: str = "general", sample_rate: int = 44100, channels: int = 2,
               policy: str = "personal") -> Project:
        with self.lock:
            return self.save(self._new_project(name, kind, sample_rate, channels, policy))

    def _new_project(self, name, kind, sample_rate, channels, policy):
        # Callers hold the project lock until the first save publishes this id.
        while True:
            pid = "p-" + secrets.token_hex(3)
            if not self.exists(pid):
                break
        t = now_iso()
        return Project(id=pid, name=_name(name, "project"), kind=kind or "general", sample_rate=_rate(sample_rate),
                       channels=_channels(channels), policy=_policy(policy), created=t, updated=t)

    def create_narration(self, name: str, track_name: str, sample_rate: int, clips: list[NarrationClip]) -> Project:
        """Publish a complete audiobook with one flow track. Each clip names an already imported take."""
        with self.lock:
            p = self._new_project(name, "audiobook", sample_rate, 2, "personal")
            track = self._new_track(p, track_name, "dialogue", "flow")
            for i, entry in enumerate(clips, 1):
                if not self.artifacts.exists(entry.take):
                    raise ProjectNotFound(f"There is no artifact {entry.take}.")
                clip = Clip(id=f"c{i}", track=track.id, kind="speech", name=entry.name, takes=[entry.take],
                            payload=entry.payload, gain_db=_gain(entry.gain_db),
                            placement={"gap_s": start_time(max(0.0, entry.gap_s))})
                p.clips[clip.id] = clip
                track.clips.append(clip.id)
            p.relink_flow(track)
            return self.save(p)

    def change(self, pid: str, name=None, sample_rate=None, channels=None, policy=None, remote=None, *, attest=None, withdraw=None) -> Project:
        with self.lock:
            p = self.load(pid)
            # Validate the entire edit before publishing any part of it.
            if attest or withdraw:
                try:
                    attestations.attest(p, attest)
                    attestations.withdraw(p, withdraw)
                except ValueError as ex:
                    raise ProjectError(str(ex)) from None
            if policy is not None:
                p.policy = _policy(policy)
            if remote is not None:
                p.remote = _remote(remote)
            if name is not None:
                p.name = _name(name, "project")
            if sample_rate is not None:
                p.sample_rate = _rate(sample_rate)
            if channels is not None:
                p.channels = _channels(channels)
            return self.save(p)

    def rename(self, pid: str, name: str) -> Project:
        return self.change(pid, name=name)

    def delete(self, pid: str):
        with self.lock:
            f = self._file(pid)
            if not self.exists(pid):
                raise ProjectNotFound(f"There is no project {pid}.")
            shutil.rmtree(f.parent)

    def set_reference(self, pid: str, key: str | None, kind: str = "video", name: str = "") -> Project:
        with self.lock:
            p = self.load(pid)
            p.reference = None if key is None else {"artifact": key, "kind": kind, "name": name}
            return self.save(p)

    # ---------------- tracks
    def add_track(self, pid: str, name: str, kind: str = "dialogue", layout: str = "anchored", *, automatic=False) -> tuple[Project, Track]:
        if kind not in TRACK_KINDS:
            raise ProjectError(f"A track's kind must be one of {', '.join(TRACK_KINDS)}.")
        if layout not in LAYOUTS:
            raise ProjectError(f"A track's layout must be one of {', '.join(LAYOUTS)}.")
        with self.lock:
            p = self.load(pid)
            t = self._new_track(p, name, kind, layout, automatic=automatic)
            self.save(p)
            return p, t

    @staticmethod
    def _new_track(p, name, kind, layout, *, automatic=True):
        if automatic and name:
            name = _available_name(name, (t.name for t in p.tracks))
        t = Track(id=p.next_track_id(), name=_name(name, "track"), kind=kind, layout=layout)
        p.tracks.append(t)
        hidden_last(p)
        return t

    def change_track(self, pid: str, tid: str, name=None, gain_db=None, mute=None, solo=None, index=None) -> tuple[Project, Track]:
        """index: the track's place among the project's tracks, from 0 (clamped to them): the order they are shown in."""
        with self.lock:
            p = self.load(pid)
            t = p.track(tid)
            _open(t)
            if index is not None:
                if isinstance(index, bool) or not isinstance(index, int):
                    raise ProjectError("A track's index must be a whole number.")
                p.tracks.remove(t)
                p.tracks.insert(max(0, min(index, len(p.tracks))), t)
                hidden_last(p)
            if name is not None:
                t.name = _name(name, "track")
            if gain_db is not None:
                t.gain_db = _gain(gain_db)
            if mute is not None:
                t.mute = bool(mute)
                if t.mute:
                    t.solo = False
            if solo is not None:
                t.solo = bool(solo) and not mute
                if t.solo:
                    t.mute = False
            self.save(p)
            return p, t

    def stem_track(self, p, source, stem, kind):
        """Use one readable name for both the new track and its waveform."""
        title = stem.replace("_", " ").capitalize()
        if source:
            title += " · " + (source.name or source.id)
        label = _available_name(title, [t.name for t in p.tracks] + [c.name for c in p.clips.values()])
        return self._new_track(p, label, kind, "anchored")

    def solo_stems(self, p, ids):
        """Solo just the chosen stems. Split old shared lanes without copying or rendering audio.
        The caller owns the project snapshot and commits all changes together.
        """
        chosen = set(ids)
        if not chosen:
            raise ProjectError("This recording has no separated tracks.")
        for track in list(p.tracks):
            group = [p.clip(cid) for cid in track.clips if cid in chosen]
            if not group and not track.solo:
                continue
            _open(track)
            if hidden(track) or any(c.extra.get(LOCKED) for c in group):
                raise ProjectError("Choose unlocked tracks to solo.")
            track.solo = False
            if not group:
                continue
            if len(group) == len(track.clips):
                track.mute, track.solo = False, True
                continue
            if track.layout != "anchored":
                raise ProjectError("Move the separated clips to their own tracks first.")
            # Keep split sections of the same stem together. Moving anchored clips keeps
            # the original sample positions, volume, trim, take history and clip IDs.
            lanes = {}
            for clip in group:
                stem = clip.payload["stem"]
                source = p.clips.get(clip.payload["source"])
                if stem not in lanes:
                    lane = self.stem_track(p, source, stem, track.kind)
                    lane.gain_db, lane.solo = track.gain_db, True
                    lanes[stem] = lane
                self._move(p, clip, lanes[stem].id, clip.placement["start_s"])
                if source and clip.name == f"{source.name} {stem}".strip():
                    clip.name = _available_name(lanes[stem].name, (c.name for c in p.clips.values() if c.id != clip.id))

    def delete_track(self, pid: str, tid: str) -> Project:
        with self.lock:
            p = self.load(pid)
            t = p.track(tid)
            _open(t)
            for cid in t.clips:
                p.clips.pop(cid, None)
            p.tracks.remove(t)
            return self.save(p)

    # ---------------- clips
    def add_clip(self, pid: str, tid: str, takes=(), name: str = "", kind: str = "audio", payload=None,
                 start_s: float | None = None, gap_s: float = 0.0, status: str = "ok") -> tuple[Project, Clip]:
        """A new clip on a track. Anchored: at start_s (default: where the track's last clip ends). Flow: placed in
        order by start_s, or at the end after gap_s."""
        for k in takes:
            if not self.artifacts.exists(k):
                raise ProjectNotFound(f"There is no artifact {k}.")
        if status not in STATUSES:
            raise ProjectError(f"A clip's status must be one of {', '.join(STATUSES)}.")
        with self.lock:
            p = self.load(pid)
            t = p.track(tid)
            _open(t)
            c = Clip(id=p.next_clip_id(), track=t.id, kind=kind or "audio", name=name or "", payload=dict(payload or {}),
                     takes=list(takes), chosen=0, status=status)
            self._insert(p, t, c, start_s, gap_s)
            self.save(p)
            return p, c

    def attach_media(self, pid, name, audio, video=None, *, track=None, start_s=None):
        """Commit the reference, track and clip in one project revision after import.

        A video owns its reference track at time zero. A silent video only changes
        the reference. Audio joins the specified track or starts a dialogue track.
        """
        with self.lock:
            p = self.load(pid)
            if video:
                p.reference = {"artifact": video, "kind": "video", "name": name}
                if not audio:
                    return self.save(p), None
                track, start_s = None, 0.0
            stem = _available_name(Path(name).stem.strip() or "audio", (c.name for c in p.clips.values()))
            if track:
                t = p.track(track)
                _open(t)
            else:
                t = self._new_track(p, stem, "reference" if video else "dialogue", "anchored")
                stem = t.name
            c = Clip(id=p.next_clip_id(), track=t.id, kind="audio", name=stem, takes=[audio])
            self._insert(p, t, c, start_s, 0.0)
            return self.save(p), c

    def _insert(self, p, t, c, start_s, gap_s):
        c.name = _available_name(c.name or t.name, (other.name for other in p.clips.values()))
        p.clips[c.id] = c
        if t.layout == "flow":
            c.placement = {"after": None, "gap_s": start_time(max(0.0, float(gap_s or 0.0)))}
            if start_s is None:
                t.clips.append(c.id)
                p.relink_flow(t)
            else:
                self._place_flow(p, t, c, start_s)
        else:
            if start_s is None:
                times = self.times(p)
                start_s = max((sum(times[x]) for x in t.clips if x in times), default=0.0)
            c.placement = {"start_s": start_time(start_s)}
            t.clips.append(c.id)

    def _place_flow(self, p: Project, t: Track, c: Clip, start_s: float):
        """Put clip c into flow track t where a clip starting at start_s belongs, with the gap that starts it there
        (or right after the previous clip when start_s falls inside it)."""
        start_s = start_time(start_s)
        if c.id in t.clips:
            t.clips.remove(c.id)
        p.relink_flow(t)
        times = self.times(p)
        idx, prev_end = 0, 0.0
        for i, cid in enumerate(t.clips):
            s, d = times.get(cid, (0.0, 0.0))
            if s <= start_s:
                idx, prev_end = i + 1, s + d
        c.placement = {"after": None, "gap_s": max(0.0, start_s - prev_end)}
        t.clips.insert(idx, c.id)
        p.relink_flow(t)

    def move_clip(self, pid: str, cid: str, track: str | None = None, start_s: float | None = None) -> tuple[Project, Clip]:
        with self.lock:
            p = self.load(pid)
            self._move(p, p.clip(cid), track, start_s)
            self.save(p)
            return p, p.clips[cid]

    def _move(self, p: Project, c: Clip, track, start_s):
        src = p.track(c.track)
        dst = p.track(track) if track is not None else src
        _open(src)
        _open(dst)
        if start_s is None:
            start_s = self.times(p).get(c.id, (0.0, 0.0))[0] if dst is not src else None
        if dst is not src:
            src.clips.remove(c.id)
            if src.layout == "flow":
                p.relink_flow(src)
            c.track = dst.id
        if start_s is None:  # same track, no new time: nothing moves
            return
        if dst.layout == "flow":
            self._place_flow(p, dst, c, start_s)
        else:
            c.placement = {"start_s": start_time(start_s)}
            if c.id not in dst.clips:
                dst.clips.append(c.id)

    def change_clip(self, pid: str, cid: str, name=None, track=None, start_s=None, gain_db=None, trim=None,
                    chosen=None, status=None, payload=None, checks=None, *, payload_patch=None, pan=None) -> tuple[Project, Clip]:
        """Every change the page can make to a clip, in one save."""
        with self.lock:
            p = self.load(pid)
            c = p.clip(cid)
            _open(p.track(c.track))
            if name is not None:
                c.name = str(name)
            if gain_db is not None:
                c.gain_db = _gain(gain_db)
            if pan is not None:
                c.pan = stereo_position(pan)
            if trim is not None:
                c.trim = _trim(trim, c.trim, self.take_dur(c.take) if c.take else None)
            if chosen is not None:
                _select(c, _chosen(chosen, c))
            if status is not None:
                if status not in STATUSES:
                    raise ProjectError(f"A clip's status must be one of {', '.join(STATUSES)}.")
                c.status = status
            if payload is not None:
                c.payload = dict(payload)
            if payload_patch is not None:
                c.payload.update(payload_patch)
            if checks is not None:
                c.checks = dict(checks)
            if track is not None or start_s is not None:
                self._move(p, c, track, start_s)
            self.save(p)
            return p, c

    def trim_clip(self, pid, cid, start_s=0.0, end_s=None):
        return self.change_clip(pid, cid, trim={"start_s": start_s, "end_s": end_s})

    def level_clip(self, pid, cid, gain_db):
        return self.change_clip(pid, cid, gain_db=gain_db)

    def detach_take(self, c: Clip, key: str):
        """Edit an in-memory clip. The caller checks locks and saves the revision for undo."""
        if not isinstance(key, str) or key not in c.takes:
            raise ProjectError("This take is no longer on the clip.")
        if len(set(c.takes)) < 2:
            raise ProjectError("Keep at least one take on the clip.")
        replacement = None
        if key == c.take:
            # Prefer the previous version, then the next. A trim can exclude an entire shorter take.
            index = c.takes.index(key)
            for candidate in [*reversed(c.takes[:index]), *c.takes[index + 1:]]:
                if candidate == key or clip_duration(c, self.take_dur(candidate)) <= 0:
                    continue
                try:
                    if self.recording_path(candidate).is_file():
                        replacement = candidate
                        break
                except (KeyError, OSError, ProjectError):
                    continue
            if replacement is None:
                raise ProjectError("No other take can play within this clip’s trim.")
        _discard_takes(c, {key}, replacement)

    def choose_take(self, pid, cid, chosen):
        return self.change_clip(pid, cid, chosen=chosen)

    def save_transcript(self, pid, cid, take, transcript):
        """Transcription may finish after a take switch. Keep it with the audio the plugin heard."""
        with self.lock:
            p = self.load(pid)
            c = p.clip(cid)
            _open(p.track(c.track))
            if take not in c.takes:
                raise ProjectError("The recording is no longer available.")
            target, key = (c.checks, "transcript") if c.take == take else (c.checks.setdefault("transcript_history", {}), take)
            old = target.get(key) or {}
            current = dict(transcript, take=take)
            if old.get("take") == take and "source_map" in old:
                current["source_map"] = old["source_map"]
            target[key] = current
            self.save(p)

    def add_take(self, pid: str, cid: str, key: str, choose: bool = True, *, transcript=None) -> tuple[Project, Clip]:
        if not self.artifacts.exists(key):
            raise ProjectNotFound(f"There is no artifact {key}.")
        with self.lock:
            p = self.load(pid)
            c = p.clip(cid)
            _open(p.track(c.track))
            if key not in c.takes:
                c.takes.append(key)
            if choose:
                _select(c, c.takes.index(key), transcript)
                c.status = "ok"
            self.save(p)
            return p, c

    def delete_clip(self, pid: str, cid: str) -> Project:
        with self.lock:
            p = self.load(pid)
            c = p.clip(cid)
            t = p.track(c.track)
            _open(t)
            if cid in t.clips:
                t.clips.remove(cid)
            del p.clips[cid]
            if t.layout == "flow":
                p.relink_flow(t)
            return self.save(p)

    # ---------------- forgetting
    def forget_inputs(self, keys, *, cache_prefixes=(), prune_extra=None) -> dict:
        """Remove everything made from these artifact keys (ArtifactStore.forget_inputs) and take the removed takes off
        every clip in every project. A clip left with no take becomes stale. An optional prune_extra(project, gone)
        removes references in application metadata and reports whether the project changed.
        Returns {"removed": [...], "projects": [...]}."""
        with self.lock:
            removed = self.artifacts.forget_inputs(keys, cache_prefixes=cache_prefixes)
            if not removed:
                return {"removed": [], "projects": []}
            gone, touched = set(removed), []
            for p in self.list():
                changed = prune_extra(p, gone) if prune_extra else False
                if p.reference and p.reference.get("artifact") in gone:
                    p.reference, changed = None, True
                for c in p.clips.values():
                    if gone.intersection(c.takes):
                        _discard_takes(c, gone)
                        changed = True
                if changed:
                    self.save(p)
                    touched.append(p.id)
            return {"removed": removed, "projects": touched}


# ---------------- checks of values, each refused with a plain sentence
def _name(v, what) -> str:
    v = str(v or "").strip()
    if not v:
        raise ProjectError(f"A {what} needs a name.")
    if len(v) > 200:
        raise ProjectError(f"A {what}'s name can be at most 200 letters long.")
    return v


def _rate(v) -> int:
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ProjectError("The sample rate must be a whole number of hertz.") from None
    if not 8000 <= v <= 192000:
        raise ProjectError("The sample rate must be between 8000 and 192000 Hz.")
    return v


def _channels(v) -> int:
    if v not in (1, 2):
        raise ProjectError("A project has 1 or 2 channels.")
    return int(v)


def _policy(v) -> str:
    if v not in POLICIES:
        raise ProjectError(f"A project's policy must be one of {', '.join(POLICIES)}.")
    return v


def _remote(v) -> bool:
    if not isinstance(v, bool):
        raise ProjectError("A project's remote setting is true or false.")
    return v


def _gain(v) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ProjectError("A gain must be a number of decibels.") from None
    if not -60.0 <= v <= 24.0:
        raise ProjectError("A gain must be between -60 and +24 dB.")
    return v


def start_time(v) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ProjectError("A start time must be a number of seconds.") from None
    if not math.isfinite(v):
        raise ProjectError("A start time must be a number of seconds.")
    if v < 0:
        raise ProjectError("A start time cannot be before zero.")
    if v > MAX_S:
        raise ProjectError(f"A start time can be at most 24 hours ({MAX_S:g} seconds).")
    return v


FADE_MOST = 30.0  # seconds: the longest fade-out a clip's end can have


def _trim(t, old, take_dur) -> dict:
    """start_s and end_s into the take (end None: to its end), and fade_out_s: the clip's last seconds fade to silence
    (0 or absent: none), as where a music bed is cut short of its own ending. A key left out keeps its old value."""
    if not isinstance(t, dict):
        raise ProjectError("A trim is given as start_s and end_s.")
    start = t.get("start_s", old.get("start_s", 0.0))
    end = t["end_s"] if "end_s" in t else old.get("end_s")
    fade = t["fade_out_s"] if "fade_out_s" in t else old.get("fade_out_s")
    try:
        start = 0.0 if start is None else float(start)
        end = None if end is None else float(end)
        fade = 0.0 if fade is None else float(fade)
    except (TypeError, ValueError):
        raise ProjectError("A trim is given in seconds.") from None
    if not math.isfinite(start) or (end is not None and math.isnan(end)):
        raise ProjectError("A trim is given in seconds.")
    if not math.isfinite(fade) or not 0 <= fade <= FADE_MOST:
        raise ProjectError(f"A fade-out is 0 to {FADE_MOST:g} seconds.")
    if start < 0:
        raise ProjectError("A trim cannot start before the take does.")
    if end is not None:
        if end <= start:
            raise ProjectError("A trim must end after it starts.")
    if take_dur is not None and start >= take_dur:
        raise ProjectError("A trim cannot start after the take ends.")
    return {"start_s": start, "end_s": end, **({"fade_out_s": fade} if fade else {})}


def _chosen(v, c: Clip) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < len(c.takes):
        raise ProjectError(f"This clip has {len(c.takes)} take(s); choose one from 0 to {max(len(c.takes) - 1, 0)}.")
    return v
