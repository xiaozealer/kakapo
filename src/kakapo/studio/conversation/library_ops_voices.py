"""Preview voice-bank preferences against the current bank. Never grant rights or erase source audio."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Literal, NamedTuple

from pydantic import Field

from kakapo.project.model import ProjectError
from kakapo.studio.timeline_plan import revision
from kakapo.tts import banks

from .planning import Args, Operation, Patch


class Bank(Args):
    name: str = Field(min_length=1, max_length=40, description="Exact voice bank name stated by the user.")


class Voice(Patch):
    voice: str = Field(default=None, min_length=1, max_length=200, description="Exact voice name in the active bank. Omit to use the selected voice.")


class Reference(Voice):
    change: Literal["default", "automatic", "hide", "restore"] = Field(description=(
        "Pin a default clip, return to automatic selection, hide an active clip or restore a removed one."))
    number: int = Field(default=None, ge=1, description=(
        "One-based clip number. Use the removed list for restore, active list for default or hide. Omit for automatic."))


class Preset(Voice):
    preset: str = Field(min_length=1, max_length=120, description="Preset ID for the current speech model. Use automatic to clear this voice's override.")


@contextmanager
def _idle(chat):
    workflow = chat.studio.workflow
    engine, jobs = workflow.engine, workflow.voice_jobs
    busy = workflow.runner.busy() or jobs.bank_busy() or jobs.processes or jobs.design_lock.locked()
    if busy or not engine.lock.acquire(blocking=False):
        raise ProjectError.refused(chat.t("Wait for voice and chapter jobs to finish.", "请等待音色和章节任务完成。"))
    try:
        yield engine
    finally:
        engine.lock.release()


class _State(NamedTuple):
    name: str
    active: str
    signature: str
    preferences: dict


# The rights statement and source paths never belong in undo history.
_PREFERENCES = ("narrator", "standing", "presets", "removed_clips", "removed")


def _state(engine):
    meta, built, own = banks.read_clips(engine.root, engine.bank_name)
    prefs = {key: meta[key] for key in _PREFERENCES if key in meta}
    return _State(engine.bank_name, banks.active(engine.root), revision([meta, built, own]), prefs)


def _changed(t):
    return ProjectError(t("The voice library changed. Ask for a new preview.", "音色库已更改，请重新预览。"))


def _voice(engine, chat, step, *, write=False):
    selected = chat.ctx.get("voice")
    name = step.get("voice", selected)
    if not name or name not in engine.bank or selected and name != selected:
        raise ProjectError.refused(chat.t("Select the voice or request its exact name.", "请选择该音色或给出完整名称。"))
    return name


def _inspect(chat, steps):
    engine, t = chat.studio.workflow.engine, chat.t
    step = steps[0]
    if step["op"] == "list_banks":
        return dict(action=step["op"], title=t("Voice banks", "音色库"), detail=engine.bank_name,
                    details=banks.names(engine.root)[:50])
    name = _voice(engine, chat, step)
    rows = []
    for refs, label in [(engine.bank[name], t("Active", "使用中")), (engine.removed_clips.get(name, []), t("Removed", "已移除"))]:
        for i, ref in enumerate(refs[:50], 1):
            rows.append(f"{label} {i} · {ref.get('emotion', '')} · {ref.get('dur', 0)} s")
    return dict(action=step["op"], title=t("Reference clips", "参考音频"), detail=name, details=rows)


def _switch(chat, steps):
    step, t = steps[0], chat.t
    target, create = step["name"], step["op"] == "new_bank"
    if target != banks.DEFAULT and not banks.valid_name(target):
        raise ProjectError.refused(t("Include a valid bank name in your request.", "请在请求中写明有效的音色库名称。"))

    def destination(engine):
        if create:
            if target == banks.DEFAULT or os.path.lexists(banks.folder(engine.root, target)):
                raise ProjectError.refused(t("Choose an unused bank name.", "请选择未被使用的音色库名称。"))
        else:
            if target not in banks.names(engine.root) or target == engine.bank_name:
                raise ProjectError.refused(t("Choose another existing bank.", "请选择另一个现有的音色库。"))
            return revision(banks.read_clips(engine.root, target))

    with _idle(chat) as engine:
        before, saved = _state(engine), destination(engine)
    original = before.name

    def switch(engine, name):
        previous = engine.bank_name
        try:
            engine.use_bank(name)
            banks.set_active(engine.root, name)
        except Exception:
            engine.use_bank(previous)
            raise
        return dict(action=step["op"], title=t("Active voice bank", "当前音色库"), detail=name, refresh="voices")

    def execute():
        with _idle(chat) as engine:
            if before != _state(engine) or saved != destination(engine):
                raise _changed(t)
            if create:
                banks.create(engine.root, target)
            result = switch(engine, target)
            after = _state(engine)

        def undo():
            with _idle(chat) as engine:
                if after != _state(engine) or original not in banks.names(engine.root):
                    raise _changed(t)
                return switch(engine, original)

        return dict(result, undo=undo)

    label = t("Create and switch bank", "新建并切换音色库") if create else t("Switch bank", "切换音色库")
    card = dict(action=step["op"], title=label, detail=f"{original} → {target}", confirm=label, execute=execute, effects=["voice"])
    if create:
        card["warning"] = t("Undo switches back and keeps the new bank.", "撤销只切回原音色库，新音色库会保留。")
    return card


def _preference(chat, steps):
    step, t = steps[0], chat.t
    with _idle(chat) as engine:
        before = _state(engine)
        if before.preferences != {key: engine.meta[key] for key in _PREFERENCES if key in engine.meta}:
            raise _changed(t)
        if step["op"] == "restore_voices":
            name = before.name
            title = t("Restore hidden audiobook voices", "恢复已隐藏的有声书音色")
            detail = " · ".join(engine.hidden)
            change = type(engine).restore_voices
        else:
            name = _voice(engine, chat, step, write=True)
            title, detail, change = _change(chat, engine, name, step)

    def execute():
        with _idle(chat) as engine:
            if before != _state(engine):
                raise _changed(t)
            change(engine)
            after = _state(engine)

        def undo():
            with _idle(chat) as engine:
                if after != _state(engine):
                    raise _changed(t)
                # Hiding a reference can also clear the narrator's standing reference.
                # Restore all affected preferences, including an originally unset default.
                meta = banks.read_meta(engine.root, engine.bank_name)
                for key in _PREFERENCES:
                    if before.preferences.get(key) != after.preferences.get(key):
                        meta.pop(key, None)
                        if key in before.preferences:
                            meta[key] = before.preferences[key]
                banks.write_meta(engine.root, engine.bank_name, meta)
                engine.load_bank()
            return dict(action=step["op"], title=t("Voice settings restored", "音色设置已恢复"), detail=name, refresh="voices")

        return dict(action=step["op"], title=t("Voice settings saved", "音色设置已保存"), detail=detail, refresh="voices", undo=undo)

    return dict(action=step["op"], title=title, detail=detail, scope=f"{before.name} · {name}" if name != before.name else before.name,
                confirm=t("Apply to voice bank", "应用到音色库"), execute=execute, effects=["voice"])


def _change(chat, engine, name, step):
    t = chat.t
    if step["op"] == "set_narrator":
        if "NARRATOR" in engine.bank:
            raise ProjectError.refused(t("This bank has a fixed narrator.", "此音色库已有固定旁白。"))
        return t("Change bank narrator", "更改音色库旁白"), name, lambda current: current.set_narrator(name)
    if step["op"] == "voice_preset":
        preset = None if step["preset"] == "automatic" else step["preset"]

        def selected(current):
            model = current.speech.find()
            choices = {row["id"] for row in current.speech.facts().get("presets", ())}
            if not model or not choices or preset is not None and preset not in choices:
                raise ProjectError.refused(t("Choose an available preset in Voices.", "请在音色中选择可用预设。"))
            return model.id

        model = selected(engine)

        def apply(current):
            if selected(current) != model:
                raise _changed(t)
            current.set_preset(model, name, preset)

        return t("Set voice preset", "设置音色预设"), f"{name} · {step['preset']}", apply

    action, number = step["change"], step.get("number")
    if action == "automatic" and number is None:
        return t("Use automatic reference", "自动选择参考音频"), name, lambda current: current.set_standing(name, None)
    refs = (engine.removed_clips if action == "restore" else engine.bank).get(name, [])
    if action == "automatic" or not number or number > len(refs):
        raise ProjectError.refused(t("Choose an available reference number.", "请选择有效的参考音频编号。"))
    ref = refs[number - 1]
    detail = f"{name} · #{number} · {ref.get('emotion', '')} · {ref.get('dur', 0)} s"
    if action == "hide":
        if len(refs) == 1:
            raise ProjectError.refused(t("Keep at least one reference.", "请保留至少一个参考音频。"))
        return t("Hide reference", "移除参考音频"), detail, lambda current: current.remove_clip(name, ref["id"])
    if action == "restore":
        return t("Restore reference", "恢复参考音频"), detail, lambda current: current.restore_clips(name, [ref["id"]])
    return t("Set default reference", "设置默认参考音频"), detail, lambda current: current.set_standing(name, ref["id"])


def catalog(chat):
    fixed_voice = chat.ctx.get("_fixed_selection") == "voice"
    tools = {}
    if not fixed_voice:
        tools["list_banks"] = Operation("List saved bank names and identify the active bank.", Args, _inspect, read_only=True)
    workflow = chat.studio.workflow
    if not getattr(workflow, "voice_jobs", None):
        return tools
    if not fixed_voice:
        tools.update({
            "new_bank": Operation("Create an empty voice bank under an unused name and activate it. Undo switches back and retains the bank.", Bank, _switch),
            "switch_bank": Operation("Activate an existing voice bank by name. This changes the available voices.", Bank, _switch),
        })
    if not fixed_voice and workflow.engine.hidden:
        tools["restore_voices"] = Operation("Restore all hidden audiobook voices in the active bank.", Args, _preference)
    if workflow.engine.bank:
        tools.update({
            "voice_references": Operation("List one voice's active and removed clips by number, emotion and duration.",
                                          Voice, _inspect, read_only=True),
            "voice_reference": Operation("Change one voice's reference preference or clip visibility. Keep at least one active clip.", Reference, _preference),
        })
        if workflow.engine.speech.facts().get("presets"):
            tools["voice_preset"] = Operation("Set or clear one bank voice's preset for the current speech model.", Preset, _preference)
        if not fixed_voice and "NARRATOR" not in workflow.engine.bank:
            tools["set_narrator"] = Operation("Choose an existing voice as the default narrator for the active bank.", Voice, _preference)
    return tools
