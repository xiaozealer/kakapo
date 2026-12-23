"""Expose the Models sheet's speech preferences in explicit Studio scope."""
from __future__ import annotations

from kakapo.project.model import ProjectError
from kakapo.studio import generation_settings as settings

from .planning import Args, Operation, Patch


def _rows(t, current, changes=None):
    labels = dict(direction=t("Direction strength", "指导力度"), idle_unload_s=t("Idle unload", "空闲卸载"),
                  ref_clips=t("Voice clips per line", "每句参考音频数"), batch=t("Lines per batch", "每批行数"))

    def show(key, value):
        if key == "direction":
            return f"{value:.0%}"
        if key == "idle_unload_s":
            return t(f"{value:g} seconds", f"{value:g} 秒") if value else t("Never", "从不")
        return str(value)

    return [f"{labels[k]} · {show(k, current[k])}" + (f" → {show(k, changes[k])}" if changes else "")
            for k in changes or current]


def _prepare(chat, steps):
    t, engine = chat.t, chat.studio.workflow.engine
    params = dict(steps[0])
    op = params.pop("op")
    detail = t("Studio-wide · Future speech generation", "整个工作室 · 后续语音生成")
    title = t("Speech generation settings", "语音生成设置")
    if op == "list_generation_settings":
        return dict(action=op, title=title, detail=detail, details=_rows(t, settings.values(engine)))
    try:
        change = settings.Change.preview(engine, params)
    except (ValueError, OSError):
        raise ProjectError.refused(t("Check the current settings and choose a different value.", "请检查当前设置并选择不同的值。")) from None
    rows = _rows(t, change.before.effective(), change.changes)

    def guarded(fn):
        try:
            return fn()
        except (ValueError, OSError):
            raise ProjectError(t("Generation is busy or the settings changed. Check Models and try again.",
                                 "正在生成或设置已变更。请检查模型设置后重试。")) from None

    def execute():
        revert = guarded(lambda: change.apply(engine))

        def undo():
            guarded(revert)
            return dict(action=op, title=t("Settings restored", "已恢复设置"), detail=detail, refresh="generation")

        return dict(action=op, title=t("Settings updated", "已更新设置"), detail=detail, details=rows, refresh="generation", undo=undo)

    return dict(action=op, title=title, detail=detail, details=rows, execute=execute, effects=["setting"],
                confirm=t("Apply across Studio", "应用到整个工作室"),
                warning=t("Applies to future speech in all projects. Existing takes stay in place.",
                          "影响所有项目之后生成的语音。现有录音将保留。"))


def catalog(chat):
    ctx = chat.ctx
    if ctx.get("workspace") != "studio" or chat.project or any(
            ctx.get(k) for k in ("dirty", "direct", "project", "book", "chapter", "line", "clip", "voice", "enhance")):
        return {}
    engine = chat.studio.workflow.engine
    if not getattr(engine, "speech", None) or not (control := settings.controls(engine)).keys:
        return {}
    return {
        "list_generation_settings": Operation("Read current Studio-wide speech defaults.", Args, _prepare, read_only=True, navigation=True,
                                               label="View speech defaults", label_zh="查看语音生成默认设置", external=False),
        "generation_settings": Operation("Change speech defaults for future generation across all projects. Existing takes stay intact.",
                                         settings.fields(control, Patch), _prepare, label="Change speech defaults", label_zh="更改语音生成默认设置",
                                         external=False),
    }
