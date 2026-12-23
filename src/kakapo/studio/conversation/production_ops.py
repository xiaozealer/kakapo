"""Book → editable scene → scored audition. Reuse Studio's media and review checks."""
from __future__ import annotations

import math
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from kakapo import books
from kakapo.cinematic.plan import ACTIONS, ARCS, SETTINGS
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio import chapter_strip, cinematic_session, scene_copy
from kakapo.studio.review_media import _revision

from . import chapter_ops, mix_audio, preview
from .context import link
from .planning import Args, Operation, Patch


class Excerpt(Patch):
    first: int = Field(default=None, ge=1, description="First line, inclusive. Omit both limits to use the selection.")
    last: int = Field(default=None, ge=1, description="Last line, inclusive. The scene must last 2 to 90 seconds.")
    spatial: bool = Field(default=False, description="Position copied voices in stereo. Default keeps voices centered.")

    @model_validator(mode="after")
    def limits(self):
        # The scene's length (2-90 s, scene_copy) bounds an excerpt; no line count does.
        if (self.first is None) != (self.last is None) or self.first and self.last < self.first:
            raise ValueError("Choose a first line and a later last line.")
        return self


class ScoreScene(Patch):
    mood: Literal[("auto", "director", *ARCS)] = Field(default="auto", description="Music arc. Use auto for the default or director for a model suggestion.")
    setting: Literal[("auto", *SETTINGS)] = Field(default="auto", description="Ambient environment. Use auto for the scene default.")
    music_break_line: int = Field(default=None, ge=1, description="Playing dialogue line to leave clear of music")
    effect: Literal[ACTIONS] = Field(default=None, description="Specific sound cue to add. Requires effect_line.")
    effect_line: int = Field(default=None, ge=1, description="One-based playing dialogue line to anchor effect. Supply both together.")
    align: bool = Field(default=False, description="Try local word timing")
    balance: bool = Field(default=False, description="Adjust dialogue gains as well as the backing")
    mute_existing: bool = Field(default=False, description="Allow replacing audible backing by muting it, retaining its clips")

    @model_validator(mode="after")
    def pair(self):
        if bool(self.effect_line) != bool(self.effect):
            raise ValueError("Specify a sound cue and its line together.")
        return self


def _fit(chat, steps):
    b = chapter_ops._bind(chat, steps[0])
    t = b.say
    if b.numbers != [chat.ctx["chapter"]]:
        raise ProjectError.refused(t("Open the chapter you want to fit.", "请打开需要调整时长的章节。"))
    ch = b.chapters[0]
    target = b.shelf.chapter(b.book, ch.n).get("target_s")
    if not target or not 1 <= target <= 3600:
        raise ProjectError.refused(t("Set a target duration first.", "请先设置目标时长。"))
    if not b.engine.speech.facts().get("speed"):
        raise ProjectError.refused(t("Choose a speech model with speed control.", "请选择支持语速控制的模型。"))
    if any(ch.locked(i) for i in range(len(ch.lines))):
        raise ProjectError.refused(t("This chapter contains protected lines.", "此章节包含受保护的台词。"))
    lay = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
    gaps = sum(x["gap_s"] for x in lay["lines"])
    if target - gaps < 1:
        raise ProjectError.refused(t("Shorten the text or increase the target to allow for pauses.", "请缩短文本或提高目标时长以保留停顿。"))
    factor = (lay["duration_s"] - gaps) / (target - gaps)
    capped = False

    def speed(line, request, label, details):
        nonlocal capped
        old = request["speed"]
        if not .5 <= old <= 1.5:
            raise ProjectError.refused(t("Check the existing line speeds in Script.", "请在脚本中检查当前语速。"))
        raw = old * factor
        capped |= raw < .5 or raw > 1.5
        value = min(1.5, max(.5, math.floor(raw * 100 + .5) / 100))
        if old == value:
            return {}, {}
        details.append(f"{label} · {old:g}× → {value:g}×")
        return {"speed": value}, {"speed": value}

    start = lay["duration_s"]
    title = t(f"Fit narration · {start:.1f} s → {target:g} s", f"匹配旁白时长 · {start:.1f} 秒 → {target:g} 秒")
    card = chapter_ops.request_edits(b, [(ch, i) for i in range(len(ch.lines))], speed, title,
                                     extra_snapshot=lambda: bool(b.engine.speech.facts().get("speed")))
    card["warning"] = (t("Some speeds hit the 0.5–1.5× limit. ", "部分语速已达 0.5–1.5 倍限制。") if capped else "") + t(
        "Estimated fit only. Pauses stay fixed. Generate again to measure the result.", "预估时长，保留停顿。请重新生成后核对结果。")
    return card


def _timeline(chat, steps):
    b = chapter_ops._bind(chat, steps[0])
    t, n = b.say, chat.ctx["chapter"]
    if b.numbers != [n]:
        raise ProjectError.refused(t("Open one chapter first.", "请先打开一个章节。"))
    ch = b.chapters[0]
    title = t("Open chapter in Timeline", "在时间线中打开章节")

    def execute():
        with b.shelf.lock, b.store.lock:
            b.read(b.version)
            linked = b.shelf.chapters.find(b.bid, n)
            if not linked or linked.id != ch.project.id:
                raise ProjectError(t("Reopen the chapter.", "请重新打开章节。"))
            # Same join timing as the strip. Opening a timeline does not unlock its narration.
            layout = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
            project = chapter_strip.narrate(b.store, b.bid, n, ch.lines, layout, b.engine.pace)
            if not project or project.id != ch.project.id:
                raise ProjectError(t("Reopen the chapter.", "请重新打开章节。"))
        return b.result(title, project.name, refresh="project", project=project.id)

    return b.result(title, ch.project.name, confirm=title, execute=execute,
                    warning=t("Narration stays locked. Edit lines in Script.", "旁白保持锁定，请在脚本中修改台词。"))


def _copy(chat, steps):
    ctx, t, step = chat.ctx, chat.t, steps[0]
    workflow = chat.studio.workflow
    shelf, bid, n = workflow.shelf, ctx["book"], ctx["chapter"]
    store = shelf.chapters.store
    lo, hi = ctx.get("line") or ctx.get("startLine"), ctx.get("line") or ctx.get("endLine")
    if "first" in step:
        if lo and (not hi or not lo <= step["first"] <= step["last"] <= hi):
            raise ProjectError.refused(t("Keep the copy within the selected lines.", "请仅复制选中范围内的台词。"))
        lo, hi = step["first"], step["last"]

    def make(pick=None):
        with shelf.lock, store.lock:
            try:
                snapshot = scene_copy._snapshot(workflow, bid, n)
                view, source, _, _ = snapshot
                rows = view["lines"]
                if not source or not 1 <= (lo or 1) <= (hi or len(rows)) <= len(rows):
                    raise ProjectError.refused(t("Choose recorded lines in this chapter.", "请选择本章已有录音的台词。"))
                if not pick:
                    pick = scene_copy.Selection(revision=view["revision"], first=rows[(lo or 1) - 1]["id"],
                                                last=rows[(hi or len(rows)) - 1]["id"], spatial=step["spatial"])
                    return pick, scene_copy._copy(workflow, *snapshot, pick, preview=True)
                saved = scene_copy._copy(workflow, *snapshot, pick)
                return store.load(saved["project"])
            except HTTPException as exc:
                raise ProjectError(exc.detail) from None
            except (AttributeError, OSError, KeyError, TypeError):
                raise ProjectError.refused(t("Check the source chapter and recording.", "请核对原章节和录音。")) from None

    selection, draft = make()
    seconds = store.duration_s(draft)
    detail = f"{draft.name} · {seconds:.1f} s"
    dialogue = (mix_audio.Track(preview.audible(draft), store.artifacts) if seconds > 45
                else preview.sample(draft, store.artifacts, duration=45))
    audio = [chat.studio.listen(t("Dialogue preview", "对白试听"), dialogue)]

    def execute():
        project = make(selection)
        stamp = _revision(project)

        def undo():
            with store.lock:
                path = store._file(project.id)
                if (path.parent.is_symlink() or path.is_symlink() or set(path.parent.iterdir()) != {path}
                        or _revision(store.load(project.id)) != stamp):
                    raise ProjectError(t("The copy changed. Keep it and review your projects.", "副本已有变更，请在项目列表中检查。"))
                store.delete(project.id)
            return dict(action="undo", title=t("Scene copy removed", "已移除场景副本"), detail=detail, refresh="project")

        # Stay on the original chapter. Undo must never delete the active timeline.
        return dict(action="copy_scene", title=t("Scene saved to Projects", "已保存到项目"), detail=detail,
                    refresh="project", links=[link(t, "projects")], undo=undo)

    return dict(action="copy_scene", title=t("Copy to an editable scene", "复制为独立场景"), detail=detail, audio=audio,
                details=[t("Dialogue only. The chapter stays intact.", "仅复制对白，保留原章节。"),
                         t("Spatial placement", "空间定位") if step["spatial"] else t("Centered voices", "人声居中")],
                confirm=t("Create copy", "创建副本"), execute=execute, creates=[dict(kind="project")])


def _score(chat, steps):
    t, pid, step = chat.t, chat.project.id, steps[0]
    session = cinematic_session.SceneSession(chat.studio.reviewer)
    choice = session.choices(pid)
    if choice["revision"] != _revision(chat.project):
        raise ProjectError(t("Reopen the scene.", "请重新打开场景。"))
    if choice["muted"] and not step["mute_existing"]:
        raise ProjectError.refused(t("This scene already has backing. Allow muting it to preview a new score.",
                             "场景已有背景音，请先允许静音原背景音再预览新配乐。"))
    # The card names the backing tracks the score would mute, so the user checks the model's choice.
    muted = [tr.name or tr.id for tr in chat.project.tracks if tr.kind in {"music", "effects"} and tr.clips and not tr.mute]
    if step["mood"] == "director" and not choice["can_direct"]:
        raise ProjectError.refused(t("Choose a music mood or set up a local Director.", "请选择配乐情绪或配置本机导演模型。"))

    def line(field):
        if index := step.get(field):
            if index > len(choice["lines"]):
                raise ProjectError.refused(t("Choose a playing dialogue line.", "请选择正在播放的对白行。"))
            return choice["lines"][index - 1]["id"]

    setting = choice["setting"] if step["setting"] == "auto" else step["setting"]
    mood = choice["mood"] if step["mood"] == "auto" else step["mood"]
    body = dict(revision=choice["revision"], setting=setting, mood=mood, balance=step["balance"], align=step["align"],
                clear=line("music_break_line"), anchor=line("effect_line"), effect=step.get("effect"))
    info = []
    if choice["muted"]:
        count = choice["muted"]
        info.append(t(f"Mute {count} existing backing tracks", f"将静音 {count} 条原背景音轨") + " · " + ", ".join(muted))
    if body["balance"]:
        info.append(t("Adjust dialogue levels", "调整对白音量"))
    if body["align"]:
        info.append(t("Try local word alignment", "尝试本机字词对齐"))
    if body["clear"]:
        n = step["music_break_line"]
        info.append(t(f"No music on line {n}", f"第 {n} 行无配乐"))
    if body["effect"]:
        info.append(f"{body['effect']} · {step['effect_line']}")

    def render(cancel):
        if mood == "director":
            body["mood"] = session.request(pid, "direction", dict(revision=choice["revision"]))["suggestion"]
        if cancel.is_set():
            raise ProjectError(t("Cancelled.", "已取消。"))
        candidate, report = session.request(pid, "preview", body)
        ticket = dict(approval=report["approval"])
        original, _ = session.request(pid, "current", ticket)
        cues = sorted(report["music"] + report["effects"] + [("—", s) for s in report["breaks"]], key=lambda v: v[1])
        audio = [chat.studio.listen(t("A · Current", "A · 当前混音"), original),
                 chat.studio.listen(t("B · Scored", "B · 配乐版"), candidate)]
        data = dict(action="score_scene", title=t("Compare the scene", "对比场景"), detail=f"{body['mood']} · {setting}",
                    audio=audio, details=info + [f"{s:g} s · {cue}" for cue, s in cues])
        if report["blocked"]:
            return dict(data, warning=t("Mix checks blocked this score. Review the audio before trying again.",
                                        "混音检查未通过，请先检查音频后再试。") + " · " + report["blocked"])

        def execute():
            receipt = session.request(pid, "apply", ticket)

            def undo():
                session.request(pid, "undo", dict(approval=receipt["undo"]))
                return dict(action="undo", title=t("Score removed", "已移除配乐"), detail=chat.project.name,
                            refresh="project", project=pid)

            return dict(action="score_scene", title=t("Added editable score tracks", "已添加可编辑的配乐轨道"),
                        detail=chat.project.name, undo=undo, refresh="project", project=pid)

        return dict(data, auditionRequired=2, confirm=t("Apply score", "应用配乐"), execute=execute)

    return dict(action="score_scene", title=t("Preview a standalone score", "预览独立场景配乐"),
                detail=f"{mood} · {setting}", details=info, confirm=t("Render preview", "生成试听"), render=render)


def scenes(chat):
    p = chat.project
    if (chat.ctx.get("clip") or chat.ctx.get("book") or p.reference or p.extra.get("link")
            or not any(track.kind == "dialogue" and track.clips for track in p.tracks)
            or any(x.extra.get(LOCKED) or x.extra.get("approved") for x in (p, *p.tracks, *p.clips.values()))):
        return {}
    return {"score_scene": Operation("Preview music, ambience and effects across a standalone dialogue project. "
                                     "Number playing dialogue lines from 1. Preserves prior layers unless you permit muting.",
                                     ScoreScene, _score, external=False, label_zh="为独立场景配乐")}


def chapters(chat):
    ctx = chat.ctx
    if not ctx.get("chapter") or ctx.get("enhance") == "book":
        return {}
    tools = {"copy_scene": Operation("Create a separate dialogue project from recorded chapter lines (2–90 seconds). Leave the chapter intact.",
                                     Excerpt, _copy, external=False, label_zh="复制为独立场景")}
    if not ctx.get("line") and not ctx.get("startLine") and ctx.get("enhance") != "scene":
        tools["open_chapter_timeline"] = Operation("Switch to the linked chapter timeline editor with narration locked.",
                                                   Args, _timeline, navigation=True, external=False, label_zh="打开章节时间线")
        if ctx["book"] == books.OWN:
            tools["fit_chapter_duration"] = Operation("Set narration speed for the next recording using this personal chapter's saved duration goal. Existing audio stays intact.",
                                                      Args, _fit, external=False, label_zh="匹配旁白目标时长")
    return tools
