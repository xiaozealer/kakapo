"""Typed timeline tools. The ordinary editor's mutations run on a private project until approved."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Literal

import numpy as np
from pydantic import Field

from kakapo import book_project
from kakapo.project import mixdown
from kakapo.project.model import MAX_S, ProjectError
from kakapo.project.store import LOCKED, ProjectStore, hidden
from kakapo.reviewer import mix_stream
from kakapo.studio import edit_subjects, transcript_session

from . import draft_log, drafts, primitives, selection
from .context import editable
from .feedback import Issue, Preflight, TargetName
from .planning import Args, Caller, Operation, Patch, Planner, caller
from .preview import Edit, audible, fingerprint, verify_media, wav
from .quantities import Gain, Hertz, Pan, Seconds, TrackLevel
from .registry import label as action_label


class ProjectSettings(Patch):
    name: str = Field(default=None, min_length=1, max_length=200, description="New project title")
    sample_rate: Hertz = Field(default=None, ge=8000, le=192000, description="Project sample rate in Hz. Convert kHz to Hz.")
    channels: int = Field(default=None, ge=1, le=2, description="Audio format: mono = 1, stereo = 2")


class AddTrack(Args):
    name: str = Field(min_length=1, max_length=200, description="Name of the new track")
    kind: Literal["dialogue", "music", "effects", "reference"] = Field(description="Purpose of the new track")
    layout: Literal["anchored", "flow"] = Field(default="anchored", description=(
        "Anchored clips use absolute times. Flow clips follow the previous clip."))


class TrackTarget(Patch):
    track: TargetName = Field(default=None, min_length=1, max_length=200,
                       description="Unique visible name from the project. For settings, omit to target the selected clip's track.")


class TrackSettings(TrackTarget):
    name: str = Field(default=None, min_length=1, max_length=200, description="New name for the target track")
    gain_db: TrackLevel = Field(default=None, ge=-60, le=24, description="Set the track level in dB. Omit for a relative change.")
    gain_change_db: Gain = Field(default=None, ge=-24, le=24, description="Relative dB change, positive louder or negative quieter")
    mute: bool = Field(default=None, description="True silences this track. False unmutes it.")
    solo: bool = Field(default=None, description="True adds this track to the solo group. False removes it from solo.")
    position: int = Field(default=None, ge=1, description="One-based display order")


class Place(Patch):
    destination: TargetName = Field(default=None, min_length=1, max_length=200, description="Exact name of the unlocked anchored track to receive the clip")
    start_s: Seconds = Field(default=None, ge=0, le=MAX_S, description="Absolute timeline start in seconds. Leaves source trim unchanged.")


class ClipSettings(Place):
    name: str = Field(default=None, min_length=1, max_length=200, description="New name for the selected clip")
    trim_start_s: Seconds = Field(default=None, ge=0, le=MAX_S, description="Trim from the beginning to this source time (seconds), independent of placement")
    trim_end_s: Seconds = Field(default=None, gt=0, le=MAX_S, description="End time in seconds from the original take start, before trimming")
    restore_trim: bool = Field(default=None, description="True clears trim and fade. Omit trim and fade fields when restoring.")
    fade_out_s: Seconds = Field(default=None, ge=0, le=30, description="End fade duration in seconds. Zero removes the fade.")
    gain_db: Gain = Field(default=None, ge=-60, le=24, description="Set the clip level in dB. Omit for a relative change.")
    gain_change_db: Gain = Field(default=None, ge=-24, le=24, description="Relative dB change, positive louder or negative quieter")
    pan: Pan = Field(default=None, ge=-1, le=1, description="Stereo position as signed fraction, negative left, zero center, positive right. Convert percent by dividing by 100.")


class SpeechText(Args):
    text: str = Field(min_length=1, max_length=4000, description="Proposed replacement script. Preserve supplied copy. Audio is unchanged.")


class Split(Args):
    offset_s: Seconds = Field(gt=0, lt=MAX_S, description="Seconds from the trimmed clip's start")


class ChooseTake(Args):
    take: int = Field(ge=1, description="One-based take number")


class _Draft(ProjectStore):
    """Use ProjectStore validation, placement, transcript history and flow linking without disk writes."""

    def __init__(self, edit):
        super().__init__(edit.store.workspace, edit.store.artifacts)
        self.project = edit.after

    def load(self, pid):
        if pid != self.project.id:
            raise ProjectError("The project changed.")
        return self.project

    def save(self, p):
        self.settle(p)
        return p


def _cut_source(clip):
    transcript = clip.checks.get("transcript")
    if clip.kind != "audio" or not isinstance(transcript, dict) or transcript.get("take") != clip.take:
        return None
    mapping = transcript.get("source_map")
    source = mapping.get("source") if isinstance(mapping, dict) else None
    if source in clip.takes and source != clip.take:
        return source
    return None


def _fixed_track(chat):
    """The launcher's selected clip can address only its own saved track."""
    if chat.ctx.get("_fixed_selection") == "clip":
        return chat.project.clip(chat.ctx["clip"]).track
    return None


def may_delete_track(chat, p):
    """Whole tracks may be removed only where delete_track is offered: not in a chapter, not a fixed selection."""
    return not chat.ctx.get("direct") and p.kind != book_project.KIND and not _fixed_track(chat)


def may_delete_clip(chat, cid):
    """A clip may be removed where delete_clip is offered: under a fixed selection, only the selected clip."""
    return not chat.ctx.get("direct") and (not _fixed_track(chat) or cid == chat.ctx.get("clip"))


def removes(edit):
    """True when a draft drops any clip or track it started with, however many steps it took."""
    before, after = edit.before, edit.after
    return bool(before.clips.keys() - after.clips.keys()) or bool(
        {t.id for t in before.tracks} - {t.id for t in after.tracks})


def catalog(chat):
    ctx, p = chat.ctx, chat.project
    if (not p or ctx.get("dirty") or "rangeStart" in ctx or chat.previous.get("level")
            or (chat.previous.get("pending") and drafts.stack_base(chat.previous, p) is None)):
        # A pending timeline draft from timeline edits can be extended; any other pending preview cannot.
        return {}
    chapter = p.kind == book_project.KIND
    if chapter:
        # The Script strip deliberately sends just a project and backing
        # clip. Bind through that project's own link, never a guessed book.
        link = p.extra.get(book_project.LINK)
        if ctx.get("book") or ctx.get("chapter"):
            if not ctx.get("book") or not ctx.get("chapter") or not book_project.linked(p, ctx["book"], ctx["chapter"]):
                return {}
        elif not (ctx.get("clip") and isinstance(link, dict) and link.get("book") and link.get("chapter")
                  and book_project.narration_track(p)):
            return {}
    tools = {}
    if not ctx.get("direct"):
        tools["timeline_track"] = Operation("Set mute, solo, constant gain, name or order for one entire track, including pauses. Use one call per track.",
                                           TrackSettings, prepare, transaction="timeline", label="Track settings", label_zh="音轨设置",
                                           changes=tuple(k for k in TrackSettings.model_fields if k != "track"))
        if may_delete_track(chat, p):
            tools.update({
                "timeline_project": Operation("Rename the open project or change the audio format for all tracks.",
                                              ProjectSettings, prepare, transaction="timeline", label="Project settings", label_zh="项目设置",
                                              changes=tuple(ProjectSettings.model_fields)),
                "add_track": Operation("Add an empty track to the open project. No audio is created.", AddTrack, prepare, transaction="timeline", label_zh="添加音轨"),
                "delete_track": Operation("Remove the entire track and all its clips. Exact track name required.", TrackTarget, prepare, label_zh="删除音轨"),
            })
        # General draft tools by handle, in the same transaction: one draft and one approval.
        tools.update(primitives.draft_operations(chat, prepare))
        tools.update(branch_operations(chat))
    if cid := ctx.get("clip"):
        try:
            clip = editable(p, cid)
        except ProjectError:
            return tools
        if p.track(clip.track) is book_project.narration_track(p):
            return tools
        if clip.status == "ok" and clip.take:
            tools["timeline_clip"] = Operation("Edit only the selected clip's position, trim, end fade, name, gain or pan. Keep the source take.",
                                               ClipSettings, prepare, transaction="timeline", label="Edit clip", label_zh="编辑片段",
                                               changes=tuple(ClipSettings.model_fields))
            if clip.kind == "speech":
                tools["edit_speech_text"] = Operation("Replace only the selected speech clip's script. Regenerate separately to hear the new words.",
                                                      SpeechText, prepare, transaction="timeline", label="Edit script only", label_zh="编辑配音文本")
            if _cut_source(clip) and not any(clip.trim.get(k) for k in ("start_s", "end_s", "fade_out_s")):
                tools["undo_cuts"] = Operation("Restore the selected recording and transcript before its last cuts.",
                                               Args, prepare, transaction="timeline", label="Undo transcript cuts", label_zh="撤销转写剪辑")
            if len(clip.takes) > 1:
                tools["choose_take"] = Operation("Select an existing take of this clip without generating audio.",
                                                 ChooseTake, prepare, transaction="timeline", label="Switch take", label_zh="切换录音版本")
            if p.track(clip.track).layout == "anchored":
                tools["split_clip"] = Operation("Split the selected clip at a clip-relative offset. Later steps target the left part.",
                                                Split, prepare, transaction="timeline", label_zh="拆分片段")
                tools["duplicate_clip"] = Operation("Duplicate the selected clip at a specified start or directly after it. Further steps target the original.",
                                                    Place, prepare, transaction="timeline", label_zh="复制片段")
        tools["delete_clip"] = Operation("Remove only the selected clip from the timeline. Keep the track and original media.", Args, prepare, label_zh="删除片段")
    return tools


def _provided(name):
    """A proposed title is new content, never an existing track identifier."""
    return name.isprintable() and bool(name.strip())


def _resolve_track(p, name, chat, *, field="track", optional=False):
    """Bind a named track or the original selection. Never infer a different destination from a prefix."""
    t, cid = chat.t, chat.ctx.get("clip")
    visible = [x for x in p.tracks if not hidden(x)]
    if name:
        track = selection.unique_track(visible, name)
        if track is None:
            # The selected clip already identifies one track; the caller may omit the name.
            implicit = bool(optional and cid)
            raise Preflight(t("Specify one exact, unique track name.", "请明确指定唯一的音轨名称。"),
                            Issue.TARGET, field=field, allow_implicit=implicit, choices=selection.track_choices(visible))
    elif cid:
        original = chat.project.clip(cid).track
        if original != p.clip(cid).track:
            raise ProjectError.refused(t("Name the track to adjust after moving the clip.", "移动片段后，请指明要调整的音轨。"))
        track = p.track(original)
    else:
        raise ProjectError.refused(t("Name the track to change.", "请指明需要修改的音轨。"))
    if (fixed := _fixed_track(chat)) and track.id != fixed:
        raise ProjectError.refused(t("Use the selected clip's track only.", "只能使用所选片段所在的音轨。"))
    return track


def _track(p, name, chat, *, destination=False, optional=False):
    return _resolve_track(p, name, chat, field="destination" if destination else "track", optional=optional)


def _bind_track_batch(chat, steps):
    """Bind all named tracks to saved IDs before any level, order or name changes.

    Single-target plans and draft destinations retain step-by-step resolution.
    """
    ordinary = [None] * len(steps)
    if caller(chat) is Caller.FORM or len(steps) < 2 or any(s["op"] != "timeline_track" for s in steps):
        return ordinary
    p, t = chat.project, chat.t

    # Bind the complete list before a rename or reorder could redirect a later step.
    def resolve(step):
        track = _resolve_track(p, step.get("track"), chat)
        _guard_track(p, track, t)
        return track

    tracks = selection.bind_tracks(steps, resolve, renames=(s["name"] for s in steps if "name" in s))
    return [track.id for track in tracks]


def _guard_track(p, track, t):
    if hidden(track) or track.extra.get(LOCKED) or track is book_project.narration_track(p):
        raise ProjectError.refused(t("This track is protected.", "此音轨受保护。"))
    for cid in track.clips:
        editable(p, cid)


def _copy(draft, c, track, at):
    """Preserve alternate takes, transcript history, processing and metadata. Placement belongs to the new clip."""
    p = draft.project
    _, copy = draft.add_clip(p.id, track.id, c.takes, c.name, c.kind, deepcopy(c.payload), start_s=at)
    copy.chosen, copy.gain_db, copy.pan, copy.mute = c.chosen, c.gain_db, c.pan, c.mute
    copy.trim, copy.checks, copy.extra = deepcopy((c.trim, c.checks, c.extra))
    return copy


def _clip_edit(draft, chat, op, args):
    # Clip tools act on the saved selection only. They have no target argument.
    p, t = draft.project, chat.t
    c = editable(p, chat.ctx["clip"])
    track = p.track(c.track)
    if track is book_project.narration_track(p):
        raise ProjectError.refused(t("Edit narration in Script.", "请在脚本中编辑旁白。"))
    if destination := args.pop("destination", None):
        track = _track(p, destination, chat, destination=True)
        if track.layout != "anchored" or hidden(track) or track is book_project.narration_track(p):
            raise ProjectError.refused(t("Choose an editable anchored track.", "请选择可编辑的固定音轨。"))
        args["track"] = track.id
    start, duration = draft.times(p)[c.id]
    target, at = c.id, start
    if op == "delete_clip":
        draft.delete_clip(p.id, c.id)
        target = None
    elif op == "edit_speech_text":
        draft.change_clip(p.id, c.id, payload_patch={"text": args["text"]})
    elif op == "undo_cuts":
        source = _cut_source(c)
        if not source:
            raise ProjectError(t("The edited recording has changed.", "已编辑的录音已更改。"))
        transcript_session.request(draft, p.id, c.id, "undo", {"source": source, "take": c.take})
    elif op == "choose_take":
        draft.choose_take(p.id, c.id, args["take"] - 1)
    elif op == "split_clip":
        offset = args["offset_s"]
        if offset >= duration or duration - offset < (c.trim.get("fade_out_s") or 0):
            raise Preflight(t("Split inside the clip before its final fade.", "请在片段末尾淡出之前拆分。"), Issue.POSITION, field="offset_s")
        point = (c.trim.get("start_s") or 0) + offset
        at = start + offset
        right = _copy(draft, c, track, at)
        draft.change_clip(p.id, c.id, trim={"end_s": point, "fade_out_s": 0})
        draft.change_clip(p.id, right.id, trim={"start_s": point})
    elif op == "duplicate_clip":
        at = args.get("start_s", start + duration)
        target = _copy(draft, c, track, at).id
    else:
        trim = {key.removeprefix("trim_"): args.pop(key) for key in ("trim_start_s", "trim_end_s", "fade_out_s") if key in args}
        if args.pop("restore_trim", False):
            if trim:
                raise ProjectError.refused(t("Restore the full take or select new trim points.", "请恢复完整录音或指定新的裁剪点。"))
            args["trim"] = {"start_s": 0., "end_s": None, "fade_out_s": 0.}
        elif trim:
            if trim.get("end_s", 0) > (draft.take_dur(c.take) or 0):
                raise Preflight(t("The trim exceeds the take length.", "裁剪位置超出素材时长。"), Issue.DURATION, field="trim_end_s")
            args["trim"] = trim
        if "pan" in args and p.channels != 2:
            raise ProjectError.refused(t("Positioning needs a stereo project.", "声像定位需要立体声项目。"))
        if not args:
            raise ProjectError.refused(t("Specify the clip change.", "请指定片段修改。"))
        _level(args, c, t)
        draft.change_clip(p.id, c.id, **args)
        at, seconds = draft.times(p)[c.id]
        fade = c.trim.get("fade_out_s") or 0
        if fade > seconds:
            raise Preflight(t("Choose a shorter fade.", "请选择更短的淡出时长。"), Issue.DURATION, field="fade_out_s")
        if "fade_out_s" in trim or "end_s" in trim:
            at += seconds - fade
    if target and draft.times(p)[target][1] <= 0:
        raise ProjectError.refused(t("The selected take is shorter than the trim.", "所选录音短于裁剪范围。"))
    return target, at


def _audition_stream(edit, project, omitted):
    """Resolve placements once, before skipping unfinished clips on the private mix."""
    view = deepcopy(audible(project))
    times = edit.store.times(view)
    playing = mixdown.playing_tracks(view)
    for track in playing:
        missing = {c.id for c in mixdown.unmuted_clips(view, track) if not c.take or c.status != "ok"}
        if missing:
            omitted.update(missing)
            track.clips = [cid for cid in track.clips if cid not in missing]
    if any(c for track in playing for c in mixdown.unmuted_clips(view, track)):
        return mix_stream.Timeline(view, edit.store.artifacts, times=times)


def _window(stream, project, start, seconds):
    """Mix the overlap at native rate. Pad after limiting so the saved tail stays exact."""
    rate = project.sample_rate
    a, count = round(start * rate), max(1, round(seconds * rate))
    if stream is None or a >= stream.frames:
        return wav(np.zeros((count, project.channels), np.float32), rate), 0.
    b = min(a + count, stream.frames)
    guard = rate // 4
    left = max(0, a - guard)
    raw = np.concatenate(list(stream.blocks(start=left, stop=b + guard)))
    excerpt = mixdown.limit(raw, rate)[a - left:b - left]
    if len(excerpt) < count:
        excerpt = np.pad(excerpt, ((0, count - len(excerpt)), (0, 0)))
    # Only measure the audible interval. Guard samples are mixer state.
    peak = float(np.max(np.abs(raw[a - left:b - left]), initial=0))
    return wav(excerpt, rate), peak


@dataclass(frozen=True)
class _Comparison:
    audio: list
    omitted: set
    identical: bool = False
    peaks: tuple[float, float] = (0., 0.)

    def check(self, edit, card):
        """Report only facts about this sample. A pre-existing peak is not a new problem."""
        if not self.audio:
            return
        changes = edit_subjects.control_pair(edit.before, edit.after, card["subjects"])
        if not changes:
            return
        t = edit.t
        old, new = self.peaks
        if self.identical:
            card["details"].append(t("These controls make no difference in this excerpt. Check the full mix.",
                                     "这段试听中听不到调整前后的差别，请检查完整混音。"))
        if new > max(old, mixdown.CEILING):
            card["details"].append(t("The mix limiter is reducing peaks in this preview.",
                                     "这段试听中，限幅器正在压低峰值。"))
            card["control_check"] = dict(status="limiting", before_peak=old, after_peak=new,
                                         ceiling=mixdown.CEILING, changes=changes[:12])
        else:
            card["control_check"] = dict(status="identical" if self.identical else "measured", after_peak=new)


def _audition(edit, at):
    """Compare the same bounded timeline interval, including silence after either mix ends."""
    omitted = set()
    pair = [(edit.before, edit.t("Before", "原混音")), (edit.after, edit.t("Preview mix", "试听混音"))]
    streams = [_audition_stream(edit, p, omitted) for p, _ in pair]
    start = max(0., at - 1.5)
    # Snap the start on each source clock before computing the shared span.
    # A fractional frame at either boundary must not introduce a spurious sample.
    remaining = ((s.frames - round(start * s.rate)) / s.rate for s in streams if s is not None)
    seconds = min(12., max(remaining, default=0.))
    if seconds <= 0:
        return _Comparison([], omitted)
    (before, old), (after, new) = [_window(stream, project, start, seconds)
                                   for stream, (project, _) in zip(streams, pair)]
    audio = [edit.studio.listen(label, data) for (_, label), data in zip(pair, (before, after))]
    # Both excerpts use the same deterministic PCM16 encoder and fixed WAV header.
    return _Comparison(audio, omitted, before == after, (old, new))


def _level(args, target, t):
    if "gain_change_db" not in args:
        return
    if "gain_db" in args:
        raise ProjectError.refused(t("Choose either an absolute level or a relative change.", "请选择绝对音量或相对调整。"))
    level = round(target.gain_db + args.pop("gain_change_db"), 6)
    if not -60 <= level <= 24:
        raise Preflight(t("The resulting level must be between −60 and +24 dB.", "调整后音量应在 −60 至 +24 分贝之间。"), Issue.LEVEL, field="gain_change_db")
    args["gain_db"] = level


def _track_edit(draft, chat, op, args, track_id):
    p, t = draft.project, chat.t
    name = args.pop("track", None)
    if op == "delete_track" and not name:
        raise ProjectError.refused(t("Name the track to change.", "请指明需要修改的音轨。"))
    track = p.track(track_id) if track_id else _track(p, name, chat, optional=op == "timeline_track")
    _guard_track(p, track, t)
    if any(old.id == track.id for old in chat.project.tracks):
        _guard_track(chat.project, chat.project.track(track.id), t)
    label = track.name
    previous = {key: getattr(track, key) for key in ("gain_db", "name", "mute", "solo")}
    if "position" in args:
        previous["position"] = 1 + [x.id for x in p.tracks if not hidden(x)].index(track.id)
    at = min((start for key, (start, _) in draft.times(p).items() if key in track.clips), default=0.)
    if op == "delete_track":
        draft.delete_track(p.id, track.id)
    else:
        if "position" in args:
            if args["position"] > sum(not hidden(x) for x in p.tracks):
                raise Preflight(t("The track position is out of range.", "音轨位置超出范围。"), Issue.POSITION, field="position")
            args["index"] = args.pop("position") - 1
        _level(args, track, t)
        draft.change_track(p.id, track.id, **args)
    return track, label, at, previous


def _check_ripple(store, old, new, cid, t):
    """Even unchanged flow links can move neighbours after a trim or take switch."""
    before, after = store.times(old), store.times(new)
    for other in (before.keys() & after.keys()) - {cid}:
        if before[other] != after[other] or old.clip(other) != new.clip(other):
            raise ProjectError.refused(t("This edit would move other clips. Edit the flow track manually.",
                                 "此操作会移动其他片段，请手动编辑顺序音轨。"))


FIELD_LABELS = {
    "restore_trim": ("Restore full take", "恢复完整录音"), "text": ("New script", "新台词"),
    "name": ("Name", "名称"), "track": ("Track", "音轨"), "position": ("Track position", "轨道顺序"),
    "sample_rate": ("Rate (Hz)", "采样率 (Hz)"), "channels": ("Channels", "声道"),
    "kind": ("Track type", "音轨类型"), "layout": ("Layout", "布局"),
    "destination": ("Destination", "目标音轨"), "trim_start_s": ("Source in (s)", "素材入点 (秒)"),
    "trim_end_s": ("Source out (s)", "素材出点 (秒)"), "fade_out_s": ("Fade out (s)", "淡出 (秒)"),
    "start_s": ("Timeline start (s)", "时间线起点 (秒)"), "offset_s": ("Split at (clip seconds)", "片段拆分点 (秒)"),
    "gain_change_db": ("Change (dB)", "调整量 (dB)"),
    "gain_db": ("Level (dB)", "音量 (dB)"), "pan": ("Pan", "声像"), "take": ("Take", "录音版本"),
    "solo": ("Solo", "独奏"), "mute": ("Mute", "静音"),
}


def _details(args, t):
    switches = {True: t("On", "开启"), False: t("Off", "关闭")}
    return [f"{t(*FIELD_LABELS[k])} · {switches[v] if isinstance(v, bool) else v}" for k, v in args.items()]


def _check_names(chat, steps):
    """A new title must be printable text. The typed arguments, not the request wording, name the targets."""
    for step in steps:
        if "name" in step and not _provided(step["name"]):
            raise ProjectError.refused(chat.t("Please provide the exact name.", "请提供确切名称。"))


@dataclass(frozen=True)
class _Change:
    title: str
    label: str
    details: list[str]
    at: float | None
    target: str | None
    affected: tuple[str, ...]


def _track_details(chat, step, track, previous, selected):
    """Describe the actual resolved target and resulting values, including relative gains."""
    t = chat.t
    details = []
    for field, value in step.items():
        if field in ("op", "track"):
            continue
        key = "gain_db" if field == "gain_change_db" else field
        if key in previous:
            old, new = previous[key], getattr(track, key, value)
            if key == "gain_db":
                old, new = f"{old:g} dB", f"{new:g} dB"
            elif isinstance(old, bool):
                old = t("On", "开启") if old else t("Off", "关闭")
                new = t("On", "开启") if new else t("Off", "关闭")
            value = f"{old} → {new}"
        details.append(f"{t(*FIELD_LABELS[key])} · {value}")
    if selected and selected != track.id:
        details.append(t("Outside the selected clip’s track", "目标不是所选片段所在的音轨"))
    return details


def _stage(edit, draft, chat, step, *, title, track_id):
    if step["op"] in primitives.DRAFT_OPS:
        return primitives.stage(edit, draft, chat, step, title=title)
    t, p = chat.t, draft.project
    args = dict(step)
    op = args.pop("op")
    target, affected, at = None, (), 0.
    details = _details(args, t)
    # A clip edit may change only its own clip. Compare with the draft as it was before this step,
    # so earlier steps in the same draft are not mistaken for this one's side effects.
    start = None if op in {"timeline_project", "add_track", "timeline_track", "delete_track"} else deepcopy(p)
    if op == "timeline_project":
        label = p.name
        draft.change(p.id, **args)
    elif op == "add_track":
        _, track = draft.add_track(p.id, **args)
        label = track.name
    elif op in {"timeline_track", "delete_track"}:
        track, label, at, previous = _track_edit(draft, chat, op, args, track_id)
        selected = chat.project.clip(chat.ctx["clip"]).track if chat.ctx.get("clip") else None
        details = _track_details(chat, step, track, previous, selected)
        affected = tuple(track.clips)
        count = len(track.clips)
        details.append(t("Entire track · 1 clip" if count == 1 else f"Entire track · {count} clips",
                         f"整条音轨 · {count} 个片段"))
        if op == "delete_track" and affected:
            details.append(t("Remove clips", "移除片段") + " · " + ", ".join(
                chat.project.clip(cid).name or cid for cid in affected))
    else:
        cid = chat.ctx["clip"]
        label = p.clip(cid).name or cid
        if op == "timeline_clip" and {"gain_db", "gain_change_db", "pan"} & args.keys():
            details.append(t("Entire clip", "整个片段"))
        if op == "edit_speech_text":
            details.insert(0, t("Current script", "当前台词") + " · " + str(p.clip(cid).payload.get("text") or ""))
            details.append(t("Existing takes are unchanged. Generate again to hear the new script.",
                             "保留现有录音。请重新生成以听取新台词。"))
        target, at = _clip_edit(draft, chat, op, args)
        affected = (cid,)
        _check_ripple(edit.store, start, p, cid, t)
    if draft.duration_s(p) > MAX_S:
        raise ProjectError.refused(t("The timeline exceeds 24 hours.", "时间线超过 24 小时。"))
    audible_fields = step.keys() - {"op", "name", "position", "track"}
    if op in {"add_track", "edit_speech_text"} or (not audible_fields and op not in {
        "delete_clip", "delete_track", "duplicate_clip", "undo_cuts"
    }):
        at = None
    return _Change(title, label, details, at, target, affected)


def _bind_media(edit, card, changes, target):
    # Edit verifies a retained clip. A track or copy may include additional takes.
    # An extended draft also verifies every clip its earlier edits touched.
    affected = {cid for change in changes for cid in change.affected} | edit.affected
    edit.affected = set(affected)
    affected.update(edit.after.clips.keys() - edit.before.clips.keys())
    if target in edit.before.clips:
        affected.discard(target)
    keys = {clip.take for p in (edit.before, edit.after) for cid in affected if (clip := p.clips.get(cid))
            and clip.take and clip.status == "ok"}
    if keys:
        apply = card["execute"]

        def checked():
            with edit.store.lock:
                verify_media(edit.store, keys, edit.t)
                return apply()

        card["execute"] = checked
    return card


def _build(chat, steps, base, *, menu=None):
    """Stage one validated batch on a private draft: from base's after-state, or from the saved project."""
    t = chat.t
    menu = catalog(chat) if menu is None else menu
    planner = Planner(menu)
    steps = planner.validate({"steps": steps}).steps
    _check_names(chat, steps)
    track_ids = _bind_track_batch(chat, steps)
    edit = base.extended(chat.project) if base else Edit(chat.studio, chat.project, t)
    edit.stackable = True
    draft = _Draft(edit)
    changes = [_stage(edit, draft, chat, step, track_id=track_id,
                      title=action_label(step["op"], menu[step["op"]], chat.ctx.get("lang")))
               for step, track_id in zip(steps, track_ids, strict=True)]
    start = len(edit.lines)
    edit.lines = [*edit.lines, *(f"{i}. {change.title} · {change.label} — " + " · ".join(change.details)
                                 for i, change in enumerate(changes, start + 1))]
    audible_changes = [c for c in changes if c.at is not None]
    if audible_changes:
        focus = next((c for c in reversed(audible_changes) if c.target), audible_changes[0])
        edit.focus_at = focus.at
    if not edit.target:
        edit.target = next((change.target for change in changes if change.target), None)
    edit.affected |= {cid for change in changes for cid in change.affected}
    # Only a draft whose every edit is logged can be kept across a restart. A draft that started from
    # another producer (an arrangement, a transcript cut) stays in memory only.
    from .turns import address

    entry = draft_log.batch(steps, chat.ctx)
    if base is None:
        edit.log = draft_log.Log.start(chat.project.id, fingerprint(chat.project), address(chat.ctx), entry)
    elif base.log is not None:
        try:
            edit.log = base.log.appended(entry)
        except draft_log.LogError:
            edit.log = None
    else:
        edit.log = None
    return edit, steps, changes


def _offer(chat, edit, steps, changes):
    """One final audition and one revision-bound approval for the whole draft."""
    t = chat.t
    if changes:
        first = changes[0]
        op, title, label, details, target = steps[0]["op"], first.title, first.label, first.details, first.target
    else:
        # A fork or a switch re-offers the draft as it stands: describe it by its edits.
        op, title, label, details, target = (edit.offered or {}).get("action", "timeline_transaction"), "", "", [], None
    if len(edit.lines) > 1 or not changes:
        op = "timeline_transaction" if len(edit.lines) > 1 else op
        count = len(edit.lines)
        title = t(f"Preview {count} timeline edits", f"试听 {count} 项时间线编辑") if count > 1 else (
            (edit.offered or {}).get("title") or t("Preview timeline edit", "试听时间线编辑"))
        selected = chat.ctx.get("clip")
        targeted = edit.target or any(change.target for change in changes)
        if not targeted:
            target = None
        elif selected and changes and not all(step["op"] in primitives.DRAFT_OPS for step in steps):
            target = selected
        else:
            # General tools name their own clips by handle; the selection may be another clip or none.
            target = next((change.target for change in changes if change.target), edit.target)
        label = (chat.project.clip(target).name or target) if target in chat.project.clips else chat.project.name
        details = list(edit.lines)
    edit.target = target
    comparison = _Comparison([], set())
    if edit.focus_at is not None:
        comparison = _audition(edit, edit.focus_at)
    warning = t("Incomplete audio omitted from audition only.", "仅试听时跳过未完成的录音。") if comparison.omitted else None
    # A removal anywhere in the draft, alone or among other edits, keeps the destructive confirmation.
    confirm = t("Remove from timeline", "从时间线移除") if op in {"delete_clip", "delete_track", "remove"} or removes(edit) else None
    card = edit.offer(op, title, label, target=target, details=details, audio=comparison.audio, warning=warning, confirm=confirm)
    comparison.check(edit, card)
    if edit.log is not None and len(edit.log.branches) > 1:
        card["draftBranches"] = edit.log.listing()
    return _bind_media(edit, card, changes, target)


def prepare(chat, steps):
    """One private project, one final audition, one revision-bound approval for the entire request."""
    if steps and steps[0].get("op") in BRANCH_OPS:
        return branch(chat, steps)
    # A pending draft from earlier timeline edits on this selection is extended, not discarded:
    # one draft, one new approval for every change. Its old approval was retired by this follow-up.
    base = drafts.stack_base(chat.previous, chat.project)
    edit, steps, changes = _build(chat, steps, base)
    return _offer(chat, edit, steps, changes)


# Alternatives of a pending draft. Both re-offer the draft with one fresh approval; neither applies anything.
BRANCH_OPS = ("draft_fork", "draft_switch")


class Fork(Args):
    name: str = Field(min_length=1, max_length=40, pattern=draft_log.BRANCH.pattern,
                      description="Name for the new alternative, for example 'quieter'")


class Switch(Args):
    branch: str = Field(min_length=1, max_length=40, pattern=draft_log.BRANCH.pattern,
                        description="Name of an existing alternative of the pending draft")


def branch_operations(chat):
    """Offered only while a kept timeline draft is pending on this selection."""
    base = drafts.stack_base(chat.previous, chat.project) if chat.project else None
    if base is None or base.log is None:
        return {}
    return {
        "draft_fork": Operation(
            "Keep the pending draft as it is and continue in a new named alternative. The user approves one alternative.",
            Fork, prepare, label="New alternative", label_zh="新建备选方案"),
        "draft_switch": Operation(
            "Offer one alternative of the pending draft for approval: another one, or the active one again "
            "(a draft restored after a restart has no approval until it is offered again).",
            Switch, prepare, label="Switch alternative", label_zh="切换备选方案"),
    }


def branch(chat, steps):
    """Fork the pending draft, or switch to another of its alternatives. Always a fresh approval."""
    t = chat.t
    if len(steps) != 1:
        raise ProjectError.refused(t("Fork or switch alternatives in a step of its own.", "请单独执行备选方案操作。"))
    step = Planner(branch_operations(chat)).validate({"steps": steps}).steps[0]
    base = drafts.stack_base(chat.previous, chat.project)
    if base is None or base.log is None:
        raise ProjectError.refused(t("There is no kept draft to branch.", "没有可分支的草稿。"))
    try:
        if step["op"] == "draft_fork":
            log = base.log.forked(step["name"])
        else:
            log = base.log.switched(step["branch"])
    except draft_log.LogError as exc:
        raise ProjectError.refused(t(str(exc), str(exc))) from None
    if step["op"] == "draft_fork":
        # The new alternative starts as a copy: the same draft, offered under its new name.
        edit = base.extended(chat.project)
        edit.log = log
        edit.offered = base.offered
        return _offer(chat, edit, [], [])
    # Switching to the active alternative offers the pending draft again; another one is replayed from the base.
    replayed = replay(chat, log, base=base if step["branch"] == base.log.active else None)
    if replayed.edit is None:
        raise ProjectError.refused(t("No edit of that alternative still applies. Make the edits again.",
                                     "该备选方案中的编辑已无法应用，请重新编辑。"))
    card = _offer(chat, replayed.edit, [], [])
    if replayed.stale:
        card["state"]["draft_restore"] = dict(status="stale", stale=replayed.stale, needs_offer=False)
    return card


def restore(studio, ctx, project, t, kept):
    """Rebuild a chat's kept draft after a restart. Returns state for the chat's previous turn.

    The draft comes back as a proposal with no approval: the model or the panel must offer it again.
    A draft that no longer applies at all leaves only its public restore facts.
    """
    from types import SimpleNamespace

    try:
        log = draft_log.Log.load(kept["body"])
    except (draft_log.LogError, KeyError, TypeError):
        return {}
    if project is None or log.project != project.id:
        return {}
    from .turns import address

    if draft_log.address_key(log.address) != draft_log.address_key(address(ctx)):
        # Kept for another clip or range of this project: never rebuilt here, and kept for that selection.
        kept_for = {k: v for k, v in zip(("clip", "rangeStart", "rangeEnd"), log.address[2:]) if v is not None}
        return dict(draft_restore=dict(status=draft_log.OTHER_SELECTION, kept_for=kept_for, branches=log.listing(),
                                       needs_offer=False))
    chat = SimpleNamespace(studio=studio, t=t, ctx=ctx, project=project, previous={})
    replayed = replay(chat, log)
    facts = dict(status=replayed.status, branches=log.listing(), needs_offer=replayed.edit is not None)
    if replayed.stale:
        facts["stale"] = replayed.stale
    if replayed.edit is None:
        return dict(draft_restore=facts)
    edit = replayed.edit
    count = len(edit.lines)
    edit.offered = dict(action="timeline_transaction" if count > 1 else edit.log.batches[0]["steps"][0]["op"],
                        title=t(f"Preview {count} timeline edits", f"试听 {count} 项时间线编辑") if count > 1
                        else t("Preview timeline edit", "试听时间线编辑"),
                        before=fingerprint(project), after=fingerprint(edit.after))
    return dict(draft=edit, pending=True, revision=fingerprint(project), draft_restore=facts)


@dataclass
class Replayed:
    edit: Edit | None
    status: str
    stale: list


def replay(chat, log, *, base=None):
    """Rebuild the active branch on the saved project, batch by batch. Nothing is offered or applied.

    status is "as saved" on the base revision, "rebased" when the project changed and every batch still
    validates, or "stale" when some no longer apply: those are dropped and listed by number and reason.
    """
    from types import SimpleNamespace

    from . import results

    project = chat.project
    store = chat.studio.workflow.plans.store
    if base is not None:
        # The active alternative is the pending draft itself: offer it again as it stands.
        edit = base.extended(project)
        edit.log = log
        edit.offered = base.offered
        return Replayed(edit, "as saved", [])
    edit, stale, kept = None, [], []
    for number, entry in enumerate(log.batches, 1):
        ops = [step["op"] for step in entry["steps"]]
        missing = [key for key in draft_log.media(entry) if not store.artifacts.exists(key)]
        if missing:
            stale.append(dict(edit=number, ops=ops, code="needs_render",
                              reason="Its generated audio is no longer in the cache. Generate it again."))
            continue
        if entry["ctx"].get("project") not in (None, project.id):
            stale.append(dict(edit=number, ops=ops, code="other_project", reason="It was made for another project."))
            continue
        bound = SimpleNamespace(studio=chat.studio, t=chat.t, project=project, previous={},
                                ctx=dict(entry["ctx"], workspace=chat.ctx.get("workspace"), project=project.id,
                                         lang=chat.ctx.get("lang")))
        try:
            built, _, _ = _build(bound, entry["steps"], edit)
        except Exception as exc:  # noqa: BLE001 - a batch that no longer applies is reported, never raised
            facts = results.from_exception(exc).public()
            stale.append(dict(edit=number, ops=ops, code=facts.get("code", "invalid_proposal"),
                              reason=facts.get("reason", "")))
            continue
        edit = built
        kept.append(entry)
    if edit is None:
        return Replayed(None, "stale", stale)
    current = fingerprint(project)
    edit.log = log.with_batches(kept).rebased(current)
    status = "stale" if stale else ("as saved" if current == log.base else "rebased")
    return Replayed(edit, status, stale)
