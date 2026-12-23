"""Translate a private ASR result with the chosen Director. Speech needs a reviewed text first."""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from kakapo.ops import bindings
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer import content
from kakapo.runtime import plans

from . import shared_translate, transcripts


def dialogue_summary(t):
    return t("Dubbed dialogue only. Leave out this clip’s separated background. Other tracks stay unchanged.",
             "只保留配音对白，不播放此片段分离出的背景音。其他音轨保持不变。")


def _reference_notes(segments, voice, t):
    """Use the same spans as Translate.prepare, without creating any voice clips before approval."""
    minimum = voice.seconds[0] if voice and voice.seconds else bindings.SHORTEST_VOICE_S
    for segment in segments:
        low, high = bindings.Translate._voice_span(segment, segments)
        notes = []
        if (low, high) != (segment["start"], segment["end"]):
            notes.append(t("Brief line. Check the speaker borrowed from a nearby line.",
                           "台词很短，将用附近台词作为声音参考，请确认说话人。"))
        if high - low < minimum:
            notes.append(t(f"Short voice reference ({high-low:.2f} s). Listen for a voice change or clipped words.",
                           f"声音参考较短（{high-low:.2f} 秒），请留意音色变化和吞字。"))
        yield notes


def require(executor, project, named, proposal):
    """Pin an explicitly selected specialist only if it can serve this local request."""
    for step, row in zip(proposal["plan"], proposal["preview"], strict=True):
        if row["op"] != "translate/1":
            continue
        needs = executor.binding(row["op"]).needs(step, project)
        plugin = transcripts._worker(executor, project, row["op"], needs, named)
        if not plugin or step.get("plugin") not in (None, named):
            problem = dict(en="The selected translator is unavailable for this request.",
                           zh="所选翻译模型无法处理此请求。")
            row.update(model=None, missing=problem, why=None)
            proposal.update(runnable=False, problem=problem)
        else:
            row.update(model=dict(id=plugin.id, name=plugin.name), why=None)


def offer(choice, proposal):
    """Substitute only the translation slot of the standard implicit translator recipe."""
    steps = proposal["plan"]
    if ([s["op"] for s in steps] != ["separate/1", "transcribe/1", "translate/1", "speak/1"]
            or steps[2].get("plugin") or steps[2].get("clip") != {"step": 1}
            or set(steps[2]["args"]) != {"to"} or steps[3]["args"].get("clips") != {"step": 2}):
        return False
    if proposal["problem"] and not proposal["preview"][2]["missing"]:
        return False
    choice.executor.check(choice.project.id, steps)
    proposal["preview"][2].update(model=dict(id=None, name=choice.name), missing=None, why=None)
    proposal["problem"] = next((row["missing"] for row in proposal["preview"] if row["missing"]), None)
    proposal["runnable"] = not proposal["problem"]
    return True


def _source(work, draft, touched, source, target, t):
    """Reject a partial trim before showing words or preparing any voice references."""
    stems = [draft.clip(cid) for cid in touched if draft.clip(cid).payload.get("stem") == "speech"]
    if len(stems) != 1 or stems[0].payload.get("source") != source:
        raise ProjectError.refused(t("Check the separated speech.", "请检查分离出的人声。"))
    stem, = stems
    tr = stem.checks.get("transcript") or {}
    original = draft.clip(source)
    duration = work.times(draft)[source][1]
    lo = float(original.trim.get("start_s") or 0.)
    rows, invalid = content.visible_segments(tr.get("segments"), lo, duration, work.take_dur(stem.take))
    segments = bindings.Translate._segments(stem)
    if (tr.get("take") != stem.take or invalid or not rows or len(rows) != len(segments)
            or any(not r["complete"] or not r["text"] for r in rows)):
        raise ProjectError.refused(t("Check the transcript and trim. The dub needs whole timed segments.",
                             "请检查转写和裁切范围，配音需要有时间标记的完整句子。"))
    item = {"from": tr.get("lang") or None, "to": target, "context": "", "segments": []}
    for seg, row in zip(segments, rows, strict=True):
        if not isinstance(seg.get("id"), str) or not seg["id"]:
            raise shared_translate.Unusable
        row["index"] = seg["id"]
        item["segments"].append(dict(id=seg["id"], text=seg["text"], dur_s=round(seg["end"] - seg["start"], 3)))
    return stem.id, rows, item


@dataclass
class Pending:
    choice: object
    draft: object
    touched: list
    media: set
    item: dict
    result: dict
    stem: str

    def render(self, work, plan, cancel, t):
        """The original binding owns voice cuts, fit_s, segments and placement."""
        from . import tasks

        self.choice.check(cancel, t)
        executor = self.choice.executor
        tasks._verify_media(work, self.media, t)
        self.draft.remote = False
        work.save(self.draft)
        step = dict(plan[2], clip=self.stem)
        binding = executor.binding(step["op"])
        binding.validate(step, self.draft, work.artifacts)
        ctx = bindings.Context(tmp=work.workspace, store=work, artifacts=work.artifacts)
        prep, = binding.prepare(step, self.draft, ctx)
        if prep.item != self.item:
            raise ProjectError(t("Translation scope changed. Ask again.", "翻译范围有变，请重试。"))
        files = binding.collect(self.result, prep)
        key = work.artifacts.put(files[binding.RESULT], origin="made", op=step["op"], name="translation.result",
                                 plugin="kakapo.local-director@1", variant="chat",
                                 weights=self.result["director"]["sha256"],
                                 inputs=[self.draft.clip(self.stem).take],
                                 licence=dict(name=self.choice.name, commercial_use="unknown", outputs="unknown", verified=False))
        tasks._verify_media(work, [key], t)
        ids = binding.apply(work, self.draft.id, step, prep, {binding.RESULT: key})
        translated = work.load(self.draft.id)
        status = dict(state="done", clips=ids, artifacts=[key])
        tasks._check_translation(work, translated, step, status, t)
        speech = plans.resolve(plan[3], {2: status}, translated)
        refs = {ref for cid in ids for ref in translated.clip(cid).payload["voice"]["refs"]}
        tasks._verify_media(work, refs, t)
        self.choice.check(cancel, t)
        final, spoken, media = tasks._render(executor, self.choice.project, [speech], work, cancel, t, staged=translated)
        if set(ids) != set(spoken):
            raise ProjectError.refused(t("Not every approved line was rendered.", "部分已确认的台词未能生成。"))
        for cid in ids:
            final.clip(cid).extra["translation"] = dict(artifact=key, **self.result["director"])
        return final, [*self.touched, *spoken], self.media | refs | media | {key}


def preview(studio, choice, plan, state, cancel, t, *, dialogue_only=False):
    from . import tasks

    choice.check(cancel, t)
    executor, project = choice.executor, choice.project
    with tempfile.TemporaryDirectory(prefix="kakapo-dub-") as tmp:
        work = ProjectStore(Path(tmp), executor.artifacts)
        draft, touched, media = tasks._render(executor, project, plan[:2], work, cancel, t)
        target = plan[2]["args"]["to"]
        try:
            stem, rows, item = _source(work, draft, touched, plan[0]["clip"], target, t)
            result = choice.run(item, cancel, t)
        except shared_translate.Unusable:
            choice.check(cancel, t)
            return shared_translate.recovery(t, state, choice)
        result["director"] = dict(model=choice.name, sha256=choice.digest(cancel, t))
        pending = Pending(choice, draft, touched, media, item, result, stem)
        details = transcripts._translation(result, rows, target, t)["details"]
        plugin = executor.registry.get(plan[3]["plugin"])
        operation = plugin.manifest.op("speak/1") if plugin else None
        notes = _reference_notes(bindings.Translate._segments(draft.clip(stem)), operation.voice if operation else None, t)
        details = [" · ".join([line, *warnings]) for line, warnings in zip(details, notes, strict=True)]
        if dialogue_only:
            details.insert(0, dialogue_summary(t))

    def render(cancel):
        return tasks._audition(studio, project, plan, False, t, "dub", False, cancel,
                               pending=pending, dialogue_only=dialogue_only)

    return dict(action="dub", title=t("Check the translated lines", "核对译文"),
                detail=t("Clip times. Check names, meaning, numbers and timing before using each source voice.",
                         "时间相对片段起点。使用原录音声音之前请核对人名、语义、数字和时长。"),
                details=[choice.name, *details], warning=shared_translate.alternative(t),
                confirm=t("Approve text and preview voices", "确认译文并试听配音"), render=render, state=state)
