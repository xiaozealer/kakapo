"""Review handles are resolved against saved outputs and never supplied by the model."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from kakapo.project.model import ProjectError
from kakapo.reviewer.profiles import PROFILES
from kakapo.studio.review_request import validate_targets

from . import review
from .context_pages import PageCount, detail_page
from .planning import Args, Operation, Patch
from .preview import verify
from .quantities import Seconds


class PreviewItems(Args):
    first: int = Field(default=1, ge=1, description="First entry to show, numbered from one.")
    count: PageCount = 16
    chapter: int = Field(default=None, ge=1, description="Optional chapter number within a book preview")


def _items(chat, steps):
    [step] = steps
    t = chat.t
    chapter = step.get("chapter")
    rows = [row for n, row in chat.previous["preview_items"] if chapter is None or n == chapter]
    first, total = step["first"], len(rows)
    if first > total:
        raise ProjectError.refused(t("That entry is outside the preview.", "该条目不在预览范围内。"))
    page = detail_page(((i, rows[i - 1]) for i in range(first, total + 1)), step["count"])
    end = first - 1 + len(page["details"])
    return dict(action="preview_items", discussion=True, state=chat.previous.copy(),
                title=t("Pending preview", "待确认的预览"),
                detail=t(f"Entries {first}–{end} of {total}. Nothing applied.",
                         f"第 {first}–{end} 项，共 {total} 项。尚未应用。"),
                **page)


def preview_items(chat):
    if not (getattr(chat, "previous", None) or {}).get("preview_items"):
        return {}
    return {"preview_items": Operation(
        "Read pending preview details, cue times or recorded lines. These are proposed, not saved. "
        "Several cue points may belong to one edit.", PreviewItems, _items, read_only=True, external=False,
        label="Pending preview", label_zh="待确认的预览")}


class Checks(Patch):
    workflow: Literal[tuple(PROFILES)] = Field(description="Production task that determines which quality checks apply")
    duration_s: Seconds = Field(default=None, gt=0, le=86400, description="Requested target length in seconds")
    target_lufs: float = Field(default=None, ge=-60, le=0, description="Explicit delivery loudness target in LUFS")
    mood: str = Field(default=None, min_length=1, max_length=120, description="Requested acting direction to check")

    @model_validator(mode="after")
    def supported(self):
        validate_targets(self.workflow, self.model_fields_set)
        return self


class Compare(Checks):
    source_name: str = Field(default=None, min_length=1, max_length=120, description="Exact original or preceding clip name")
    source_take: int = Field(default=None, ge=1, description="One-based take on the source clip, or on the selection if source_name is omitted")
    reference_name: str = Field(default=None, min_length=1, max_length=120, description="Exact voice reference clip name")
    reference_take: int = Field(default=None, ge=1, description="One-based reference take. Defaults to the selected clip if unnamed.")
    approach_from: Literal["left", "right"] = Field(default=None, description="Approach side for an effect. Requires a dialogue source.")


def _handle(chat, choices, name, number):
    t = chat.t
    # The typed name and take identify the comparison. The card shows both before anything runs.
    if name:
        matches = [c for c in choices if c["name"].casefold() == name.casefold()]
    else:
        matches = [c for c in choices if c["clip"] == chat.ctx.get("clip")]
    if len(matches) != 1:
        raise ProjectError.refused(t("Choose one unique, finished comparison clip.", "请选择一个名称唯一且已完成的对照片段。"))
    clip = matches[0]
    if number is not None and number > len(clip["takes"]):
        raise ProjectError.refused(t("Choose an existing take.", "请选择已有的录音版本。"))
    take = clip["takes"][number - 1] if number else clip["take"]
    ordinal = number or clip["takes"].index(take) + 1
    return dict(clip=clip["clip"], take=take), clip["name"] + t(f" · Take {ordinal}", f" · 版本 {ordinal}")


def _compare(chat, steps):
    t, studio, project = chat.t, chat.studio, chat.project
    fields = dict(steps[0])
    fields.pop("op")
    profile = fields.pop("workflow")
    cid = chat.ctx.get("clip")
    verify(studio.workflow.plans.store, project)
    choices = studio.reviewer.choices(project.id)["clips"]
    if cid and not any(c["clip"] == cid for c in choices):
        raise ProjectError.refused(t("Finish the selected take first.", "请先完成所选版本。"))
    sources = {}
    for role in ("source", "reference"):
        name = fields.pop(role + "_name", None)
        number = fields.pop(role + "_take", None)
        if name is not None or number is not None:
            sources[role] = _handle(chat, choices, name, number)
    if not sources:
        raise ProjectError.refused(t("Choose a source or a voice reference.", "请选择原始片段或声音参考。"))
    if fields.get("approach_from") and "source" not in sources:
        raise ProjectError.refused(t("Choose the dialogue as the timing source.", "请指定对白片段作为时间参考。"))
    # The typed workflow chooses the checks. The request wording plays no part.
    return review.review(studio, project, cid, t, profile=profile, intent=fields, comparisons=sources)


def comparisons(chat):
    scope = ("the selected output" if chat.ctx.get("clip") else "the full mix")
    return {"compare_output": Operation(
        f"Check {scope} against a source, a voice reference or both. Identify each by exact clip name or take number.",
        Compare, _compare, label="Compare output and reference", label_zh="对比输出与参考", external=False)}


class Pace(Patch):
    unit: Literal["words", "han"] = Field(description="Rate unit for this check, words or Han characters per minute")
    minimum: int = Field(default=None, ge=1, le=1000, description="Flag slower narration below this rate. Omit when clearing.")
    clear: bool = Field(default=False, description="Turn off this threshold for the current session")


class Repairs(Patch):
    lines: list[int] = Field(min_length=1, max_length=12, description="Distinct one-based numbers of flagged lines in this chapter report")


def _session(chat, steps):
    step = dict(steps[0])
    action = step.pop("op")
    t = chat.t
    detail = t("Only the current chapter report changes. Audio and saved reviews are untouched.",
               "仅更改本章的临时报告，录音和已保存的审听结果保持不变。")
    if action == "set_review_pace":
        if ("minimum" in step) == step["clear"]:
            raise ProjectError.refused(t("Set one minimum or clear it.", "请设置或清除一项下限。"))
        unit = t("words/min", "词/分钟") if step["unit"] == "words" else t("Han characters/min", "汉字/分钟")
        title = t("Review pace", "审听语速") + " · " + str(step.get("minimum", t("Off", "关闭"))) + " " + unit
    elif action == "preview_repairs":
        rows = step["lines"]
        if any(i < 1 for i in rows) or len(set(rows)) != len(rows):
            raise ProjectError.refused(t("Choose distinct line numbers starting at 1.", "请选择从 1 开始、不重复的句号。"))
        title = t("Compare repairs", "对比修复") + " · " + ", ".join(map(str, rows))
        detail = t("Audition the selected repairs. You choose which candidates to apply.",
                   "试听所选修复方案，再决定应用哪些候选版本。")
    else:
        title = t("Remove this session report", "移除本次会话报告")
    return dict(action=action, command=action, commandArgs=step, title=title, detail=detail)


def _restore(chat, steps):
    from kakapo.studio.memory_api import Restore

    bid, n, t = chat.ctx["book"], chat.ctx["chapter"], chat.t
    history = chat.studio.note_history
    item = history.inspect(bid, n)
    change = Restore(revision=item.revision, undo=item.ticket)
    summary = " · ".join(filter(None, (item.speaker, item.kind, item.subject)))

    def save():
        redo = history.restore(bid, n, change)

        def undo():
            redo()
            return dict(action="undo", title=t("Note edit reinstated", "已重新应用笔记修改"), detail=summary, refresh="book")

        return dict(action="restore_direction_note", title=t("Note restored", "已恢复笔记"),
                    detail=summary, refresh="book", undo=undo)

    prior = item.edit.previous
    result = ((prior[0].get("note") or t("Stop inheritance", "停止沿用")) if prior
              else t("Remove this chapter's correction", "移除本章修正"))
    return dict(action="restore_direction_note", title=t("Undo the last manual note edit", "撤销上次手动笔记修改"),
                detail=summary, details=[result], confirm=t("Restore note", "恢复笔记"), execute=save)


def chapter(chat):
    ctx = chat.ctx
    if not ctx.get("chapter") or ctx.get("line") or ctx.get("startLine") or ctx.get("enhance") in {"book", "scene"}:
        return {}
    items = {}
    history = getattr(chat.studio, "note_history", None)
    if history and history.available(ctx["book"], ctx["chapter"]):
        items["restore_direction_note"] = Operation(
            "Undo only the most recent manual direction note edit in this chapter. Leave takes unchanged.", Args, _restore, external=False,
            label="Restore direction note", label_zh="恢复表演笔记")
    if ctx.get("reviewSession"):
        items.update({
            "set_review_pace": Operation(
                "Set a minimum narration rate or clear it in this session report. Does not retime audio.",
                Pace, _session, external=False, label_zh="设置审听语速下限"),
            "forget_review": Operation(
                "Clear the open chapter's session report without changing takes or fixing issues. Reversible.",
                Args, _session, external=False, label="Remove session report", label_zh="移除会话报告"),
            "preview_repairs": Operation(
                "Audition repair candidates for specified flagged lines. The user chooses which to apply.",
                Repairs, _session, external=False, label_zh="对比所选句子修复方案"),
        })
    return items
