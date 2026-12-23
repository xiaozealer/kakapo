"""A music layer from the local music contract, bound to the chapter clock."""
from __future__ import annotations

from pydantic import Field

from kakapo.ops.bindings import MAX_DUR_S
from kakapo.project.model import ProjectError
from kakapo.studio import chapter_strip
from kakapo.studio.narration import TakeChanged

from . import chapter_ops, cues, memory, model_parameters, quantities, score_edit, score_scene, template_actions
from .book_args import LineRange
from .context import link


class Music(LineRange):
    prompt: str = Field(min_length=1, max_length=400, description=(
        "Describe music, instruments, mood and any requested vocal style. Supply words separately."))
    lyrics: str = Field(default=None, min_length=1, max_length=2000, description=memory.LYRICS_HELP)
    model: str = Field(default=None, min_length=1, max_length=120, description=(
        "Installed local music model suited to the brief. Omit for automatic selection."))
    start_s: quantities.Seconds = Field(default=None, ge=0, description="Absolute chapter time in seconds. Omit for the selection start.")
    dur_s: quantities.Seconds = Field(default=None, gt=0, le=MAX_DUR_S, description=(
        "Explicit requested duration in seconds. Omit to cover the entire selection."))


def prepare(chat, step):
    b = chapter_ops._bind(chat, step)
    t, executor = b.say, b.workflow.plans
    if len(b.chapters) != 1 or b.chapters[0].n != chat.ctx["chapter"]:
        raise ProjectError.refused(t("Select one chapter or passage for music.", "请选择需要配乐的一章或一个片段。"))
    ch, = b.chapters
    indices = tuple(b.req.span(ch.n, ch.lines))
    if not indices or any(track.solo for track in chapter_strip.shown(ch.project)):
        raise ProjectError.refused(t("Select a passage and turn off Solo to preview music.", "请选择片段并关闭独奏以试听配乐。"))
    layout = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
    scene = score_scene.Passage(ch, layout, indices)
    start = step.get("start_s", scene.start)
    duration = step.get("dur_s", scene.end - start)
    if start < scene.start or not 0 < duration <= MAX_DUR_S or start + duration > scene.end + 1e-6:
        raise ProjectError.refused(t("Keep the music inside the selected passage, up to ten minutes.",
                             "请将配乐限制在选中片段内，最长十分钟。"))
    rows = layout["lines"]
    cues.require_audio(t, ch, rows, (i for i in indices if rows[i]["start_s"] < start + duration
                                     and rows[i]["start_s"] + rows[i]["dur_s"] > start))
    op = step["op"]
    job = dict(op=op, args=dict(prompt=step["prompt"], dur_s=duration, start_s=start))
    if lyrics := step.get("lyrics"):
        lyrics = memory.check_lyrics(chat, lyrics, labels=(step.get("model"), step["prompt"]))
        job["args"]["lyrics"] = lyrics
    worker = None
    destination = link(t, "models")
    if hasattr(executor, "local_proposal"):
        executor.refresh()
        binding = executor.binding(op)
        if binding:
            worker, destination = model_parameters.resolve(
                executor, ch.project, op, binding.needs(job, ch.project), t, ready=executor.ready(),
                args=job["args"], overrides=model_parameters.options(step), name=step.get("model"))
    if not worker:
        if lyrics:
            return dict(action="setup", title=t("Check vocal music models", "检查演唱模型"),
                        detail=t("No ready local model can sing these lyrics.",
                                 "没有可用于演唱这些歌词的本机模型。"), links=[destination])
        return dict(action="setup", title=t("Check local music models", "检查本机音乐模型"),
                    detail=t("No installed music model fits this language, memory budget and project licence.",
                             "没有已安装的音乐模型同时满足语言、内存和项目许可要求。"), links=[destination])
    job["plugin"] = worker.id
    settings = model_parameters.bind(executor, worker, op, ch.project.id, model_parameters.options(step), t)
    if settings.overrides:
        job["options"] = settings.overrides
    executor.check(ch.project.id, [job])
    scope = t(f"Chapter {ch.n} · {start:.1f}–{start + duration:.1f} s", f"第 {ch.n} 章 · {start:.1f}–{start + duration:.1f} 秒")
    details = [worker.name, step["prompt"], t("Existing takes and layers stay in place.", "保留原有录音和音层。")]

    if lyrics:
        details.insert(2, t("Proposed lyrics", "拟用歌词") + " · " + lyrics)

    if settings.values:
        details.append(settings.summary())

    def render(cancel):
        settings.check(executor, t)
        stage = template_actions.render_layers(b, scene, [job], cancel)
        stage.start, stage.end = start, start + duration
        cid, = stage.touched
        clip = stage.after.clip(cid)
        record = executor.artifacts.record(clip.take)
        if (clip.kind != "music" or record.get("op") != op or record.get("inputs")
                or record.get("plugin") != worker.id + "@" + worker.manifest.version
                or record.get("variant") != worker.variant.name):
            raise TakeChanged
        return score_edit.Draft(b, {ch.n: stage}, b.version, scope, details).offer()

    title = t("Preview song", "试听歌曲") if lyrics else t("Preview instrumental music", "试听纯音乐")
    if lyrics:
        details.insert(1, t("Generated vocals · No voice reference", "生成歌声 · 未使用参考音色"))
    return b.result(title, scope, details=details,
                    confirm=t("Render preview", "生成试听"), render=b.guard(render))
