"""Choosing a model for an operation for the user (docs/LICENSING.md), with the reason in English and
Chinese.

    choice = choose("speak", {"style_text", "lang:zh"}, reg.plugins(), "personal", "mlx", "darwin-arm64", 17.0, {"openbmb.voxcpm2"})
    choice.plugin, choice.variant, choice.reason["en"]

Keep the plugins that serve the operation with what is needed, that the licence policy allows, that have a variant for
this backend and platform, and that fit the memory budget; then prefer those already installed, then the one the
studio's own step of the operation uses (`default`), then a higher `quality` (an [[op]]'s rank, when it has one), then
less memory. An [[op]] with `auto = false` (a model kept for one job, such as
a voice designer's clips) is considered only when it is the one `preferred`. Pure: nothing is read but the arguments.

`needs` holds what the request uses: a direction control ("style_text", "events", ...: native or emulated support),
"lang:<code>" for a language the operation must speak or hear, "lang:detect" (DETECT) when the language is not known and
the model must find it out (it lists more than one), "voice:<mode>" for a voice mode (clone, design, preset), and
"stem:<id>" for a separate/1 stem it must make (its [[op]] stems).

Models that run somewhere else (a variant with backend = "remote") are chosen only when the project allows it
(`remote=True`; the default is no), and even then only when no model on this computer meets the needs and fits; a
remote variant is considered only when the plugin is set up (its id in `hosts`, {plugin id: host}, or, without hosts,
in `installed`). The reason then says, in both languages, that the text and audio of the step leave this computer and
to which host.

Policies (section 8.2): personal allows anything; commercial-safe allows weights that
may be used commercially with unrestricted outputs, verified by the registry, and a conditional licence only when the
user has attested to its condition (`attested`); hosted additionally needs hosted_service = yes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

POLICIES = ("personal", "commercial-safe", "hosted")
LEGACY_STEMS = ("speech", "music", "other")  # separate/1's stems before a plugin declared its own (discovery.LEGACY_STEMS)
DETECT = "lang:detect"  # a need: the language is not known, so the model must find it out (it hears more than one)
POLICY_WORDS = {"personal": ("personal", "个人使用"), "commercial-safe": ("commercial-safe", "可商用"), "hosted": ("hosted", "托管服务")}


@dataclass(frozen=True)
class Choice:
    plugin: object | None            # what was chosen (a registry Plugin or a Manifest, as given), or None
    variant: object | None
    reason: dict = field(default_factory=dict)   # {"en": one sentence, "zh": one sentence}
    auto: bool = True

    def __bool__(self):
        return self.plugin is not None


def _manifest(p):
    return getattr(p, "manifest", p)


def _gb(x) -> str:
    return f"{x:g}"


def length_need(seconds) -> str:
    """The need for a model that makes this many seconds at once (an operation's max_s; one that declares none is
    not held to a length)."""
    return f"length:{float(seconds):g}"


def supports(plugin, op, needs):
    """Check declared capabilities independently of installation, policy and automatic selection."""
    m = _manifest(plugin)
    return m.serves(op) and all(_has(m, op, n) for n in needs)


def _has(m, op, need) -> bool:
    o = m.op(op)
    if o is None:
        return False
    if need.startswith("length:"):
        return o.max_s is None or float(need.split(":", 1)[1]) <= o.max_s
    if need == DETECT:  # no language given: a model that hears more than one finds out which (transcribe/1: lang null)
        return len(o.languages) > 1
    if need.startswith(("lang:", "language:")):  # an operation that lists no languages is not held to one (a sound from a description)
        return not o.languages or need.split(":", 1)[1] in o.languages
    if need.startswith("voice:"):
        return o.voice is not None and need.split(":", 1)[1] in o.voice.modes
    if need.startswith("stem:"):  # separate/1: a stem it declares; one declaring none makes the contract's first stems
        return need.split(":", 1)[1] in (o.stems or LEGACY_STEMS)
    return o.direction.get(need, "none") in ("native", "emulated")


def _order(backend, platform) -> tuple:
    """The backends whose builds to look for, best first: the backend's own, then the CPU's. On this computer with no
    NVIDIA GPU, the CPU's first: a CUDA build is several GB larger there, and is for a model that has no other."""
    from kakapo import config
    from kakapo.runtime.manifest import current_platform

    if backend == "cuda" and platform and platform == current_platform() and config.host_backends()[0] != "cuda":
        return "cpu", "cuda"
    return backend, "cpu"


def local_variant(m, backend, platform):
    """The variant of a manifest that runs on this computer (_order), or None. One that was tested on this platform comes
    before one still being tested there, such as the CPU's before an untested GPU build. A build that cannot do without its GPU
    (needs_gpu) is not taken where there is none; any other CUDA build runs on the processor there. The rule is the same
    on every system. KAKAPO_PREVIEW_BUILDS=1, for testing, takes the best build whatever its state."""
    import os

    order = _order(backend, platform)
    here = [v for b in order for v in m.variants
            if v.backend == b and b != "remote" and (platform is None or not v.platforms or platform in v.platforms)
            and not (v.needs_gpu and backend == "cuda" and order[0] != "cuda")]
    if os.environ.get("KAKAPO_PREVIEW_BUILDS", "").strip() != "1":
        if here and here[0].previewed(platform):
            return next((v for v in here if v.backend in (order[0], "cpu") and not v.previewed(platform)), here[0])
    return here[0] if here else None


def remote_variant(m):
    """The manifest's variant that runs somewhere else, or None."""
    return next((v for v in m.variants if v.backend == "remote"), None)


def variant_for(m, backend, platform, remote=False):
    """The variant to use here: the local one; a remote one only when `remote` is true and there is no local one."""
    return local_variant(m, backend, platform) or (remote_variant(m) if remote else None)


def remote_words(name, host) -> dict:
    """What the user is told when a model that runs somewhere else is used: what leaves this computer, and to where."""
    where_en = host or "the service it is set up for"
    where_zh = host or "它设置的服务"
    return {"en": f"Using {name}, which runs somewhere else: the text and audio of this step leave this computer and are sent to {where_en}.",
            "zh": f"使用 {name}，它在别处运行：这一步的文字和音频会离开这台电脑，发送到 {where_zh}。"}


def allowed(m, policy, attested=()) -> bool:
    """Whether a manifest's licence facts pass a policy."""
    lic = m.licence
    if policy == "personal":
        return True
    if policy not in POLICIES:
        raise ValueError(f"the licence policy must be one of {', '.join(POLICIES)}, not {policy!r}")
    if not lic.verified:
        return False
    if lic.commercial_use == "yes" and lic.outputs == "unrestricted":
        ok = True
    else:
        ok = m.id in attested and lic.commercial_use in ("yes", "conditional") and lic.outputs in ("unrestricted", "conditional")
    if policy == "hosted":
        ok = ok and (lic.hosted_service == "yes" or (lic.hosted_service == "conditional" and m.id in attested))
    return ok


def _none(en, zh) -> Choice:
    return Choice(None, None, {"en": en, "zh": zh})


def _why(m, v, policy, budget_gb, installed, op, how) -> dict:
    """The reason for choosing m: what it fits, what it may be used for, whether it needs a download."""
    en, zh = [], []
    if v.network == "loopback":
        return {"en": f"Using {m.name} through its local server.", "zh": f"通过本地服务使用 {m.name}。"}
    if budget_gb is not None:
        en.append(f"it fits in the {_gb(budget_gb)} GB free here")
        zh.append(f"能放进这里可用的 {_gb(budget_gb)} GB 内存")
    if policy == "commercial-safe":
        en.append("it may be used commercially")
        zh.append("可以商用")
    elif policy == "hosted":
        en.append("it may be served to others")
        zh.append("可以作为服务提供给他人")
    if m.id in installed:
        en.append("it is already installed")
        zh.append("已经安装")
    else:
        en.append(f"it needs a {v.size_mb / 1000:.1f} GB download")
        zh.append(f"需要下载 {v.size_mb / 1000:.1f} GB")
    lead_en = {"preferred": f"Using {m.name}, as chosen", "auto": f"Using {m.name}"}[how]
    lead_zh = {"preferred": f"按你的选择使用 {m.name}", "auto": f"使用 {m.name}"}[how]
    sen = en[0] if len(en) == 1 else ", ".join(en[:-1]) + " and " + en[-1]
    return {"en": f"{lead_en}: {sen}.", "zh": f"{lead_zh}：{'，'.join(zh)}。"}


def choose(op, needs, plugins, policy, backend, platform, budget_gb, installed, preferred=None, attested=(), remote=False,
           hosts=None, default=None) -> Choice:
    """The plugin to use for `op`, its variant here and a one-sentence reason in both languages; or a Choice whose
    plugin is None, with the reason nothing could be chosen. preferred: a plugin id the user picked, used when it
    passes every filter (otherwise the reason says why another was used). budget_gb None: no memory limit.
    remote: the project allows a model that runs somewhere else (default no). hosts: {plugin id: host} of the remote
    plugins that are set up (default: those in `installed`). default: the plugin the studio's own step of this
    operation uses (services/steps.py), ahead of the others when it is installed and fits, with the usual reason (it
    was not picked by hand); so a newly added model does not replace it by being smaller."""
    needs = list(needs or ())
    installed = set(installed or ())
    # an operation whose manifest says auto = false is used only when it is the one named
    pool = [p for p in plugins if _manifest(p).serves(op) and (_manifest(p).op(op).auto or _manifest(p).id == preferred)]
    if not pool:
        return _none("No model here can do this yet.", "这里还没有能做这件事的模型。")
    capable = [p for p in pool if supports(p, op, needs)]
    if not capable:
        missing = [n for n in needs if not any(_has(_manifest(p), op, n) for p in pool)]
        if missing and all(n.startswith("lang:") and n != DETECT for n in missing):  # only the language: say which ones they take
            from kakapo.recipes import LANGUAGE_NAMES as names

            takes = list(dict.fromkeys(x for p in pool for x in (_manifest(p).op(op).languages or ())))
            asked = [n.split(":", 1)[1] for n in missing]
            say = lambda codes, i, sep: sep.join(names.get(x, (x, x))[i] for x in codes)  # noqa: E731
            if takes:
                return _none(f"No model here works in {say(asked, 0, ', ')}; the ones here take {say(takes, 0, ', ')}.",
                             f"这里没有模型支持{say(asked, 1, '、')}；这里的模型支持{say(takes, 1, '、')}。")
        if missing and all(n.startswith("length:") for n in missing):  # only the length: say the longest one here makes
            longest = max((_manifest(p).op(op).max_s or 0 for p in pool), default=0)
            if longest:
                return _none(f"No model here makes {missing[0].split(':', 1)[1]} seconds at once; the longest here is {longest:g} seconds.",
                             f"这里没有模型能一次生成 {missing[0].split(':', 1)[1]} 秒；这里最长可生成 {longest:g} 秒。")
        what = ", ".join("finding out the language" if n == DETECT else n.split(":", 1)[-1] for n in missing) or ", ".join(needs)
        what_zh = ", ".join("识别语种" if n == DETECT else n.split(":", 1)[-1] for n in missing) or ", ".join(needs)
        return _none(f"No model here can do all that is asked: none supports {what}.", f"这里没有模型能做到全部要求：没有一个支持 {what_zh}。")
    licensed = [p for p in capable if allowed(_manifest(p), policy, attested)]
    if not licensed:
        en, zh = POLICY_WORDS.get(policy, (policy, policy))
        return _none(f"Every model that can do this is excluded by the {en} licence setting.", f"能做这件事的模型都被“{zh}”许可设置排除了。")
    hosts = None if hosts is None else dict(hosts)
    set_up = set(hosts) if hosts is not None else installed
    runnable = [(p, local_variant(_manifest(p), backend, platform)) for p in licensed]
    waiting = {_manifest(p).id for p, v in runnable if v and v.network == "loopback" and _manifest(p).id not in installed}
    runnable = [(p, v) for p, v in runnable if v is not None and _manifest(p).id not in waiting]
    far = [(p, remote_variant(_manifest(p))) for p in licensed]
    far = [(p, v) for p, v in far if v is not None]
    usable_far = [(p, v) for p, v in far if remote and _manifest(p).id in set_up]
    if not runnable and not usable_far:
        if waiting:
            return _none("Connect a local server under Models to use this model.", "请在模型中连接此模型的本地服务。")
        if far and not remote:
            return _none("The only models that can do this run somewhere else, and this project keeps everything on this computer.",
                         "能做这件事的模型都在别处运行，而这个项目只在这台电脑上处理。")
        if far:
            return _none("The only models that can do this run somewhere else, and none of them is set up yet.",
                         "能做这件事的模型都在别处运行，而且还没有一个设置好。")
        return _none("No model that can do this runs on this computer.", "能做这件事的模型都不能在这台电脑上运行。")
    fitting = [(p, v) for p, v in runnable if budget_gb is None or v.memory_gb <= budget_gb]
    if not fitting and not usable_far:
        least = min(v.memory_gb for _, v in runnable)
        return _none(f"Every model that can do this needs more memory than the {_gb(budget_gb)} GB free here (the smallest needs {_gb(least)} GB).",
                     f"能做这件事的模型需要的内存都超过这里可用的 {_gb(budget_gb)} GB（最小的也要 {_gb(least)} GB）。")

    def rank(pv):
        p, v = pv
        m = _manifest(p)
        q = m.op(op).quality
        return (m.id not in installed, m.id != default, -(q if q is not None else float("-inf")), v.memory_gb, m.id)

    def far_rank(pv):
        m = _manifest(pv[0])
        q = m.op(op).quality
        return (-(q if q is not None else float("-inf")), m.id)

    fitting.sort(key=rank)
    usable_far.sort(key=far_rank)

    def far_reason(p):
        m = _manifest(p)
        r = remote_words(m.name, (hosts or {}).get(m.id, ""))
        if runnable:
            least = min(x.memory_gb for _, x in runnable)
            return {"en": r["en"][:-1] + f", because every model here needs more memory than the {_gb(budget_gb)} GB free (the smallest needs {_gb(least)} GB).",
                    "zh": r["zh"][:-1] + f"，因为这里的模型需要的内存都超过可用的 {_gb(budget_gb)} GB（最小的也要 {_gb(least)} GB）。"}
        return {"en": r["en"][:-1] + ", because no model on this computer can do this.", "zh": r["zh"][:-1] + "，因为这台电脑上没有模型能做这件事。"}

    # A saved local preference should not displace a ready match with a download.
    # Explicit operation pins restrict the candidate pool before ranking.
    if (preferred and preferred not in installed and fitting and _manifest(fitting[0][0]).id in installed
            and any(_manifest(p).id == preferred for p, _ in fitting)):
        preferred = None
    if preferred:
        hit = next(((p, v) for p, v in fitting if _manifest(p).id == preferred), None)
        if hit:
            return Choice(hit[0], hit[1], _why(_manifest(hit[0]), hit[1], policy, budget_gb, installed, op, "preferred"))
        hit = next(((p, v) for p, v in usable_far if _manifest(p).id == preferred), None)
        if hit:  # the user picked a model that runs somewhere else, in a project that allows it
            m = _manifest(hit[0])
            r = remote_words(m.name, (hosts or {}).get(m.id, ""))
            return Choice(hit[0], hit[1], {"en": r["en"][:-1] + ", as chosen.", "zh": "按你的选择" + r["zh"]})
    if fitting:
        p, v = fitting[0]
        reason = _why(_manifest(p), v, policy, budget_gb, installed, op, "auto")
    else:
        p, v = usable_far[0]
        reason = far_reason(p)
    if preferred:
        named = next((_manifest(x) for x in pool if _manifest(x).id == preferred), None)
        label = named.name if named else preferred
        why = (("needs a local server connection", "需要连接本地服务") if preferred in waiting else
               _not_used(named, op, needs, policy, attested, backend, platform, budget_gb, remote, set_up))
        reason = {"en": f"{reason['en'][:-1]}; {label}, the one chosen, {why[0]}.", "zh": f"{reason['zh'][:-1]}；你选的 {label} {why[1]}。"}
    return Choice(p, v, reason)


def _not_used(m, op, needs, policy, attested, backend, platform, budget_gb, remote=False, set_up=()):
    """Why a preferred plugin was passed over, as an (en, zh) clause."""
    if m is None:
        return ("is not available", "不可用")
    if not all(_has(m, op, n) for n in needs):
        return ("cannot do all that is asked", "做不到全部要求")
    if not allowed(m, policy, attested):
        en, zh = POLICY_WORDS.get(policy, (policy, policy))
        return (f"is excluded by the {en} licence setting", f"被“{zh}”许可设置排除了")
    v = local_variant(m, backend, platform)
    if v is None and remote_variant(m) is not None:
        if not remote:
            return ("runs somewhere else, which this project does not allow", "在别处运行，而这个项目不允许")
        if m.id not in set_up:
            return ("runs somewhere else and is not set up yet", "在别处运行，还没有设置好")
    if v is None:
        return ("does not run on this computer", "不能在这台电脑上运行")
    return (f"needs {_gb(v.memory_gb)} GB", f"需要 {_gb(v.memory_gb)} GB 内存")
