"""Bank and voice actions. Never accept local paths, files, or permission assertions.

A managed handoff is a sealed description of a particular editor operation.
The browser revalidates the same typed proposal before delegating to the
existing picker, record controls, installer or destructive confirmation.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import Field

from kakapo.project.model import ProjectError
from kakapo.studio import voices_api
from kakapo.studio.timeline_plan import revision
from kakapo.tts import banks

from . import library_ops_voices as voices
from .context import link
from .planning import Args, Operation


class Capture(Args):
    source: Literal["record", "files"] = Field(description="Offer microphone recording or local audio file selection.")
    name: str = Field(default=None, min_length=1, max_length=40, description="New or existing voice name. Omit to append to the selected voice.")
    append: bool = Field(False, description="True adds clips to an existing voice. False starts a new voice.")


class Transfer(Args):
    mode: Literal["import", "save"] = Field(description=(
        "Import and activate a bank from a file or save a copy of the active bank with clips and usage statements."))


class Extraction(Args):
    mode: Literal["stop", "resume", "discard"] = Field(description=(
        "Stop keeps completed work. Resume continues a paused job. Discard permanently deletes its unfinished files."))
    name: str = Field(default=None, min_length=1, max_length=40, description="Exact unfinished bank name. Optional when stopping the running job.")


def _name(chat, name):
    if any(c in name for c in "/\\\n\r\0"):
        raise ProjectError.refused(chat.t("Give the exact name.", "请提供准确名称。"))
    return name


def _builds(workflow):
    job = getattr(workflow.voice_jobs, "bank", {})
    running = job.get("name") if job.get("state") == "running" else None
    paused = {}
    root = Path(workflow.engine.root)
    for name in voices_api.paused_builds(root, job):
        path = root / "studio/builds" / name
        if banks.valid_name(name) and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()):
            st = path.stat()
            paused[name] = (st.st_ino, st.st_mtime_ns)
    return running, job.get("started") if running else None, paused


def _inspect(chat, steps):
    step, workflow, t = steps[0], chat.studio.workflow, chat.t
    engine = workflow.engine
    running, _, paused = _builds(workflow)
    details = [t("Narrator", "旁白") + " · " + (engine.narrator() or "—"),
               t("Extracting", "正在提取") + " · " + (running or "—")]
    if paused:
        details.append(t("Unfinished", "未完成") + " · " + ", ".join(sorted(paused)[:30]))
    details.extend(f"{name} · {len(refs)}" for name, refs in list(engine.bank.items())[:50])
    return dict(action=step["op"], title=t("Active voice bank", "当前音色库"), detail=engine.bank_name,
                details=details, links=[link(t, "voices")])


def _prepare(chat, steps):
    step, t, workflow = steps[0], chat.t, chat.studio.workflow
    engine, op = workflow.engine, step["op"]
    bank = engine.bank_name
    before = voices._state(engine)
    if before.active != bank:
        raise voices._changed(t)
    if op != "voice_extraction":
        with voices._idle(chat):
            if voices._state(engine) != before:
                raise voices._changed(t)
    warning, extra = "", None

    if op == "capture_voice":
        record, name = step["source"] == "record", step.get("name")
        if step["append"]:
            name = voices._voice(engine, chat, {"voice": name} if name else {})
            step = dict(step, name=name)
        elif name and (_name(chat, name) in engine.bank or name in ("OTHER", "NARRATOR")):
            raise ProjectError.refused(t("Use an unused name or explicitly append clips.", "请使用新名称或明确选择追加音频。"))
        title = t("Record a voice", "录制音色") if record else t("Add voice recordings", "添加音色录音")
        if name:
            title += " · " + name
        detail = (t("You choose when to start the microphone.", "由你决定何时开始录音。") if record else
                  t("Choose local recordings in the file picker.", "请在文件选择器中选择本机录音。"))
        warning = t("Check voice permissions before adding any clips.", "添加片段前请核对音色使用授权。")
    elif op == "bank_archive":
        if step["mode"] == "import":
            title = t("Import a voice bank", "导入音色库")
            detail = t("Choose a bank file. A new bank will become active.", "选择库文件，导入后将切换到新音色库。")
        else:
            if not engine.bank:
                raise ProjectError.refused(t("This bank is empty.", "音色库为空。"))
            title = t("Save the active voice bank", "保存当前音色库")
            detail = t("Save a copy including voice clips and their usage statements.", "副本包括音色片段和授权声明。")
    elif op == "delete_bank":
        if _name(chat, step["name"]) != bank or not banks.valid_name(bank):
            raise ProjectError.refused(t("Only the active non-default bank can be deleted here.", "仅可删除当前非默认音色库。"))
        title = t("Review bank deletion", "确认删除音色库")
        detail = t("The bank and all its recordings will be deleted permanently.", "将永久删除此库及全部录音。")
    elif op == "remove_voice":
        name = voices._voice(engine, chat, step)
        step = dict(step, voice=name)
        title = t("Review voice removal", "确认移除音色") + " · " + name
        detail = (t("Added recordings and audio generated from them will be deleted permanently.",
                    "后添加的录音及其生成的音频将被永久删除。") if engine.custom_voices.get(name) else
                  t("This voice can be restored from the audiobook bank.", "可从有声书音色库恢复此音色。"))
    elif op == "starter_voices":
        if engine.bank:
            raise ProjectError.refused(t("Choose an empty bank for starter voices.", "请选择空白音色库以生成入门音色。"))
        extra = voices_api.starter_view(engine)
        if not (extra["ready"] or extra["need"]):
            return dict(action=op, title=t("No local voice designer", "未找到本机音色设计模型"),
                        detail=t("Set up a compatible speech model first.", "请先安装兼容的语音模型。"), links=[link(t, "models")])
        title = t("Three synthetic starter voices", "三个合成入门音色")
        detail = (t("Ready to generate", "可生成") + " · " + extra["model"] if extra["ready"] else
                  t("Review required model setup", "检查所需模型的安装") + " · " + extra["need"]["name"])
    else:
        running, started, paused = extra = _builds(workflow)
        name = step.get("name")
        if op == "build_voice_bank":
            if (not banks.valid_name(_name(chat, name)) or name in paused or name == running
                    or os.path.lexists(banks.folder(engine.root, name)) or os.path.lexists(Path(engine.root, "studio/builds", name))):
                raise ProjectError.refused(t("Choose a new bank name.", "请选择新的音色库名称。"))
            title = t("Extract a voice bank", "从录音提取音色库") + " · " + name
            detail = t("Choose recordings, review permissions and start extraction. Generation pauses during the build.",
                       "请选取录音，确认授权后启动提取。提取时将暂停语音生成。")
        elif step["mode"] == "stop":
            if not running or name and name != running:
                raise ProjectError.refused(t("Choose the active extraction.", "请选择正在运行的提取任务。"))
            step = dict(step, name=running)
            title = t("Stop voice extraction", "停止音色提取") + " · " + running
            detail = t("Completed work is kept for later.", "已完成的部分将保留。")
        else:
            if not name or _name(chat, name) not in paused or running:
                raise ProjectError.refused(t("Choose one paused build while extraction is idle.", "请在空闲时选择已暂停的提取任务。"))
            if step["mode"] == "resume":
                title = t("Resume extraction", "继续提取") + " · " + name
                detail = t("Continue using the original sources and permissions.", "继续使用原始录音和授权信息。")
            else:
                title = t("Discard extraction", "丢弃提取任务") + " · " + name
                detail = t("The unfinished build's files will be deleted permanently.", "将永久删除未完成任务的文件。")

    return dict(action=op, scope=bank, title=title, detail=detail, warning=warning, command="review_voice_operation",
                commandArgs=dict(bank=bank, step=step, revision=revision([before, extra], step)))


def catalog(chat):
    workflow, ctx = chat.studio.workflow, chat.ctx
    if (not getattr(workflow, "voice_jobs", None) or not hasattr(workflow.engine, "custom_voices")
            or chat.project or ctx.get("line") or ctx.get("startLine")):
        return {}
    tools = {
        "inspect_voice_bank": Operation(
            "Return the active bank, narrator, voice names, clip counts and running or unfinished extraction jobs.",
            Args, _inspect, read_only=True, external=False, label_zh="查看当前音色库"),
        "capture_voice": Operation(
            "Prepare reference capture for one voice. The user chooses files or starts recording and checks permissions.",
            Capture, _prepare, external=False, label_zh="录制或导入音色"),
        "bank_archive": Operation(
            "Transfer a whole voice bank through a local archive.",
            Transfer, _prepare, external=False, label_zh="导入或保存音色库"),
        "build_voice_bank": Operation(
            "Prepare extraction into a new bank. The user selects recordings and confirms permissions.",
            voices.Bank, _prepare, external=False, label_zh="从录音提取音色库"),
        "voice_extraction": Operation(
            "Manage one existing voice extraction job. Check bank status for its name.",
            Extraction, _prepare, external=False, label_zh="管理音色提取"),
    }
    if ctx["workspace"] in {"studio", "voices"} and not ctx.get("book"):
        if not workflow.engine.bank:
            tools["starter_voices"] = Operation(
                "Prepare three synthetic voices for the empty active bank. May require local model setup.",
                Args, _prepare, external=False, label_zh="生成入门音色")
        if ctx["workspace"] == "voices" and ctx.get("voice") in workflow.engine.bank:
            tools["remove_voice"] = Operation(
                "Review removal of the selected voice. Custom recordings and audio derived from them are permanently deleted on confirmation.",
                voices.Voice, _prepare, external=False, label_zh="移除音色")
        if workflow.engine.bank_name != banks.DEFAULT:
            tools["delete_bank"] = Operation(
                "Request permanent deletion of the active non-default bank and all its recordings. Requires extra confirmation.",
                voices.Bank, _prepare, external=False, label_zh="删除音色库")
    return tools
