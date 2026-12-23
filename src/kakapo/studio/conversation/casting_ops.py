"""Studio casting. Only the browser owns its pool. Only the chapter owns its takes."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field

from kakapo import books, script
from kakapo.project.model import ProjectError
from kakapo.studio import casting
from kakapo.studio.timeline_plan import revision

from . import chapter_ops, library_ops_voices
from .planning import Args, Operation


class Pool(Args):
    mode: Literal["all", "only", "include", "exclude"] = Field(description=(
        "all resets the pool, only replaces it with the list, include adds voices and exclude removes voices."))
    voices: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default=None, min_length=1, max_length=200, description="Distinct eligible voice names excluding the narrator. Omit only for all.")


class Cast(Args):
    mode: Literal["missing", "everyone"] = Field(default="missing", description=(
        "Fill missing assignments by default. Choose everyone only to reconsider existing character assignments too."))


def _pool(engine):
    cards = script.read_cards(engine.card_files())
    return [v for v in engine.bank if v in cards and v != engine.narrator()]


def _pool_card(chat, steps):
    step, t, engine = steps[0], chat.t, chat.studio.workflow.engine
    mode, choices = step["mode"], step.get("voices", [])
    before = chat.ctx.get("castPool")
    available = _pool(engine)
    if (not available or (mode == "all") != (not choices) or len(set(choices)) != len(choices)
            or not set(before or []) <= set(available)
            or not set(choices) <= set(available)):
        raise ProjectError.refused(t("Choose eligible non-narrator voices by name.", "请指定可用于选角的非旁白音色。"))
    permitted = set(available if before is None else before)
    target = {"only": set(choices), "include": permitted | set(choices), "exclude": permitted - set(choices)}
    after = None if mode == "all" else [v for v in available if v in target[mode]]
    if before == after or (before is not None and after is not None and set(before) == set(after)):
        raise ProjectError.refused(t("The casting pool is already set that way.", "选角范围已为该设置。"))

    def show(selection):
        return t("All eligible voices", "所有可选音色") if selection is None else (", ".join(selection) or t("None", "无"))

    return dict(action=step["op"], title=t("Automatic casting pool", "自动选角范围"), scope=engine.bank_name,
                detail=t("This bank on this device. Saved lines remain unchanged.", "仅此设备的当前音色库。已保存的台词不变。"),
                details=[show(before), "→ " + show(after)], command="apply_casting_pool",
                commandArgs=dict(bank=engine.bank_name, before=before, after=after, available=available))


def _recast(chat, steps):
    step = steps[0]
    b = chapter_ops._bind(chat, step)
    t, engine, workflow = b.say, b.engine, b.workflow
    if (len(b.chapters) != 1 or b.chapters[0].n != chat.ctx["chapter"]
            or any(chat.ctx.get(k) for k in ("line", "startLine", "endLine"))):
        b.req.ask("Choose the whole current chapter to recast.", "请先选择整个当前章节再重新选角。")
    chapter = b.chapters[0]
    pool = chat.ctx.get("castPool")
    everyone = step["mode"] == "everyone"
    if pool is not None and (not pool or not set(pool) <= set(_pool(engine))):
        b.req.ask("Check the selected voices in Speakers.", "请先在角色面板检查可用音色。")

    def snapshot():
        return revision([library_ops_voices._state(engine), script.read_cards(engine.card_files()), engine.narrator()])

    stamp = snapshot()
    title = t("Recast everyone", "重新为所有角色选角") if everyone else t("Cast missing speakers", "为未分配声音的角色选角")

    def check():
        b.check()
        if snapshot() != stamp or workflow.voice_jobs.bank_busy():
            raise library_ops_voices._changed(t)

    def propose(cancel):
        check()
        request = casting.CastReq(lines=chapter.lines, voices=pool, everyone=everyone,
                                  book=b.bid if b.bid != books.OWN else None,
                                  profiles=b.shelf.chapter(b.book, chapter.n).get("cast") if b.bid == books.OWN else None)
        try:
            result = casting.cast_chapter(request, engine, b.shelf, workflow.ensure_llm)
        except HTTPException:
            raise ProjectError.refused(t("Check the local casting model in Models.", "请在模型面板检查本机选角模型。")) from None
        check()
        if cancel.is_set():
            raise ProjectError(t("Cancelled.", "已取消。"))
        targets, changes = [], {}
        for i, (line, voice) in enumerate(zip(chapter.lines, result["voices"], strict=True)):
            if voice == line.get("voice"):
                continue
            label = line.get("label")
            if (not label or label in ("NARRATOR", "OTHER") or voice not in engine.bank or voice == engine.narrator()
                    or chapter.locked(i) or (pool is not None and voice not in pool)
                    or (not everyone and not books.unvoiced(line.get("voice"), set(engine.bank), engine.narrator()))):
                raise ProjectError.refused(t("A protected line or unavailable voice would change.", "选角将更改受保护的台词或使用不可用音色。"))
            targets.append((chapter, i))
            changes[label] = voice
        if not targets:
            return b.result(title, t("No eligible voice changes found. Check the voice cards and casting pool.",
                                     "没有合适的音色变更。请检查音色卡与选角范围。"))

        def edit(old, request, label, details):
            voice = changes[old["label"]]
            details.append(f"{label} · {old['label']} · {old.get('voice') or '—'} → {voice}")
            patch = dict(voice=voice, ref_id=None, support_ref_id=None, delivery_id=None, delivery_strength=None)
            return patch, patch

        card = chapter_ops.request_edits(b, targets, edit, title, extra_snapshot=snapshot)
        card["warning"] = t("Only these lines change. Voice and delivery pins will be cleared.",
                            "只更改所列台词。将清除固定的声音和表演参考。")
        if left := result["unknown"]:
            card["details"].append(t("Still unassigned · ", "仍未分配 · ") + ", ".join(left))
        return card

    return b.result(title, t("Uses the current casting pool. Only the current chapter can change. Book defaults stay in place.",
                             "按当前选角范围预览。仅调整本章，保留全书默认设置。"),
                    confirm=t("Preview cast", "预览选角"), render=lambda cancel: b.guard(lambda: propose(cancel))())


def catalog(chat):
    ctx, workflow = chat.ctx, chat.studio.workflow
    if (ctx.get("workspace") != "script" or not ctx.get("chapter") or ctx.get("line")
            or ctx.get("startLine") or ctx.get("enhance") in {"scene", "book"}
            or not getattr(workflow, "voice_jobs", None) or not hasattr(workflow.engine, "card_files")):
        return {}
    return {
        "casting_pool": Operation("Change which bank voices automatic casting may use on this device. Existing assignments stay intact.",
                                  Pool, _pool_card, external=False, label_zh="设置自动选角范围"),
        "recast_speakers": Operation("Preview new character assignments from the casting pool for the whole current chapter. Keep book defaults.",
                                     Cast, _recast, external=False, label_zh="预览本章重新选角"),
    }
