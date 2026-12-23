"""Saved-project commands with an explicit handoff at the local file or destructive boundary."""
from __future__ import annotations

from copy import copy
from typing import Literal

from pydantic import Field

from kakapo.project.model import MAX_S, ProjectError
from kakapo.project.store import LOCKED, hidden
from kakapo.runtime import policy
from kakapo.studio.timeline_plan import revision

from . import library_ops
from .planning import Args, Operation, Patch
from .preview import verify
from .quantities import Seconds
from .registry import label


class Archive(Args):
    takes: Literal["chosen", "all"] = Field(description="Use chosen for the active take of each clip or all to include alternates.")


class Remove(Args):
    name: str = Field(min_length=1, max_length=200, description="Exact name of the open project to remove")


class Import(Patch):
    track: str = Field(default=None, min_length=1, max_length=200, description="Exact name of one unlocked anchored track. Omit to create a new track.")
    start_s: Seconds = Field(default=None, ge=0, le=MAX_S, description="File start on the project timeline in seconds")


def _project(chat):
    project, ctx = chat.project, chat.ctx
    if (project and ctx.get("workspace") == "timeline" and library_ops._visible(project)
            and not (ctx.get("direct") or ctx.get("dirty") or ctx.get("book") or "rangeStart" in ctx)):
        return project


def _licenses(chat, steps):
    t, project = chat.t, _project(chat)
    executor = chat.studio.workflow.plans
    verify(executor.store, project)
    plugins = executor.registry.plugins()
    report = policy.check_project(project, executor.artifacts, plugins=plugins)
    summary = policy.summary(project, executor.artifacts, plugins=plugins)
    lang = chat.ctx.get("lang", "en")
    def local(value):
        return value.get(lang) or value["en"]
    rows = [local(f["message"]) for f in report["findings"]]
    rows += [f"{m.get('name') or m['plugin']} · {(m.get('licence') or {}).get('weights') or '—'}"
             for m in summary["models"]]
    rows += [f"{use} · " + (t("allowed", "允许") if item["ok"] else t("blocked", "受限"))
             for use, item in summary["uses"].items()]
    return dict(action="project_licenses", title=t("Project licence check", "项目许可检查"),
                detail=project.policy + " · " + local(report["message"]), details=rows[:50],
                warning=local(report["note"]))


def _menu(chat, steps):
    t, p = chat.t, _project(chat)
    verify(chat.studio.workflow.plans.store, p)
    add = steps[0]["op"] == "list_add_clip_actions"
    # Bind a read-only menu without the selected clip. New project actions
    # and plugin recipes join their groups without another dispatch table.
    menu = copy(chat)
    menu.ctx = {k: v for k, v in chat.ctx.items() if k != "clip"}
    operations = chat.studio.actions.bind(menu, for_model=True).operations
    lang = chat.ctx.get("lang", "en")
    details = []
    for key, spec in operations.items():
        layer = spec.group in {"audio", "plugins"} or key == "import_media"
        workspace = spec.scope == "project" or spec.group in {"project", "delivery", "library"}
        if (layer if add else workspace) and key != steps[0]["op"]:
            details.append(f"{label(key, spec, lang)} · {key}")
    return dict(action=steps[0]["op"], title=t("Add to timeline", "添加到时间线") if add else t("Project actions", "项目操作"),
                detail=p.name, details=details, command="project_handoff", commandArgs={"menu": "add" if add else "project"})


def _file(chat, steps):
    [step] = steps
    t, project, op = chat.t, _project(chat), step["op"]
    if op == "open_project_file":
        return dict(action=op, title=t("Open a project archive", "打开项目归档"),
                    detail=t("Choose one .vsproj file. Studio will import it as a new project.",
                             "请选择一个 .vsproj 文件，将其导入为新项目。"),
                    command="project_handoff", commandArgs={})
    verify(chat.studio.workflow.plans.store, project)
    args = dict(revision=revision(project.to_dict()))
    if op == "delete_project":
        if not library_ops._copyable(project) or project.name != step["name"] or not project.name.isprintable():
            raise ProjectError.refused(t("Enter the exact unlocked project name.", "请提供未锁定项目的完整名称。"))
        title = t("Review project deletion", "核对要删除的项目")
        detail = t("Confirm in the editor to permanently delete this project and its clips. Exports remain.",
                   "请在编辑器中确认永久删除项目及片段。已导出文件将保留。")
    elif op == "save_project_archive":
        title = t("Save a project archive", "保存项目归档")
        args["takes"] = step["takes"]
        detail = t("Include all takes.", "包含所有录音版本。") if step["takes"] == "all" else t(
            "Include chosen takes only.", "仅包含选中的录音版本。")
        detail += t(" The download includes local media. Keep it private.", " 下载文件含本地素材，请妥善保管。")
    else:
        name = step.get("track")
        tracks = [track for track in project.tracks if not hidden(track)]
        if name:
            matches = [track for track in tracks if track.name == name]
            if (len(matches) != 1 or matches[0].extra.get(LOCKED) or matches[0].layout != "anchored"
                    or not name.isprintable()):
                raise ProjectError.refused(t("Choose one unlocked anchored track by exact name.", "请按完整名称选择未锁定的固定音轨。"))
            args["track"] = matches[0].id
        title = t("Choose audio or video", "选择音频或视频")
        detail = name or t("New track", "新音轨")
        if "start_s" in step:
            args["start"] = step["start_s"]
            detail += f" · {step['start_s']:g} s"
        detail += t(" · Select one local file to import.", " · 请选择一个本地文件进行导入。")
    return dict(action=op, title=title, detail=project.name + " · " + detail,
                command="project_handoff", commandArgs=args)


def catalog(chat):
    ctx = chat.ctx
    if ctx.get("direct") or ctx.get("dirty") or "rangeStart" in ctx:
        return {}
    tools = {}
    p = _project(chat)
    if p or ctx.get("workspace") == "studio" and not any(ctx.get(k) for k in ("project", "book", "voice")):
        tools["open_project_file"] = Operation("Ask the user to pick a local .vsproj archive to import as a new project.",
                                               Args, _file, external=False, label_zh="打开项目文件")
    if not p:
        return tools
    tools.update({
        "save_project_archive": Operation("Download the open project and its media as an editable .vsproj archive.", Archive, _file,
                                          external=False, label_zh="保存项目归档"),
        "project_licenses": Operation("Check models, licences and export restrictions for the open project.", Args, _licenses,
                                      external=False, read_only=True, label_zh="检查项目许可"),
        "list_project_actions": Operation("List available project commands, independent of the selected clip.", Args, _menu,
                                          external=False, label_zh="项目操作列表"),
        "import_media": Operation("Ask the user to pick one local audio or video file to add to this timeline.", Import, _file,
                                   external=False, label_zh="导入本地音视频"),
        "list_add_clip_actions": Operation("List ways to import or generate new clips on this timeline.", Args, _menu,
                                           external=False, label_zh="查看添加片段操作"),
    })
    if library_ops._copyable(p):
        tools["delete_project"] = Operation("Request editor confirmation to permanently delete the open project and its clips. Exports remain.",
                                            Remove, _file, external=False, label_zh="核对项目删除")
    return tools
