"""Word-level edits and new takes, anchored to the user's selected recording."""
from __future__ import annotations

import tempfile
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from pydantic import Field

from kakapo import book_project, speech_edit
from kakapo.ops import bindings
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore

from . import chapter_ops, model_parameters, pipeline, speech, tasks, timeline_ops
from .context import editable, link
from .planning import Args, Operation, Patch
from .preview import Edit, verify_media


class Phrase(Patch):
    phrase: str = Field(min_length=1, max_length=500, description="Original words copied from the selected take. Must occur exactly once in the take.")
    replacement: str = Field(default=None, min_length=1, max_length=500, description="New spoken words to audition. Preserve any exact wording supplied.")
    delivery: str = Field(default=None, min_length=1, max_length=speech_edit.DESC_MAX, description="Performance direction for the phrase, keeping its words")
    rate: float = Field(default=None, ge=speech_edit.RATE_MIN, le=speech_edit.RATE_MAX,
                        description="Phrase speed multiplier. Below 1 slows speech, above 1 speeds it up.")
    semitones: int = Field(default=None, description="Pitch shift in semitones. Positive raises pitch.",
                           json_schema_extra={"enum": speech_edit.PITCH_SEMITONES})
    remove: bool = Field(default=None, description="Remove this exact phrase from the take")


def _operation(chat, step, text):
    t = chat.t
    phrase = step["phrase"]
    start = text.find(phrase)
    if start < 0 or not phrase.strip() or start != text.rfind(phrase):
        raise ProjectError.refused(t("Quote one unique passage from the current take.", "请引用当前录音中唯一的一段原文。"))
    if sum(k in step for k in ("replacement", "delivery", "rate", "semitones")) + bool(step.get("remove")) != 1:
        raise ProjectError.refused(t("Choose one phrase edit at a time.", "每次请选择一项短语编辑。"))
    op = dict(start=start, end=start + len(phrase))
    if "replacement" in step:
        op.update(kind="replace", text=step["replacement"])
    elif "delivery" in step:
        op.update(kind="emotion", desc=step["delivery"])
    elif "rate" in step:
        op.update(kind="rate", factor=step["rate"])
    elif "semitones" in step:
        op.update(kind="pitch", semitones=step["semitones"])
    else:
        op.update(kind="delete")
    try:
        speech_edit.compile_edit(text, [op])
    except speech_edit.EditError as exc:
        raise ProjectError(str(exc)) from None
    return op


def _details(step, t):
    if "replacement" in step:
        return [f"{step['phrase']} → {step['replacement']}"]
    details = [step["phrase"]]
    for key, value in step.items():
        if key not in ("op", "phrase", "remove"):
            details.append(f"{key} · {value}")
    if step.get("remove"):
        details.append(t("Remove phrase", "删除短语"))
    return details


def _line(chat, steps):
    [step] = steps
    b = chapter_ops._bind(chat, step)
    targets = chapter_ops._lines(b)
    t = chat.t
    if len(targets) != 1 or targets[0][1] + 1 != chat.ctx["line"]:
        raise ProjectError.refused(t("Select one matching script line.", "请选中对应的一行。"))
    ch, i = targets[0]
    line = ch.lines[i]
    if not line.get("res") or line["res"].get("edit"):
        raise ProjectError.refused(t("Choose an original recorded line in Script.", "请在脚本中选择有原始录音的一行。"))
    op = _operation(chat, step, line["text"])
    return dict(action=step["op"], title=t("Edit a recorded phrase", "编辑录制短语"),
                detail=t("Review the highlighted edit. Preview and keep the new take in Edit Recording.",
                         "请核对编辑内容，在录音编辑器中试听并保留新版本。"),
                details=_details(step, t), command="line_phrase_handoff",
                commandArgs=dict(line=i + 1, lineId=line.get("id"), takeKey=line.get("key"), text=line["text"], edit=op))


def _voice(chat, c):
    voice = c.payload.get("voice") or {}
    if not isinstance(voice, dict):
        raise ProjectError("Check the saved voice in the speech editor.")
    if not voice.get("refs") and not voice.get("name"):
        return None
    name = voice.get("name")
    if isinstance(name, str) and name:
        actor = speech.Actor.lookup(chat.studio, chat.project, name, chat.t)
        refs = voice.get("refs")
        if (actor.ref == voice.get("ref_id") and actor.bank == voice.get("bank")
                and isinstance(refs, list) and len(refs) == 1 and isinstance(refs[0], dict)
                and refs[0].get("audio") == actor.digest):
            return actor
    raise ProjectError.refused(chat.t("Review the original voice reference and permission in the speech editor.",
                              "请在语音编辑器中核对原始声音参考和授权。"))


def _only_take(project, draft, step):
    """Allow one chosen take and its take-specific metadata, preserving the edit and all other clips."""
    cid = step["clip"]
    source, clip = project.clip(cid), draft.clip(cid)
    if not clip.take or clip.status != "ok":
        return False
    previous = replace(draft, updated=project.updated, clips={**draft.clips, cid: source})
    if previous != project:
        return False
    takes = source.takes if clip.take in source.takes else [*source.takes, clip.take]
    payload, extra = dict(source.payload), dict(source.extra)
    if step["op"] == "edit_speech/1":
        target = speech_edit.compile_edit(step["args"]["text"], step["args"]["edits"])["target_text"]
        said = payload.get("said")
        payload["said"] = {**(said if isinstance(said, dict) else {}), clip.take: target}
    else:
        extra.pop("error", None)
    return clip == replace(source, takes=takes, chosen=takes.index(clip.take), payload=payload,
                           extra=extra, status="ok", checks=clip.checks)


def _render(chat, step, actor, details, cancel):
    t, project, cid = chat.t, chat.project, step["clip"]
    edit = Edit(chat.studio, project, t)
    executor = chat.studio.workflow.plans
    if actor:
        actor.verify(chat.studio, project, t)
    with tempfile.TemporaryDirectory(prefix="studio-take-") as scratch:
        work = ProjectStore(Path(scratch), executor.artifacts)
        draft, touched, media = tasks._render(executor, project, [step], work, cancel, t)
        c = draft.clip(cid)
        if touched != [cid] or not _only_take(project, draft, step):
            raise ProjectError.refused(t("The editor could not isolate this take.", "无法单独编辑此录音。"))
        if c.take == project.clip(cid).take:
            raise ProjectError.refused(t("This take is identical to the original.", "此录音与原版相同。"))
        edit.after = draft
        timeline_ops._check_ripple(edit.store, edit.before, edit.after, cid, t)
        review_view = draft
        if step["op"] == "edit_speech/1" and c.kind == "speech":
            # The saved generation script is still used for future takes.
            # Check this take against its own edited words instead.
            review_view = deepcopy(draft)
            review_view.clip(cid).payload["text"] = bindings.take_words(c)
        rows, report = pipeline._review(work, executor, review_view, cid, [step["op"]], t)
        at = work.times(draft)[cid][0]
        comparison = timeline_ops._audition(edit, at)
        audio = [*comparison.audio, dict(label=t("New take", "新录音"), url=f"/api/artifacts/{c.take}/audio")]
        card = edit.offer("project_take", t("Review new take", "检查新录音"), c.name or cid,
                          target=cid, details=[*details, *rows], audio=audio,
                          warning=t("Incomplete audio omitted from mix.", "混音已跳过未完成音频。") if comparison.omitted else None)
        apply = card["execute"]

        def checked():
            with edit.store.lock:
                if actor:
                    actor.verify(chat.studio, project, t)
                verify_media(edit.store, media, t)
                return apply()

        return dict(card, execute=checked, evidence=[report], auditionRequired=len(audio))


def _project(chat, steps):
    [step] = steps
    t, project = chat.t, chat.project
    clip = editable(project, pipeline._selection(chat))
    executor = chat.studio.workflow.plans
    redo = step["op"] == "regenerate_speech"
    if redo:
        actor = _voice(chat, clip)
        details = [clip.payload["text"]]
        if actor:
            details.append(actor.name)
        plan = dict(op="speak/1", clip=clip.id, args={})
    else:
        actor = None
        text = bindings.take_words(clip)
        op = _operation(chat, step, text)
        details = _details(step, t)
        plan = dict(op="edit_speech/1", clip=clip.id, args=dict(text=text, edits=[op]))
    binding = executor.binding(plan["op"]) if hasattr(executor, "binding") else None
    plugin, destination = model_parameters.resolve(
        executor, project, plan["op"], binding.needs(plan, project), t) if binding else (None, link(t, "models"))
    if not plugin:
        return dict(action="setup", title=t("Set up a local model", "请设置本机模型"),
                    detail=plan["op"], links=[destination])
    if actor:
        actor.bind(plan, plugin, t)
    elif redo:
        speech.require_automatic(plugin, t)
    plan["plugin"] = plugin.id
    executor.check(project.id, [plan])
    return dict(action="plan", title=t("Preview a new take", "试听新录音"),
                detail=t("The full selected take goes to the local model. Compare the result before applying.",
                         "本机模型将处理整个选中录音，请比较后再应用。"), details=[*details, plugin.name],
                confirm=t("Render preview", "生成试听"), render=lambda cancel: _render(chat, plan, actor, [] if redo else details, cancel))


def catalog(chat):
    ctx, project = chat.ctx, chat.project
    if (ctx.get("dirty") or "rangeStart" in ctx
            or any((chat.previous or {}).get(k) for k in ("pending", "level", "revise", "speaker", "span"))):
        return {}
    if not project:
        if (ctx.get("book") and ctx.get("chapter") and ctx.get("line") and ctx.get("workspace") == "script"
                and not ctx.get("direct")):
            return {"edit_line_phrase": Operation(
                "Open Edit Recording to audition a phrase in the selected recorded take. Change its spoken words, delivery, "
                "speed or pitch, or remove the phrase. Opening the editor leaves the manuscript and audio unchanged.",
                Phrase, _line, external=False, label_zh="编辑台词录音短语")}
        return {}
    if not ctx.get("clip") or project.kind == book_project.KIND:
        return {}
    try:
        c = editable(project, ctx["clip"])
    except ProjectError:
        return {}
    tools = {}
    script = c.payload.get("text")
    if c.kind == "speech" and isinstance(script, str) and script.strip():
        tools["regenerate_speech"] = Operation("Regenerate the entire selected speech clip using its saved script and voice.",
                                               Args, _project, external=False, label_zh="重新生成当前语音")
    transcript = c.checks.get("transcript") or {}
    if not isinstance(transcript, dict):
        return tools
    segments = transcript.get("segments") or []
    if (c.kind in ("speech", "audio") and c.take and c.status == "ok"
            and not any(c.trim.get(k) for k in ("start_s", "end_s", "fade_out_s"))
            and isinstance(segments, list) and all(isinstance(r, dict) for r in segments)
            and len({str(r.get("speaker")) for r in segments}) <= 1
            and bindings.take_words(c)):
        tools["edit_clip_phrase"] = Operation(
            "Audition one phrase edit in the selected recording. Replace or remove the phrase, or change its delivery, "
            "speed or pitch. Applying selects a new take and retains the original.",
            Phrase, _project, external=False, label_zh="编辑片段录音短语")
    return tools
