"""General tools with handles: read first, then change the draft.

The read tools return a handle for every object they show (handles.py). The draft tools take
those handles and stage their change on the timeline draft (timeline_ops.prepare, preview.Edit),
in the same "timeline" transaction as the selection's own timeline tools. Several calls in one
plan therefore build one draft with one approval, and a later turn's timeline edit extends a
pending draft (drafts.stack_base) instead of replacing it.

Reads and edits see one view (views.py): while a draft is pending, its after-state, so the model can
draft, measure and refine before approval; ``view: saved`` reads the saved state for comparison.
A read admits a handle from any revision or view of its object and answers with fresh handles; an edit
takes only a handle of the view it changes (views.View.admit and View.check).

Effects, as each tool declares them:

- read, safe to repeat: ``list``, ``read``, ``measure``;
- draft, applied only when the user approves the card: ``set``, ``place``, ``split``, ``remove``.

Committing stays with the approval card. A primitive never saves, exports or deletes saved work.
The scope root is the open project: hidden tracks are invisible, locked tracks and clips and a
chapter's narration refuse every change, and the launcher's fixed clip selection keeps changes
on its own track. Only the model's planner offers these tools; Actions forms and external
clients keep their typed forms.
"""
from __future__ import annotations

import math
import subprocess
from copy import copy, deepcopy
from typing import Annotated, Literal

from pydantic import Field

from kakapo import book_project
from kakapo.project.model import MAX_S, ProjectError
from kakapo.project.store import LOCKED, hidden
from kakapo.reviewer import mix_stream

from . import handles, views
from .planning import Args, Caller, Operation, Patch
from .quantities import Fraction, Hertz, Seconds, Unit

READ_OPS = ("list", "read", "measure")
DRAFT_OPS = ("set", "place", "split", "remove")
EFFECTS = {**dict.fromkeys(READ_OPS, "read"), **dict.fromkeys(DRAFT_OPS, "draft")}
PAGE = 100
MEASURE_S = 300.


def offered(chat):
    """Only the model's planner gets the general tools. Forms and external clients keep typed actions."""
    origin = getattr(chat, "caller", None)
    return isinstance(origin, Caller) and not origin.manual and bool(getattr(chat, "model", None))


def _handle(description=handles.DESCRIPTION, **options):
    return Field(pattern=handles.PATTERN, max_length=100, description=description, **options)


def _view():
    # Omitted means draft: a pending draft's after-state, or the saved state when nothing is pending.
    return Field(default=None, description=views.DESCRIPTION)


class ListArgs(Args):
    handle: str = _handle("Object whose contents to list, from an earlier list or read. Omit for the open project or book.",
                          default=None)
    first: int = Field(default=1, ge=1, le=100000, description="First entry to return, numbered from one.")
    view: Literal[views.NAMES] = _view()


class ReadArgs(Args):
    handle: str = _handle()
    view: Literal[views.NAMES] = _view()


class SetArgs(Patch):
    handle: str = _handle("The clip, track or project to change, from list or read.")
    name: str = Field(default=None, min_length=1, max_length=200, description="New name.")
    gain_db: Annotated[float, Unit.DB] = Field(default=None, ge=-60, le=24, description="Clip or track level in dB.")
    pan: Fraction = Field(default=None, ge=-1, le=1, description="Clip stereo position, -1 left to 1 right.")
    start_s: Seconds = Field(default=None, ge=0, le=MAX_S, description="Clip start on the timeline in seconds.")
    trim_start_s: Seconds = Field(default=None, ge=0, le=MAX_S, description="Clip source in point in seconds.")
    trim_end_s: Seconds = Field(default=None, gt=0, le=MAX_S, description="Clip source out point in seconds from the take start.")
    fade_out_s: Seconds = Field(default=None, ge=0, le=30, description="Clip end fade in seconds. Zero removes it.")
    mute: bool = Field(default=None, description="Track mute.")
    solo: bool = Field(default=None, description="Track solo.")
    position: int = Field(default=None, ge=1, description="Track display order, from one.")
    sample_rate: Hertz = Field(default=None, ge=8000, le=192000, description="Project sample rate in Hz.")
    channels: int = Field(default=None, ge=1, le=2, description="Project channels: 1 mono, 2 stereo.")


# What each kind of object declares editable. Anything else is refused, whatever the schema allows.
EDITABLE = {
    "clip": ("name", "gain_db", "pan", "start_s", "trim_start_s", "trim_end_s", "fade_out_s"),
    "track": ("name", "gain_db", "mute", "solo", "position"),
    "project": ("name", "sample_rate", "channels"),
}
_PROPERTIES = tuple(dict.fromkeys(name for names in EDITABLE.values() for name in names))


class PlaceArgs(Args):
    handle: str = _handle("The clip to move, from list or read, or a draft: handle to add that audio as a new clip.")
    start_s: Seconds = Field(ge=0, le=MAX_S, description="New start on the timeline in seconds.")
    track: str = _handle("Destination anchored track, from list or read. Required for a draft: handle; otherwise "
                         "omit to stay on the same track.", default=None)


class SplitArgs(Args):
    handle: str = _handle("The clip to split, from list or read.")
    offset_s: Seconds = Field(gt=0, lt=MAX_S, description="Seconds from the clip's trimmed start.")


class RemoveArgs(Args):
    handle: str = _handle("The clip or track to remove from the timeline, from list or read.")


def _bounds():
    from .agent import parameters

    schema = parameters(SetArgs)["properties"]
    keep = ("type", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "maxLength")
    return {name: {k: v for k, v in schema[name].items() if k in keep} for name in _PROPERTIES}


_BOUNDS = None


def editable(kind):
    """The declared editable properties of one kind of object, with their bounds."""
    global _BOUNDS
    if _BOUNDS is None:
        _BOUNDS = _bounds()
    return {name: dict(_BOUNDS[name]) for name in EDITABLE.get(kind, ())}


# ---- timeline objects ------------------------------------------------------------------------


def _protected(p, track):
    return bool(track.extra.get(LOCKED)) or track is book_project.narration_track(p)


def resolve(p, handle, view=None):
    """The object a handle names in this view of the project. Hidden tracks and their clips do not exist."""
    kind, ident = handle.kind, handle.id
    if kind == "project" and ident == p.id:
        return p
    if kind == "track":
        track = next((t for t in p.tracks if t.id == ident), None)
        if track is not None and not hidden(track):
            return track
    if kind == "clip" and ident in p.clips:
        clip = p.clips[ident]
        if not hidden(p.track(clip.track)):
            return clip
    if kind == "asset":
        # A take is named by its clip and number, never by its storage key.
        cid, _, n = ident.rpartition(".")
        clip = p.clips.get(cid)
        if clip is not None and n.isdigit() and 1 <= int(n) <= len(clip.takes) and not hidden(p.track(clip.track)):
            return clip
    raise view.missing() if view is not None else handles.unknown()


def _round(value):
    return round(value, 3) if isinstance(value, float) and math.isfinite(value) else value


# Every record carries each property set may change on its kind, under the property's own name.
def _track_record(p, track, rev, times):
    starts = [times[cid][0] for cid in track.clips if cid in times]
    position = 1 + [x.id for x in p.tracks if not hidden(x)].index(track.id)
    return dict(handle=handles.make("track", track.id, rev), alias=track.name, name=track.name, kind=track.kind,
                layout=track.layout, position=position, clips=len(track.clips), gain_db=_round(track.gain_db),
                mute=bool(track.mute), solo=bool(track.solo), locked=_protected(p, track),
                first_start_s=_round(min(starts)) if starts else None)


def _clip_record(p, clip, rev, times):
    track = p.track(clip.track)
    start, seconds = times.get(clip.id, (None, None))
    return dict(handle=handles.make("clip", clip.id, rev), alias=clip.name or clip.id, name=clip.name, kind=clip.kind,
                track=handles.make("track", track.id, rev), start_s=_round(start), duration_s=_round(seconds),
                gain_db=_round(clip.gain_db), pan=_round(clip.pan), status=clip.status, takes=len(clip.takes),
                take=(clip.chosen + 1) if clip.takes else None,
                locked=_protected(p, track) or bool(clip.extra.get(LOCKED)))


def _asset_records(store, clip, rev):
    rows = []
    for i, key in enumerate(clip.takes, 1):
        seconds = store.take_dur(key)
        rows.append(dict(handle=handles.make("asset", f"{clip.id}.{i}", rev), alias=f"Take {i}", take=i,
                         chosen=i == clip.chosen + 1, duration_s=_round(float(seconds)) if seconds else None))
    return rows


def _project_record(p, rev, store):
    return dict(handle=handles.make("project", p.id, rev), alias=p.name, name=p.name, kind=p.kind, sample_rate=p.sample_rate,
                channels=p.channels, duration_s=_round(float(store.duration_s(p))),
                tracks=sum(not hidden(t) for t in p.tracks))


def _page(chat, records, first, title, view):
    t = chat.t
    shown = records[first - 1:first - 1 + PAGE]
    card = dict(action="list", title=title, records=shown, view=view.public(),
                detail=t(f"{len(shown)} of {len(records)} entries.", f"共 {len(records)} 项，显示 {len(shown)} 项。"))
    if first - 1 + PAGE < len(records):
        card["next_first"] = first + PAGE
    return card


def _list(chat, steps):
    args = steps[0]
    view = views.timeline(chat, args.get("view") or views.DRAFT)
    p, rev = view.project, view.stamp()
    store = chat.studio.workflow.plans.store
    times = store.times(p)
    t = chat.t
    handle = None
    if args.get("handle"):
        handle = handles.parse(args["handle"], ("project", "track", "clip"))
        view.admit(handle)
        obj = resolve(p, handle, view)
    if handle is None or handle.kind == "project":
        records = [_track_record(p, track, rev, times) for track in p.tracks if not hidden(track)]
        title = t("Tracks", "音轨")
        empty = t("This timeline has no tracks visible in the editor.", "当前时间线没有可见音轨。")
    elif handle.kind == "track":
        records = [_clip_record(p, p.clip(cid), rev, times) for cid in obj.clips]
        title = t("Clips on ", "音轨片段 · ") + obj.name
        empty = t("This track has no clips.", "此音轨没有片段。")
    else:
        records = _asset_records(store, obj, rev)
        title = t("Takes of ", "录音版本 · ") + (obj.name or obj.id)
        empty = t("This clip has no takes.", "此片段没有录音版本。")
    card = _page(chat, records, args["first"], title, view)
    if not records:
        card["detail"] = empty
    return card


def _read(chat, steps):
    view = views.timeline(chat, steps[0].get("view") or views.DRAFT)
    p, rev = view.project, view.stamp()
    store = chat.studio.workflow.plans.store
    handle = handles.parse(steps[0]["handle"], ("project", "track", "clip", "asset"))
    view.admit(handle)
    obj = resolve(p, handle, view)
    times = store.times(p)
    if handle.kind == "project":
        record = _project_record(p, rev, store)
    elif handle.kind == "track":
        record = _track_record(p, obj, rev, times)
    elif handle.kind == "clip":
        record = _clip_record(p, obj, rev, times)
        record.update(trim_start_s=_round(obj.trim.get("start_s") or 0.), trim_end_s=_round(obj.trim.get("end_s")),
                      fade_out_s=_round(obj.trim.get("fade_out_s") or 0.))
        if obj.kind == "speech" and isinstance(text := obj.payload.get("text"), str):
            record["script"] = text[:400]
    else:
        fresh = handles.make(handle.kind, handle.id, rev)
        record, = [row for row in _asset_records(store, obj, rev) if row["handle"] == fresh]
        record["clip"] = handles.make("clip", obj.id, rev)
    if handle.kind != "asset" and not record.get("locked"):
        record["editable"] = editable(handle.kind)
    return dict(action="read", title=str(record.get("alias", handle.kind)), records=[record], view=view.public())


def _decibels(value):
    return round(20 * math.log10(value), 2) if value > 1e-9 else None


def _loudness(rate, channels, blocks):
    """Integrated loudness (EBU R128) of the measured blocks through the local ffmpeg, or None."""
    try:
        process = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-nostats", "-f", "f32le", "-ar", str(rate), "-ac", str(channels),
             "-i", "pipe:0", "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError:
        return None
    try:
        for block in blocks:
            process.stdin.write(block.astype("<f4").tobytes())
        process.stdin.close()
        err = process.stderr.read().decode("utf-8", errors="replace")
        process.wait(timeout=60)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        process.kill()
        return None
    summary = err.rpartition("Summary:")[2]
    for line in summary.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "I:" and parts[2] == "LUFS":
            try:
                value = float(parts[1])
            except ValueError:
                return None
            return value if value > -70 else None
    return None


def _measure(chat, steps):
    """Peak, RMS and loudness of a clip, a track or the whole mix, as it plays, before the mix limiter.

    It renders the view privately: a pending draft's after-state is measured without saving anything.
    """
    view = views.timeline(chat, steps[0].get("view") or views.DRAFT)
    store = chat.studio.workflow.plans.store
    handle = handles.parse(steps[0]["handle"], ("project", "track", "clip"))
    view.admit(handle)
    obj = resolve(view.project, handle, view)
    mix = deepcopy(view.project)
    times = store.times(mix)
    selected = None
    if handle.kind in ("track", "clip"):
        track = mix.track(obj.track if handle.kind == "clip" else obj.id)
        if handle.kind == "clip":
            track.clips = [obj.id]
        for other in mix.tracks:
            other.solo = False
        track.mute = False
        selected = {track.id}
    stream = mix_stream.Timeline(mix, store.artifacts, selected, times=times)
    if handle.kind == "clip":
        start, seconds = times[obj.id]
    else:
        start, seconds = 0., stream.frames / stream.rate
    a = round(start * stream.rate)
    b = min(stream.frames, a + round(min(seconds, MEASURE_S) * stream.rate))
    if b <= a:
        raise ProjectError.refused("There is no audio to measure here.", code="nothing_to_measure")
    peak, total, count = 0., 0., 0

    def blocks():
        nonlocal peak, total, count
        for block in stream.blocks(start=a, stop=b):
            peak = max(peak, float(abs(block).max(initial=0)))
            total += float((block.astype("float64") ** 2).sum())
            count += block.size
            yield block

    loudness = _loudness(stream.rate, stream.channels, blocks())
    if loudness is None:
        # Without a loudness reading the pass may have stopped early: read the audio once more for peak and RMS.
        peak, total, count = 0., 0., 0
        for _ in blocks():
            pass
    record = dict(handle=handles.make(handle.kind, handle.id, view.stamp()), seconds=round((b - a) / stream.rate, 3),
                  peak_dbfs=_decibels(peak), rms_dbfs=_decibels(math.sqrt(total / count)) if count else None)
    if loudness is not None:
        record["integrated_lufs"] = round(loudness, 1)
    if seconds > MEASURE_S:
        record["partial"] = True
        record["measured_first_s"] = MEASURE_S
    t = chat.t
    return dict(action="measure", title=t("Measurement", "测量"), records=[record], view=view.public(),
                detail=t("Measured as it plays, before the mix limiter.", "按播放状态测量，未经混音限幅。"))


def timeline_reads(chat):
    ctx = chat.ctx
    if not offered(chat) or not getattr(chat, "project", None) or ctx.get("dirty") or "rangeStart" in ctx:
        return {}
    return {
        "list": Operation("List the open project's tracks, a track's clips or a clip's takes, each with a handle "
                          "for later calls and its current values, including a pending draft's. Read before you change anything.",
                          ListArgs, _list, read_only=True, independent_read=True, external=False, label="List", label_zh="列出"),
        "read": Operation("Read every property of one handle, including which properties set may change and their bounds.",
                          ReadArgs, _read, read_only=True, independent_read=True, external=False, label="Read", label_zh="读取"),
        "measure": Operation("Measure peak, RMS and integrated loudness of a clip, a track or the whole mix as it plays, "
                             "including a pending draft's changes.",
                             ReadArgs, _measure, read_only=True, independent_read=True, external=False, label="Measure", label_zh="测量"),
    }


def draft_operations(chat, prepare):
    """The draft tools, in the selection's timeline transaction. Offered only to the model."""
    if not offered(chat):
        return {}
    common = dict(transaction="timeline", external=False)
    return {
        "set": Operation("Change declared properties of a clip, track or project by handle. Read first: read lists "
                         "what each object may change and the bounds.", SetArgs, prepare, label="Set properties",
                         label_zh="设置属性", changes=_PROPERTIES, **common),
        "place": Operation("Move a clip by handle to a start time, on its own or another anchored track.",
                           PlaceArgs, prepare, label="Place clip", label_zh="放置片段", **common),
        "split": Operation("Split a clip by handle at an offset from its trimmed start. The left part keeps the handle.",
                           SplitArgs, prepare, label="Split clip", label_zh="拆分片段", **common),
        "remove": Operation("Remove a clip or a whole track by handle from the timeline. Media files are kept.",
                            RemoveArgs, prepare, label="Remove", label_zh="移除", **common),
    }


def _fixed(chat, p, track):
    from .timeline_ops import _fixed_track

    fixed = _fixed_track(chat)
    if fixed and track.id != fixed:
        raise ProjectError.refused(chat.t("Use the selected clip's track only.", "只能使用所选片段所在的音轨。"))


def _guard_clip(chat, p, clip):
    track = p.track(clip.track)
    if _protected(p, track) or clip.extra.get(LOCKED):
        raise ProjectError.refused(chat.t("This clip is protected.", "此片段受保护。"), code="protected")
    _fixed(chat, p, track)


def _guard_track(chat, p, track):
    from .timeline_ops import _guard_track as guard

    try:
        guard(p, track, chat.t)
    except ProjectError:
        raise ProjectError.refused(chat.t("This track is protected.", "此音轨受保护。"), code="protected") from None
    _fixed(chat, p, track)


def _snapshot(draft, p):
    return draft.times(p), {cid: deepcopy(clip) for cid, clip in p.clips.items()}


def _ripple(chat, draft, p, before, exclude):
    """A step may change only its own objects. Flow tracks can move neighbours; refuse that here."""
    times, clips = before
    after = draft.times(p)
    for cid in (times.keys() & after.keys()) - set(exclude):
        if times[cid] != after[cid] or clips[cid] != p.clips.get(cid):
            raise ProjectError.refused(chat.t("This edit would move other clips. Edit the flow track manually.",
                                              "此操作会移动其他片段，请手动编辑顺序音轨。"), code="ripple")


def _selected(chat, cid):
    bound = copy(chat)
    bound.ctx = dict(chat.ctx, clip=cid)
    return bound


def stage(edit, draft, chat, step, *, title):
    """Stage one primitive on the timeline draft. Returns the change for the card."""
    from . import timeline_ops as tl

    t, p = chat.t, draft.project
    args = dict(step)
    op = args.pop("op")
    kinds = {"set": ("clip", "track", "project"), "place": ("clip", "draft"), "split": ("clip",),
             "remove": ("clip", "track")}[op]
    handle = handles.parse(args.pop("handle"), kinds)
    # Handles name objects in the view the model read: the draft this edit extends, or the saved project.
    view = views.timeline(chat)
    if handle.kind == "draft":
        return _place_draft(chat, draft, p, handle, args, title, view)
    view.check(handle)
    obj = resolve(p, handle)
    before = _snapshot(draft, p)
    target, at, affected = None, None, ()
    details = tl._details({k: v for k, v in args.items() if k != "track"}, t)
    if op == "set":
        allowed = EDITABLE[handle.kind]
        if extra := sorted(args.keys() - set(allowed)):
            raise ProjectError.refused(t("These properties cannot be set on this object.", "此对象不能设置这些属性。"),
                                       code="not_editable", fields=extra, allowed=list(allowed))
        if handle.kind == "clip":
            _guard_clip(chat, p, obj)
            label = obj.name or obj.id
            target, at = tl._clip_edit(draft, _selected(chat, obj.id), "timeline_clip", dict(args))
            affected = (obj.id,)
        elif handle.kind == "track":
            _guard_track(chat, p, obj)
            label = obj.name
            track, _, at, previous = tl._track_edit(draft, chat, "timeline_track", dict(args), obj.id)
            details = tl._track_details(chat, args, track, previous, None)
            affected = tuple(track.clips)
            if not ({"gain_db", "mute", "solo"} & args.keys()):
                at = None
        else:
            if p.kind == book_project.KIND or tl._fixed_track(chat):
                raise ProjectError.refused(t("This project's settings are fixed here.", "此处不能修改项目设置。"),
                                           code="protected")
            label = p.name
            draft.change(p.id, **args)
    elif op == "place":
        _guard_clip(chat, p, obj)
        label = obj.name or obj.id
        destination = p.track(obj.track)
        if args.get("track"):
            dest = handles.parse(args["track"], ("track",))
            view.check(dest)
            destination = resolve(p, dest)
            if _protected(p, destination):
                raise ProjectError.refused(t("This track is protected.", "此音轨受保护。"), code="protected")
            _fixed(chat, p, destination)
            details.insert(0, t("Destination", "目标音轨") + " · " + destination.name)
        if destination.layout != "anchored":
            raise ProjectError.refused(t("Choose an editable anchored track.", "请选择可编辑的固定音轨。"), code="flow_track")
        draft.change_clip(p.id, obj.id, track=destination.id, start_s=args["start_s"])
        target, at, affected = obj.id, args["start_s"], (obj.id,)
    elif op == "split":
        _guard_clip(chat, p, obj)
        label = obj.name or obj.id
        if p.track(obj.track).layout != "anchored":
            raise ProjectError.refused(t("Split clips on anchored tracks only.", "只能拆分固定音轨上的片段。"), code="flow_track")
        target, at = tl._clip_edit(draft, _selected(chat, obj.id), "split_clip", dict(args))
        affected = (obj.id,)
    else:
        if handle.kind == "clip":
            _guard_clip(chat, p, obj)
            if not tl.may_delete_clip(chat, obj.id):
                raise ProjectError.refused(t("Only the selected clip can be removed here.", "此处只能移除所选片段。"),
                                           code="protected")
            label = obj.name or obj.id
            at = draft.times(p).get(obj.id, (None,))[0]
            draft.delete_clip(p.id, obj.id)
            affected = (obj.id,)
            details = [t("Remove clip", "移除片段") + " · " + label]
        else:
            _guard_track(chat, p, obj)
            if not tl.may_delete_track(chat, chat.project):
                raise ProjectError.refused(t("Whole tracks cannot be removed here.", "此处不能移除整条音轨。"), code="protected")
            label = obj.name
            starts = [start for cid, (start, _) in draft.times(p).items() if cid in obj.clips]
            at = min(starts, default=None)
            affected = tuple(obj.clips)
            draft.delete_track(p.id, obj.id)
            details = [t("Remove track", "移除音轨") + " · " + label,
                       t(f"Entire track · {len(affected)} clips", f"整条音轨 · {len(affected)} 个片段")]
    _ripple(chat, draft, p, before, affected)
    if draft.duration_s(p) > MAX_S:
        raise ProjectError.refused(t("The timeline exceeds 24 hours.", "时间线超过 24 小时。"))
    if target and draft.times(p)[target][1] <= 0:
        raise ProjectError.refused(t("The selected take is shorter than the trim.", "所选录音短于裁剪范围。"))
    if op == "set" and not ({"gain_db", "pan", "start_s", "trim_start_s", "trim_end_s", "fade_out_s",
                             "mute", "solo", "sample_rate", "channels"} & args.keys()):
        at = None
    return tl._Change(title, label, details, at, target, affected)


def _place_draft(chat, draft, p, handle, args, title, view):
    """Add a run_code program's draft audio as a new clip on an anchored track of the draft."""
    from . import run_code
    from . import timeline_ops as tl

    t = chat.t
    key = handle.id
    store = chat.studio.workflow.plans.store
    if handle.revision != key[:8] or not store.artifacts.exists(key) or store.artifacts.record(key).get("op") != run_code.OP:
        raise handles.unknown()
    if not args.get("track"):
        raise ProjectError.refused(t("Choose the destination track for new audio.", "请为新音频选择目标音轨。"),
                                   code="missing_track")
    dest = handles.parse(args["track"], ("track",))
    view.check(dest)
    destination = resolve(p, dest)
    _guard_track(chat, p, destination)
    if destination.layout != "anchored":
        raise ProjectError.refused(t("Choose an editable anchored track.", "请选择可编辑的固定音轨。"), code="flow_track")
    before = _snapshot(draft, p)
    _, clip = draft.add_clip(p.id, destination.id, takes=[key], name=t("Program audio", "程序音频"),
                             start_s=args["start_s"])
    _ripple(chat, draft, p, before, (clip.id,))
    if draft.duration_s(p) > MAX_S:
        raise ProjectError.refused(t("The timeline exceeds 24 hours.", "时间线超过 24 小时。"))
    details = [t("New clip from draft audio", "来自草稿音频的新片段") + " · " + destination.name,
               t("Start", "开始") + f" · {args['start_s']:g} s"]
    return tl._Change(title, clip.name, details, args["start_s"], clip.id, (clip.id,))


# ---- books: chapters and lines, read only ------------------------------------------------------


def _chapter(chat, n, view):
    """A chapter's lines and their voice positions as the view shows them. A pending chapter draft is its after-state."""
    from kakapo.studio import scene_copy

    shelf = chat.studio.workflow.shelf
    title, project, clips = scene_copy._saved(shelf, chat.ctx["book"], n)
    lines, results, pans = [], {}, {}
    if project:
        state, _ = shelf.chapters.read(project)
        lines, results = state.get("lines", []), state.get("results", {})
        positions = book_project.voice_positions(view.chapter(project))
        pans = {i: positions.get(clip.id, 0.) for i, clip in enumerate(clips)}
    content = [[line.get(book_project.LINE_ID), line.get("text"), line.get("voice"), line.get("label"), line.get("key")]
               for line in lines]
    return title, lines, results, pans, content


def _line_record(line, i, results, pans, rev, n):
    take = results.get(line.get("key")) or {}
    seconds = take.get("dur")
    text = str(line.get("text") or "")
    return dict(handle=handles.make("line", line[book_project.LINE_ID], rev), alias=text[:48], line=i, chapter=n,
                speaker=str(line.get("label") or line.get("voice") or "")[:64], voice=str(line.get("voice") or "")[:64],
                text=text[:400], recorded=bool(take), pan=_round(float(pans.get(i - 1, 0.))),
                take_seconds=round(seconds, 2) if isinstance(seconds, (int, float)) and math.isfinite(seconds) else None)


def _book_list(chat, steps):
    args = steps[0]
    shelf, t = chat.studio.workflow.shelf, chat.t
    # Resolve the view before the locks: checking a chapter draft reads the book under them.
    view = views.book(chat, args.get("view") or views.DRAFT)
    with shelf.lock, shelf.chapters.store.lock:
        book = shelf.get(chat.ctx["book"])
        chapters = [dict(n=c["n"], title=c.get("title") or "") for c in book["chapters"]]
        if not args.get("handle"):
            rev = view.stamp(chapters)
            records = [dict(handle=handles.make("chapter", c["n"], rev), alias=c["title"] or f"Chapter {c['n']}",
                            chapter=c["n"]) for c in chapters]
            return _page(chat, records, args["first"], t("Chapters", "章节"), view)
        handle = handles.parse(args["handle"], ("chapter",))
        n = int(handle.id) if handle.id.isdigit() else None
        if n is None or not any(c["n"] == n for c in book["chapters"]):
            raise view.missing()
        view.admit(handle, chapters)
        title, lines, results, pans, content = _chapter(chat, n, view)
    rev = view.stamp(content)
    records = [_line_record(line, i, results, pans, rev, n) for i, line in enumerate(lines, 1)
               if isinstance(line.get(book_project.LINE_ID), str)]
    return _page(chat, records, args["first"], title[:160], view)


def _book_read(chat, steps):
    handle = handles.parse(steps[0]["handle"], ("line",))
    n = chat.ctx.get("chapter")
    if not n:
        raise ProjectError.refused(chat.t("Open the chapter to read its lines.", "请打开章节以读取台词。"), code="no_chapter")
    shelf = chat.studio.workflow.shelf
    view = views.book(chat, steps[0].get("view") or views.DRAFT)
    with shelf.lock, shelf.chapters.store.lock:
        title, lines, results, pans, content = _chapter(chat, n, view)
    view.admit(handle, content)
    rev = view.stamp(content)
    for i, line in enumerate(lines, 1):
        if line.get(book_project.LINE_ID) == handle.id:
            record = _line_record(line, i, results, pans, rev, n)
            record["text"] = str(line.get("text") or "")[:4000]
            return dict(action="read", title=record["alias"], records=[record], view=view.public())
    raise view.missing()


class BookReadArgs(Args):
    handle: str = _handle("A line handle from list on the open chapter.")
    view: Literal[views.NAMES] = _view()


def book_reads(chat):
    if not offered(chat) or getattr(chat, "project", None) or not chat.ctx.get("book"):
        return {}
    return {
        "list": Operation("List the book's chapters, or a chapter's lines, each with a handle and current values, "
                          "including a pending draft's.",
                          ListArgs, _book_list, read_only=True, independent_read=True, external=False, label="List", label_zh="列出"),
        "read": Operation("Read one line of the open chapter by handle, with its full text.",
                          BookReadArgs, _book_read, read_only=True, independent_read=True, external=False, label="Read", label_zh="读取"),
    }
