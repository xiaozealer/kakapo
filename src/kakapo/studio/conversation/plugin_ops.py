"""Find installed plugins and run their book workflows, for the assistant and MCP alike.

Every fact comes from the registry as it is now. A workflow plugin is data: Studio's own queue runs its steps
(book_production.py). A run is always a card first. Approval rebuilds the card and compares it before starting.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError, create_model, model_validator

from kakapo import book_project, books, recipes
from kakapo.action_schema import data_schema, function_name
from kakapo.project.model import ProjectError
from kakapo.runtime import model_options, registry
from kakapo.studio import book_snapshot, book_workflow, scene_copy
from kakapo.studio.edit_subjects import subject
from kakapo.studio.timeline_plan import revision

from . import chapter_queue_ops, pipeline, recipe_ops
from .context import link
from .context_pages import PageCount, detail_page
from .model_catalog_ops import _label
from .planning import Args, Operation
from .preview import fingerprint

RUN, STATUS, LIST = "run_book_workflow", "book_workflow_status", "list_plugins"
SHOWN = 40
LAYERS = {"music": "配乐", "ambience": "环境声", "effects": "音效"}
STEPS = {"split": ("split the script", "拆分台词"), "cast": ("cast voices", "选角"), "direct": ("direct the performance", "指导表演"),
         "generate": ("record missing lines", "录制缺少的台词"), "score": ("add backing", "添加配乐与音效"), "export": ("export", "导出")}


# ---------------- what is installed

def _plugins(workflow, *, refresh=False):
    plans = getattr(workflow, "plans", None)
    if refresh and callable(getattr(plans, "refresh", None)):
        plans.refresh()
    reg = getattr(plans, "registry", None)
    return [p for p in reg.plugins() if _label(p.id)] if reg is not None else []


def workflows(workflow, *, refresh=False):
    """{plugin id: plugin} for the installed book workflows, in registry order."""
    return {p.id: p for p in _plugins(workflow, refresh=refresh) if getattr(p.manifest, "book_workflow", None)}


def _titles(plugin):
    recipe = getattr(plugin.manifest, "book_workflow", None)
    name = _label(plugin.name) or plugin.id
    return name, (_label(recipe.title_zh) if recipe else "") or name


def _parameters(fields):
    schema = data_schema("parameters", fields.model_json_schema())
    return schema["properties"] if schema else {}


def _operations(plugin, workspace):
    for contract in getattr(plugin, "ops", ()):
        known = pipeline._contracts().get(contract)
        try:
            settings = model_options.schema(plugin, contract, workspace=workspace)["properties"]
        except (OSError, ValueError, KeyError):
            settings = {}
        # An operation with no host template (speech, say) is used through Studio's own editors.
        yield dict(id=contract, task=registry.task_of(contract), tool=function_name(contract) if known else None,
                   parameters=_parameters(known[1]) if known else {}, settings=settings)


def _recipes(plugin, own):
    try:
        items = recipes.of_plugin(plugin, own)
    except (recipes.RecipeError, OSError):
        return
    for item in items:
        row = dict(id=item["id"], needs=item["needs"], tool=None, parameters={})
        try:
            name, spec = recipe_ops._operation(item)
            row.update(tool=function_name(name), parameters=_parameters(spec.fields))
        except (ValidationError, TypeError, KeyError, ValueError, RecursionError):
            pass  # The task menu can still run it. No checked tool exists.
        yield row


def directory(workflow):
    """Public facts of every installed plugin. No paths, hosts, descriptions or other prose from a manifest."""
    plugins = _plugins(workflow, refresh=True)
    ready = workflow.plans.ready() if callable(getattr(workflow.plans, "ready", None)) else set()
    workspace, own, rows = getattr(workflow.engine, "root", None), recipes.load(), []
    for p in plugins:
        name, name_zh = _titles(p)
        recipe = getattr(p.manifest, "book_workflow", None)
        rows.append(dict(
            id=p.id, name=name, version=str(getattr(p.manifest, "version", "")), ready=bool(recipe) or p.id in ready,
            operations=list(_operations(p, workspace)), recipes=list(_recipes(p, own)),
            workflow=dict(title=dict(en=name, zh=name_zh), steps=list(recipe.steps), layers=list(recipe.layers),
                          preview_lines=recipe.preview_lines, tool=function_name(RUN),
                          parameters=_parameters(run_fields({p.id: p}))) if recipe else None))
    return sorted(rows, key=lambda r: (not r["ready"], r["id"]))


class Find(Args):
    query: str = Field(default=None, min_length=1, max_length=100, description="Keywords from a name, ID, operation, workflow step or layer. Omit to list everything.")
    kind: Literal["workflow", "recipe", "operation"] = Field(default=None, description="Only plugins that provide this")
    first: int = Field(default=1, ge=1, description="One-based start within the results")
    count: PageCount = 20


def matching(rows, query=None, kind=None):
    words = (query or "").casefold().split()
    for row in rows:
        have = dict(workflow=row["workflow"], recipe=row["recipes"], operation=row["operations"])
        tags = [name for name, value in have.items() if value]
        if flow := row["workflow"]:
            tags.extend(["book", "有声书工作流", *flow["title"].values(), *flow["steps"], *flow["layers"]])
            tags.extend(LAYERS[layer] for layer in flow["layers"])
            for step in flow["steps"]:
                tags.extend(STEPS.get(step, ()))
        text = " ".join([row["id"], row["name"], *tags,
                         *(f"{o['id']} {o['task'] or ''}" for o in row["operations"]), *(r["id"] for r in row["recipes"])]).casefold()
        if (not kind or have[kind]) and all(w in text for w in words):
            yield row


def _described(row, t):
    parts = [f"{row['name']} ({row['id']}) {row['version']}".strip(),
             t("Ready", "可用") if row["ready"] else t("Needs setup", "需要安装或配置")]
    if flow := row["workflow"]:
        parts.append(t("Book workflow", "有声书工作流") + ": " + ", ".join(flow["steps"]) + " · "
                     + t("layers", "声音层") + ": " + ", ".join(flow["layers"]) + " · "
                     + t(f"previews {flow['preview_lines']} lines", f"试听 {flow['preview_lines']} 行"))

    def call(item):
        names = [*item["parameters"], *item.get("settings", ())]
        return item["id"] + (f" ({', '.join(names)})" if names else "")

    for key, label in (("operations", t("Operations", "操作")), ("recipes", t("Tasks", "任务"))):
        if row[key]:
            parts.append(label + ": " + "; ".join(call(item) for item in row[key]))
    return " · ".join(parts)


def _list(chat, steps):
    t, step = chat.t, steps[0]
    rows = list(matching(directory(chat.studio.workflow), step.get("query"), step.get("kind")))
    page = detail_page(((i, _described(row, t)) for i, row in enumerate(rows, 1) if i >= step["first"]), step["count"])
    return dict(action=LIST, title=t("Installed plugins", "已安装的插件"),
                detail=t(f"{len(rows)} plugins", f"{len(rows)} 个插件") if rows else t("No matching plugins.", "没有匹配的插件。"),
                links=[dict(target="plugins", label=t("Open plugins", "打开插件")),
                       dict(target="marketplace", label=t("Search marketplace (online)", "搜索插件市场（联网）"),
                            query=step.get("query") or "")], **page)


# ---------------- run a book workflow

def run_fields(installed):
    """The parameters of a run, from the installed manifests. The only workflow need not be named."""
    ids = tuple(installed)
    known = [layer for layer in LAYERS if any(layer in p.manifest.book_workflow.layers for p in installed.values())]

    def about(p):
        name, zh = _titles(p)
        w = p.manifest.book_workflow
        return f"{p.id} = {name}{f' / {zh}' if zh != name else ''} (layers {', '.join(w.layers)}; preview {w.preview_lines} lines)"

    class Base(Args):
        @model_validator(mode="after")
        def exact(self):
            if self.whole_book and (self.chapters or self.mode == "preview"):
                raise ValueError("Preview one chapter, or produce a list of chapters or the whole book.")
            if self.chapters and (len(set(self.chapters)) != len(self.chapters) or self.mode == "preview" and len(self.chapters) != 1):
                raise ValueError("Choose distinct chapters. Preview one at a time.")
            if self.layers and len(set(self.layers)) != len(self.layers):
                raise ValueError("Choose each layer once.")
            return self

    return create_model(
        "RunBookWorkflow", __base__=Base,
        workflow=(Literal[ids], Field(default=ids[0] if len(ids) == 1 else ..., description="Installed workflow ID. " + "; ".join(map(about, installed.values())))),
        mode=(Literal["preview", "produce"], Field(description="preview: only the opening of one chapter, with a comparison and no saved backing. "
                                                               "produce: complete the chapters.")),
        chapters=(list[Annotated[int, Field(ge=1)]], Field(default=None, min_length=1, max_length=chapter_queue_ops.LIMIT,
                                                          description="Included chapter numbers in reading order. Omit for the open chapter.")),
        whole_book=(bool, Field(default=False, description="Produce every included chapter instead of a list")),
        brief=(str, Field(default="", max_length=1000, description="The user's own creative direction, if they gave any")),
        layers=(list[Literal[tuple(known)]], Field(default=None, min_length=1, max_length=len(known),
                                                   description="Backing layers to add. Omit for all of the workflow's layers.")))


def _chapters(chat, book, step):
    t, ctx = chat.t, chat.ctx
    included = [c["n"] for c in book["chapters"] if c["include"]]
    whole = step["whole_book"] or (ctx.get("enhance") == "book" and step["mode"] == "produce" and not step.get("chapters"))
    chosen = included if whole else step.get("chapters") or [ctx.get("chapter")]
    if not chosen or [n for n in included if n in chosen] != chosen:
        raise ProjectError.refused(t("Choose included chapters in reading order.", "请按阅读顺序选择已包含的章节。"))
    if ctx.get("_fixed_selection") not in (None, "book") and chosen != [ctx.get("chapter")]:
        raise ProjectError.refused(t("This proposal is limited to the original chapter.", "此提议仅限原先选择的章节。"))
    return chosen


def _saved(shelf, book, n, t):
    """One chapter's content as saved, read without migrating or recovering anything."""
    bid = book["id"]
    try:
        if not book_snapshot.local_files(shelf, bid, n):
            raise ValueError
        text = shelf.raw(bid, n)
        if not Path(shelf.path(bid, "state", f"{n}.json")).exists():
            if any(book_project.linked(p, bid, n) for p in shelf.chapters.store.list()):
                raise ValueError
            if not text.strip():
                raise ProjectError.refused(t(f"Chapter {n} is empty.", f"第 {n} 章没有内容。"))
            return [text, None], None
        _, project, clips = scene_copy._saved(shelf, bid, n)
        state, loose = shelf.chapters.read(project)
        if loose or len(clips) != len(state["lines"]):
            raise ValueError
        lines = shelf._lines(state)
        return [text, fingerprint(project), [bool(x["res"]) for x in lines]], lines
    except ProjectError:
        raise
    except (HTTPException, ValueError, KeyError, OSError, TypeError, AttributeError):
        raise ProjectError.refused(t(f"Open chapter {n} in Script to check its saved work first.",
                                     f"请先在脚本中打开第 {n} 章，核对已有内容。")) from None


def _refusal(ex, t):
    """Production's own fixed sentences, in the reader's language."""
    said = str(ex)
    zh = {"Choose included, unlocked chapters.": "请选择已包含且未锁定的章节。",
          "Turn off saved solo tracks before producing this chapter.": "请先关闭本章已保存的独奏音轨。",
          "This chapter has protected lines. Review them before running a workflow.": "本章有受保护的台词，请先检查再运行工作流。",
          "Choose an available book workflow and its layers.": "请选择可用的工作流及其声音层。"}
    return ProjectError.refused(t(said, zh.get(said, "无法运行此工作流，请检查所选章节和模型。")))


def _plan(chat, step, plugin):
    """The exact run, its card and a stamp of everything it depends on. Called with the shelf and store locked."""
    from kakapo.studio.book_production import Production
    from kakapo.studio.books_api import WorkflowSelection

    t, flow = chat.t, chat.studio.workflow
    shelf, engine, recipe = flow.shelf, flow.engine, plugin.manifest.book_workflow
    bid = chat.ctx["book"]
    book = shelf.get(bid)
    ns = _chapters(chat, book, step)
    asked = step.get("layers") or recipe.layers
    layers = [layer for layer in recipe.layers if layer in asked]
    if len(layers) != len(asked):
        raise ProjectError.refused(t("This workflow offers: ", "此工作流提供：") + ", ".join(t(x, LAYERS[x]) for x in recipe.layers))
    preview = step["mode"] == "preview"
    titles = {c["n"]: c["title"] for c in book["chapters"]}
    versions, rows = [], []
    for n in ns:
        content, lines = _saved(shelf, book, n, t)
        versions.append(content)
        ready = sum(bool(x["res"]) for x in lines or ())
        rows.append(" · ".join(filter(None, (t(f"Chapter {n}", f"第 {n} 章"), titles[n][:100],
                                             t(f"{ready}/{len(lines)} lines recorded", f"已录制 {ready}/{len(lines)} 行") if lines else
                                             t("Not started", "未开始")))))
    try:
        production = Production(chat.studio, WorkflowSelection(id=plugin.id, brief=step["brief"], preview=preview, layers=layers,
                                                               lang="zh" if chat.ctx.get("lang") == "zh" else "en"))
        for n in ns:
            production.check(bid, n)
    except ValueError as ex:
        raise _refusal(ex, t) from None
    casting = book_workflow.casting_of(book)
    engine_facts = [getattr(engine, k, None) for k in ("version", "bank_name", "bank", "pace", "direction", "ref_clips", "seed")]
    stamp = revision([plugin.id, plugin.name, str(getattr(plugin.manifest, "version", "")), asdict(recipe), book, ns, versions, casting,
                      engine_facts, engine.narrator(), production.direction_key])
    name, name_zh = _titles(plugin)
    title = t(name, name_zh)
    more = [t(f"…and {len(rows) - SHOWN} more chapters", f"……另有 {len(rows) - SHOWN} 章")] if len(rows) > SHOWN else []
    details = [t("Steps", "步骤") + " · " + " → ".join(t(*STEPS[s]) for s in production.steps if s in STEPS),
               t("Layers", "声音层") + " · " + ", ".join(t(x, LAYERS[x]) for x in layers),
               *([t("Brief", "创作说明") + " · " + production.brief] if production.brief else []), *rows[:SHOWN], *more]
    if preview:
        detail = t(f"{title} · Opening of chapter {ns[0]}, up to {production.limit} lines",
                   f"{title} · 第 {ns[0]} 章开头，最多 {production.limit} 行")
        warning = t("Casting and missing narration for the opening are saved. Backing is only previewed.",
                    "开头的选角和缺少的旁白会保存，配乐与音效仅供试听。")
        confirm = t("Make preview", "生成试听")
    else:
        detail = t(f"{title} · {len(ns)} chapter{'s' if len(ns) != 1 else ''}", f"{title} · 共 {len(ns)} 章")
        warning = t("Existing recordings are kept. New narration, editable backing tracks and exports are saved as each chapter finishes. "
                    "Pausing keeps finished work.", "保留已有录音。每章完成后会保存新旁白、可编辑的配乐音轨和导出文件，暂停不会丢失已完成的内容。")
        confirm = t(f"Produce {len(ns)} chapter{'s' if len(ns) != 1 else ''}", f"制作 {len(ns)} 章")
    if "cast" in production.steps and casting != "recorded":
        warning += t(" Casting may use a research-only voice designer.", "选角可能使用仅限研究的音色设计模型。")
    card = dict(action=RUN, title=t("Preview book workflow", "试听工作流") if preview else t("Run book workflow", "运行工作流"),
                detail=detail, details=details, warning=warning, confirm=confirm,
                subjects=[subject("chapter", n, titles[n]) for n in ns])
    return SimpleNamespace(book=bid, chapters=ns, production=production, stamp=stamp, card=card)


def _blocked(flow, t):
    job = flow.runner.view() if hasattr(flow.runner, "view") else {}
    jobs = getattr(flow, "voice_jobs", None)
    if job.get("state") == "running" or job.get("queue") or (jobs and jobs.bank_busy()):
        return dict(warning=t("Wait for the active job to finish.", "请等待当前任务完成。"))
    if not flow.engine.bank or not flow.engine.narrator():
        return dict(warning=t("Add a narration voice first.", "请先添加旁白音色。"), links=[link(t, "voices")])
    return None


def _current(chat, step):
    """Read the plugins again, then everything the run depends on, under one lock."""
    t, flow = chat.t, chat.studio.workflow
    plugin = workflows(flow, refresh=True).get(step["workflow"])
    if plugin is None:
        raise ProjectError(t("This workflow is no longer installed.", "此工作流已不再安装。"))
    try:
        return _plan(chat, step, plugin)
    except ProjectError:
        raise
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        raise ProjectError(t("Reopen the book and verify its chapters.", "请重新打开书籍并检查章节。")) from None


def _run(chat, steps):
    step, t, flow = steps[0], chat.t, chat.studio.workflow
    lock, store = flow.shelf.lock, flow.shelf.chapters.store.lock
    with lock, store:
        plan = _current(chat, step)
    if blocked := _blocked(flow, t):
        return {k: v for k, v in plan.card.items() if k not in ("confirm", "subjects")} | blocked

    def execute():
        with lock, store:
            now = _current(chat, step)
            if now.stamp != plan.stamp:
                raise ProjectError(t("The chapters, voices or workflow changed. Ask again.", "章节、音色或工作流已更改，请重试。"))
            if blocked := _blocked(flow, t):
                raise ProjectError(blocked["warning"])
            try:
                # The same start as the page's own button. A clip preferred in one browser is not known here.
                flow.runner.start(now.book, now.chapters, now.production.steps, {}, cancel_line=getattr(flow.engine, "cancel", None),
                                  production=now.production)
            except ValueError:
                raise ProjectError(t("This job is already running or waiting.", "此任务已在运行或排队。")) from None
        return dict(action=RUN, title=t("Workflow started", "工作流已开始"), detail=plan.card["detail"], refresh="book",
                    warning=t("It is not finished yet. Follow or pause it in Script.", "任务尚未完成，可在脚本中查看进度或暂停。"))

    return dict(plan.card, execute=execute)


# ---------------- follow a run

def _said(text):
    """A job's own message or error, up to the first local path. An exception can name files: those stay in Studio."""
    words = " ".join(str(text or "").split())[:300].split(" ")
    end = next((i for i, word in enumerate(words) if re.search(r"[/\\]", word)), None)
    if end is None:
        return " ".join(words)
    return " ".join([*words[:end], "… Open the book in Studio for details."]).strip()


def progress(workflow, bid=None):
    """The workflow job as data, for one book or any. Other books' jobs are only counted as busy."""
    job = workflow.runner.view() if hasattr(workflow.runner, "view") else {}
    queue = job.get("queue") or []
    mine = bid is None or job.get("book") == bid
    if not mine or not job.get("workflow"):
        return dict(state="none", busy=job.get("state") == "running" or bool(queue))
    reports = [dict({k: r[k] for k in ("chapter", "passages", "added", "kept", "skipped") if k in r}, preview_ready=bool(r.get("audio")),
                    **({"error": _said(r["error"])} if r.get("error") else {})) for r in job.get("reports") or ()]
    choice = job["workflow"]
    return dict(state=job.get("state"), busy=job.get("state") == "running" or bool(queue), book=job.get("book"),
                workflow=choice.get("id"), mode="preview" if choice.get("preview") else "produce", layers=choice.get("layers"),
                chapters=job.get("chapters"), chapter=job.get("chapter"), step=job.get("step"), done=job.get("done"), total=job.get("total"),
                chapters_done=job.get("chapters_done"), message=_said(job.get("message")),
                error=_said(job.get("error")) or None, reports=reports)


def _status(chat, steps):
    t, flow, bid = chat.t, chat.studio.workflow, chat.ctx["book"]
    now = progress(flow, bid)
    title = t("Book workflow progress", "工作流进度")
    if now["state"] == "none":
        return dict(action=STATUS, title=title, detail=t("No workflow has run for this book since Studio started.", "自启动以来，本书尚未运行工作流。"))
    states = dict(running=("Running", "运行中"), done=("Finished", "已完成"), paused=("Paused", "已暂停"), failed=("Stopped", "已停止"))
    plugin = workflows(flow).get(now["workflow"])
    name = t(*_titles(plugin)) if plugin else now["workflow"]
    where = ""
    if now["state"] == "running" and now["chapter"]:
        where = " · " + t(f"chapter {now['chapter']}", f"第 {now['chapter']} 章")
        if now["step"] in STEPS:
            where += " · " + t(*STEPS[now["step"]]) + (f" {now['done']}/{now['total']}" if now["total"] else "")
    details = []
    for r in now["reports"]:
        chapter = t(f"Chapter {r['chapter']}", f"第 {r['chapter']} 章")
        details.append(f"{chapter} · " + (r["error"] if r.get("error") else t(f"{r.get('added', 0)} sounds added", f"新增 {r.get('added', 0)} 个声音")))
    card = dict(action=STATUS, title=title, detail=f"{name} · " + t(*states.get(now["state"], (now["state"],) * 2)) + where, details=details[-SHOWN:])
    if now["error"]:
        card["warning"] = now["error"]
    audio = next((r["audio"] for r in reversed(flow.runner.view().get("reports") or []) if r.get("audio")), None)
    if now["mode"] == "preview" and now["state"] == "done" and audio:
        card["audio"] = audio
    return card


class Nothing(Args):
    pass


def tools(chat):
    """The directory is available everywhere. MCP reads the same rows through its own endpoint."""
    if chat.ctx.get("_fixed_selection"):
        return {}
    return {LIST: Operation("Find installed plugins, workflows and model operations. Also offers a marketplace search for the user to open.",
                            Find, _list, read_only=True, label="List plugins", label_zh="查看已安装的插件", external=False)}


def catalog(chat):
    ctx = chat.ctx
    if (ctx.get("workspace") not in ("script", "review") or ctx.get("book") == books.OWN
            or any(ctx.get(k) for k in ("startLine", "endLine", "direct", "dirty", "clip"))
            or ctx.get("enhance") == "scene" or ctx.get("_fixed_selection") == "passage"):
        return {}
    installed = workflows(chat.studio.workflow)
    if not installed:
        return {}
    names = "; ".join(dict.fromkeys(x for p in installed.values() for x in _titles(p)))
    return {
        RUN: Operation(f"Preview or produce whole chapters with an installed book workflow ({names}). Shows the plan for approval before anything runs.",
                       run_fields(installed), _run, label="Run book workflow", label_zh="运行有声书工作流",
                       field_labels=dict(workflow=("Workflow", "工作流"), mode=("Preview or produce", "试听或制作"), chapters=("Chapters", "章节"),
                                         whole_book=("Whole book", "整本书"), brief=("Creative brief", "创作说明"), layers=("Layers", "声音层"))),
        STATUS: Operation("Read the progress, chapter results and finished preview of this book's workflow run.",
                          Nothing, _status, read_only=True, label="Book workflow progress", label_zh="查看工作流进度", external=False),
    }
