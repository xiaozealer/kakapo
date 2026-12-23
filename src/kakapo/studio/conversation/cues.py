"""Generate described sounds at places in a chapter. Nothing here knows any particular sound or story.

Each entry is a place (targets.Spot) and a short acoustic description. Studio
owns everything else: which lines can take a sound, the moment inside the
line, the local model that makes it, the level under speech, and the single
audition the user approves.
"""
from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path

from pydantic import Field

from kakapo.ops.bindings import MAX_DUR_S
from kakapo.project.model import ProjectError, Track, clip_duration
from kakapo.project.store import ProjectStore, hidden_last
from kakapo.studio import assistant_book_effect as effect
from kakapo.studio import backing, chapter_strip, scene_alignment
from kakapo.studio.assistant_book_edit import Bound
from kakapo.studio.book_scope import Scope
from kakapo.studio.narration import TakeChanged

from . import model_parameters, tasks
from .context import link
from .context_pages import MAX_PAGES, RECORDS_PER_PAGE
from .feedback import Issue, Preflight, RecordLimits
from .planning import Args, StepFailure
from .score_edit import Change, Draft, listening_view
from .targets import Spot, locate, onset

# A merged chapter collection must fit every page the reader can deliver.
MAX_CUES = RECORDS_PER_PAGE * MAX_PAGES
DEFAULT_SECONDS = 3.


class Cue(Spot):
    dur_s: float = Field(default=None, gt=0, le=MAX_DUR_S, description=(
        "Optional seconds from the quoted words. Omit to fit a short accent automatically. "
        "The event must end inside the editable selection."))
    sound: str = Field(min_length=3, max_length=120, pattern=r"^[^\x00-\x1f/\\{}<>\"“”「」]+$", description=(
        "Use plain words without quotation marks, slashes or markup. "
        "Describe one audible event, in any language a local sound model reads. Include its source and sound, without speech or music."))


class Cues(Args):
    model: str = Field(default=None, min_length=1, max_length=120, description=(
        "Local sfx/1 provider for the whole list. Name the requested provider, including manual-only models."))
    cues: list[Cue] = Field(min_length=1, max_length=MAX_CUES, description=(
        f"List up to {MAX_CUES} events in reading order. Omit lines with no audible event."))


def require_audio(t, chapter, rows, indices):
    """Report the actual missing inputs separately from immutable passages on the saved clock."""
    missing, protected = [], []
    for i in indices:
        if chapter.locked(i):
            protected.append(i + 1)
        elif not rows[i]["audio"]:
            missing.append(i + 1)
    if missing or protected:
        reasons = []
        if missing:
            reasons.append(t("Some lines have no recorded audio. Recording them can change timing.",
                             "部分台词尚未录制，录制后时间可能变化。"))
        if protected:
            reasons.append(t("Protected lines cannot be edited.", "不能修改受保护的台词。"))
        raise ProjectError.refused(" ".join(reasons), code="unavailable_material",
                                   missing_lines=missing[:64], missing_count=len(missing),
                                   protected_lines=protected[:64], protected_count=len(protected))


def _windows(chapter, rows, allowed):
    """End of each uninterrupted recording in the selection, on the chapter clock."""
    ends = {}
    for i in reversed(range(len(rows))):
        row = rows[i]
        if i in allowed and row["audio"] and not chapter.locked(i):
            ends[i] = ends.get(i + 1, row["start_s"] + row["dur_s"])
    return ends


def _fit(clip, work, seconds):
    """A worker can pad a take. Limit playback non-destructively, keeping the source intact."""
    length = clip_duration(clip, work.take_dur(clip.take))
    if length <= 0:
        raise ProjectError("The generated sound is empty.")
    if length > seconds:
        start = clip.trim.get("start_s") or 0.
        clip.trim.update(end_s=start + seconds, fade_out_s=min(.03, seconds / 8))
    return min(length, seconds)


def propose(studio, ctx, previous, choice):
    request = Scope.of(ctx, "score", previous)
    t = request.say
    chosen = choice["cues"]
    try:
        bound = Bound(studio, request)
        if len(bound.chapters) != 1:
            request.ask("Open one chapter to place sounds.", "请打开一个章节以放置声音。")
        ch, = bound.chapters
        lay = chapter_strip.layout(bound.root, ch.lines, bound.engine.pace, bound.book.get("lang"))
        allowed = set(request.span(ch.n, ch.lines))
        spots, skipped, limits = [], 0, {}
        ends = _windows(ch, lay["lines"], allowed)

        for index, cue in enumerate(chosen):
            i = locate(ch.lines, cue)
            if not 0 <= i < len(ch.lines):
                raise Preflight(t(f"This chapter has {len(ch.lines)} lines.", f"本章共有 {len(ch.lines)} 行。"),
                                Issue.POSITION, field="cues", index=index, properties=("line", "quote"))
            # Resolve the quote first, then enforce the original selection on the actual anchor.
            if i not in allowed:
                request.ask("Keep every sound within the selected lines.", "请将所有音效限定在选中的台词范围内。")
            row = lay["lines"][i]
            if i not in ends:
                skipped += 1
                continue
            text = ch.lines[i]["text"]
            words = scene_alignment.saved_words(ch.clips[i], text, row["dur_s"])
            offset, aligned = onset(text, row["dur_s"], words, cue["quote"])
            offset = round(offset, 6)
            start = round(row["start_s"] + offset, 6)
            available = round(ends[i] - start, 6)
            if available * lay["sample_rate"] < 1:
                request.ask("Choose a point inside the recording.", "请在录音范围内选择音效位置。")
            seconds = cue.get("dur_s", min(DEFAULT_SECONDS, available))
            if seconds * lay["sample_rate"] < 1:
                raise ProjectError.refused(t(f"The sound on line {i + 1} must cover at least one sample.",
                                             f"第 {i + 1} 行的音效长度不能少于一个采样点。"), code="duration")
            if seconds > available:
                limits[index] = (i + 1, available)
            spots.append(dict(index=i, sound=cue["sound"].strip(), offset=offset, aligned=aligned,
                              start=start, dur_s=seconds))
        if limits:
            # Return all timing problems together. Keep draft text on the server.
            rows = [t(f"line {line} · up to {limit:.9g} s", f"第 {line} 行 · 最长 {limit:.9g} 秒")
                    for line, limit in list(limits.values())[:RECORDS_PER_PAGE]]
            if len(limits) > len(rows):
                rows.append(t(f"and {len(limits) - len(rows)} more", f"另有 {len(limits) - len(rows)} 项"))
            note = t("Shorten the sounds to fit the available time", "请将音效缩短至可用时长以内") + " · " + ", ".join(rows)
            # Every overrun goes back to the model with its limit. Durations are typed arguments.
            raise Preflight(note, Issue.DURATION, field="cues",
                            records=RecordLimits("dur_s", limits))
        if not spots:
            request.ask("Record or unlock those lines first.", "请先录制或解锁这些台词。")
        spots.sort(key=lambda s: s["start"])

        def describe(items):
            first, last = items[0]["index"] + 1, items[-1]["index"] + 1
            span = (t(f"Chapter {ch.n} · line {first}", f"第 {ch.n} 章 · 第 {first} 行") if first == last else
                    t(f"Chapter {ch.n} · lines {first}–{last}", f"第 {ch.n} 章 · 第 {first}–{last} 行"))
            count = t("1 sound" if len(items) == 1 else f"{len(items)} sounds", f"{len(items)} 个声音")
            rows = []
            for spot in items:
                number, seconds = spot["index"] + 1, spot["dur_s"]
                at = spot["start"]
                timing = t(f"at {at:.3f} s · {seconds:g} s", f"{at:.3f} 秒开始 · {seconds:g} 秒")
                rows.append(t(f"line {number}", f"第 {number} 行") + " · " + spot["sound"] + " · " + timing)
            return f"{span} · {count}", rows

        scope, details = describe(spots)
        warning = t(f"Skipped unrecorded or protected lines ({skipped}).", f"已跳过未录制或受保护的台词（{skipped} 处）。") if skipped else ""

        executor = bound.workflow.plans

        def setup(destination=None):
            return effect._setup(bound, scope, {}, destination, planned=details, warning=warning)

        if not getattr(executor, "registry", None) or not hasattr(executor, "choice"):
            return setup()
        executor.refresh()
        ready = executor.ready()
        jobs, providers, settings = [], {}, {}
        overrides = model_parameters.options(choice)
        notices = [warning] if warning else []
        for spot in spots:
            args = dict(prompt=spot["sound"], start_s=spot["start"], dur_s=spot["dur_s"])
            step = dict(op="sfx/1", args=args)
            op = step["op"]
            worker, destination = model_parameters.resolve(
                executor, ch.project, op, executor.binding(op).needs(step, ch.project), t, ready=ready, args=args,
                name=choice.get("model"), overrides=overrides)
            if not worker:
                return setup(destination)
            step["plugin"] = worker.id
            if worker.id not in settings:
                settings[worker.id] = model_parameters.bind(executor, worker, op, ch.project.id, overrides, t)
                licence = worker.manifest.licence
                if licence.commercial_use == "no" or licence.outputs == "non-commercial":
                    notices.append(t(f"{worker.name} is for non-commercial use only.", f"{worker.name} 仅限非商业用途。"))
            if settings[worker.id].overrides:
                step["options"] = settings[worker.id].overrides
            executor.check(ch.project.id, [step])
            if worker.id not in providers:
                providers[worker.id] = effect._local(executor, ch.project, step)
            if not providers[worker.id]:
                return setup()
            jobs.append((spot, [step], providers[worker.id]))
        warning = " ".join(notices)
        name = " · ".join(item.plugin.name + (" · " + item.summary() if item.values else "") for item in settings.values())

        def render(cancel):
            def stop():
                if cancel.is_set():
                    raise ValueError(t("Cancelled. No chapter was changed.", "已取消，未改动任何章节。"))

            stop()
            bound.check()
            for item in settings.values():
                item.check(executor, t)
            before = chapter_strip.narrate(bound.store, bound.bid, ch.n, ch.lines, lay, bound.engine.pace, persist=False)
            if not before:
                raise TakeChanged
            before = listening_view(before, lay)
            after = deepcopy(before)
            track = backing.empty(after, "effects", "effects")
            if track is None:
                track = Track(after.next_track_id(), t("Sound effects", "音效"), "effects",
                              extra={"layer": "effects", "assistant_score": True})
                after.tracks.append(track)
                hidden_last(after)
            change = Change(before, after, jobs[0][0]["start"], max(s["start"] + s["dur_s"] for s in spots))
            rendered, failed = [], []
            first_error = None
            with tempfile.TemporaryDirectory(prefix="kakapo-cues-") as tmp:
                for k, (spot, plan, model) in enumerate(jobs):
                    stop()
                    work = ProjectStore(Path(tmp) / str(k), executor.artifacts)
                    try:
                        _, made = effect._generate(bound, ch, work, plan, model, cancel)
                        clip = deepcopy(made)
                        spot = dict(spot, dur_s=_fit(clip, work, spot["dur_s"]))
                    except ProjectError as exc:
                        stop()
                        if first_error is None and isinstance(exc, StepFailure) and exc.problem:
                            first_error = exc
                        failed.append(str(spot["index"] + 1))
                        continue
                    clip.id, clip.track = after.next_clip_id(), track.id
                    clip.name = spot["sound"][:80]
                    clip.extra.update(training_allowed=False, layer="effects")
                    clip.placement = dict(start_s=spot["start"], anchor=ch.clips[spot["index"]].id, offset_s=spot["offset"])
                    after.clips[clip.id] = clip
                    track.clips.append(clip.id)
                    tasks._balance(work, after, clip)
                    rendered.append(spot)
                    change.touched.append(clip.id)
                    change.hits[clip.id] = [spot["start"]]
            stop()
            if not change.touched:
                if first_error:
                    raise first_error
                return bound.result(t("Preview failed", "预览失败"),
                                    t("Nothing changed. Check the local sound effects model.", "没有改动。请检查本地音效模型。"),
                                    links=[link(t, "models")])
            change.start, change.end = rendered[0]["start"], max(s["start"] + s["dur_s"] for s in rendered)
            actual, placed = describe(rendered)
            rows = [name, *placed, t("Each sound is placed at its line and levelled under the recorded speech. Check timing by ear.",
                                      "每个声音放在对应台词处，并已压低到人声之下。请试听时机。")]
            notes = [warning] if warning else []
            if failed:
                if first_error:
                    notes.append(str(first_error))
                lines = ", ".join(failed)
                notes.append(t(f"Could not generate sound on lines {lines}.", f"未能生成第 {lines} 行的音效。"))
            if lay["estimated"]:
                notes.append(t("Unrecorded lines stay silent in this preview.", "试听时未录制的台词保持静音。"))
            return Draft(bound, {ch.n: change}, bound.version, actual, rows, " ".join(notes)).offer()

        return bound.result(t("Preview sound effects", "预览音效"), scope,
                            details=[name, *details, t("Existing takes and layers stay in place.", "现有录音和音层保持不变。")],
                            warning=warning, confirm=t("Render preview", "生成试听"),
                            render=lambda cancel: bound.guard(lambda: render(cancel))())
    except TakeChanged:
        request.ask("The chapter changed. Reopen it for a fresh preview.", "章节已变更，请重新打开以获取预览。")
