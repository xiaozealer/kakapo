"""Typed export forms for the current editor. Studio alone resolves files and media IDs."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from kakapo import book_project
from kakapo.project.model import ProjectError

from . import export_request, library
from .files import intent
from .planning import Args, Operation


class Chapter(Args):
    mix: Literal["current", "narration"] = Field(default=None, description="Use current for the saved mix or narration to exclude all backing.")


class Backing(Args):
    format: Literal["wav", "mp3"] = Field(default=None, description="Audio format for the selected backing clip alone")


class Project(Args):
    target: Literal["mix", "selected", "recordings"] = Field(
        default=None, description="Project mix, selected clip, or separate copies of all recordings")
    format: Literal["wav", "mp3", "srt", "vtt"] = Field(
        default=None, description="WAV or MP3 audio. SRT or VTT requires a selected timed transcript and no audio processing.")
    channels: int = Field(default=None, ge=1, le=2, description="Project mix export only. 1 mono or 2 stereo. Omit to keep the project format.")
    clean: bool = Field(default=None, description="Reduce noise on imported recording copies only.")
    target_lufs: float = Field(default=None, ge=-40, le=-8, description="LUFS target for each imported recording copy. Omit for a mix.")


class Selected(Project):
    target: Literal["selected"] = Field(default=None, description="Only the selected clip")


def _eligible(chat):
    ctx, project = chat.ctx, chat.project
    if ctx.get("dirty") or ctx.get("direct") or "rangeStart" in ctx:
        return None
    if project:
        if project.kind != book_project.KIND:
            return Selected if ctx.get("_fixed_selection") == "clip" else Project
        if ctx.get("clip"):
            return Backing
    if ctx.get("book") and ctx.get("chapter"):
        if ctx.get("_fixed_selection") == "passage":
            return None
        return Chapter
    return None


def catalog(chat) -> dict[str, Operation]:
    fields = _eligible(chat)
    if not fields:
        return {}
    if fields is Chapter:
        return {"export": Operation("Export the open chapter as one MP3 with its saved mix or just narration.", Chapter, _prepare,
                                    label="Export chapter MP3", label_zh="导出章节 MP3", shortcut=dict(mix="current"))}
    if fields is Backing:
        return {"export": Operation("Export just the selected chapter backing clip to WAV or MP3.", Backing, _prepare,
                                    label="Export backing clip", label_zh="导出选中背景片段", shortcut=dict(format="wav"))}
    if fields is Selected:
        return {"export": Operation("Export only the selected clip as audio or its timed transcript as subtitles.", Selected, _prepare,
                                    label="Export clip", label_zh="导出所选片段", shortcut=dict(target="selected", format="wav"))}
    target = "selected" if chat.ctx.get("clip") else "mix"
    return {"export": Operation("Export the project mix, selected clip, individual recording copies or timed captions.", Project, _prepare,
                                label="Export audio or captions", label_zh="导出音频或字幕", shortcut=dict(target=target, format="wav"))}


def _project(chat, fields):
    t, project = chat.t, chat.project
    target = fields.get("target")
    fmt = fields.get("format", "wav")
    clean, level = fields.get("clean", False), fields.get("target_lufs")
    if "channels" in fields and target != "mix":
        raise ProjectError.refused(t("Channel conversion is available for a project mix only.", "仅项目混音支持转换声道。"))
    processing = clean or level is not None
    captions = fmt in {"srt", "vtt"}
    if captions and (target != "selected" or processing):
        raise ProjectError.refused(t("Export captions from one selected clip, without audio processing.",
                             "请选中单个片段导出字幕，不要同时处理音频。"))
    if target == "mix":
        if processing:
            raise ProjectError.refused(t("Select recordings for cleanup or loudness matching.", "请选择录音进行降噪或响度匹配。"))
        return export_request.Export(fmt, channels=fields.get("channels"))
    if target == "recordings":
        ids = export_request.recording_ids(project)
    elif target == "selected" and chat.ctx.get("clip"):
        ids = [chat.ctx["clip"]]
    else:
        raise ProjectError.refused(t("Choose the project mix, one selected clip or all recordings.", "请选择项目混音、选中片段或所有录音。"))
    export_request.check_targets(project, ids, t, recordings=processing or target == "recordings")
    edit = intent.Edit(clean=clean, target=level, audio=fmt) if processing else None
    return export_request.Export(fmt, tuple(ids), edit=edit)


def _prepare(chat, steps):
    """Bind the typed export fields to the current selection. The card states scope, format and processing."""
    [step] = steps
    fields = {k: v for k, v in step.items() if k != "op"}
    ctx, t = chat.ctx, chat.t
    kind = _eligible(chat)
    if not kind:
        raise ProjectError(t("Reopen the export selection.", "请重新打开需要导出的内容。"))
    if kind is Chapter:
        request = export_request.Export("mp3", narration=fields.get("mix") == "narration")
    else:
        target = "selected" if kind in (Backing, Selected) else fields.get("target")
        request = _project(chat, dict(fields, target=target))
    return library.export(chat.studio, chat.project, "", ctx, t, request=request)
