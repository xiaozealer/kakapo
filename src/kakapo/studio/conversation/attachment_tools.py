"""Read-only tools for the ordered local references on one assistant turn.

A ref is an ordinal in a sealed set. The model never receives a file path,
upload handle or a derived capability to edit a source.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import numpy as np
import soundfile as sf
from pydantic import Field

from kakapo import cancellation
from kakapo.project.model import ProjectError
from kakapo.reviewer import Review, listener
from kakapo.runtime import select

from . import reference, transcripts
from .attachments import MAX_REFERENCES
from .planning import Args, Operation


def manifest(items):
    rows = []
    for key, item in items.items():
        row = dict(reference=key, kind=item.kind, name=reference.evidence_text(item.name, 100) or key)
        if item.duration_s:
            row["duration_s"] = round(item.duration_s, 3)
        if item.kind == "text":
            row["characters"] = len(item.text)
        if item.kind == "voice":
            row["permission_recorded"] = item.basis != "unknown"
        if getattr(item, "selected_source", None):
            row["target_voice"] = True
        rows.append(row)
    return rows


class Inspect(Args):
    references: list[str] = Field(default=None, min_length=1, max_length=MAX_REFERENCES,
                                  description="Attached labels in order, e.g. ref1 and ref2. Omit for all.")
    mode: Literal["compare", "read", "transcribe", "listen"] = Field(default="compare", description=(
        "compare measures audio levels and shows text. read pages through attached text. "
        "transcribe recognizes speech. listen asks the local Reviewer about background audio and performance."))
    start_s: float = Field(default=0, ge=0, le=86400, description="Audio window start in seconds.")
    duration_s: float = Field(default=30, gt=0, le=30, description="Seconds of each recording to inspect.")
    offset: int = Field(default=0, ge=0, le=2097152, description="Character offset in attached text. Use next_offset with the same references to continue.")
    script: str = Field(default=None, max_length=12, description="Optional text reference for delivery and wording checks.")
    direction: str = Field(default=None, max_length=470, description="Requested performance to check against the script.")
    lang: str = Field(default=None, pattern=r"^[a-z]{2,3}$", description="Spoken language for transcription if known.")


def catalog(chat):
    if not getattr(chat, "attachments", None):
        return {}
    return {"inspect_attachments": Operation(
        "Read, listen to or compare attached files, pinned clips, lines and voice samples. "
        "Use this to obtain evidence before editing. Video uses its audio track. "
        "Listen and transcribe accept up to four recordings per call.",
        Inspect, inspect, label="Inspect attachments", label_zh="查看附件", read_only=True, independent_read=True, external=False)}


def _levels(samples):
    def db(value):
        return f"{20 * np.log10(value):.1f}" if value else "−∞"

    peak = np.max(np.abs(samples))
    rms = np.sqrt(np.mean(np.square(samples), dtype=np.float64))
    return f"RMS {db(rms)} dBFS · peak {db(peak)} dBFS"


@contextmanager
def _window(item, step):
    with sf.SoundFile(item.path) as audio:
        sr = audio.samplerate
        start = round(step.get("start_s", 0) * sr)
        if start >= len(audio):
            raise ProjectError("Outside recording")
        audio.seek(start)
        samples = audio.read(max(1, round(step.get("duration_s", 30) * sr)), dtype="float32")
    if not len(samples) or not np.isfinite(samples).all():
        raise ProjectError("Unreadable recording")
    times = f"{start/sr:.2f}–{(start + len(samples))/sr:.2f} s"
    if step.get("mode") in ("listen", "transcribe"):
        with TemporaryDirectory(prefix="studio-excerpt-") as folder:
            wav = Path(folder) / "excerpt.wav"
            sf.write(wav, samples, sr, subtype="FLOAT")
            yield times, samples, wav
    else:
        yield times, samples, None


def _listen(chat, path, script, direction):
    report = Review("voiceover", {}).result()
    listener.attach(report, chat.model.project, path, script=script, direction=direction, background=True)
    return listener.summary(report, chat.t) or chat.t(
        "Listening unavailable for this excerpt, model or project.", "当前片段、模型或项目无法进行听评。")


def _transcribe(chat, path, language):
    executor = chat.studio.workflow.plans
    op = "transcribe/1"
    needs = [f"lang:{language}" if language else select.DETECT]
    plugin = transcripts._worker(executor, chat.model.project, op, needs)
    if plugin is None:
        return chat.t("No compatible local transcription model.", "没有可用的本地转写模型。")
    result = transcripts._run(plugin, executor, op, dict(audio=str(path), lang=language, words=False, speakers=False),
                              _Stop(), chat.t)
    text = result.get("text") or " ".join(r.get("text", "") for r in result.get("segments") or [] if isinstance(r, dict))
    return reference.evidence_text(text, 1700) or chat.t("No transcript available.", "暂无转写结果。")


class _Stop:
    is_set = staticmethod(cancellation.stopped)


def _audio(chat, item, step, script):
    mode = step.get("mode")
    with _window(item, step) as (times, samples, path):
        if mode == "listen":
            result = _listen(chat, path, script or item.text, step.get("direction"))
        elif mode == "transcribe":
            result = _transcribe(chat, path, step.get("lang"))
        else:
            result = _levels(samples)
    return f"{times} · {result}"


def inspect(chat, steps):
    step, = steps
    items, t = chat.attachments, chat.t
    keys = step.get("references") or list(items)
    script = items.get(step.get("script"))
    if len(set(keys)) != len(keys) or set(keys) - items.keys():
        raise ProjectError.refused(t("Select distinct attached references.", "请指定不同的附件。"))
    if step.get("script") and (not script or script.kind != "text" or len(script.text) > 660):
        raise ProjectError.refused(t("Use a text reference of up to 660 characters.", "请选择不超过 660 字的文本附件。"))
    mode = step.get("mode", "compare")
    if mode in ("listen", "transcribe") and sum(items[k].kind != "text" for k in keys) > 4:
        raise ProjectError.refused(t("Choose up to four recordings per check.", "每次最多检查四段录音。"))
    rows = []
    # Split space evenly. Offsets count original characters, before display
    # whitespace normalization, so the next read cannot skip or repeat words.
    per_ref = 16 // len(keys)
    width = 164
    next_offset = None
    for key in keys:
        cancellation.checkpoint()
        item = items[key]
        if item.kind == "text" or mode == "read":
            offset = step.get("offset", 0)
            stop = offset + per_ref * width
            body = item.text[offset:stop]
            if stop < len(item.text):
                next_offset = stop
            result = reference.evidence_text(body, len(body)) or t("No text at this offset.", "此处没有可读文字。")
        else:
            try:
                result = _audio(chat, item, step, script.text if script else None)
            except (ValueError, RuntimeError, OSError, KeyError):
                result = t("Excerpt unavailable. Check the time and model.", "无法检查此片段，请确认时间和模型。")
        for i in range(0, min(per_ref * width, len(result)), width):
            rows.append(f"{key} · {result[i:i + width]}")
    cancellation.checkpoint()
    title = dict(compare=t("Attachment comparison", "附件对比"), read=t("Attached text", "附件文本"),
                 listen=t("Listening review", "听评"), transcribe=t("Transcription", "转写"))[mode]
    return dict(action="inspect_attachments", title=title, detail=t(
        "Only the indicated excerpts were checked. Listening results are advisory.",
        "仅检查所示片段，听评结果仅供参考。"), details=rows, next_offset=next_offset)
