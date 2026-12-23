"""Audio-only copies. Never create a project or revise a take while exporting."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from copy import copy, deepcopy
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

import soundfile as sf
from fastapi.responses import JSONResponse

from kakapo import exports
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.runtime import policy

from . import review as checks
from .context import link
from .files import intent, media, storage
from .files.jobs import Item
from .preview import verify, wav


def _clip(project, cid):
    """Keep the chosen take, trims, gain, pan and fades. Remove all other audio and leading timeline space."""
    view = copy(project)
    clip = deepcopy(project.clip(cid))
    track = deepcopy(project.track(clip.track))
    view.tracks, view.clips = [track], {cid: clip}
    track.clips, track.layout, track.mute, track.solo = [cid], "anchored", False, False
    clip.placement = dict(start_s=0.)
    view.name = f"{clip.name or cid} · {project.name}"
    return view


def _source(store, project, cid, folder):
    clip = project.clip(cid)
    if not (clip.gain_db or clip.pan or project.track(clip.track).gain_db or clip.trim.get("start_s")
            or clip.trim.get("end_s") is not None or clip.trim.get("fade_out_s")):
        # No edit to bake in. Stream the original recording at its own sample rate.
        return store.recording_path(clip.take)
    path = folder / "clip.wav"
    mixdown.export(_clip(project, cid), store.artifacts, path, fmt="wav", mark=False)
    return path


def _preview(item, name, count, t):
    # Leave room in the 64 MiB local audition cache for every before/after pair.
    rate = max(item.rate, sf.info(item.before).samplerate)
    length = min(media.EXCERPT, (48 * 1024**2) // (4 * count * rate * item.channels))
    lines = list(item.review)
    auditions = []
    limited = sf.info(item.after).duration > length
    if limited and length < media.EXCERPT:
        lines = [s for s in lines if not s.startswith(("Preview · first ", "试听前 "))]
        lines.append(t(f"Audition the first {length} seconds. The export includes the whole clip.",
                       f"试听前 {length} 秒，导出完整片段。"))
    for path, label in [(item.before, t("Before", "原音")), (item.after, t("After", "处理后"))]:
        with sf.SoundFile(path) as audio:
            samples = audio.read(length * audio.samplerate, dtype="float32")
            auditions.append((name + " · " + label, wav(samples, audio.samplerate)))
    return name + " · " + " · ".join(lines), auditions


def _checked_source(store, clip, t):
    try:
        path = store.recording_path(clip.take)
        if sha256_file(path) == clip.take:
            return
    except (OSError, KeyError):
        pass
    raise ProjectError(t("A recording changed or disappeared. Check the source and preview again.",
                         "录音已更改或缺失，请检查原始文件并重新预览。"))


def _publish(root, prepared, t):
    """Publish complete pairs without replacing another export or its attribution, including a concurrent save."""
    folder = root / exports.KEPT
    if folder.resolve() != folder:
        raise ProjectError.refused(t("Check the Studio exports folder.", "请检查工作室导出文件夹。"))
    folder.mkdir(parents=True, exist_ok=True)
    audio, created = [], []
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        try:
            for number, (path, title, summary) in enumerate(prepared):
                staged = Path(temp) / str(number)
                shutil.copyfile(path, staged)
                side = staged.with_suffix(".json")
                stem = (exports.safe_title(title) or "Audio").encode()[:190].decode(errors="ignore")
                for i in range(1, 10001):
                    suffix = f" ({i})" if i > 1 else ""
                    dest = folder / f"{stem}{suffix}{path.suffix}"
                    licence = dest.with_name(dest.name + exports.SIDE)
                    if os.path.lexists(dest) or os.path.lexists(licence):
                        continue
                    side.write_text(json.dumps(dict(summary, file=dest.name), ensure_ascii=False, indent=2), encoding="utf-8")
                    try:
                        os.link(side, licence)
                    except FileExistsError:
                        continue
                    created.append((side, licence))
                    os.link(staged, dest)
                    created.append((staged, dest))
                    audio.append(dict(label=dest.name, url="/audio?path=" + quote(dest.relative_to(root).as_posix())))
                    break
                else:
                    raise ProjectError.refused(t("No available export name.", "没有可用的导出文件名。"))
        except Exception:
            for source, dest in reversed(created):
                if dest.exists() and source.samefile(dest):
                    dest.unlink()
            raise
    return audio


def _provenance(executor, project, cid, plugins, t):
    view = _clip(project, cid)
    report = policy.check_project(view, executor.artifacts, plugins=plugins)
    if not report["ok"]:
        raise ProjectError(t(report["message"]["en"], report["message"]["zh"]))
    summary = policy.summary(view, executor.artifacts, plugins=plugins)
    if (summary["models"] or not summary["sources"] or any(s["origin"] != "imported" for s in summary["sources"])
            or executor.artifacts.record(project.clip(cid).take)["origin"] != "imported"):
        raise ProjectError.refused(t("Choose imported recordings for cleanup. Generated takes need their original export attribution.",
                             "清理操作仅适用于导入的录音。生成音频需保留原始导出标记。"))
    return dict(summary, name=project.name)


def propose(studio, project, request, context, t, export_mix):
    executor = studio.workflow.plans
    store = executor.store
    root = Path(studio.workflow.engine.root).resolve()
    ids, fmt, edit = request.ids, request.fmt, request.edit
    lang = context.get("lang", "en")
    settings = edit.summary(lang) if edit else fmt.upper()
    if request.channels:
        settings += " · " + (t("Mono", "单声道") if request.channels == 1 else t("Stereo", "立体声"))
    names = [f"{cid} · {project.clip(cid).name or cid}" for cid in ids]
    if not ids:
        scope = project.name
        detail = t("Current mix", "当前混音") + " · " + settings
    elif len(ids) == 1:
        scope = f"{project.name} · {names[0]}"
        detail = t("Clip only", "仅导出片段") + " · " + settings
    else:
        scope = project.name
        detail = t(f"{len(ids)} separate copies", f"分别导出 {len(ids)} 份副本") + " · " + settings

    def check():
        executor.refresh()
        verify(store, project)
        sources = ids or (cid for track in mixdown.playing_tracks(project) for cid in track.clips if project.clip(cid).take)
        for cid in sources:
            _checked_source(store, project.clip(cid), t)
        return executor.registry.plugins()

    def saved(audio):
        return dict(action="export", title=t("Exported", "已导出"), detail=detail, refresh="exports",
                    audio=audio, links=[link(t, "exports")])

    def write():
        plugins = check()
        prepared = []
        with tempfile.TemporaryDirectory() as directory:
            for cid in ids or [None]:
                view = _clip(project, cid) if cid else project
                options = {"channels": request.channels} if request.channels else {}
                result = export_mix(Path(directory), view, executor.artifacts, plugins, fmt, **options)
                if isinstance(result, JSONResponse):
                    raise ProjectError(json.loads(result.body)["detail"])
                if "path" not in result:
                    return saved([dict(label=detail, url=result["url"])])
                path = Path(directory) / result["path"]
                prepared.append((path, path.stem, dict(result["licence"], name=project.name)))
            with store.lock:
                verify(store, project)
                return saved(_publish(root, prepared, t))

    def render(stop):
        # Keep only encoded copies until the one-use approval is consumed, superseded or expires.
        cache = tempfile.TemporaryDirectory()
        prepared, auditions, reviews, reports = [], [], [], []
        try:
            plugins = check()
            for cid, name in zip(ids, names, strict=True):
                storage.checkpoint(stop)
                _provenance(executor, project, cid, plugins, t)
                with tempfile.TemporaryDirectory() as directory:
                    source = _source(store, project, cid, Path(directory))
                    item = Item(source, storage.stamp(source), id=cid)
                    result = media.render(item, Path(directory), edit, lang, stop)
                    review, pair = _preview(result, name, len(ids), t)
                    reviews.append(review)
                    reports.append(checks.evidence(result.report, result.report["workflow"]))
                    auditions.extend(pair)
                    result.check()
                    path = Path(cache.name) / f"{len(prepared)}.{fmt}"
                    result.output.replace(path)
                    prepared.append((path, storage.stamp(path)))
            storage.checkpoint(stop)
            verify(store, project)
        except (intent.Problem, storage.Cancelled) as exc:
            cache.cleanup()
            raise ProjectError(exc.in_language(lang) if isinstance(exc, intent.Problem) else t("Preview cancelled.", "已取消预览。")) from None
        except Exception:
            cache.cleanup()
            raise

        def save():
            with cache:
                plugins = check()
                copies = []
                for cid, (path, snapshot) in zip(ids, prepared, strict=True):
                    if not snapshot or storage.stamp(path) != snapshot:
                        raise ProjectError(t("Preview changed. Ask for a new preview.", "预览已更改，请重新预览。"))
                    summary = _provenance(executor, project, cid, plugins, t)
                    summary["processing"] = dict(**asdict(edit), training_allowed=False)
                    title = f"{project.clip(cid).name or cid} · {project.name} {time.strftime('%Y-%m-%d')}"
                    copies.append((path, title, summary))
                with store.lock:
                    verify(store, project)
                    return saved(_publish(root, copies, t))

        return dict(action="export", title=t("Review the copies", "试听副本"), detail=detail, details=reviews,
                    evidence=reports, audio=[studio.listen(label, data) for label, data in auditions],
                    confirm=t("Save to Exports", "保存到导出库"), execute=save, effects=["export"])

    card = dict(action="export", title=t("Export audio", "导出音频"), scope=scope, detail=detail, details=names)
    if not edit:
        return dict(card, confirm=t("Export", "导出"), execute=write, effects=["export"])
    # Two previews per recording plus the turn and its actions must all fit the process-local cache.
    if len(ids) > 32:
        raise ProjectError.refused(t("Preview up to 32 recordings at a time, or use Finder for a larger batch.",
                             "每次可预览最多 32 段录音。更大的批次请使用访达。"))
    if any(executor.artifacts.record(project.clip(cid).take).get("origin") != "imported" for cid in ids):
        raise ProjectError.refused(t("Choose imported recordings for cleanup.", "清理操作仅适用于导入的录音。"))
    return dict(card, confirm=t("Preview copies", "预览副本"), render=render)
