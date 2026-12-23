"""Read-only, workspace-local model discovery. No Hub, setup or inference calls.

Search only public names and contracts. Build the catalogue when the action
is invoked, never while assembling a model prompt or opening a palette.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from kakapo import config, llm_builtin
from kakapo.project.model import ProjectError
from kakapo.runtime import capabilities, discovery, model_options, policy, registry, select, setup
from kakapo.services import speak

from .context import link
from .context_pages import PageCount, detail_page
from .planning import Args, Operation


class Search(Args):
    query: str = Field(default=None, min_length=1, max_length=100, description="Partial name or ID. Omit to search by capability alone.")
    operation: str = Field(default=None, min_length=1, max_length=80,
                           description="One task group or operation. Operation names include " + ", ".join(registry.TASKS))
    language: str = Field(default=None, min_length=2, max_length=24, description="Filter by declared language code. Omit if language support is unspecified.")
    stem: str = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,31}$",
                      description="Separation only: require a model that makes this track, such as vocals, drums, bass, guitar or piano.")
    installed: bool = Field(default=None, description="True for ready models, false for those needing setup. Omit for all states.")
    commercial_only: bool = Field(default=False, description="Require a verified commercial-safe licence without relying on a project attestation.")
    first: int = Field(default=1, ge=1, description="One-based start within the filtered results.")
    count: PageCount = 20


class Inspect(Args):
    model: str = Field(min_length=1, max_length=120, description="Exact local display name. Inspection and setup also accept catalogue IDs.")


def _label(value):
    # Plugin labels and local folder names are untrusted. Never expose free
    # text, implementation notes, paths, endpoints, runtime options or errors.
    if not isinstance(value, str) or not re.fullmatch(r"[\w .,+()-]{1,120}", value):
        return ""
    if re.search(r"(?:hf_|sk-|ghp_|bearer\s|secret|password|api[_ -]?key|token\b|[A-Za-z0-9]{36,})", value, re.I):
        return ""
    return value.strip()


def _normal(s):
    return "".join(c for c in s.casefold() if c.isalnum())


@dataclass(frozen=True)
class Model:
    name: str
    identity: str
    plugin: registry.Plugin | None = None
    folder: Path | None = None

    @property
    def contracts(self):
        return self.plugin.ops if self.plugin else ["chat/1"]

    def report(self, root):
        """The shared capability report (runtime/discovery.py): the same answer the page gets."""
        if self.plugin:
            return discovery.inspect(self.plugin, root)
        return discovery.chat_folder(self.folder) if self.folder else None

    def matches(self, step, root=None):
        if step.get("stem"):
            rep = self.report(root) if self.plugin and self.plugin.manifest.serves("separate/1") else None
            if rep is None or discovery.supports(rep, "separate/1", [f"stem:{step['stem']}"])["state"] == "unsupported":
                return False
        if step.get("commercial_only") and not (self.plugin and select.allowed(self.plugin.manifest, "commercial-safe")):
            return False
        op = step.get("operation", "").casefold()
        lang = step.get("language", "").casefold()
        query = _normal(step.get("query", ""))
        if step.get("query") and not query:
            return False
        for contract in self.contracts:
            names = (contract, contract.split("/")[0], registry.task_of(contract) or "")
            if op and op not in names:
                continue
            if lang:
                codes = self.plugin.op(contract).languages if self.plugin else ()
                if not any(c.casefold() == lang or c.casefold().startswith(lang + "-") for c in codes):
                    continue
            if any(query in _normal(value) for value in (self.name, self.identity, *names)):
                return True
        return False

    def status(self, root, t):
        try:
            if not self.plugin:
                ready = not llm_builtin.problem(self.folder)
            else:
                p = self.plugin
                if not p.variant or p.manifest.protocol != 1:
                    return None, t("Unavailable on this system", "此系统不支持")
                if p.remote or p.variant.network == "run":
                    return None, t("Requires network at runtime", "运行时需要网络")
                ready = setup.state(p, root, discover=False)["ready"]
        except (OSError, ValueError, KeyError, setup.SetupError):
            return None, t("Status unavailable", "状态不可用")
        return ready, t("Installed and ready", "已安装并就绪") if ready else t("Needs setup", "需要安装或配置")


def setup_link(t, executor, plugin):
    """Offer review of a catalogue row. No external URL, setup job or automatic consent."""
    fallback = link(t, "models")
    if (not plugin or not plugin.variant or plugin.remote or plugin.variant.network == "run"
            or not (identity := _label(plugin.id))):
        return fallback
    name = _label(plugin.name) or identity
    label = t(f"Set up {name}", f"设置 {name}")
    try:
        state = setup.state(plugin, executor.workspace, discover=False)
        mb = state.get("download_mb", 0)
        if mb > 0:
            size = f"{mb / 1000:.1f} GB" if mb >= 1000 else f"{mb:g} MB"
            label += t(f" · up to {size}", f" · 最多 {size}")
    except (OSError, ValueError, KeyError, setup.SetupError):
        pass  # The library can recheck the size when opened.
    return dict(target="models", plugin=identity, label=label)


def recipe_setup(t, executor, proposals):
    """Use the first blocked step's own provider, not a new global search."""
    model = next((row["model"] for proposal in proposals for row in proposal["preview"]
                  if row.get("missing") and row.get("model")), None)
    return setup_link(t, executor, executor.registry.get(model["id"]) if model else None)


def blocked_workers(candidates, installed, t, *, op=None):
    """Report this operation's local candidates using the executor's actual readiness snapshot."""
    rows = []
    for worker in candidates:
        name = _label(worker.name) or _label(worker.id)
        if not name:
            continue
        if not worker.variant:
            status = t("Unavailable on this system", "此系统不支持")
        elif worker.remote or getattr(worker.variant, "network", None) == "run":
            status = t("Requires network at runtime", "运行时需要网络")
        elif worker.id not in installed:
            status = t("Needs setup", "需要安装或配置")
        elif op and not getattr(worker.op(op), "auto", True):
            status = t("Installed · select by name", "已安装 · 请按名称指定")
        else:
            status = t("Installed · unavailable for this request", "已安装 · 当前请求不可用")
        rows.append(f"{name} · {status}")
    return rows[:6]


def _languages(codes):
    return [c for c in codes if re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,2}", c) and _label(c)]


def constraints(spec):
    """Only contract fields, never prose from a downloaded manifest. Missing means unspecified."""
    facts = {key: value for key in ("max_s", "max_chars", "max_speakers", "sample_rate")
             if (value := getattr(spec, key, None)) is not None and (not isinstance(value, float) or math.isfinite(value))}
    facts.update({k: v for k, v in (spec.direction | spec.controls).items() if v in ("native", "emulated")})
    if languages := _languages(getattr(spec, "languages", ())):
        if len(languages) <= 30:
            facts["languages"] = languages
        else:
            facts["language_count"] = len(languages)
    if voice := getattr(spec, "voice", None):
        facts["voice"] = dict(modes=list(voice.modes), refs_min=voice.refs_min, refs_max=voice.refs_max,
                              needs_text=voice.needs_text)
        if voice.seconds and all(not isinstance(x, float) or math.isfinite(x) for x in voice.seconds):
            facts["voice"]["seconds"] = list(voice.seconds)
    if not getattr(spec, "auto", True):
        facts["selection"] = "explicit model name required"
    return facts


def installed_tools(executor, *, controls=None):
    """Current local workers by contract. Setup state is evidence, never permission to run."""
    if not hasattr(executor, "ready") or not hasattr(getattr(executor, "registry", None), "plugins"):
        return {}
    ready = executor.ready()
    workers = {}
    for plugin in executor.registry.plugins():
        if (plugin.id not in ready or not plugin.variant or plugin.remote or plugin.variant.network == "run"
                or not (name := _label(plugin.name))):
            continue
        for op in getattr(plugin, "ops", ()):
            if op in getattr(executor, "bindings", {}):
                workers.setdefault(op, {}).setdefault(name, []).append(plugin)
    installed = {op: sorted(names)[:12] for op, names in workers.items()}
    if controls is not None:
        for op, names in installed.items():
            for name in names:
                candidates = workers[op][name]
                if len(candidates) != 1:
                    continue
                spec = candidates[0].op(op)
                if declared := constraints(spec):
                    controls.setdefault(op, {})[name] = declared
    return installed


def eligible_workers(executor, op, args, ready):
    """Do not silently send sung words to an instrumental-only provider."""
    if not args.get("lyrics"):
        return ready
    return ready & {p.id for p in executor.candidates(op)
                    if p.op(op).controls.get("lyrics") in ("native", "emulated")}


def requested_worker(executor, op, name, ready, t):
    """Resolve a public model name within this operation. The normal chooser still enforces policy and fit."""
    if name is None:
        return None
    # Some tool adapters qualify a provider with the operation shown in the menu.
    name = re.sub(r"^" + re.escape(op) + r"[\s:_-]+", "", name.strip(), flags=re.I)
    key = _normal(name)
    candidates = [p for p in executor.candidates(op) if p.id in ready]
    matches = [p.id for p in candidates if key and key in (_normal(_label(p.name)), _normal(_label(p.id)))]
    if not matches:
        # Permit a short family + version only when every version component agrees.
        def parts(text):
            return re.findall(r"[^\W\d_]+|\d+", text.casefold())
        words = parts(name)
        numbers = [w for w in words if w.isdigit()]
        if numbers and words[0].isalpha() and words[1:] == numbers:
            for plugin in candidates:
                tokens = parts(_label(plugin.name))
                if tokens[:1] == words[:1] and [w for w in tokens if w.isdigit()] == numbers:
                    matches.append(plugin.id)
    if len(matches) != 1:
        raise ProjectError.refused(t("Choose one installed local model for this action in Models.",
                             "请在模型面板中为此操作选择一个已安装的本机模型。"))
    return matches[0]


def _models(chat):
    plans = chat.studio.workflow.plans
    # Read the same registry as the executor without replacing its active view.
    reg = plans.reload() if getattr(plans, "reload", None) else plans.registry
    managed = set()
    for p in reg.plugins():
        if p.manifest.runtime is not None or not _label(p.id):
            continue
        if p.source == "bundled" and (key := p.manifest.catalogue.get("id")) in config.LLM_FOLDERS:
            managed.add(config.llm_download_dir(key))
        yield Model(_label(p.name) or p.id, p.id, plugin=p)
    # An unregistered fine-tune found by the ordinary local chat picker
    # carries no verified licence, even if it shares a bundled model's name.
    if Path(chat.studio.workflow.engine.root).resolve() == config.workspace():
        for folder in config.llm_folders():
            name = _label(config.llm_label(folder))
            if name and folder not in managed:
                yield Model(name, name, folder=folder)


def _search(chat, steps):
    t, step = chat.t, steps[0]
    root = chat.studio.workflow.engine.root
    rows = []
    for model in sorted(_models(chat), key=lambda m: m.name.casefold()):
        if not model.matches(step, root):
            continue
        ready, status = model.status(root, t)
        if "installed" in step and ready is not step["installed"]:
            continue
        label = model.name if model.name == model.identity else f"{model.name} ({model.identity})"
        rows.append(f"{label} · {status} · {', '.join(model.contracts)}")
    index = step["first"] - 1
    page = detail_page(((i, rows[i - 1]) for i in range(index + 1, len(rows) + 1)), step["count"])
    detail = t("No matches on this page.", "此页没有匹配的模型。")
    if not rows and step.get("installed") is True:
        detail = t("No ready models match those filters. Leave Installed blank to include models needing setup.",
                   "没有符合条件的已就绪模型。清空已安装筛选即可查看需要配置的模型。")
    if not rows and step.get("commercial_only"):
        detail = t("No matches with a verified commercial-safe licence. Check declared terms in Models.",
                   "未找到许可经核验并通过商用筛选的匹配模型。可在模型面板查看声明的条款。")
    if page["details"]:
        part = f"{index + 1}–{index + len(page['details'])} / {len(rows)}"
        detail = t(f"Showing {part} · Use a model ID to inspect capabilities and licence.",
                   f"显示 {part} · 使用模型 ID 查看功能与许可。")
    return dict(action=step["op"], title=t("Local model catalogue", "本机模型目录"),
                detail=detail, links=[link(t, "models")], **page)


def _capabilities(p, t):
    # Keep arbitrary x options and event labels out of the reply. Only
    # manifest-defined modes and standard capabilities are displayed.
    view = capabilities.view(None, {op: p for op in p.ops})
    for contract, item in view.items():
        op = p.op(contract)
        codes = _languages(item["languages"])
        if not op.auto:
            yield t(f"{contract} · Select this model by name.", f"{contract} · 请按名称指定此模型。")
        yield contract + (" · " + ", ".join(codes[:30]) + (" …" if len(codes) > 30 else "") if codes else "")
        if voice := item.get("voice"):
            modes, refs = ", ".join(voice["modes"]), voice["refs"]
            yield t(f"Voice · {modes} · references {refs['min']}–{refs['max']}",
                    f"声音 · {modes} · 参考录音 {refs['min']}–{refs['max']}")
        limits = ((op.sample_rate, "Hz"), (op.max_chars, t("characters max", "字符上限")),
                  (op.max_s, t("seconds max", "秒上限")), (op.max_speakers, t("speakers max", "位说话人上限")))
        if specs := [f"{amount:g} {unit}" for amount, unit in limits if amount]:
            yield " · ".join(specs)
        if op.json_schema:
            yield t("Structured output · ", "结构化输出 · ") + op.json_schema
        controls = [f"{key} ({value})" for key, value in (item.get("direction", {}) | op.controls).items()
                    if value != "none"]
        if contract == "speak/1":
            fx = speak.facts(p)
            controls.extend(k for k in ("speed", "pitch", "volume", "hold") if fx[k])
        if controls:
            yield t("Controls · ", "控制项 · ") + ", ".join(controls)


STATE_WORDS = {"verified": ("verified here", "已在本机验证"), "expected": ("declared, not yet verified here", "已声明，尚未在本机验证"),
               "unknown": ("unknown", "未知"), "unsupported": ("unsupported", "不支持")}


def _discovered(rep, t):
    """The shared report's states, in words. Only ids and the contract's fields: never free text from a plugin."""
    for task in (rep or {}).get("tasks") or ():
        en, zh = STATE_WORDS[task["state"]]
        line = f"{task['op']} · " + t(en, zh)
        worker = (task.get("checks") or {}).get("worker")
        if worker == "checked" and task["state"] != "verified":
            line += t(" · its worker starts here", " · 其进程可在本机启动")
        elif worker == "failed":
            line += t(" · its worker did not start at the last check", " · 上次检查时其进程未能启动")
        yield line
        stems = task["capabilities"].get("stems")
        if stems:
            names = [x for x in stems["value"] if isinstance(x, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,31}", x)]
            seen = [x for x in stems.get("verified", []) if x in names]
            yield t("Tracks · ", "音轨 · ") + ", ".join(names) + (t(f" · verified: {', '.join(seen)}", f" · 已验证：{', '.join(seen)}") if seen else "")


def _licence(chat, p):
    t, lic = chat.t, p.manifest.licence
    name = _label(lic.weights) or t("See Models", "请查看模型面板")
    yield t("Weights licence · ", "权重许可 · ") + name
    yield t("Verified manifest", "已核验清单") if lic.verified else t("Unverified manifest", "未经核验的清单")
    yield t("Commercial use · ", "商用 · ") + lic.commercial_use
    yield t("Generated outputs · ", "生成内容 · ") + lic.outputs
    for label, value in ((t("Hosted service", "托管服务"), lic.hosted_service),
                         (t("Train on outputs", "使用输出训练"), lic.train_on_outputs),
                         (t("Redistribute weights", "再分发权重"), lic.redistribute_weights)):
        if value:
            yield f"{label} · {value}"
    if lic.conditions:
        yield t(f"{len(lic.conditions)} licence condition(s). Check the full terms in Models.",
                f"{len(lic.conditions)} 项许可条件。请在模型面板查看完整条款。")
    selected = chat.project.policy if chat.project else "commercial-safe"
    attested = policy._attested_set(policy.project_attested(chat.project)) if chat.project else ()
    ok = select.allowed(p.manifest, selected, attested)
    label = t("Project policy", "项目策略") if chat.project else t("Commercial-safe filter", "商用筛选")
    yield f"{label} ({selected}) · " + (t("passes", "通过") if ok else t("excluded", "未通过"))


def _settings(chat, model):
    """Inspect the active variant, exposing only scalar settings and safe enum choices."""
    from . import model_parameters

    plugin = model.plugin
    if model.folder and llm_builtin.engine() != "mlx":
        return
    entries = model_options.catalog([plugin] if plugin else [], [model.folder] if model.folder else [])
    root = chat.studio.workflow.engine.root
    project = chat.project.id if chat.project else None
    for row in model_options.profiles(root, entries, project):
        effective = row["defaults"] | row["project"]
        for key, spec in row["schema"]["properties"].items():
            public = model_parameters._public(spec)
            if not public:
                continue
            kind, choices, lo, hi = public
            value = effective.get(key, spec.get("default"))
            info = [row["op"], key, kind]
            if value is not None and (not isinstance(value, str) or value in choices):
                info.append(chat.t(f"current {value}", f"当前 {value}"))
            if choices:
                info.append(", ".join(map(str, choices)))
            elif lo is not None or hi is not None:
                info.append(f"{lo if lo is not None else '…'}–{hi if hi is not None else '…'}")
            yield " · ".join(info)


def _inspect(chat, steps):
    t, step = chat.t, steps[0]
    requested = step["model"].casefold()
    models = list(_models(chat))
    matches = [m for m in models if m.identity.casefold() == requested]
    if not matches:
        matches = [m for m in models if m.name.casefold() == requested]
    if len(matches) != 1:
        return dict(action=step["op"], title=t("Choose a model", "请选择模型"),
                    detail=t("Use one exact model ID from the local catalogue.", "请使用本机目录中的准确模型 ID。"),
                    links=[link(t, "models")])
    model = matches[0]
    engine = chat.studio.workflow.engine
    _, status = model.status(engine.root, t)
    rows = []
    if p := model.plugin:
        if p.variant and not p.remote:
            rows.append(f"{p.variant.backend} · {p.variant.memory_gb:g} GB" if p.variant.memory_gb else p.variant.backend)
        if p.manifest.serves("speak/1") and speak.model_id(p) == getattr(engine, "version", None):
            rows.append(t("Selected speech model", "当前语音模型"))
        rows.extend(_capabilities(p, t))
        rows.extend(_discovered(model.report(engine.root), t))
        rows.extend(_licence(chat, p))
    else:
        rows.extend(_discovered(model.report(engine.root), t))
        rows.append(t("Local chat folder. Licence and usage rights are unverified.", "本机对话模型。许可和使用权未经核验。"))
    rows.extend(_settings(chat, model))
    return dict(action=step["op"], title=model.name, detail=f"{model.identity} · {status}", details=rows,
                links=[link(t, "models")])


def catalog(chat):
    return {
        "search_models": Operation(
            "Search the local catalogue, including models needing setup. Returns names, IDs, readiness and operations.",
            Search, _search, read_only=True, label="Search local model catalogue", label_zh="搜索本机模型目录", external=False,
            field_labels={"query": ("Search", "搜索"), "operation": ("Task or operation", "任务或操作"),
                          "language": ("Language code", "语言代码"), "stem": ("Separated track", "分离音轨"), "installed": ("Installed", "已安装"),
                          "commercial_only": ("Commercial-safe only", "仅可商用"), "first": ("First result", "首条结果")}),
        "inspect_model": Operation(
            "Check one local model's readiness, capabilities, tunable settings, ranges and declared licence. Local chat folders have unverified rights.",
            Inspect, _inspect, read_only=True, label="Inspect model and licence", label_zh="查看模型和许可", external=False,
            field_labels={"model": ("Model ID or name", "模型 ID 或名称")}),
    }
