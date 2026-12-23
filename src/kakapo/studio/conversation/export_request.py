"""A typed export: format, sources and options. The export tools fill it in; request words are never parsed."""
from __future__ import annotations

from dataclasses import dataclass

from kakapo.project.model import ProjectError
from kakapo.project.store import hidden

from .context import kind
from .files import intent


@dataclass(frozen=True)
class Export:
    fmt: str
    ids: tuple[str, ...] = ()
    language: str | None = None
    edit: intent.Edit | None = None
    narration: bool = False
    channels: int | None = None


def _recording(project, clip):
    return (clip.kind == "audio" and project.track(clip.track).kind not in {"effects", "music", "ambience", "sfx"}
            and kind(project, clip) in {"recording", "speech"})


def recording_ids(project):
    return [c.id for c in project.clips.values() if not hidden(project.track(c.track)) and _recording(project, c)]


def check_targets(project, ids, t, *, recordings=False):
    """Typed forms and conversational requests are limited to the same timeline sources."""
    if not ids or len(ids) != len(set(ids)):
        raise ProjectError.refused(t("Choose available recordings once each.", "请选择可用的录音，每段只选一次。"))
    for cid in ids:
        if cid not in project.clips:
            raise ProjectError.refused(t("Choose a clip from this project.", "请选择当前项目中的片段。"))
        clip = project.clip(cid)
        if hidden(project.track(clip.track)) or not clip.take:
            raise ProjectError.refused(t("Select a visible clip with audio.", "请选择有音频的可见片段。"))
        if (recordings or len(ids) > 1) and not _recording(project, clip):
            raise ProjectError.refused(t("Choose a recording. Music and effects can be exported as individual clips.",
                                 "请选择录音。音乐和音效可以作为单独片段导出。"))
