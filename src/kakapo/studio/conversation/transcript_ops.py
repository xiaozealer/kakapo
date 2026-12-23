"""Numbered transcript edits. The host owns segment IDs, sample offsets and edit history."""
from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from pydantic import Field

from kakapo import audio_review, book_project
from kakapo.ops import bindings
from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore, _select
from kakapo.studio import transcript_edit

from . import model_parameters, preview, ranges, review, tasks
from .context import editable
from .context_pages import PageCount, detail_page
from .files import intent, media
from .files.storage import Cancelled
from .planning import Args, Operation


class Segment(Args):
    segment: int = Field(ge=1, description="One-based segment in the current transcript. Inspect the transcript to resolve references.")


class Page(Args):
    first: int = Field(default=1, ge=1, description="One-based segment to start listing from")
    count: PageCount = 20


class Cut(Segment):
    mode: Literal["remove", "restart", "pause"] = Field(
        description="Remove cuts the segment. Restart cuts its repeated opening. Pause shortens the gap before it for the same speaker.")


class Correction(Segment):
    text: str = Field(min_length=1, max_length=2000, description="Replacement caption text for review. Preserve supplied wording.")


class Performance(Segment):
    text: str = Field(default=None, min_length=1, max_length=2000, description="Quoted replacement sentence. Omit to keep the words.")
    delivery: str = Field(default=None, min_length=1, max_length=300, description="Performance direction for this segment")


def _clip(chat):
    ctx = chat.ctx
    if (not chat.project or not ctx.get("clip") or ctx.get("dirty") or "rangeStart" in ctx
            or any((chat.previous or {}).get(k) for k in ("pending", "revise", "speaker", "span", "level"))):
        return None
    try:
        clip = editable(chat.project, ctx["clip"])
    except ProjectError:
        return None
    if (clip.kind != "audio" or not clip.take or clip.status != "ok"
            or chat.project.track(clip.track) is book_project.narration_track(chat.project)
            or not isinstance(clip.checks.get("transcript"), dict) or not transcript_edit.can_cut(clip)
            or any(r.get("speaker") is not None and not isinstance(r["speaker"], str)
                   for r in clip.checks["transcript"]["segments"])):
        return None
    return clip


def catalog(chat) -> dict[str, Operation]:
    if not _clip(chat):
        return {}
    return {
        "show_transcript": Operation("Read saved transcript segments for the selected clip with numbers, times and speaker labels.", Page, _prepare, read_only=True,
                                     external=False, label_zh="查看分段转写"),
        "cut_transcript_segments": Operation("Preview cutting audio for one numbered transcript segment, its restart or its preceding pause.",
                                             Cut, _prepare, label_zh="按编号剪辑转写片段"),
        "correct_transcript": Operation("Correct a numbered transcript caption. The recorded speech stays unchanged.",
                                         Correction, _prepare, label_zh="仅更正转写文字"),
        "edit_recorded_words": Operation("Preview new audio for one numbered segment. Use quoted new words, a delivery note or both.",
                                          Performance, _prepare, label_zh="编辑分段录音"),
    }


def _describe(n, row):
    return f"{n} · {row['start']:.2f}–{row['end']:.2f} s · " + " · ".join(
        str(x) for x in (row.get("speaker"), row["text"][:2000]) if x)




def _prepare(chat, steps):
    [args] = steps
    t, clip = chat.t, _clip(chat)
    if not clip:
        raise ProjectError.refused(t("Choose an untrimmed recording with a current timed transcript.", "请选择有当前定时转写且未裁剪的录音。"))
    rows = clip.checks["transcript"]["segments"]
    n = args.get("first") or args["segment"]
    if n > len(rows):
        raise ProjectError.refused(t("That segment does not exist.", "未找到该段。"))
    store = chat.studio.workflow.plans.store
    preview.verify(store, chat.project)
    op = args["op"]
    if op == "show_transcript":
        page = detail_page(((i, _describe(i, rows[i - 1])) for i in range(n, len(rows) + 1)), args["count"])
        end = n - 1 + len(page["details"])
        return dict(action="transcript", title=t("Transcript", "转写稿"), detail=f"{n}–{end} / {len(rows)}", **page)
    row = rows[n - 1]
    if op == "cut_transcript_segments":
        labels, previous = review._speakers(rows)
        if args["mode"] == "pause" and (not previous[row["id"]] or labels[row["id"]] != labels[previous[row["id"]]]):
            raise ProjectError.refused(t("Check this gap between speakers in the transcript editor.", "请在转写编辑器检查说话人之间的停顿。"))
        return review.cut_preview(chat.studio, chat.project, clip, t, lambda _: {row["id"]: args["mode"]})
    words, delivery = args.get("text"), args.get("delivery")
    if (not words and not delivery or words == row["text"] and not delivery
            or any(not v.strip() for v in (words, delivery) if v is not None)):
        raise ProjectError.refused(t("Supply different words or a delivery direction.", "请提供不同的文字或表演指令。"))
    draft = preview.Edit(chat.studio, chat.project, t)
    transcript = draft.after.clip(clip.id).checks["transcript"]
    changed = transcript["segments"][n - 1]
    details = [_describe(n, row)]
    if words:
        changed.update(text=words)
        changed.pop("words", None)
        transcript.pop("text", None)
        transcript.pop("artifact", None)
        details.append(_describe(n, changed))
    if op == "correct_transcript":
        return draft.offer("transcript", t("Correct caption", "更正转写"), t("Only the caption changes.", "仅更正文字，录音不变。"),
                           target=clip.id, details=details)
    if delivery:
        details.append(delivery)
    if any(r is not row and r["end"] > row["start"] and r["start"] < row["end"] for r in rows):
        raise ProjectError.refused(t("Overlapping speech needs a manual selection.", "重叠语音需要手动选区。"))
    if not row["text"].strip() or row["end"] - row["start"] > bindings.EDIT_MAX_S:
        raise ProjectError.refused(t("Select a shorter passage with text.", "请选择有文字的较短片段。"))
    executor = chat.studio.workflow.plans
    plugin, destination = model_parameters.resolve(executor, chat.project, "edit_speech/1", [], t)
    if not plugin:
        return dict(action="setup", title=t("Set up a local word editor", "请设置本机录音编辑模型"),
                    links=[destination])
    step = dict(op="edit_speech/1", plugin=plugin.id, clip=clip.id,
                args={k: v for k, v in (("words", words), ("how", delivery)) if v})
    return dict(action="plan", title=t("Preview segment edit", "试听此段编辑"), details=[*details, plugin.name],
                detail=t("Only this segment is sent to the local editor.", "仅将此段交给本机编辑模型。"),
                confirm=t("Render preview", "生成试听"),
                render=lambda cancel: _render(chat, clip, n, step, draft, details, cancel))


def _fit(path, output, frames, rate, channels, t):
    """Local editors can return mono at their own sample rate. Never crop spoken samples or stretch timing."""
    with sf.SoundFile(path) as audio:
        if (audio.channels not in (1, 2) or not 8000 <= audio.samplerate <= 192000
                or abs(audio.frames / audio.samplerate - frames / rate) > min(.12, .1 * frames / rate)):
            raise ProjectError(t("The edited passage no longer fits. Try a closer reading.", "编辑后时长不符，请尝试时长更接近的读法。"))
        samples = audio.read(dtype="float32", always_2d=True)
        samples = mixdown.resample(mixdown.to_channels(samples, channels), audio.samplerate, rate)
    if len(samples) > frames and np.max(np.abs(samples[frames:])) > .001:
        raise ProjectError.refused(t("The edited passage would cut off speech. Try a shorter reading.", "将会截断语音，请尝试更简短的读法。"))
    sf.write(output, np.pad(samples[:frames], ((0, max(0, frames - len(samples))), (0, 0))), rate, subtype="FLOAT")
    check = audio_review.measure(output)
    if check.get("fault") or check.get("clipped_frames"):
        raise ProjectError.refused(t("The replacement is silent or clipped.", "替换音频为静音或存在削波。"))


def _render(chat, clip, number, step, proposed, details, cancel):
    if cancel.is_set():
        raise ProjectError(chat.t("Preview cancelled.", "试听已取消。"))
    try:
        return _preview(chat, clip, number, step, proposed, details, cancel)
    except Cancelled:
        raise ProjectError(chat.t("Preview cancelled.", "试听已取消。")) from None
    except (OSError, sf.SoundFileError):
        raise ProjectError.refused(chat.t("Unable to read or save this recording.", "无法读取或保存录音。")) from None


def _preview(chat, clip, number, step, proposed, details, cancel):
    """The worker sees only the selected passage. Never splice a changed clock into the recording."""
    t, store = chat.t, proposed.store
    cid, source = clip.id, clip.take
    draft = preview.Edit(chat.studio, chat.project, t)
    preview.verify(store, chat.project)
    preview.verify_media(store, [source], t)
    if chat.project.track(clip.track) not in mixdown.playing_tracks(chat.project):
        raise ProjectError.refused(t("Unmute the recording to compare.", "请先取消录音静音以对比。"))
    row = clip.checks["transcript"]["segments"][number - 1]
    start, end = row["start"], row["end"]
    with tempfile.TemporaryDirectory(prefix="segment-preview-") as tmp:
        work = ProjectStore(Path(tmp), store.artifacts)
        path = work.recording_path(source)
        with ranges._SequentialTake(path) as src:
            size = src.frames * src.channels * (8 if ranges._wide(src) else 4)
            if src.channels not in (1, 2) or not 8000 <= src.samplerate <= 192000 or size > media.MAX_WAV:
                raise ProjectError.refused(t("Choose a shorter mono or stereo recording.", "请选择较短的单声道或立体声录音。"))
            _, first, last = ranges._bounds(src, clip, dict(rangeStart=start, rangeEnd=end))
            excerpt = bindings.cut(store.artifacts, tmp, source, start, end)
            preview.verify_media(store, [excerpt], t)
            staged = deepcopy(chat.project)
            target = staged.clip(cid)
            target.takes, target.chosen, target.checks = [excerpt], 0, {}
            target.payload = dict(text=row["text"])
            result, _, _ = tasks._render(chat.studio.workflow.plans, chat.project, [step], work, cancel, t, staged=staged)
            processed = result.clip(cid).take
            dest = Path(tmp) / "recording.wav"
            fitted = Path(tmp) / "fitted.wav"
            _fit(work.recording_path(processed), fitted, last - first, src.samplerate, src.channels, t)
            with sf.SoundFile(fitted) as replacement:
                ranges._assemble(src, replacement, ranges.Plan("segment", intent.Edit(), ""), [(first, last)], cancel, dest)
        inputs = [source, processed]
        take = store.artifacts.put(dest, name=clip.name or "Recording", origin="made", op="segment_edit", inputs=inputs,
                                   args=dict(start=first, end=last, training_allowed=False),
                                   licence=store.artifacts.record(processed)["licence"])
        if store.artifacts.record(take).get("inputs") != inputs or take in clip.takes:
            raise ProjectError.refused(t("This take already exists. Compare takes first.", "此版本已存在，请先对比录音。"))
    edited = draft.after.clip(cid)
    transcript = deepcopy(proposed.after.clip(cid).checks["transcript"])
    transcript.pop("source_map", None)
    transcript.pop("artifact", None)
    transcript["segments"][number - 1].pop("words", None)
    transcript["segments"][number - 1]["unverified"] = True
    edited.takes.append(take)
    edited.extra["training_allowed"] = False
    _select(edited, len(edited.takes) - 1, transcript)
    at = store.times(chat.project)[cid][0] + start
    audio = draft.compare(max(0, at - 1), end - start + 2)
    return draft.offer("transcript", t("Compare performance", "对比表演"),
                       t("New take. Samples outside the segment are unchanged.", "新增录音版本。片段外的采样保持原样。"),
                       warning=t("Listen to verify the words and speaker.", "请试听核对文字和说话人。"),
                       details=details, audio=audio, target=cid)
