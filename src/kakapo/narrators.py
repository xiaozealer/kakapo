"""Choosing a narrator: the speech models that can narrate here, with what each asks of this computer.

One view for the installer (`kakapo models choose`), the studio's first run and its Models sheet (GET /api/narrators).
Everything is read from the plugins' manifests, their set-up state and this computer's memory. No model or hardware is
named here, and nothing is chosen for the user: a model is downloaded only after it was picked and its licence accepted.
"""
from __future__ import annotations

import os
import textwrap
import time

from kakapo import memory, models
from kakapo.settings import WorkspaceSettings

DOWNLOAD, SERVER = "download", "server"


def options(registry, workspace=None, room=None) -> list:
    """The narrators that can be used here: set up already, installable, or run by a local server the user starts.
    A model whose environment cannot be made here, or that needs an online service nobody set up, is left out.
    In [catalogue] order, which in_use() follows as config.speech_model does. ranked() is the order they are shown in."""
    from kakapo.casting import starter
    from kakapo.runtime import registry as rg
    from kakapo.runtime import remote_config, setup
    from kakapo.services import speak

    room = models.llm_room()["room_gb"] if room is None else room
    out = []
    for p in speak.narrators(registry):
        try:
            state = setup.state(p, workspace)
        except Exception:  # its state cannot be read: not something to offer
            continue
        server = remote_config.is_local_server(p)
        ready = bool(state["ready"])
        env = state["environment"] or {}
        if p.source == "external" and state["next"] and not state["ready"] and not all(w["present"] for w in state["weights"]):
            continue  # its folder is not there now
        if not ready and not server and (remote_config.is_remote(p) or not (env.get("ready") or env.get("makes"))):
            continue
        m, v = p.manifest, p.variant
        out.append({
            "plugin": p.id, "speech": speak.model_id(p), "name": p.name, "about": {"en": m.about.en, "zh": m.about.zh},
            "way": SERVER if server else DOWNLOAD, "ready": ready, "in_place": p.source == "external",
            "download_mb": 0 if server else state["download_mb"], "experimental": rg.experimental(v, registry.platform),
            **memory.hardware(v.memory_gb, room, measured=v.measured, server=remote_config.is_service(p)),
            "makes_voices": starter.designs(p),
            "licence": {"name": m.licence.weights, "url": m.licence.url or None, "commercial_use": m.licence.commercial_use,
                        "note": m.catalogue.get("install_note") or None}})
    return out


def ranked(rows) -> list:
    """The order to show them in: ready, then what likely fits, the lighter first, one still being tested on this system
    after those that were. A model too large for this computer comes after those, and last a server the user would have
    to set up."""
    fits = {"fits": 0, "tight": 1, None: 2, "too_large": 3}
    return sorted(rows, key=lambda r: (not r["ready"], not r["ready"] and r["way"] == SERVER, fits[r["fit"]], r["experimental"],
                                       r["memory_gb"] or 0, r["download_mb"], r["name"].lower()))


def saved(workspace) -> str | None:
    """The narrator chosen before, in the studio or an earlier set-up."""
    return WorkspaceSettings(workspace).read().get("speech")


def view(registry, workspace, current=None) -> dict:
    """GET /api/narrators: this computer's memory, the narrator in use and the options."""
    room = models.llm_room()
    return {"memory": room, "current": current, "options": ranked(options(registry, workspace, room["room_gb"]))}


def in_use(rows, choice=None) -> dict | None:
    """The narrator the studio would start with: the one chosen before while it is ready, else the first that is ready.
    A local server and a model used in place count only when chosen (config.speech_model)."""
    ready = [r for r in rows if r["ready"]]
    return next((r for r in ready if r["speech"] == choice), None) or next((r for r in ready if r["way"] != SERVER and not r.get("in_place")), None)


def remember(workspace, speech, replace=True) -> bool:
    """Save the narrator the studio starts with. replace=False keeps an earlier choice."""
    settings = WorkspaceSettings(workspace)
    with settings.edit() as data:
        if data.get("speech") and not replace:
            return False
        data["speech"] = speech
    return True


# ---------------- on the terminal
def _zh() -> bool:
    return next((v for k in ("LC_ALL", "LC_MESSAGES", "LANG") if (v := os.environ.get(k))), "").lower().startswith("zh")


def size(mb) -> str:
    return f"{mb / 1000:.1f} GB" if mb >= 100 else f"{max(1, round(mb))} MB"


def _say(en, zh):
    return zh if _zh() else en


def computer(room) -> str:
    total, use = f"{room['total_gb']:g}", f"{room['room_gb']:g}"
    if room["where"] == "gpu":
        return _say(f"{room['name']}: {total} GB of graphics memory, about {use} GB for models.",
                    f"{room['name']}：显存 {total} GB，模型约可用 {use} GB。")
    if room["where"] == "cpu":
        return _say(f"No NVIDIA GPU was found. Models run on the processor, which is slower, with about {use} of {total} GB of memory.",
                    f"未找到 NVIDIA 显卡。模型将在处理器上运行，速度较慢，内存 {total} GB，约可用 {use} GB。")
    return _say(f"This Mac has {total} GB of memory, about {use} GB for models.", f"这台 Mac 有 {total} GB 内存，模型约可用 {use} GB。")


def needs(row) -> str:
    """What running it takes, how sure that is, and how it compares with this computer."""
    label = _say(row["fit_label"]["en"], row["fit_label"]["zh"])
    if row["way"] == SERVER:
        return _say(f"Memory: [{label}] Kakapo cannot see what your server uses.", f"内存：[{label}] Kakapo 无法得知你的服务占用多少。")
    if row["memory_gb"] is None:
        return _say(f"Memory: [{label}]", f"内存：[{label}]")
    gb = f"{row['memory_gb']:g}"
    how = _say(*(("measured on a test computer", "在测试电脑上实测") if row["measured"] else ("an estimate, not measured", "估计值，未实测")))
    return _say(f"Memory: about {gb} GB, {how} [{label}]", f"内存：约 {gb} GB，{how} [{label}]")


def way(row) -> str:
    if row["way"] == SERVER:
        return _say("Local server: connected", "本地服务：已连接") if row["ready"] else _say(
            "Local server: you install and start it yourself. Kakapo downloads nothing", "本地服务：由你自行安装并启动，Kakapo 不下载任何内容")
    if row["ready"]:
        return _say("Installed", "已安装")
    if not row["download_mb"]:
        return _say("Weights are on this computer. Its runtime is still to install", "权重已在本机，还需安装运行环境")
    return _say(f"Download: about {size(row['download_mb'])}, plus its runtime packages", f"下载：约 {size(row['download_mb'])}，另需运行环境")


def _wrap(text):
    return textwrap.fill(text, 88, initial_indent="     ", subsequent_indent="     ")


def _uses(row) -> str:
    return _say(*{"yes": ("commercial use allowed", "可商用"), "no": ("non-commercial use only", "仅限非商业用途"),
                  "conditional": ("commercial use has conditions", "商用有条件")}.get(row["licence"]["commercial_use"], ("commercial use not stated", "商用条款未注明")))


def listing(rows, room, current=None) -> str:
    lines = [computer(room), ""]
    for n, r in enumerate(rows, 1):
        mark = _say("  (in use)", "（使用中）") if current and r["speech"] == current["speech"] else ""
        lines += [f"  {n}. {r['name']}{mark}", _wrap(way(r)), _wrap(needs(r)),
                  _wrap(_say(f"Licence: {r['licence']['name'] or 'not stated'}, {_uses(r)}", f"许可：{r['licence']['name'] or '未注明'}，{_uses(r)}")),
                  _wrap(_say(r["about"]["en"], r["about"]["zh"] or r["about"]["en"])), ""]
    lines.append(_say("More speech models, many of them smaller: in the studio, open Models, then Add model, then Choose a narrator.",
                      "更多语音模型（许多更小）：在工作室打开“模型”→“添加模型”→“选择旁白模型”。"))
    return "\n".join(lines)


def terminal(prompt) -> str | None:
    """One answer from the terminal, also when the installer itself is piped in. None without a terminal."""
    try:
        with open("/dev/tty", "r+b", buffering=0) as tty:
            tty.write(prompt.encode())
            line = tty.readline()
    except OSError:
        return None
    return line.decode(errors="replace").strip() if line else None


def progress_printer(name):
    """Every stage as it starts, and download progress every few seconds."""
    said = [None, 0.0]

    def progress(frac, stage):
        loading = stage.startswith("downloading")
        if stage != said[0] or (loading and time.time() - said[1] > 3):
            print(f"{name}: {stage}" + (f" {round(frac * 100)}%" if loading else ""), flush=True)
            said[0], said[1] = stage, time.time()
    return progress


def choose(registry, workspace, if_needed=False, answer=terminal, set_up=None) -> str | None:
    """Ask which narrator to use, set it up and save the choice. Returns its speech id, or None when nothing changed.
    if_needed: say which narrator is kept instead of asking when one is ready."""
    from kakapo.runtime import remote_config, setup

    room = models.llm_room()
    rows = options(registry, workspace, room["room_gb"])
    now = in_use(rows, saved(workspace))
    rows = ranked(rows)
    if if_needed and now:
        print(_say(f"Narrator: {now['name']}, already set up. Your choice was not changed.", f"旁白模型：{now['name']}，已安装，选择未更改。"))
        return None
    skipped = _say("No narrator was changed. Choose one later in the studio under Models, or run: kakapo models choose",
                   "旁白模型未更改。可稍后在工作室的“模型”中选择，或运行：kakapo models choose")
    if not rows:
        print(_say("No narrator in the catalogue runs on this computer.", "目录中没有可在这台电脑上运行的旁白模型。"))
        return None
    print(listing(rows, room, now), flush=True)
    while True:
        said = answer(_say(f"\nChoose a narrator, 1 to {len(rows)}, or press Enter to skip: ", f"\n选择旁白模型（1 到 {len(rows)}），按回车跳过："))
        if not said:
            print(("\n" if said is None else "") + skipped)
            return None
        if not said.isascii() or not said.isdigit() or not 1 <= int(said) <= len(rows):
            print(_say(f"Type a number from 1 to {len(rows)}, or press Enter to skip.", f"请输入 1 到 {len(rows)} 的数字，或按回车跳过。"))
            continue
        row = rows[int(said) - 1]
        if row["ready"]:
            try:  # a server may have stopped since it was connected: ask it before anything is saved, as the studio does
                remote_config.check_selected(workspace, registry.get(row["plugin"]))
            except remote_config.RemoteConfigError as ex:
                print(f"{ex}\n" + _say("Your narrator was not changed.", "旁白模型未更改。"))
                continue
            break
        if row["way"] == SERVER:
            print(_say(f"{row['name']} runs from a server you start. Start it, then in the studio open Models, Add model, {row['name']}, "
                       "Connect local server, and choose Use for narration. Nothing was downloaded.",
                       f"{row['name']} 由你启动的服务运行。启动后，在工作室打开“模型”→“添加模型”→ {row['name']}，连接本地服务，再点击“用于旁白”。未下载任何内容。"))
            continue
        lic = row["licence"]
        print("\n" + "\n".join(x for x in (row["name"], way(row) + _say(".", "。"), needs(row), _say(f"Licence: {lic['name'] or 'not stated'} {lic['url'] or ''}",
                               f"许可：{lic['name'] or '未注明'} {lic['url'] or ''}").rstrip(), lic["note"]) if x))
        if (answer(_say("Accept this licence and set it up? Type yes or no: ", "接受此许可并安装？输入 yes 或 no：")) or "").lower() not in ("y", "yes", "是"):
            print(_say("Not accepted. Nothing was downloaded.", "未接受，未下载任何内容。"))
            continue
        try:
            (set_up or setup.set_up)(registry.get(row["plugin"]), progress=progress_printer(row["name"]))
        except setup.SetupError as ex:
            raise SystemExit(f"{row['name']} failed:\n{ex}") from None
        break
    remember(workspace, row["speech"])
    print(_say(f"Kakapo will narrate with {row['name']}.", f"Kakapo 将使用 {row['name']} 朗读旁白。"))
    return row["speech"]
