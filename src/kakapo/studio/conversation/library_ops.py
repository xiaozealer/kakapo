"""Library actions create independent work. Model arguments never carry a project ID or path."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from kakapo import book_project, templates
from kakapo.project import archive
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, hidden

from . import library_ops_voices, views
from .context import link
from .planning import Args, Operation, Patch
from .preview import verify


class Named(Args):
    name: str = Field(min_length=1, max_length=200, description="Exact project name stated by the user")


class New(Named):
    sample_rate: int = Field(default=44100, ge=8000, le=192000, description="Samples per second. Convert kHz to Hz.")
    channels: int = Field(default=2, ge=1, le=2, description="Channel count. Use 1 for mono or 2 for stereo.")


class Copy(Patch):
    name: str = Field(default=None, min_length=1, max_length=200, description="New name for the copy. Omit unless the user specifies one.")


class Template(Args):
    template: Literal[tuple(item["id"] for item in templates.listing())] = Field(description="Built-in template ID for the requested workflow.")
    language: Literal["en", "zh"] = Field(default=None, description="Language of the starter content. Omit to follow the interface language.")


def _visible(project):
    return not project.extra.get("link") and project.kind != book_project.KIND


def _copyable(project):
    return (_visible(project) and not project.extra.get(LOCKED)
            and not any(hidden(track) or track.extra.get(LOCKED) for track in project.tracks)
            and not any(clip.extra.get(LOCKED) for clip in project.clips.values()))


def _project(chat, steps):
    t, store = chat.t, chat.studio.workflow.plans.store
    step, source = steps[0], chat.project
    op, name = step["op"], step.get("name")
    if name and not name.isprintable():
        raise ProjectError.refused(t("Use a project name made of printable characters.", "项目名称只能包含可显示的字符。"))
    if op == "list_projects":
        projects = [p for p in store.list() if _visible(p)]
        detail = t(f"{len(projects)} saved projects", f"已保存 {len(projects)} 个项目")
        current = next((p for p in projects if source and p.id == source.id), None)
        if current:
            detail += t(f". Open now: {current.name}", f"。当前打开：{current.name}")
        return dict(action=op, title=t("Projects", "项目"), detail=detail,
                    details=[p.name for p in projects[:50]], links=[link(t, "projects")])
    if op == "open_project":
        projects = store.list()
        matches = [p for p in projects if _visible(p) and p.name.casefold() == name.casefold()]
        # A pending rename changes the name in the assistant's view, not the saved identity.
        shown = views.timeline(chat).project if source and _visible(source) else None
        pending_name = shown and shown.name != source.name and shown.name.casefold() == name.casefold()
        if pending_name and matches and any(p.id != source.id for p in matches):
            raise ProjectError.refused(t("That name also matches the pending rename. Resolve the draft before switching.",
                                         "该名称与待确认的新名称相同。请先处理草稿再切换。"))
        if pending_name or (source and len(matches) == 1 and matches[0].id == source.id):
            raise ProjectError.refused(t("This project is already open. Use the current timeline to answer.",
                                         "此项目已打开。请根据当前时间线回答。"), code="already_open")
        if len(matches) != 1:
            raise ProjectError.refused(t("Choose a unique project name or open it from Projects.", "请用唯一项目名，或从项目列表中打开。"))
        target, title = matches[0], t("Open project", "打开项目")
        detail = target.name
    elif op == "duplicate_project":
        if not source or not _copyable(source):
            raise ProjectError.refused(t("Choose an unlocked project to copy.", "请选择未锁定的项目再复制。"))
        title = t("Duplicate project", "复制项目")
        detail = f"{source.name} → {name}" if name else source.name
    else:
        title = t("Create project", "创建项目")
        detail = f"{name} · {step['sample_rate']} Hz · " + (t("Stereo", "立体声") if step["channels"] == 2 else t("Mono", "单声道"))

    def execute():
        with store.lock:
            if source:
                verify(store, source)
            if op == "open_project":
                project = verify(store, target)
            elif op == "duplicate_project":
                project = store.load(archive.duplicate(source.id, store, name))
            else:
                project = store.create(name, sample_rate=step["sample_rate"], channels=step["channels"])
        done = t("Open project", "打开项目") if op == "open_project" else t("Project created", "项目已创建")
        return dict(action=op, title=done, detail=project.name, project=project.id, scope=project.name, refresh="project")

    # New work beyond this conversation's scope is declared, so the card shows it and the receipt allows it.
    creates = [] if op == "open_project" else [dict(kind="project")]
    return dict(action=op, title=title, detail=detail, confirm=title, execute=execute, creates=creates)


def _template(chat, steps):
    t, workflow = chat.t, chat.studio.workflow
    step = steps[0]
    lang = step.get("language", chat.ctx.get("lang", "en"))
    template = next(item for item in templates.load() if item["id"] == step["template"])
    title = template["title"][lang]
    script = template["start"] == "script"
    destination = t("My chapters", "我的章节") if script else t("Projects", "项目")
    label = t("Start from template", "从模板开始")

    def execute():
        shelf, store = workflow.shelf, workflow.plans.store
        with shelf.lock, store.lock:
            if chat.project:
                verify(store, chat.project)
            if template not in templates.load():
                raise ProjectError(t("The template changed. Preview it again.", "模板已更改，请重新预览。"))
            result = templates.start(template["id"], lang, shelf=shelf, store=store)
        card = dict(action=step["op"], scope=title, detail=template["next"][lang])
        if script:
            chapter = result["chapter"]
            return dict(card, title=f"{destination} · {chapter} · {title}", refresh="book", createdChapter=chapter)
        return dict(card, title=title, refresh="project", project=result["project"])

    creates = [dict(kind="chapter", book=book_project.OWN)] if script else [dict(kind="project")]
    return dict(action=step["op"], title=label, detail=f"{destination} · {title} ({lang})",
                details=[template["about"][lang], template["next"][lang]], confirm=label, execute=execute, creates=creates)


def catalog(chat) -> dict[str, Operation]:
    if chat.ctx.get("direct") or chat.ctx.get("dirty") or "rangeStart" in chat.ctx:
        return {}
    if chat.ctx.get("_fixed_selection") not in (None, "studio"):
        if chat.ctx.get("_fixed_selection") == "voice" and chat.ctx.get("workspace") == "voices":
            return library_ops_voices.catalog(chat)
        return {}
    tools = {
        "new_project": Operation("Create and open a blank timeline with the requested audio format.", New, _project),
        "start_template": Operation("Create a personal chapter or timeline from a template. Generate audio separately.", Template, _template),
        "list_projects": Operation("Browse the library of saved project names. Excludes chapter timelines. Does not describe the open timeline.", Args, _project, read_only=True),
        "open_project": Operation("Switch to a different saved timeline by unique name only when the user asks to switch projects.", Named, _project, navigation=True),
    }
    if chat.project and _copyable(chat.project):
        tools["duplicate_project"] = Operation("Duplicate the whole open, unlocked timeline into a separate project. Open the copy.", Copy, _project)
    if chat.ctx.get("workspace") == "voices" and not chat.project and not chat.ctx.get("book"):
        tools.update(library_ops_voices.catalog(chat))
    return tools
