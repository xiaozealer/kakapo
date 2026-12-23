"""One editable arrangement on a bound chapter or timeline, using local operations.

Only the timing adapter differs between book and project workflows. The executor
owns generation. Derived clips keep their input lineage and never replace takes.
"""
from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import Field

from kakapo.action_schema import MAX_STEPS
from kakapo.cinematic import dsp
from kakapo.ops.bindings import MAX_DUR_S
from kakapo.project import mixdown
from kakapo.project.model import MAX_S, Clip, ProjectError, Track
from kakapo.project.store import LOCKED, ProjectStore, hidden_last
from kakapo.reviewer.mix_stream import Timeline
from kakapo.studio import backing, chapter_strip, scene_alignment

from . import audio_math, chapter_ops, cues, model_parameters, preview, score_edit, score_scene, tasks
from .book_args import LineRange
from .context import editable
from .feedback import Issue, Preflight
from .planning import Args, Operation


class Event(Args):
    stage: str = Field(default=None, min_length=1, max_length=80, description=(
        "Name this approval step. Give related events the same stage. Stages run in order of first appearance."))
    source: Literal["music", "ambience", "effect", "synth"] = Field(description=(
        "Music uses music/1. Ambience and effect use sfx/1. Synth evaluates a waveform formula."))
    prompt: str = Field(min_length=1, max_length=400, description=(
        "Acoustic brief. For synth only, a formula using seconds t, noise, pi, + - * / sin cos exp abs tanh."))
    line: int = Field(default=None, ge=1, description="Chapter line number starting at 1. Omit for absolute timing.")
    quote: str = Field(default=None, min_length=1, max_length=120, description=(
        "For synchronized events copy a unique phrase verbatim from the indicated line in its original language. "
        "The sound starts on that phrase. Omit for a line boundary."))
    start_s: float = Field(default=0., ge=0, le=MAX_S, description=(
        "Additional seconds from quote or line start if line given, else absolute timeline seconds."))
    dur_s: float = Field(ge=.05, le=MAX_DUR_S, description="Length in seconds. Leave space between events for intentional silence.")
    # Relative changes take the timeline's range (timeline_ops gain_change_db); the clip's level is checked at -60..+24.
    gain_db: float = Field(default=0., ge=-24, le=24, description="Trim relative to automatic speech balance.")
    pan: float = Field(default=0., ge=-1, le=1, description="Stereo position from -1 left through 0 center to 1 right.")


class Arrangement(LineRange):
    events: list[Event] = Field(min_length=1, max_length=MAX_STEPS, description=(
        "Ordered list of new clips. Use short prompts and group them by named approval stage."))
    music_model: str = Field(default=None, min_length=1, max_length=120, description="Name the requested music/1 provider. Manual-only models require an explicit choice. Omit for automatic.")
    effects_model: str = Field(default=None, min_length=1, max_length=120, description="Name the requested sfx/1 provider. Manual-only models require an explicit choice. Omit for automatic.")
    style: str = Field(default=None, min_length=1, max_length=240, description="Shared musical identity prepended to each music brief.")
    trim_db: float = Field(default=0., ge=-24, le=24, description="Adjust the whole stage relative to speech, in dB. Negative is quieter.")
    duck: bool = Field(default=True, description="Lower new layers while people speak.")
    process: str = Field(default=None, min_length=1, max_length=400, description=(
        "Optional formula applied to each new sound. x is audio, t is seconds. Same math as synth."))


def catalog(chat):
    if chat.project:
        if chat.project.extra.get("link") or chat.project.extra.get(LOCKED) or chat.project.extra.get("approved"):
            return {}
    elif not chat.ctx.get("chapter") or chat.ctx.get("enhance") == "book":
        return {}
    return {"arrange_audio": Operation(
        "Plan multiple music sections, ambience, synchronized sound effects or custom synthesis across the selection. "
        "Group events into named stages for separate preview, feedback and approval. Keep existing tracks intact.",
        Arrangement, prepare, label="Arrange audio", label_zh="编排音频", external=False, partition=("events", "stage"))}


def _timing(chat, step):
    t = chat.t
    if chat.project:
        project = chat.project
        start, end = 0., MAX_S
        if cid := chat.ctx.get("clip"):
            editable(project, cid)
            start, length = chat.studio.workflow.plans.store.times(project)[cid]
            end = start + length
        scene = bound = None
    else:
        bound = chapter_ops._bind(chat, step)
        if len(bound.chapters) != 1 or bound.chapters[0].n != chat.ctx["chapter"]:
            raise ProjectError.refused(t("Choose one chapter.", "请选择一章。"))
        ch, = bound.chapters
        layout = chapter_strip.layout(bound.root, ch.lines, bound.engine.pace, bound.book.get("lang"))
        indices = tuple(bound.req.span(ch.n, ch.lines))
        if not indices:
            raise ProjectError.refused(t("Choose a recorded passage.", "请选择已录制的片段。"))
        scene = score_scene.Passage(ch, layout, indices)
        project, start, end = ch.project, scene.start, scene.end
        rows = layout["lines"]
        allowed = set(indices)
    if any(track.solo for track in project.tracks):
        raise ProjectError.refused(t("Turn off Solo before arranging.", "请先关闭独奏。"))
    events = deepcopy(step["events"])
    for e in events:
        e["gain_db"] += step["trim_db"]
        at = e["start_s"]
        if line := e.get("line"):
            if not scene or line - 1 not in allowed:
                raise Preflight(t("Choose a recorded, unprotected line in this selection.", "请选择已录制且未受保护的台词。"), Issue.POSITION)
            cues.require_audio(t, ch, rows, [line - 1])
            row, clip = rows[line - 1], ch.clips[line - 1]
            if quote := e.get("quote"):
                text = ch.lines[line - 1]["text"]
                if not quote.strip() or text.casefold().count(quote.casefold().strip()) != 1:
                    raise ProjectError.refused(t("Choose a unique phrase from the indicated line.", "请从该行选择唯一的原文片段。"))
                words = scene_alignment.saved_words(clip, text, row["dur_s"])
                offset, aligned = cues.onset(text, row["dur_s"], words, quote)
                at += offset
                e["estimated"] = not aligned and offset > 0
            e.update(anchor=clip.id, offset_s=at)
            at += row["start_s"]
        elif e.get("quote"):
            raise ProjectError.refused(t("Choose the chapter line for this phrase.", "请选择这一短语所在的台词行。"))
        stop = at + e["dur_s"]
        if at < start or stop > end + 1e-6:
            raise Preflight(t("Keep events within the selected time span.", "请将声音放在所选时段内。"), Issue.DURATION)
        if scene:
            cues.require_audio(t, ch, rows, (i for i in indices if rows[i]["start_s"] < stop
                                             and rows[i]["start_s"] + rows[i]["dur_s"] > at))
        e["start_s"] = at
    return project, bound, scene, events


def prepare(chat, steps):
    step, = steps
    t, executor = chat.t, chat.studio.workflow.plans
    project, bound, scene, events = _timing(chat, step)
    program = audio_math.parse(step["process"]) if step.get("process") else None
    jobs, settings, details, notices = [], {}, [], []
    if any(e["source"] != "synth" for e in events):
        executor.refresh()
        ready = executor.ready()
    if program:
        details.append(t("Signal expression", "信号表达式") + " · " + step["process"])
    for event in events:
        role, prompt = event["source"], event["prompt"]
        if role == "synth":
            audio_math.parse(prompt)
            name = t("Local synthesis", "本机合成")
        else:
            op = "music/1" if role == "music" else "sfx/1"
            if role == "music" and step.get("style"):
                prompt = step["style"] + ". " + prompt
            args = dict(prompt=prompt, start_s=event["start_s"], dur_s=event["dur_s"])
            job = dict(op=op, args=args)
            worker, destination = model_parameters.resolve(
                executor, project, op, executor.binding(op).needs(job, project), t, ready=ready, args=args,
                name=step.get("music_model" if role == "music" else "effects_model"))
            if not worker:
                return dict(action="arrangement-setup", title=t("Choose a model for this step", "为此步骤选择模型"),
                            detail=op, links=[destination], provider_target=(op, "music_model" if role == "music" else "effects_model"),
                            details=[f"{e['start_s']:.2f} s · {e['dur_s']:g} s · {e['prompt']}" for e in events])
            job["plugin"] = worker.id
            name = worker.name
            if (worker.id, op) not in settings:
                settings[worker.id, op] = model_parameters.bind(executor, worker, op, project.id, {}, t)
                lic = worker.manifest.licence
                if lic.commercial_use == "no" or lic.outputs == "non-commercial":
                    notices.append(t(f"{name} is for non-commercial use only.", f"{name} 仅限非商业用途。"))
            jobs.append(job)
        when = ""
        if phrase := event.get("quote"):
            when = f"“{phrase}” · "
            if event["estimated"]:
                when += t("estimated · ", "估算 · ")
        details.append(f"{when}{event['start_s']:.2f} s · {event['dur_s']:g} s · {name} · {prompt}"
                       f" · {event['gain_db']:+g} dB · pan {event['pan']:g}")
    if jobs:
        executor.check(project.id, jobs)
    title = events[0].get("stage") or t("Arrange audio", "编排音频")
    description = t(f"{len(events)} new clips", f"新增 {len(events)} 个片段")
    if step["duck"]:
        description += t(" · Duck under dialogue", " · 人声时降低音量")
    warning = " ".join(notices)

    def render(cancel):
        for setting in settings.values():
            setting.check(executor, t)
        if bound:
            bound.check()
        preview.verify(executor.store, project)
        before = scene.view(bound) if scene else project
        change = _compose(executor, project, before, jobs, events, program, step["duck"], cancel, t)
        if bound:
            bound.check()
            return score_edit.Draft(bound, {scene.chapter.n: change}, bound.version, title, details, warning).offer()
        edit = preview.Edit(chat.studio, project, t)
        edit.after = change.after
        # A follow-up timeline edit (typed or general tool) extends this draft: one approval for both.
        # Its apply verifies the new clips' media through the draft's affected clips.
        edit.stackable = True
        edit.lines = [f"1. {title} · {description}"]
        edit.affected = set(change.touched)
        edit.focus_at = change.start
        audio = edit.compare(max(0., change.start - 1.))
        card = edit.offer("arrange_audio", title, description, details=details, audio=audio, warning=warning)
        execute = card["execute"]

        def apply():
            preview.verify_media(executor.store, [change.after.clip(cid).take for cid in change.touched], t)
            return execute()

        return dict(card, execute=apply)

    return dict(action="arrange_audio", title=title, detail=description, details=details, warning=warning,
                confirm=t("Render preview", "生成试听"), render=bound.guard(render) if bound else render)


def _sources(executor, project, jobs, cancel, t):
    if not jobs:
        return
    with tempfile.TemporaryDirectory(prefix="studio-layers-") as tmp:
        work = ProjectStore(Path(tmp), executor.artifacts)
        results = []
        draft, touched, _ = tasks._render(executor, project, jobs, work, cancel, t, results=results)
        if len(results) != len(jobs) or len(touched) != len(jobs) or any(len(row) != 1 for row in results):
            raise ProjectError("Expected one new clip per event.")
        for job, (cid,) in zip(jobs, results, strict=True):
            clip = draft.clip(cid)
            record = executor.artifacts.record(clip.take)
            if (cid in project.clips or record.get("origin") != "made" or record.get("op") != job["op"]
                    or record.get("inputs") or clip.payload.get("prompt") != job["args"]["prompt"]
                    or (record.get("plugin") or "").split("@")[0] != job["plugin"]):
                raise ProjectError("The generated take did not match the approved operation.")
            yield clip.take


def _wave(store, event, key, program, speech, cancel):
    samples = dsp.frames(event["dur_s"])
    if key:
        raw, rate = mixdown.read_take(store.path(key), {"end_s": event["dur_s"]})
        wave = mixdown.to_channels(mixdown.resample(raw, rate, dsp.RATE), 2)[:samples].copy()
        if not len(wave):
            raise ProjectError("The generated take was empty.")
    else:
        wave = np.zeros((samples, 2), np.float32)
        audio_math.process(audio_math.parse(event["prompt"]), wave, dsp.RATE, cancel)
    if program:
        audio_math.process(program, wave, dsp.RATE, cancel)
    wave /= max(1., float(np.max(np.abs(wave))))
    if speech:
        start = round(event["start_s"] * speech.rate)
        stop = start + round(len(wave) * speech.rate / dsp.RATE)
        blocks = list(speech.blocks(start=start, stop=stop)) if start < speech.frames else []
        if blocks:
            dialogue = mixdown.to_channels(mixdown.resample(np.concatenate(blocks), speech.rate, dsp.RATE), 2)
            if len(dialogue):
                curve = dsp.pressure(dialogue)[:len(wave)]
                wave[:len(curve)] *= (10 ** (-curve / 20))[:, None]
    if event["source"] in {"music", "ambience"}:
        dsp.fade(wave, .6, 1.5)
    else:
        dsp.fade(wave)
    return wave


def _compose(executor, project, before, jobs, events, program, duck, cancel, t):
    store = executor.store
    after = deepcopy(before)
    start = min(e["start_s"] for e in events)
    stop = max(e["start_s"] + e["dur_s"] for e in events)
    change = score_edit.Change(before, after, start, stop)
    voices = {tr.id for tr in mixdown.playing_tracks(before) if tr.kind == "dialogue" and tr.clips}
    speech = Timeline(before, store.artifacts, voices) if duck and voices else None
    lanes = {}
    sources = _sources(executor, project, jobs, cancel, t)
    for event in events:
        if cancel.is_set():
            raise ProjectError("Preview cancelled.")
        source = event["source"]
        role = source if source in {"music", "ambience"} else "effects"
        key = None if source == "synth" else next(sources)
        wave = _wave(store.artifacts, event, key, program, speech, cancel)
        record = store.artifacts.record(key) if key else {}
        args = dict(event, duck=bool(speech), training_allowed=False)
        take = store.artifacts.put_bytes(preview.wav(wave, dsp.RATE), "wav", origin="made", op="arrange_audio",
                                         inputs=[key] if key else [], licence=record.get("licence"), args=args)
        if store.artifacts.record(take).get("inputs") != ([key] if key else []):
            raise ProjectError("Cannot verify the source of this layer.")
        if role not in lanes:
            kind = "music" if role == "music" else "effects"
            lane = backing.empty(after, kind, role)
            if lane is None:
                label = {"music": t("Music", "配乐"), "ambience": t("Ambience", "环境声"), "effects": t("Effects", "音效")}
                lane = Track(after.next_track_id(), label[role], kind, extra=dict(layer=role, assistant_score=True))
                after.tracks.append(lane)
                hidden_last(after)
            lanes[role] = lane
        lane = lanes[role]
        clip = Clip(after.next_clip_id(), lane.id, "music" if role == "music" else "effect",
                    name=event["prompt"][:80], takes=[take], placement=dict(start_s=event["start_s"]),
                    pan=event["pan"], extra=dict(layer=role, training_allowed=False))
        if "anchor" in event:
            clip.placement.update(anchor=event["anchor"], offset_s=event["offset_s"])
        after.clips[clip.id] = clip
        lane.clips.append(clip.id)
        tasks._balance(store, after, clip)
        clip.gain_db += event["gain_db"]
        if not -60 <= clip.gain_db <= 24:
            raise ProjectError("The resulting clip level is out of range.")
        change.touched.append(clip.id)
        change.hits[clip.id] = [event["start_s"]]
    store.settle(after)
    return change
