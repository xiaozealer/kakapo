"""Typed clip tools for a time span, one speaker's turns and a looped layer.

Every value is a typed argument the model chose: clip-relative seconds, an exact saved
speaker label, a level in dB, a loop length. Nothing here reads the request text. Each
tool previews a new take on the private timeline draft and needs the usual approval;
locked or hidden layers refuse through ``context.editable`` and the draft's own checks.
"""
from __future__ import annotations

import threading
from typing import Literal

import numpy as np
from pydantic import Field, model_validator

from kakapo.project import mixdown
from kakapo.project.model import MAX_S, ProjectError
from kakapo.reviewer.content import speaker_label

from . import mix, preview, ranges
from .context import editable
from .files.intent import Edit
from .planning import Args, Operation
from .quantities import Control, Seconds
from .workflows import registry

MAX_LOOP_S = 600.


class Span(Args):
    start_s: Seconds = Field(default=None, ge=0, lt=MAX_S, description=(
        "Start of the span in seconds from the selected clip's start. Convert timecodes such as 1:05 to 65."))
    end_s: Seconds = Field(default=None, gt=0, le=MAX_S, description="End of the span in seconds from the clip's start.")

    @model_validator(mode="after")
    def _ordered(self):
        start, end = self.start_s, self.end_s
        if (start is None) != (end is None):
            raise ValueError("Give both start_s and end_s, or neither.")
        if start is not None and end <= start:
            raise ValueError("end_s must be later than start_s.")
        return self


class TimedRange(Span):
    start_s: Seconds = Field(ge=0, lt=MAX_S, description=(
        "Start of the span in seconds from the selected clip's start. Convert timecodes such as 1:05 to 65."))
    end_s: Seconds = Field(gt=0, le=MAX_S, description="End of the span in seconds from the clip's start.")
    effect: Literal["mute", "in", "out", "level"] = Field(description=(
        "mute, fade in, fade out, or level for cleanup, gain or loudness."))
    clean: bool = Field(default=False, description="Enable cleanup with level only.")
    gain_db: Control = Field(default=0, ge=-24, le=24, description="Relative dB change with level. Omit for target_lufs.")
    target_lufs: float = Field(default=None, ge=-40, le=-8, description="Absolute loudness in LUFS with level. Omit for gain_db.")


class SpeakerGain(Span):
    speaker: str = Field(min_length=1, max_length=120, description="One exact speaker label from the saved transcript.")
    gain_db: Control = Field(ge=-24, le=24, description="Relative dB change for that speaker's solo turns. Negative is quieter.")


class Loop(Args):
    length_s: Seconds = Field(gt=0, le=MAX_LOOP_S, description=(
        "Total length of the looped clip in seconds, longer than the clip now. Crossfades join the repeats."))


def _scoped(chat, args):
    """The typed span becomes the same clip-relative range a waveform selection gives."""
    ctx = dict(chat.ctx)
    if args.get("start_s") is not None:
        ctx.update(rangeStart=float(args["start_s"]), rangeEnd=float(args["end_s"]))
    return ctx


def _labels(clip):
    transcript = clip.checks.get("transcript")
    rows = transcript.get("segments") if isinstance(transcript, dict) and transcript.get("take") == clip.take else None
    if not isinstance(rows, list):
        return ()
    return tuple(sorted({label for row in rows if isinstance(row, dict) and (label := speaker_label(row.get("speaker")))}))


def _recorded(chat):
    try:
        clip = editable(chat.project, chat.ctx["clip"])
    except (KeyError, ProjectError):
        return None
    return clip if clip.take and clip.status == "ok" else None


def _timed_range(chat, steps):
    args = steps[0]
    change = Edit(args["clean"], args.get("target_lufs"), args["gain_db"])
    effect = args["effect"]
    if (effect == "level") == (change == Edit()) or (change.target is not None and change.gain):
        raise ProjectError.refused(chat.t("Check the requested range effect.", "请检查选区效果。"))
    name = change.summary(chat.ctx["lang"]) if effect == "level" else effect
    span = chat.t(f" · {args['start_s']:g}–{args['end_s']:g} s", f" · {args['start_s']:g}–{args['end_s']:g} 秒")
    return ranges.propose(chat.studio, _scoped(chat, args), chat.project, chat.previous, chat.t,
                          plan=ranges.Plan(effect, change, name + span))


def _speaker_gain(chat, steps):
    args, t = steps[0], chat.t
    project, cid = chat.project, chat.ctx["clip"]
    clip = editable(project, cid)
    labels = _labels(clip)
    if args["speaker"] not in labels:
        raise ProjectError.refused(t("Use one of the saved speaker labels: ", "请使用已保存的说话人标签：") + ", ".join(labels))
    if not args["gain_db"]:
        raise ProjectError.refused(t("Choose a level change other than 0 dB.", "请选择非 0 dB 的音量调整。"))
    if project.track(clip.track).kind not in {"dialogue", "reference"} or clip.kind != "audio":
        raise ProjectError.refused(t("Choose a recording on a dialogue or reference track.", "请选择对白或参考轨道上的录音。"))
    title = t("Speaker", "说话人") + f" · {args['speaker']} · {args['gain_db']:+g} dB"
    plan = ranges.Plan("level", Edit(gain=args["gain_db"]), title, args["speaker"])
    context = _scoped(chat, args)
    length = chat.studio.workflow.plans.store.take_dur(clip.take)
    if not length:
        raise ProjectError.refused(t("Choose an available recording first.", "请先选择可用的录音。"))
    if length > 60:
        return dict(action="speaker-gain", title=title, detail=clip.name or cid, state=ranges._speaker_state(project, cid, plan),
                    confirm=t("Render preview", "生成试听"),
                    render=lambda stop: ranges._preview(chat.studio, project, context, plan, t, stop))
    return ranges._preview(chat.studio, project, context, plan, t, threading.Event())


def _loop(chat, steps):
    seconds, t = float(steps[0]["length_s"]), chat.t
    draft = preview.Edit(chat.studio, chat.project, t)
    preview.verify(draft.store, chat.project)
    cid = chat.ctx["clip"]
    clip = editable(draft.after, cid)
    track = draft.after.track(clip.track)
    if track.layout != "anchored":
        raise ProjectError.refused(t("Move the layer to an anchored track before looping it.", "请先将该音层移到锚定轨道再循环。"))
    if track.kind == "dialogue" or clip.kind == "speech" or clip.checks.get("transcript"):
        raise ProjectError.refused(t("Loop a music, ambience or effects layer. Speech stays unchanged.",
                                     "请循环音乐、氛围或音效音层，语音保持不变。"))
    _, length = draft.store.times(draft.after)[cid]
    if seconds <= length:
        raise ProjectError.refused(t(f"Choose a length longer than the clip's {length:.1f} s.",
                                     f"请选择比当前 {length:.1f} 秒更长的长度。"))
    data, rate = mixdown.read_take(draft.store.recording_path(clip.take), clip.trim)
    data = data.reshape(len(data), -1)
    repeated = mix._repeat(data, round(seconds * rate), rate)
    if not len(repeated) or np.max(np.abs(repeated)) > 1:
        raise ProjectError.refused(t("Lower the source peak before looping this layer.", "请先降低源音频峰值再循环。"))
    parent = draft.store.artifacts.record(clip.take)
    args = dict(seconds=seconds, trim=dict(clip.trim), training_allowed=False)
    if credit := parent.get("args", {}).get("credit"):
        args["credit"] = credit
    key = draft.store.artifacts.put_bytes(preview.wav(repeated, rate), "wav", name=clip.name, origin="made", op="loop",
                                          inputs=[clip.take], args=args, licence=parent["licence"])
    record = draft.store.artifacts.record(key)
    if key == clip.take or record.get("inputs") != [clip.take] or record.get("licence") != parent["licence"]:
        raise ProjectError("The loop no longer matches the approved recording.")
    if key not in clip.takes:
        clip.takes.append(key)
    clip.chosen = clip.takes.index(key)
    clip.trim = dict(start_s=0.0, end_s=None)
    at = draft.store.times(draft.before)[cid][0]
    title = t("Loop", "循环") + f" · {clip.name or cid} · {seconds:g} s"
    detail = t(f"New take repeats the trimmed clip to {seconds:g} s with crossfades. The original take stays available.",
               f"新版本以交叉淡化将裁剪后的片段循环至 {seconds:g} 秒，原版本保留。")
    return draft.offer("loop-layer", title, detail, target=cid, audio=draft.compare(at, min(24., seconds)))


@registry.provider("audio", scope="clip", direct=True)
def _clip_tools(chat):
    clip = _recorded(chat)
    if clip is None:
        return {}
    tools = {"timed_range": Operation(
        "Preview one change inside a span of the selected clip given in seconds from its start. "
        "Audio outside the span stays intact.", TimedRange, _timed_range, label="Edit a time span", label_zh="编辑时间段")}
    if labels := _labels(clip):
        tools["speaker_gain"] = Operation(
            "Change the level of one saved speaker's solo turns in the selected recording, optionally within a span. "
            "Overlapping speech and other voices stay unchanged. Saved speaker labels: " + ", ".join(labels[:24]) + ".",
            SpeakerGain, _speaker_gain, label="Speaker level", label_zh="说话人音量")
    if chat.project.track(clip.track).layout == "anchored":
        tools["loop_layer"] = Operation(
            "Repeat the selected music, ambience or effects clip with crossfades until it lasts length_s seconds.",
            Loop, _loop, label="Loop layer", label_zh="循环音层")
    return tools
