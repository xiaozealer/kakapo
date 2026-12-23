"""Make pending music and effect cues from the personal chapter's saved template."""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

from pydantic import Field

from kakapo import books
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.studio import backing, chapter_strip
from kakapo.studio.narration import TakeChanged

from . import chapter_auditions, chapter_ops, model_parameters, pipeline, score_edit, score_scene, tasks
from .context import link
from .planning import MAX_STEPS, Operation, Patch


class Pending(Patch):
    number: int = Field(default=None, ge=1, description="One-based pending template layer number. Omit to preview all pending layers together.")


def _cue(item, layout, chapter):
    """Resolve the same timing as the strip. Never silently move a deleted or ambiguous quote."""
    lines = layout["lines"]
    at, dur = item["at"], item["dur_s"]
    if at == "under":
        target = chapter.get("target_s")
        start = 0.
        dur = math.ceil(target) if target else max(dur, math.ceil(layout["duration_s"]))
    elif at == "start":
        start = lines[0]["start_s"]
    elif at == "end":
        start = lines[-1]["start_s"] + lines[-1]["dur_s"]
    elif at in ("line", "after"):
        quote = " ".join(item.get("quote", "").split())
        if quote:
            [line] = [row for row in lines if " ".join(row["text"].split()).startswith(quote)]
        else:
            i = item["line"]
            if type(i) is not int or not 0 <= i < len(lines):
                raise ValueError
            line = lines[i]
        start = line["start_s"] + (line["dur_s"] if at == "after" else 0.)
    else:
        raise ValueError
    op = {"add-effect": "sfx/1", "add-music": "music/1"}[item["task"]]
    args = pipeline._contracts()[op][1](prompt=item["prompt"], dur_s=dur, start_s=start)
    return dict(op=op, args=args.model_dump())


def _commit(b, scene, stage, version, items, *, restore=None):
    """Save the cue list and the backing together, under the same scope and revision."""
    with b.shelf.lock, b.store.lock:
        book = b.shelf.get(b.bid)
        [current], _ = b.read(version)
        _, clocks = score_edit.commit(b, {scene.chapter.n: stage}, version, restore=restore)
        try:
            b.shelf.own_todo(scene.chapter.n, items=items)
            _, after = b.read()
            return after, clocks
        except Exception:
            b.store.save(current.project)
            b.shelf.save(book)
            raise


def render_layers(b, scene, plan, cancel):
    t = b.say
    executor = b.workflow.plans
    b.check()
    view = scene.view(b)
    b.store.settle(view)
    with tempfile.TemporaryDirectory(prefix="studio-template-") as scratch:
        work = ProjectStore(Path(scratch), executor.artifacts)
        draft, touched, _ = tasks._render(executor, scene.chapter.project, plan, work, cancel, t, staged=view)
        if (len(touched) != len(plan) or set(draft.clips) - set(view.clips) != set(touched)
                or any(draft.clips.get(cid) != c for cid, c in view.clips.items())
                or any(draft.track(track.id) != track for track in view.tracks)):
            raise TakeChanged
        backing.route_generated(view, draft, plan)
        for cid in touched:
            tasks._balance(work, draft, draft.clip(cid))
        stage = score_edit.Change(view, draft, scene.start, max(scene.end, work.duration_s(draft)), touched)
    b.check()
    return stage


def _render(b, scene, plan, items, remaining, details, cancel):
    t = b.say
    stage = render_layers(b, scene, plan, cancel)
    at, length, audio = stage.audition(b, targets=())
    if len(audio) < 2:
        raise ProjectError.refused(t("Unable to compare the rendered mix. Check the backing tracks.",
                             "无法对比生成的混音，请检查背景音轨。"))
    detail = t("New backing clips only. Existing takes and layers stay in place.",
               "仅添加新背景片段，原有录音和音层将保留。")

    def apply():
        saved, clocks = _commit(b, scene, stage, b.version, remaining)

        def undo():
            _commit(b, scene, stage, saved, items, restore=clocks)
            return b.result(t("Template cues restored", "已恢复模板提示"), detail, refresh="book")

        return b.result(t("Template layers added", "已添加模板音层"), detail, refresh="book", undo=undo)

    n = scene.chapter.n
    options = chapter_auditions.choices(b, {n: stage}, b.version, n, at, length)
    return b.result(t("Review template layers", "检查模板音层"), detail, audio=audio, details=details, auditionRequired=2,
                    auditions=options,
                    confirm=t("Apply to chapter", "应用到本章"), execute=apply)


def _prepare(chat, steps):
    [step] = steps
    b = chapter_ops._bind(chat, step)
    t, executor = b.say, b.workflow.plans
    if len(b.chapters) != 1 or b.chapters[0].n != chat.ctx["chapter"]:
        raise ProjectError.refused(t("Open the personal chapter to edit.", "请打开要编辑的个人章节。"))
    [ch] = b.chapters
    chapter = b.shelf.chapter(b.book, ch.n)
    if any(track.solo for track in chapter_strip.shown(ch.project)):
        raise ProjectError.refused(t("Turn off Solo to hear new layers in the chapter mix.", "请先关闭独奏，以便在章节混音中试听新音层。"))
    items = chapter.get("todo") or []
    numbers = [step["number"]] if "number" in step else list(range(1, len(items) + 1))
    if not 1 <= len(numbers) <= MAX_STEPS or any(i > len(items) for i in numbers):
        raise ProjectError.refused(t("Choose one pending layer by number.", "请选择一个待制作的音层编号。"))
    remaining = [x for i, x in enumerate(items, 1) if i not in numbers]
    layout = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
    scene = score_scene.Passage(ch, layout, tuple(range(len(ch.lines))))
    for i in scene.indices:
        if not layout["lines"][i]["audio"] or ch.locked(i):
            raise ProjectError.refused(t("This chapter includes protected or unfinished lines.", "本章有受保护或未完成的台词。"))
        b.take(ch, i)
    plan, details = [], []
    for n in numbers:
        try:
            job = _cue(items[n - 1], layout, chapter)
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
            raise ProjectError.refused(t("Check the cue text and duration in Set Up.", "请在设置中核对提示文字和时长。")) from None
        op, args = job["op"], job["args"]
        binding = executor.binding(op) if hasattr(executor, "binding") else None
        plugin, destination = model_parameters.resolve(
            executor, ch.project, op, binding.needs(job, ch.project), t) if binding else (None, link(t, "models"))
        if not plugin:
            return dict(action="setup", title=t("Set up a local model", "请设置本机模型"),
                        detail=op, links=[destination])
        plan.append(dict(job, plugin=plugin.id))
        details.append(f"#{n} · {args['start_s']:.2f}s + {args['dur_s']:g}s · {args['prompt']} · {plugin.name}")
    executor.check(ch.project.id, plan)
    return dict(action="plan", title=t("Make template layers", "制作模板音层"), details=details,
                detail=t("Preview saved cues at their script positions.", "按脚本位置试听已保存的提示。"),
                confirm=t("Render preview", "生成试听"),
                render=lambda cancel: _render(b, scene, plan, items, remaining, details, cancel))


def catalog(chat):
    ctx = chat.ctx
    if (ctx.get("book") != books.OWN or not ctx.get("chapter") or ctx.get("workspace") != "script"
            or ctx.get("enhance") not in (None, "auto", "chapter")
            or any(ctx.get(k) for k in ("dirty", "direct", "line", "startLine", "endLine", "clip", "locked"))):
        return {}
    shelf = chat.studio.workflow.shelf
    try:
        with shelf.lock:
            if not shelf.chapter(shelf.get(books.OWN), ctx["chapter"]).get("todo"):
                return {}
    except (KeyError, IndexError):
        return {}
    return {"generate_template_layers": Operation("Preview saved template music and effect cues in a finished personal chapter. Existing audio stays intact.",
                                                   Pending, _prepare, external=False, label_zh="制作本章模板音层")}
