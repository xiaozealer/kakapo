"""Transcript-only local operations. A request about written words must never clone a voice."""
from __future__ import annotations

import io
import tempfile
from pathlib import Path

import soundfile as sf

from kakapo import recording_review
from kakapo.project.model import ProjectError
from kakapo.reviewer import Review, content
from kakapo.runtime import protocol
from kakapo.studio.chapter_review import stamp
from kakapo.studio.language_request import LANGS, lang_code

from . import model_parameters, review, shared_translate
from .context import editable, link
from .preview import Edit, verify


def _help(t, detail):
    return dict(action="clarify", title=t("Choose the scope", "请选择处理范围"), detail=detail, links=[link(t, "inspector")])








def _worker(executor, project, op, needs, named=None):
    executor.refresh()
    ready = executor.ready()
    if isinstance(named, str) and op == "translate/1":
        ready = ready & {named}
    choice = executor.local_choice(op, needs, ready, project)
    if choice:
        plugin = choice.plugin.using(choice.variant)
        if not plugin.remote and plugin.variant.network != "run":
            return plugin
    return None


def incomplete(result):
    """Local result flags survive in data artifacts even when a recipe step says done."""
    flags = result.get("flags", [])
    return not isinstance(flags, list) or any(f in ("truncated", "cut_off", "same_language") for f in flags)


def _run(plugin, executor, op, item, cancel, t):
    try:
        result = executor.pool.run(plugin, op, [dict(item, key="preview")], should_stop=cancel.is_set)
        items = result.get("items", [])
        if (not cancel.is_set() and len(items) == 1 and items[0].get("ok") and items[0].get("key") == "preview"
                and not incomplete(items[0])):
            return items[0]
    except (protocol.WorkerError, protocol.ProtocolError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
        pass  # worker exceptions can include private paths or the input text
    raise ProjectError.refused(t("The local pass stopped or returned incomplete results. No changes were made.",
                         "本机处理已停止或返回的结果不完整，未做任何修改。"))


def _translation(result, rows, target, t):
    segments = result.get("segments")
    if not isinstance(segments, list) or len(segments) != len(rows):
        raise ProjectError.refused(t("The translation is incomplete.", "译文不完整。"))
    details, reports = [], []
    for row, translated in zip(rows, segments, strict=True):
        if (not isinstance(translated, dict) or translated.get("id") != str(row["index"])
                or not isinstance(translated.get("text"), str) or not translated["text"].strip()):
            raise ProjectError.refused(t("The translated lines do not match the transcript.", "译文与转写行不匹配。"))
        original, words = row["text"], translated["text"].strip()
        check = Review("translation", {"segment": row["index"]})
        content.translation(check, original, words)
        if len(reports) < 8:
            reports.append(dict(review.evidence(check.result(), "translation"), segment=row["index"]))
        issues = {"numbers": t("Check numbers and dates", "请核对数字和日期"), "unchanged": t("Unchanged text", "文字未变化")}
        flags = [issues.get(issue["code"], issue["message"]) for issue in check.findings]
        details.append(" · ".join([f"{row['start']:.2f}–{row['end']:.2f} s", original, words, *flags]))
    return dict(action="translation", title=t("Bilingual preview", "双语预览") + " · " + target,
                detail=t("Clip times. Original transcript and audio unchanged.", "时间相对片段起点，原转写和音频均未改动。"),
                warning=t("Check meaning and names before using these lines.", "使用前请核对语义与人名。"), details=details, evidence=reports)


def _labels(studio, project, clip, rows, turns, seconds, plugin, t, limited):
    if not isinstance(turns, list) or not turns:
        raise ProjectError.refused(t("No speaker turns were detected.", "未检测到说话人发言。"))
    active = []
    aliases = {}
    # Reserve labels outside the trim too. Extending the trim later must not
    # silently join distinct people under one speaker gain control.
    reserved = {(content.speaker_label(r.get("speaker")) or "").casefold()
                for r in (clip.checks.get("transcript") or {}).get("segments", [])}
    for turn in turns:
        if not isinstance(turn, dict):
            raise ProjectError.refused(t("Invalid speaker result.", "说话人分析结果无效。"))
        a, b = turn.get("start"), turn.get("end")
        label = content.speaker_label(turn.get("speaker"))
        if type(a) not in (float, int) or type(b) not in (float, int) or not 0 <= a < b <= seconds + .15 or not label:
            raise ProjectError.refused(t("Invalid speaker times or labels.", "发言时间或说话人标签无效。"))
        if label not in aliases:
            n = len(aliases) + 1
            while (name := t(f"Speaker {n}", f"说话人{n}")).casefold() in reserved:
                n += 1
            aliases[label] = name
            reserved.add(name.casefold())
        active.append((a, min(b, seconds), aliases[label]))
    active.sort()
    edit = Edit(studio, project, t)
    selected = edit.after.clip(clip.id).checks.get("transcript")
    changes, audio = [], []
    for row in rows:
        if row["speaker"] or not row["complete"]:
            continue
        # Do not assign words that span a hand-off or overlapping speech.
        a, b = row["start"], row["end"]
        hits = [(start, end, name) for start, end, name in active if start < b and end > a]
        if len(hits) == 1 and hits[0][0] <= a and hits[0][1] >= b:
            label = hits[0][2]
            selected["segments"][row["index"] - 1].update(speaker=label, speaker_by=plugin.id)
            if len(audio) < 2:
                data = io.BytesIO()
                with sf.SoundFile(limited) as source:
                    window = recording_review.Window(round(a * source.samplerate), min(source.frames, round(min(b, a + 5) * source.samplerate)))
                    recording_review.write(source, data, window)
                audio.append(studio.listen(f"{label} · {a:.2f} s", data.getvalue()))
            changes.append(f"{a:.2f}–{b:.2f} s · {label} · {row['text']}")
    warning = t("Estimated labels, not verified identities. Existing labels and ambiguous turns stay unchanged.",
                "标签为模型估计，未经身份确认。保留已有标签，跳过不确定的发言。")
    if not changes:
        return dict(action="speakers", title=t("Speaker turns", "说话人时间段"),
                    detail=t("Clip times only. No complete unlabelled transcript line could be assigned.",
                             "仅显示片段内的时间，未找到可标注的完整转写行。"),
                    details=[f"{a:.2f}–{b:.2f} s · {name}" for a, b, name in active], warning=warning)
    return edit.offer("speakers", t("Speaker labels", "说话人标签"),
                      t(f"Add {len(changes)} labels to the transcript. Audio stays unchanged.",
                        f"为转写新增 {len(changes)} 个标签，不更改音频。"),
                      target=clip.id, details=changes, audio=audio, warning=warning, confirm=t("Save these labels", "保存这些标签"))


def _clip(project, context, t):
    """The selected whole recording. The selection is the only target."""
    cid = context.get("clip")
    if "rangeStart" in context:
        raise ProjectError.refused(t("Select the whole recording.", "请选中整段录音。"))
    if not cid:
        raise ProjectError.refused(t("Select one recording on the timeline.", "请在时间线上选择一段录音。"))
    clip = editable(project, cid)
    if clip.status != "ok" or not clip.take:
        raise ProjectError.refused(t("Choose a finished recording.", "请选择已完成的录音。"))
    return clip


def propose(studio, project, context, t, *, operation, target=None, segment=None, director=None, specialist=False,
            draft_store=None):
    """Preview speaker labels or a written translation of the selected recording's transcript."""
    if operation not in {"diarize/1", "translate/1"}:
        raise ValueError(f"Unsupported transcript operation {operation!r}")
    translation = operation == "translate/1"
    clip = _clip(project, context, t)
    executor = studio.workflow.plans
    store = draft_store or executor.store
    path = store.recording_path(clip.take)
    before = stamp(path.parent.resolve(), path.resolve())
    try:
        with sf.SoundFile(path) as source:
            window = recording_review.Window.trimmed(source, clip.trim)
            lo, seconds = window.start / source.samplerate, (window.end - window.start) / source.samplerate
            duration = source.frames / source.samplerate
    except (OSError, RuntimeError):
        raise ProjectError.refused(t("The recording is unavailable.", "无法读取录音。")) from None
    tr = clip.checks.get("transcript") or {}
    if tr and (not isinstance(tr, dict) or tr.get("take") != clip.take or not isinstance(tr.get("segments"), list)):
        raise ProjectError.refused(t("Transcribe the current take first.", "请先转写当前录音版本。"))
    segments = tr.get("segments", [])
    rows, invalid = content.visible_segments(segments, lo, seconds, duration)
    if invalid:
        raise ProjectError.refused(t("Check the transcript timing first.", "请先检查转写时间。"))
    indices = [n for n, segment_ in enumerate(segments, 1) if segment_["end"] > lo and segment_["start"] - lo < seconds]
    for i, row in zip(indices, rows, strict=True):
        row["index"] = i
    needs = []
    if translation:
        if not rows:
            return _help(t, t("Transcribe the recording first, then ask to translate its transcript.",
                              "请先转写录音，然后再请求翻译转写稿。"))
        if not target:
            return dict(action="clarify", title=t("Choose a language", "请选择语言"),
                        detail=t("Which language should the transcript be translated into?", "请问要翻译成哪种语言？"))
        source_lang = lang_code(tr.get("lang"))
        if target == source_lang:
            return _help(t, t("The transcript is already in that language.", "转写稿已经是目标语言。"))
        if segment is not None:
            rows = [r for r in rows if r["index"] == segment]
        if not rows or any(not r["complete"] or not r["text"] for r in rows):
            return _help(t, t("Choose a complete, visible transcript segment with text.", "请选择有文字的完整可见转写句子。"))
        needs = [f"lang:{code}" for code in (source_lang, target) if code]
        op, title = "translate/1", t("Translate transcript", "翻译转写稿")
        unit = "segment" if len(rows) == 1 else "segments"
        detail = t(f"{len(rows)} {unit} into {LANGS[target][0]}. Text preview only.",
                   f"将 {len(rows)} 句转写文字翻译成{LANGS[target][1]}，仅预览文字。")
    else:
        if rows and all(row["speaker"] for row in rows):
            return dict(action="speakers", title=t("Saved speaker labels", "已有说话人标签"),
                        detail=t("The transcript already has speaker labels. No changes.", "转写已有说话人标签，未做改动。"),
                        details=[f"{r['start']:.2f}–{r['end']:.2f} s · {r['speaker']} · {r['text']}" for r in rows])
        op, title = "diarize/1", t("Identify speaker turns", "识别说话人时间段")
        detail = (t("Preview anonymous labels for the timed transcript. Listen before saving.", "预览带时间戳转写的匿名标签。保存前请试听。") if rows else
                  t("Show estimated speaker times only. Transcribe first for editable labels.", "仅显示估计的发言时间。可先转写再编辑标签。"))
    base = dict(action="translation" if translation else "speakers", title=title, scope=clip.name or clip.id)
    shared = None
    if translation and source_lang:
        shared = shared_translate.choose(executor, project, director, target, source=source_lang, specialist=specialist)
    plugin = None
    if not shared:
        plugin, setup_link = model_parameters.resolve(
            executor, project, op, needs, t, owner=specialist if isinstance(specialist, str) else None)
    if not (plugin or shared):
        return dict(**base, detail=detail, warning=t(f"No eligible local {op} model. Check Models and project policy.",
                                                    f"无可用本机 {op} 模型，请检查模型和项目策略。"),
                    links=[setup_link])

    binding = (plugin.id, plugin.variant) if plugin else None

    def unchanged(cancel):
        verify(store, project)
        if cancel.is_set() or not before or stamp(path.parent.resolve(), path.resolve()) != before:
            raise ProjectError(t("Stopped or recording changed. Try again.", "已停止或录音已更改，请重试。"))

    def render(cancel):
        unchanged(cancel)
        if not shared:
            current = _worker(executor, project, op, needs, specialist)
            if not current or (current.id, current.variant) != binding:
                raise ProjectError(t("Stopped or model changed. Request another preview.", "已停止或模型已更改，请重新请求预览。"))
        if translation:
            item = {"from": source_lang, "to": target, "segments": [{"id": str(r["index"]), "text": r["text"]} for r in rows]}
            if shared:
                state = shared_translate.remember(project, "", "")
                for seg, row in zip(item["segments"], rows, strict=True):
                    seg["dur_s"] = round(row["end"] - row["start"], 3)
                try:
                    result = shared.run(item, cancel, t)
                except shared_translate.Unusable:
                    unchanged(cancel)
                    return shared_translate.recovery(t, state, shared)
            else:
                result = _run(current, executor, op, item, cancel, t)
            answer = _translation(result, rows, target, t)
            if shared:
                answer["state"] = state
                answer["warning"] += " " + shared_translate.alternative(t)
                answer["details"].insert(0, shared.name)
        else:
            with tempfile.TemporaryDirectory() as tmp, sf.SoundFile(path) as source:
                limited = Path(tmp) / "selection.wav"
                recording_review.write(source, limited, window)
                result = _run(current, executor, op, {"audio": str(limited)}, cancel, t)
                answer = _labels(studio, project, clip, rows, result.get("turns"), seconds, current, t, limited)
        unchanged(cancel)
        if apply := answer.get("execute"):
            def save():
                unchanged(cancel)
                return apply()
            answer["execute"] = save
        return answer

    return dict(**base, detail=detail, details=[(shared or plugin).name],
                confirm=t("Run local preview", "本机预览"), render=render)
