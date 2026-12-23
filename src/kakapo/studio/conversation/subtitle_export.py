"""Return the active recording's timed text only after approval. No URL or server filename is accepted."""
from __future__ import annotations

import html
import re

from kakapo import exports
from kakapo.project.model import ProjectError
from kakapo.studio.language_request import LANGS, lang_code
from kakapo.studio.transcript_edit import _timed

from .preview import verify, verify_media


def _stamp(ms, fmt):
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, ms = divmod(ms, 1000)
    separator = "," if fmt == "srt" else "."
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{ms:03}"


def _captions(clip, request, duration, t):
    transcript = clip.checks.get("transcript") or {}
    if (not isinstance(transcript, dict) or transcript.get("take") != clip.take or not duration
            or not isinstance(transcript.get("segments"), list) or not transcript["segments"]):
        raise ProjectError.refused(t("Transcribe the selected take with timestamps first.", "请先为选中的音频生成带时间戳的转写。"))
    language = lang_code(transcript.get("lang") or transcript.get("language"))
    if request.language and language != request.language:
        raise ProjectError.refused(t("The transcript language does not match. Export the original language or prepare a timed translation.",
                             "转写语种不匹配。请导出原文或先准备带时间戳的译文。"))
    start = clip.trim.get("start_s") or 0
    end = min(duration, clip.trim.get("end_s") or duration)
    cues = []
    previous = 0
    for row in transcript["segments"]:
        if (not isinstance(row, dict) or not _timed(row) or row["start"] < previous or row["end"] > duration
                or not isinstance(row.get("text"), str)):
            raise ProjectError.refused(t("Check the transcript for missing, overlapping or invalid timings.",
                                 "请检查转写中是否有缺失、重叠或无效的时间戳。"))
        previous = row["end"]
        if row["end"] <= start or row["start"] >= end:
            continue
        text = " ".join(row["text"].replace("\x00", "").split())
        a, b = (round((row[key] - start) * 1000) for key in ("start", "end"))
        if row["start"] < start or row["end"] > end or a >= b or not text:
            raise ProjectError.refused(t("A subtitle is empty, too short or crosses a trim. Check the clip boundaries and timing.",
                                 "字幕为空、过短或跨越裁剪边界。请检查片段边界和时间戳。"))
        times = f"{_stamp(a, request.fmt)} --> {_stamp(b, request.fmt)}"
        cues.append(f"{len(cues) + 1}\n{times}\n{html.escape(text, quote=False)}")
    if not cues:
        raise ProjectError.refused(t("No captions fall inside the clip.", "片段内没有字幕。"))
    header = "WEBVTT\n\n" if request.fmt == "vtt" else ""
    return header + "\n\n".join(cues) + "\n", len(cues), language


def propose(studio, project, request, t):
    store = studio.workflow.plans.store
    clip = project.clip(request.ids[0])
    text, count, language = _captions(clip, request, store.take_dur(clip.take), t)
    stem = exports.safe_title(re.sub(r"[^\w -]", "_", clip.name or clip.id))
    filename = f"{stem or clip.id}.{request.fmt}"
    fmt = request.fmt.upper()
    label = t(*LANGS[language][:2]) if language else t("Original language", "原文")
    detail = f"{fmt} · {label} · " + t(f"{count} cues from the start of this clip", f"{count} 条字幕，从片段起点计时")
    scope = f"{project.name} · {clip.name or clip.id} · {clip.id}"

    def prepare():
        verify(store, project)
        verify_media(store, [clip.take], t)
        return dict(action="subtitles", title=t("Subtitles ready", "字幕已准备好"), detail=detail,
                    links=[dict(target="subtitle", label=t(f"Download {fmt}", f"下载 {fmt}"), filename=filename, text=text)])

    return dict(action="subtitles", title=t("Export timed subtitles", "导出带时间戳的字幕"), detail=detail,
                scope=scope, confirm=t("Prepare subtitles", "准备字幕"), execute=prepare, effects=["export"])
