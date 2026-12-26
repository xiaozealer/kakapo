"""Local model controls. Downloads, removal, search and plugin sources stay in user-owned dialogs."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from kakapo import config, hub, llm, llm_builtin, llm_providers
from kakapo.project.model import ProjectError
from kakapo.runtime import model_options, registry, select, setup
from kakapo.services import speak
from kakapo.studio import generation_settings, voice_audition
from kakapo.studio.timeline_plan import revision

from . import library, library_ops_voices, model_catalog_ops, model_parameters, settings_ops
from .context import link
from .director import conversing, selected
from .model_catalog_ops import _label
from .planning import Args, Operation, Patch
from .preview import verify

Task = Literal[tuple(sorted(set(registry.TASKS.values()) | {"other"}))]


class Settings(Args):
    task: Task = Field(default=None, description="Optional task group to show alongside the active model settings.")


class Mode(Patch):
    mode: Literal["words", "clips"] = Field(default=None, description="Check written direction or reference clip support. Omit to show the current mode.")


class Online(Args):
    task: Task = Field(description="Model task group to search on Hugging Face.")
    query: str = Field(default=None, min_length=1, max_length=100, description="Public name or owner/repository given by the user. Omit to let them enter it.")


class Setup(model_catalog_ops.Inspect):
    mode: Literal["setup", "stop", "remove"] = Field(description=(
        "Set up an available plugin, stop its running setup, or remove an inactive installation."))


class Add(Args):
    source: Literal["folder", "zip"] = Field(description="Local plugin package type to request from the user.")


class Narration(Args):
    text: str = Field(min_length=1, max_length=240, description="Copy the requested test line verbatim, without instructions.")
    voice: str = Field(default=None, min_length=1, max_length=200, description="Preset ID or exact bank voice name. Omit to use the selected bank voice.")
    model: str = Field(default=None, min_length=1, max_length=120, description="Optional active speech model name or ID. This cannot switch models.")
    commercial: bool = Field(default=None, description=(
        "True when the user intends commercial use. Applies the commercial-safe licence policy."))


class Choose(model_catalog_ops.Inspect, Patch):
    role: Literal["speech", "director", "assistant", "reviewer"] = Field(description=(
        "speech narrates, director handles scripts and casting, assistant converses and calls tools, "
        "reviewer evaluates results and can listen with compatible models."))
    direction: Literal["words", "clips"] = Field(default=None, description="Only for speech. Require words or clips if the user explicitly requests that mode.")


def _direction(facts):
    if facts.get("words"):
        return "words"
    if facts.get("delivery"):
        return "clips"
    return None


def _speech_options(chat, info):
    """The picker controls installation. The registered speech plugin controls direction."""
    plans = chat.studio.workflow.plans
    reg = plans.reload() if getattr(plans, "reload", None) else plans.registry
    for row in info["speech"]["options"]:
        if not row.get("available") or not _label(row["label"]) or not _label(row["id"]):
            continue
        plugin = speak.find(reg, row["id"])
        if plugin and speak.narrates(plugin) and not plugin.remote and plugin.variant.network != "run":
            yield row, plugin.id, _direction(speak.facts(plugin))


def _read(chat, steps):
    t, engine, step = chat.t, chat.studio.workflow.engine, steps[0]
    op = step["op"]
    speech = _label(getattr(engine, "version", "")) or "—"
    mode = _direction(engine.speech.facts()) or t("Unavailable", "不可用")
    detail = t("Speech", "语音") + " · " + speech
    card = dict(action=op, detail=detail, links=[link(t, "models")])
    if op == "direction_mode":
        reason = t("The active speech model determines the available direction mode.",
                   "当前语音模型决定可用的指导方式。")
        if step.get("mode", mode) != mode:
            candidates = []
            if callable(getattr(chat.studio, "models", None)):
                candidates = [row["label"] for row, _, direction in _speech_options(chat, chat.studio.models())
                              if direction == step["mode"]]
            return dict(card, title=t("Direction mode unavailable", "不支持该指导方式"),
                        details=[reason, t("Current", "当前") + " · " + mode, *candidates],
                        warning=t("Switch to a compatible narration model first. Nothing changed.",
                                  "请先切换至兼容的旁白模型。未更改任何设置。"))
        return dict(card, title=t("Direction mode", "指导方式"), details=[mode, reason])
    rows = [t("Director", "导演") + " · " + (_label(selected()) or "—")]
    if conversing() != selected():
        rows.append(t("Assistant", "助手") + " · " + (_label(conversing()) or "—"))
    reviewer = config.reviewer_chosen()
    rows.append(t("Reviewer", "审听") + " · " + (_label(config.llm_label(reviewer) if reviewer else selected()) or "—"))
    if op == "model_activity":
        st, p = engine.status(), engine.progress
        rows.append(t("Speech worker", "语音进程") + " · " +
                    (t("Busy", "忙碌") if st.get("busy") else t("Loaded", "已加载") if st.get("loaded") else t("Idle", "空闲")))
        rows.append(t("Director loaded", "导演已加载") if llm.ready() else t("Director unloaded", "导演未加载"))
        if st.get("gpu_mb"):
            rows.append(t("Memory", "内存") + f" · {st['gpu_mb']:.0f} MB")
        if p:
            from kakapo.runtime.progress import current

            detail = current(p)
            amount = f"{detail['fraction']:.0%}" if detail["source"] == "measured" else f"{detail['elapsed_seconds']:.0f} s"
            rows.append(t("Progress", "进度") + " · " + amount)
        return dict(card, title=t("Model activity", "模型活动"), details=rows)
    rows.append(t("Direction mode", "指导方式") + " · " + mode)
    rows.extend(settings_ops._rows(t, generation_settings.values(engine)))
    if llm_builtin.engine() == "mlx":
        agent = llm_providers.folder() or (config.llm_path() if not llm_providers.chosen() else None)
        for folder in dict.fromkeys((agent, config.llm_path(), reviewer)):
            if folder and _label(config.llm_label(folder)):
                options = model_options.assistant_settings if folder == agent else model_options.chat_settings
                if values := options(engine.root, folder):
                    rows.append(f"{config.llm_label(folder)} · {model_parameters.summary(values)}")
    if task := step.get("task"):
        rows.extend(m.name for m in model_catalog_ops._models(chat) if m.matches({"operation": task}))
        card.update(command="review_model_operation", commandArgs=dict(step=step, revision=revision(rows)))
    return dict(card, title=t("Model settings", "模型设置"), details=rows)


def _online(chat, steps):
    t, step = chat.t, steps[0]
    if step["op"] == "add_plugin":
        title = t("Inspect a local plugin", "检查本机插件")
        detail = t("Choose the plugin and review its manifest before adding it. Setup is separate.",
                   "选择插件，检查清单后再添加。模型安装为单独步骤。")
    else:
        task = step["task"]
        plans = chat.studio.workflow.plans
        reg = plans.reload() if getattr(plans, "reload", None) else plans.registry
        if not hasattr(reg, "runtimes") or task not in hub.findable(reg):
            raise ProjectError.refused(t("No online search provider is available for that task.", "当前任务没有可用的在线搜索服务。"))
        query = step.get("query", "")
        parts = query.split("/")
        if query and (len(parts) > 2 or not all(_label(part) and not part.startswith(".") for part in parts)):
            raise ProjectError.refused(t("Supply a public model name or owner/repository.", "请提供公开模型名称或所有者/仓库。"))
        title = t("Search Hugging Face", "在 Hugging Face 搜索") + " · " + task
        detail = t("Review the query and press Search to send it. Downloads require your choice.",
                   "核对关键词并点击搜索才会发送请求。下载需另行选择。")
    return dict(action=step["op"], title=title, detail=detail, details=[step.get("query") or step.get("source") or ""],
                command="review_model_operation", commandArgs=dict(step=step, revision=revision(step)))


def _manage(chat, steps):
    step, t = steps[0], chat.t
    requested = step["model"].casefold()
    catalogue = list(model_catalog_ops._models(chat))
    models = [m for m in catalogue if m.plugin and requested in {m.identity.casefold(), m.name.casefold()}]
    if len(models) != 1:
        raise ProjectError.refused(t("Specify one exact plugin ID from the local catalogue.", "请从本机目录指定一个准确的插件 ID。"))
    model, mode = models[0], step["mode"]
    plugin = model.plugin
    if plugin.remote or not plugin.variant or plugin.variant.network == "run" or plugin.manifest.protocol != 1:
        raise ProjectError.refused(t("Choose a compatible local model.", "请选择兼容的本机模型。"))
    stage, active = chat.studio.models.setup_status(plugin)
    state = setup.state(plugin, chat.studio.workflow.engine.root, discover=False)
    if stage and mode != "stop" or mode == "stop" and not stage:
        raise ProjectError.refused(t("Check the current setup job in Models.", "请在模型面板查看当前安装任务。"))
    if mode == "remove":
        if active or (plugin.source not in ("installed", "external") and not state["installed"]):
            raise ProjectError.refused(t("Choose an inactive installed model.", "请选择未在使用的已安装模型。"))
        title = t("Review removal", "确认移除")
        detail = (t("Remove the installed plugin and its local weights.", "移除已添加的插件和本机权重。") if plugin.source == "installed"
                  else t("Remove it from Kakapo. The original files stay in their folder.", "只从模型库中移除，原文件仍保留在原文件夹中。") if plugin.source == "external"
                  else t("Remove the downloaded weights. The bundled model stays listed.", "移除已下载的权重，保留内置模型条目。"))
    elif mode == "stop":
        title, detail = t("Stop model setup", "停止模型安装"), t("Only this running setup will stop.", "仅停止该安装任务。")
    else:
        env = state.get("environment") or {}
        if state["installed"] or not (env.get("ready") or env.get("makes")):
            raise ProjectError.refused(t("Already installed or unavailable. Inspect this model first.", "已安装或不可用。请先检查该模型。"))
        title = t("Review model setup", "核对模型安装")
        detail = t("Maximum download", "最大下载量") + f" · {state['download_mb']:.0f} MB"
    step = dict(step, model=plugin.id)
    stamp = revision([plugin.id, plugin.source, plugin.manifest.version, repr(plugin.variant), stage,
                      active, state["installed"], state.get("download_mb")], step)
    return dict(action=step["op"], title=title + " · " + model.name, detail=detail,
                details=list(model_catalog_ops._licence(chat, plugin)), command="review_model_operation",
                commandArgs=dict(step=step, revision=stamp))


def _switch(chat, steps):
    step, t, studio = steps[0], chat.t, chat.studio
    key, field = library.ROLES[step["role"]]
    needle = step["model"].casefold()
    direction = step.get("direction")

    def resolve(info):
        speech = {}
        if field == "speech":
            speech = {row["id"]: (plugin, mode) for row, plugin, mode in _speech_options(chat, info)}
        catalogue = []
        for row in info[field]["options"]:
            names = {row["label"]}
            if field == "speech":
                names.add(row["id"])
                if row["id"] in speech:
                    names.add(speech[row["id"]][0])
            catalogue.append((row, names))
        choices = [row for row, names in catalogue if _label(row["label"])
                   and row.get("available", True) and (field != "speech" or row["id"] in speech)
                   and needle in {name.casefold() for name in names}]
        if len(choices) != 1 or info[field]["current"] == choices[0]["id"]:
            raise ProjectError.refused(t("Choose a different installed model by its exact label.", "请指定另一个已安装模型的准确名称。"))
        choice = choices[0]
        mode = speech[choice["id"]][1] if field == "speech" else None
        if direction and mode != direction:
            raise ProjectError.refused(t("Choose a speech model supporting that direction mode.", "请选择支持该指导方式的语音模型。"))
        # Loading and idle unloading do not change the picker's selection.
        return dict(id=choice["id"], label=choice["label"]), mode

    info = studio.models()
    entry, mode = resolve(info)
    result = library.model_change(studio, info, key, entry, t)
    change = result["execute"]

    def apply():
        if resolve(studio.models()) != (entry, mode):
            raise ProjectError(t("The model selection changed. Check Models.", "模型选择已改变，请检查模型面板。"))
        return change()

    result["execute"] = apply
    if mode:
        result["details"] = [t("Direction mode", "指导方式") + " · " + mode]
    return result


def _narration(chat, steps):
    step, t, studio = steps[0], chat.t, chat.studio
    engine = studio.workflow.engine
    plugin = engine.speech.find()
    if (not plugin or not speak.narrates(plugin) or plugin.remote or plugin.variant.network == "run"
            or step.get("model", plugin.id).casefold() not in {v.casefold() for v in (plugin.id, plugin.name, speak.model_id(plugin))}):
        raise ProjectError.refused(t("Use the current local narration model or switch first.", "请先切换至所需模型，或使用当前本机语音模型。"))
    text = step["text"]
    if voice_audition.supports_audition(plugin):
        name = library_ops_voices._voice(engine, chat, step)
        return library.voice(studio, chat.ctx, chat.project, t, name=name, line=text,
                             commercial=bool(step.get("commercial")))
    voice = step.get("voice")
    presets = {x["id"] for x in speak.facts(plugin)["presets"]}
    if not voice or voice not in presets:
        raise ProjectError.refused(t("Choose a preset voice from this model.", "请选择该模型的预设声音。"))
    project = chat.project
    if not project and chat.ctx.get("book") and chat.ctx.get("chapter"):
        project = studio.workflow.shelf.chapters.find(chat.ctx["book"], chat.ctx["chapter"])
    policy = project.policy if project else "personal"
    if step.get("commercial") and policy == "personal":
        policy = "commercial-safe"
    if not select.allowed(plugin.manifest, policy):
        raise ProjectError.refused(t("This model is excluded by the usage policy.", "使用策略禁止使用此模型。"))
    card = dict(action=step["op"], title=_label(plugin.name) or plugin.id, detail=text, details=[voice])

    def audition():
        if project:
            verify(studio.workflow.plans.store, project)
        if studio.workflow.narration.bank_busy() or engine.speech.find() != plugin:
            raise ProjectError.refused(t("Check the active speech model and try again.", "请检查当前语音模型后重试。"))
        result = studio.workflow.narration.preview_model(plugin, text, voice)
        return dict(card, audio=[dict(label=voice, url=result["url"])])

    return dict(card, confirm=t("Audition preset", "试听预设"), execute=audition)


def catalog(chat):
    studio, ctx = chat.studio, chat.ctx
    engine = studio.workflow.engine
    if not getattr(engine, "speech", None):
        return {}
    tools = {
        "model_settings": Operation("Show current model assignments, saved chat settings, direction mode and speech defaults in Models.",
                                    Settings, _read, navigation=True, external=False, label_zh="查看模型设置"),
        "direction_mode": Operation("Check which direction mode the speech model supports. An incompatible mode lists alternatives without switching.",
                                    Mode, _read, read_only=True, external=False, label_zh="检查指导方式"),
    }
    if hasattr(engine, "status"):
        tools["model_activity"] = Operation("Report speech worker and Director load status, memory used and generation progress when available.",
                                            Args, _read, read_only=True, external=False, label_zh="查看模型活动")
    if ctx.get("clip") or ctx.get("line") or ctx.get("startLine"):
        return tools
    if hasattr(engine.speech, "find"):
        tools["preview_narration"] = Operation("Audition one supplied sentence using the active speech model. Saved takes stay intact.",
                                               Narration, _narration, external=False, label_zh="试听模型朗读")
    tools["online_model_search"] = Operation("Prepare a Hugging Face search. The user submits the query and chooses any download separately.",
                                             Online, _online, external=False, label_zh="准备在线搜索模型")
    if callable(getattr(studio, "models", None)):
        tools["switch_model"] = Operation("Assign a named installed model to one role. Roles following the Director track its changes.",
                                          Choose, _switch, external=False, label_zh="切换本机模型")
        if hasattr(studio.models, "setup_status"):
            tools["model_setup"] = Operation("Review setup, cancellation or removal for one local plugin. Installation and role selection are separate.",
                                             Setup, _manage, external=False, label_zh="管理模型安装")
            tools["add_plugin"] = Operation("Ask the user to choose a local plugin and review its manifest. Model setup is separate.",
                                            Add, _online, external=False, label_zh="添加本机插件")
    return tools
