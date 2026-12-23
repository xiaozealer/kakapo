"""Projects, tracks and clips as plain typed objects, and the JSON they are saved as (CONTRACTS.md section 5).

A track has one of two layouts. `anchored`: each clip sits at an absolute time, placement {"start_s": t}. `flow`: the
clips follow each other in the track's order, each after a gap (in whole samples of the project's rate, as audio is
joined), placement {"after": <previous clip id or None>, "gap_s": g}; the order of the track's clip list is what counts,
"after" is kept in step with it.

An anchored clip may instead sit after another clip, wherever that one is: placement {"anchor": <clip id>, "offset_s":
o, "start_s": t}, starting o seconds after its anchor starts (t is where it was last, for when the anchor is gone). A
clip waiting for its audio (status not "ok") may say how long it is expected to last (PLACEHOLDER), so what is placed
after it is where it will be."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

SCHEMA = 1
LAYOUTS = ("anchored", "flow")
TRACK_KINDS = ("dialogue", "music", "effects", "reference")
STATUSES = ("ok", "stale", "failed", "pending")
POLICIES = ("personal", "commercial-safe", "hosted")  # the licence policies (runtime/policy.py); same as runtime.select.POLICIES
MAX_S = 86400.0  # the longest a project may be, and the latest a clip may start: 24 hours
PLACEHOLDER = "placeholder_s"  # in a clip: the seconds it is expected to last while its status is not "ok"


class ProjectError(ValueError):
    """A request the project cannot take; the message is one plain sentence a user can read."""

    feedback = None

    @classmethod
    def refused(cls, message, *, code="precondition", **facts):
        """Opt a fixed editor sentence and public facts into tool feedback. Never include user or worker text."""
        error = cls(message)
        error.feedback = dict(code=code, reason=message, **facts)
        return error


class ProjectNotFound(ProjectError):
    """The requested project, track, clip or artifact does not exist."""


def _pop_known(d: dict, names) -> tuple[dict, dict]:
    d = dict(d)
    known = {n: d.pop(n) for n in list(names) if n in d}
    return known, d


def stereo_position(value) -> float:
    """Validate the normalized position on both API edits and project imports."""
    if type(value) not in (float, int) or not -1 <= value <= 1:
        raise ProjectError("Stereo position must be between -1 and 1.")
    return float(value)


@dataclass
class Clip:
    id: str
    track: str
    kind: str = "audio"
    name: str = ""
    payload: dict = field(default_factory=dict)
    placement: dict = field(default_factory=lambda: {"start_s": 0.0})
    trim: dict = field(default_factory=lambda: {"start_s": 0.0, "end_s": None})
    gain_db: float = 0.0
    takes: list = field(default_factory=list)
    chosen: int = 0
    checks: dict = field(default_factory=dict)
    status: str = "ok"
    extra: dict = field(default_factory=dict)  # keys a newer writer added; kept as they were
    pan: float = 0.0
    mute: bool = False  # silent in every mix and export; written only when true, so older files keep their revision

    FIELDS = ("id", "track", "kind", "name", "payload", "placement", "trim", "gain_db", "takes", "chosen", "checks", "status")

    @property
    def take(self) -> str | None:
        """The chosen take's artifact key, or None when the clip has no takes yet."""
        if not self.takes:
            return None
        return self.takes[min(max(self.chosen, 0), len(self.takes) - 1)]

    def to_dict(self) -> dict:
        doc = {**self.extra, **{n: getattr(self, n) for n in self.FIELDS}}
        if self.pan:
            doc["pan"] = self.pan
        if self.mute:
            doc["mute"] = True
        return doc

    @classmethod
    def from_dict(cls, d: dict) -> Clip:
        known, extra = _pop_known(d, (*cls.FIELDS, "pan", "mute"))
        trim = {"start_s": 0.0, "end_s": None, **(known.pop("trim", None) or {})}
        known["pan"] = stereo_position(known.get("pan", 0))
        known["mute"] = known.get("mute") is True
        return cls(**known, trim=trim, extra=extra)


@dataclass
class Track:
    id: str
    name: str = ""
    kind: str = "dialogue"
    layout: str = "anchored"
    gain_db: float = 0.0
    mute: bool = False
    solo: bool = False
    clips: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    FIELDS = ("id", "name", "kind", "layout", "gain_db", "mute", "solo", "clips")

    def to_dict(self) -> dict:
        return {**self.extra, **{n: getattr(self, n) for n in self.FIELDS}}

    @classmethod
    def from_dict(cls, d: dict) -> Track:
        known, extra = _pop_known(d, cls.FIELDS)
        # Older sessions could store both. Keep the track silent without silencing the whole mix.
        if known.get("mute"):
            known["solo"] = False
        return cls(**known, extra=extra)


@dataclass
class Project:
    id: str
    name: str
    kind: str = "general"
    sample_rate: int = 44100
    channels: int = 2
    policy: str = "personal"
    remote: bool = False  # True: a step may be given to a model that runs somewhere else (runtime/select.py); old files read as False
    created: str = ""
    updated: str = ""
    reference: dict | None = None
    tracks: list = field(default_factory=list)  # [Track]
    clips: dict = field(default_factory=dict)  # id -> Clip
    schema: int = SCHEMA
    extra: dict = field(default_factory=dict)

    SCALARS = ("schema", "id", "name", "kind", "sample_rate", "channels", "policy", "remote", "created", "updated", "reference")

    def to_dict(self) -> dict:
        d = {**self.extra, **{n: getattr(self, n) for n in self.SCALARS}}
        d["schema"] = SCHEMA
        d["tracks"] = [t.to_dict() for t in self.tracks]
        d["clips"] = {cid: c.to_dict() for cid, c in self.clips.items()}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Project:
        known, extra = _pop_known(d, (*cls.SCALARS, "tracks", "clips"))
        known["remote"] = known.get("remote") is True  # anything but an explicit true is no
        tracks = [Track.from_dict(t) for t in known.pop("tracks", None) or []]
        clips = {cid: Clip.from_dict({**c, "id": c.get("id", cid)}) for cid, c in (known.pop("clips", None) or {}).items()}
        return cls(**known, tracks=tracks, clips=clips, extra=extra)

    # ---------------- lookups
    def track(self, tid: str) -> Track:
        for t in self.tracks:
            if t.id == tid:
                return t
        raise ProjectNotFound(f"This project has no track {tid}.")

    def clip(self, cid: str) -> Clip:
        c = self.clips.get(cid)
        if c is None:
            raise ProjectNotFound(f"This project has no clip {cid}.")
        return c

    def next_track_id(self) -> str:
        used = {t.id for t in self.tracks}
        return next(f"t{i}" for i in range(1, len(used) + 2) if f"t{i}" not in used)

    def next_clip_id(self) -> str:
        used = set(self.clips)
        # Deleting an original must not give a later import ownership of its surviving stems.
        for c in self.clips.values():
            source = c.payload.get("source")
            if isinstance(source, dict):
                source = source.get("clip")
            if isinstance(source, str):
                used.add(source)
        return next(f"c{i}" for i in range(1, len(used) + 2) if f"c{i}" not in used)

    def relink_flow(self, track: Track):
        """Keep each flow clip's "after" in step with the track's order."""
        prev = None
        for cid in track.clips:
            c = self.clips[cid]
            c.placement = {"after": prev, "gap_s": float(c.placement.get("gap_s", 0.0) or 0.0)}
            prev = cid


# ---------------- resolving times
def clip_duration(c: Clip, take_dur: float | None) -> float:
    """Seconds a clip plays: its chosen take between the trim points (0 when the take's length is unknown)."""
    if take_dur is None:
        return 0.0
    start = max(0.0, float(c.trim.get("start_s") or 0.0))
    end = c.trim.get("end_s")
    end = take_dur if end is None else min(float(end), take_dur)
    return max(0.0, end - start)


def gap_samples(gap_s, sample_rate) -> float:
    """A gap in whole samples, as audio is joined (joining.write_concat_list): int(rate * gap) / rate."""
    sr = int(sample_rate or 44100)
    return int(sr * max(0.0, float(gap_s or 0.0))) / sr


def anchor_of(c: Clip) -> str | None:
    a = c.placement.get("anchor")
    return a if isinstance(a, str) and a else None


def resolve(project: Project, take_dur: Callable[[str], Any]) -> dict:
    """Start and length of every clip, in seconds: {clip id: (start_s, dur_s)}. take_dur(key) gives a take's length
    (None when unknown). Anchored clips start where they are placed, or offset_s after their anchor's start (where they
    were last when the anchor is gone or is itself anchored); flow clips start a gap after the previous one ends (the
    first a gap after zero). A clip not "ok" with a PLACEHOLDER length lasts that long."""
    out, after = {}, []
    for t in project.tracks:
        cursor = 0.0
        for cid in t.clips:
            c = project.clips.get(cid)
            if c is None:
                continue
            if c.status != "ok" and isinstance(c.extra.get(PLACEHOLDER), (int, float)):
                dur = max(0.0, float(c.extra[PLACEHOLDER]))
            else:
                dur = clip_duration(c, take_dur(c.take) if c.take else None)
            if t.layout == "flow":
                start = cursor + gap_samples(c.placement.get("gap_s", 0.0), project.sample_rate)
                cursor = start + dur
            else:
                start = max(0.0, float(c.placement.get("start_s", 0.0) or 0.0))
                if anchor_of(c):
                    after.append(cid)
            out[cid] = (start, dur)
    for cid in after:  # each after its anchor (one that is not anchored itself)
        c = project.clips[cid]
        a = anchor_of(c)
        if a in out and a not in after:
            start = min(MAX_S, max(0.0, out[a][0] + float(c.placement.get("offset_s") or 0.0)))
            out[cid] = (start, out[cid][1])
    return out


def duration(times: dict) -> float:
    return max((s + d for s, d in times.values()), default=0.0)
