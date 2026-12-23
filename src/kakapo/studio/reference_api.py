"""Shared reference selection for the timeline, voice bank and Assistant.

Resolve server-owned inputs, never paths supplied by the picker. The selection is
relative to the audible portion of a clip. A preview never commits a take.
"""
from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

import soundfile as sf
from fastapi import APIRouter, File, HTTPException, UploadFile

from kakapo import recipes
from kakapo.ops import bindings
from kakapo.project import media, mixdown
from kakapo.project.model import Project
from kakapo.project.store import ProjectStore
from kakapo.runtime import voice_reference
from kakapo.tts import banks


def _project(store, pid):
    if pid is None:
        return Project("voice", "Reference")
    if not isinstance(pid, str) or not pid:
        raise ValueError("Choose a project.")
    return store.load(pid)


def _number(value):
    if type(value) not in (int, float) or not 0 <= value <= 1e12 or not math.isfinite(value):
        raise ValueError("Enter a valid time in seconds.")
    return float(value)


def _source(store, project, source, tmp):
    artifacts = store.artifacts
    if not isinstance(source, str) or not (source in project.clips or artifacts.valid_key(source) or source.startswith("bank:")):
        raise ValueError("Choose a saved voice, uploaded recording or project clip.")
    bindings.check_voice_ref(source, project, artifacts)
    return bindings.voice_key(source, project, bindings.Context(tmp, artifacts, store))


def resolve_selection(workspace, project_id, source, start_s, end_s, original=None):
    store = ProjectStore(workspace)
    project = _project(store, project_id)
    with tempfile.TemporaryDirectory() as folder:
        key, _ = _source(store, project, source, Path(folder))
        if original is not None and key != original:
            raise ValueError("The recording changed. Review the reference again.")
        a, b = _number(start_s), _number(end_s)
        duration = sf.info(store.artifacts.path(key)).duration
        if a >= b or b > duration + .00001:
            raise ValueError("Choose a range inside the recording.")
        return bindings.cut(store.artifacts, folder, key, a, min(b, duration))


def _bank(artifacts, project, source, auto, op, limits):
    # Check the submitted bank, visibility and permission before offering alternatives.
    root = artifacts.workspace
    bindings._bank_reference(source, project, artifacts)
    bank, name, chosen = json.loads(source[5:])
    meta, built, own = banks.read_clips(root, bank)
    clips = banks.visible_clips(meta, built, own)[0][name]
    ranked = voice_reference.rank_clips(clips, op, limits)
    pin = (meta.get("standing") or {}).get(name)
    if auto:
        chosen = next((r["id"] for r in clips if r["id"] == pin), ranked[0]["id"])
    options = [{"id": r["id"], "dur": r["dur"], "emotion": r.get("emotion"), "default": r["id"] == pin}
               for r in ranked]
    return "bank:" + json.dumps([bank, name, chosen], ensure_ascii=False, separators=(",", ":")), options


def _model(executor, project, body):
    op, requested = body.get("op"), body.get("model")
    if not isinstance(op, str) or not executor.binding(op) or (requested and not isinstance(requested, str)):
        raise ValueError("Choose a model with a voice reference.")
    executor.refresh()
    needs = ["voice:clone"] if op == "speak/1" else []
    if op == "speak/1" and body.get("lang"):
        needs.append(f"lang:{body['lang']}")
    ready = executor.ready()
    choice = executor.local_proposal(op, needs, ready, project, eligible=ready, requested=requested or None)
    if not choice:
        if requested:
            raise ValueError("This model is unavailable for this voice. Check the model and language.")
        return None, {}
    plugin = choice.plugin.using(choice.variant)
    limits = voice_reference.constraints(plugin, op)
    voice = plugin.manifest.op(op).voice
    if voice:
        limits.update(needs_text=voice.needs_text, min_refs=voice.refs_min)
    return {"id": plugin.id, "name": plugin.name}, limits


def inspect_reference(executor, body):
    store = executor.store
    project = _project(store, body.get("project"))
    source, op = body.get("source"), body.get("op")
    model, limits = _model(executor, project, body)
    limits = voice_reference.guidance(limits, op)
    clips = []
    if isinstance(source, str) and source.startswith("bank:"):
        source, clips = _bank(store.artifacts, project, source, body.get("auto_clip", False), op, limits)
    with tempfile.TemporaryDirectory() as folder:
        key, text = _source(store, project, source, Path(folder))
    path = store.artifacts.path(key)
    wave = mixdown.peaks(path, 480)
    if wave["dur"] < .1:
        raise ValueError("Choose a longer voice recording.")
    selection = voice_reference.analyze(path, op, limits)
    # Do not lose the transcript for a few milliseconds of edge padding.
    fits = limits.get("min_s", 0) <= wave["dur"] <= limits.get("max_s", math.inf)
    auto_limit = limits["preview_above_s"] or math.inf
    selection["end_s"] = min(selection["end_s"], selection["start_s"] + auto_limit, wave["dur"])
    if fits and wave["dur"] <= auto_limit and (selection["reason"] == "whole_file" or (text and limits.get("needs_text") and clips)):
        selection.update(start_s=0., end_s=wave["dur"], reason="whole_file")
    elif selection["reason"] == "whole_file":
        selection["reason"] = "best_section"
    return dict(wave, source=source, key=key, text=text, clips=clips, model=model, limits=limits, auto=selection)


def _preview(executor, body):
    pid, cid = body.get("project"), body.get("clip")
    if not isinstance(pid, str) or not isinstance(cid, str):
        raise ValueError("Choose a source vocal.")
    project = executor.store.load(pid)
    project.remote = False
    clip = project.clip(cid)
    if not clip.take or body.get("take") != clip.take:
        raise ValueError("The vocal changed. Choose the source again.")
    result = recipes.plan("change-voice", project, cid, body.get("params"), executor,
                          model=body.get("model"), local_only=True)
    if not result["runnable"]:
        raise ValueError(result["problem"]["en"])
    step = result["plan"][0]
    step["plugin"] = result["preview"][0]["model"]["id"]
    base = _number(clip.trim.get("start_s") or 0)
    start = base + _number(body.get("offset", 0))
    source = executor.artifacts.path(clip.take)
    stop = min(sf.info(source).duration, clip.trim.get("end_s") or math.inf)
    if stop <= start:
        raise ValueError("Choose a preview start inside the vocal.")
    start = voice_reference.preview_start(source, start, stop, automatic=body.get("auto_offset") is True)
    end = min(stop, start + voice_reference.PREVIEW_S)
    # The executor retains the private store for the job lifetime. Its temp
    # directory is released with the job, including on failure or cancellation.
    scratch = tempfile.TemporaryDirectory(prefix="voice-audition-")
    work = ProjectStore(Path(scratch.name), executor.artifacts)
    work.scratch = scratch
    work.audition_pitch_source = source
    original = bindings.cut(executor.artifacts, scratch.name, clip.take, start, end)
    clip.takes, clip.chosen, clip.trim = [original], 0, {"start_s": 0., "end_s": None}
    clip.checks = {}
    work.save(project)
    job = executor.start(pid, [step], preview_store=work, voice_preview=True)
    return {"job": job, "original": original, "duration": end - start, "offset": start - base}


def make_router(executor):
    router = APIRouter(prefix="/api/reference")

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, sf.LibsndfileError, FileNotFoundError) as exc:
            raise HTTPException(400, str(exc)) from None

    @router.post("/upload")
    def upload(file: UploadFile = File(...)):
        name = Path(file.filename or "reference").name
        key, _ = call(media.store_media, executor.store, file.file, name, audio_only=True)
        return {"key": key, "name": name}

    @router.post("/inspect")
    def inspect(body: dict):
        return call(inspect_reference, executor, body)

    @router.post("/select")
    def select(body: dict):
        key = call(resolve_selection, executor.workspace, body.get("project"), body.get("source"),
                   body.get("start_s"), body.get("end_s"), body.get("original"))
        return {"key": key}

    @router.post("/preview")
    def preview(body: dict):
        return call(_preview, executor, body)

    return router
