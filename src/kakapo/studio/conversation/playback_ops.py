"""Data-only navigation. The foreground editor owns timing, media and actual playback."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from kakapo import book_project
from kakapo.project.model import MAX_S, ProjectError

from .planning import Args, Operation, Patch
from .quantities import Seconds

RATES = (.85, 1., 1.05, 1.1, 1.15, 1.25, 1.5)


class Time(Args):
    seconds: Seconds = Field(ge=0, le=MAX_S, description="Absolute timeline position in seconds")


class Clip(Patch):
    seconds: Seconds = Field(default=None, ge=0, le=MAX_S, description="Absolute project time in seconds. Omit when using edge.")
    edge: Literal["start", "end"] = Field(default=None, description="Start or end of the trimmed selection. Omit when using seconds.")


class Chapter(Patch):
    seconds: Seconds = Field(default=None, ge=0, le=MAX_S, description="Absolute chapter time in seconds")
    line: int = Field(default=None, ge=1, description="One-based script line number")
    cue: int = Field(default=None, ge=1, description="One-based backing cue number, earliest start first")


class Speed(Args):
    rate: float = Field(description="Playback speed multiplier for this audition. 1 is normal speed.", json_schema_extra={"enum": RATES})

    @field_validator("rate")
    @classmethod
    def allowed(cls, value):
        if value not in RATES:
            raise ValueError("Choose a supported playback speed.")
        return value


def catalog(chat) -> dict[str, Operation]:
    ctx, project = chat.ctx, chat.project
    if ctx.get("direct") or ctx.get("dirty") or "rangeStart" in ctx:
        return {}
    if project and ctx.get("workspace") == "timeline" and project.kind != book_project.KIND:
        return {"seek_playback": Operation(
            "Pause and move the project playhead to one position. Clips stay in place.",
            Clip if ctx.get("clip") else Time, _prepare, external=False, navigation=True,
            label="Seek project playhead", label_zh="跳转项目播放位置")}
    if not project and ctx.get("workspace") == "script" and ctx.get("book") and ctx.get("chapter"):
        tools = {"seek_playback": Operation(
            "Pause and move the chapter playhead. Give exactly one time, script line or backing cue.",
            Chapter, _prepare, external=False, navigation=True, label="Go to time, line or cue", label_zh="跳转到时间、行或提示点")}
        if ctx.get("line") or ctx.get("playheadLine"):
            tools["preview_speed"] = Operation(
                "Change listening speed for the current line only. Use pace to change the performance itself.",
                Speed, _prepare, external=False, navigation=True, label="Adjust voice preview speed", label_zh="调整人声试听速度")
        return tools
    return {}


def _prepare(chat, steps):
    [step] = steps
    t = chat.t
    payload = {k: v for k, v in step.items() if k != "op"}
    if len(payload) != 1:
        raise ProjectError.refused(t("Specify exactly one playback position.", "请指定一个播放位置。"))
    if chat.project and "seconds" in payload:
        if payload["seconds"] > chat.studio.workflow.plans.store.duration_s(chat.project):
            raise ProjectError.refused(t("That time is past the project end.", "该时间已超过项目时长。"))
    title = (t("Voice preview speed", "人声试听速度") if "rate" in payload
             else t("Move playhead", "跳转播放位置"))
    return dict(action="playback", title=title, playback=payload,
                detail=t("Only playback changes. Saved audio and exports stay as they are.",
                         "仅调整试听，不更改已保存的音频或导出。"))
