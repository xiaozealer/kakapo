"""Private assistant references. Pin the selected bytes without adding them to a project.

The app owns one registry. A reference is a random handle to a detached snapshot,
not a pathname, project ID or grant to change the source. Every use checks the
snapshot. Saved-voice consent is a live constraint even after pinning.

A selection from the voice reference picker is pinned the same way: its source
(a saved voice's clip, a project clip or an upload) is checked as attaching it
directly would be, and the trimmed audio is the artifact the picker made.
"""
from __future__ import annotations

import json
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from kakapo import config
from kakapo.project.artifacts import ArtifactStore, sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import hidden
from kakapo.runtime import policy
from kakapo.tts import banks

from . import ranges
from .files import intent, media, storage

_MIB = 1024**2
MAX_REFERENCES = 64
MAX_UPLOAD = 256 * _MIB
MAX_TEXT = 2 * _MIB
MAX_AUDIO = 512 * _MIB
MAX_TOTAL = 2 * 1024 * _MIB
IDLE_SECONDS = 2 * 60 * 60
TEXT = {"txt", "md", "srt", "vtt"}
STALE = "This attachment changed or expired. Attach it again."


def _name(value):
    simple = value.replace("\\", "/").rsplit("/", 1)[-1]
    clean = "".join(c for c in simple if c.isprintable()).strip()
    return clean[:160] or "Attachment"


class Clip(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    project: str = Field(pattern=r"^p-[0-9a-z]{4,32}$")
    clip: str = Field(min_length=1, max_length=100)
    rangeStart: float | None = Field(None, ge=0, le=86400)
    rangeEnd: float | None = Field(None, gt=0, le=86400)

    @model_validator(mode="after")
    def complete(self):
        if self.rangeStart is not None or self.rangeEnd is not None:
            if self.rangeStart is None or self.rangeEnd is None or self.rangeStart >= self.rangeEnd:
                raise ValueError("Select a valid range in one clip.")
        return self


class Voice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    voice: str = Field(min_length=1, max_length=200)


class Selection(BaseModel):
    """A range the voice reference picker trimmed: its artifact (key) and where it came from (source): a saved voice's
    clip as "bank:" + JSON [bank, voice, clip id], a project's clip id, or the artifact key of an upload."""
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    key: str = Field(pattern="^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=200)
    transcript: str = Field(default="", max_length=10000)
    source: str = Field(min_length=1, max_length=1000)
    project: str | None = Field(None, pattern=r"^p-[0-9a-z]{4,32}$")
    start_s: float = Field(ge=0, le=86400)
    end_s: float = Field(gt=0, le=86400)

    @model_validator(mode="after")
    def ordered(self):
        if self.start_s >= self.end_s:
            raise ValueError("Select a valid range.")
        return self


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    book: str = Field(pattern="^[a-f0-9]{12}$")
    chapter: int = Field(ge=1)
    line: int = Field(ge=1)


@dataclass(frozen=True)
class Attachment:
    id: str
    name: str
    kind: str
    path: Path
    size: int
    digest: str
    duration_s: float | None = None
    text: str = ""
    basis: str = "unknown"
    voice: str | None = None
    bank: str | None = None
    ref_id: str | None = None
    ref_digest: str | None = None
    source_take: str | None = None
    source_start_s: float | None = None
    source_end_s: float | None = None
    selected_source: str | None = None  # only the reference picker can bind an upload as a target voice
    selected_project: str | None = None
    transcript: str = ""

    def public(self):
        data = dict(id=self.id, name=self.name, kind=self.kind, size=self.size)
        if self.duration_s is not None:
            data["duration_s"] = self.duration_s
        if self.kind == "voice":
            data["basis"] = self.basis
        return data


def _finish(folder, path, name, kind, **details):
    duration = None
    size = path.stat().st_size
    if kind != "text":
        info = sf.info(path)
        if size > MAX_AUDIO or not info.frames or info.channels not in (1, 2) or not 8000 <= info.samplerate <= 192000:
            raise ProjectError("Choose a shorter, playable mono or stereo recording at 8–192 kHz.")
        duration = info.duration
    return Attachment(folder.name, _name(name), kind, path, size, sha256_file(path), duration, **details)


def _upload(folder, file, stop):
    name = _name(file.filename or "")
    ext = Path(name).suffix[1:].lower()
    if not file.size or file.size > MAX_UPLOAD:
        raise ProjectError("Attach a nonempty file up to 256 MiB.")
    if ext in TEXT:
        if file.size > MAX_TEXT:
            raise ProjectError("Text attachments can be up to 2 MiB.")
        text = file.file.read().decode("utf-8-sig")
        if not text.strip() or any(ord(c) < 32 and not c.isspace() for c in text):
            raise ProjectError("Choose a nonempty UTF-8 text file.")
        path = folder / "document.txt"
        path.write_text(text, encoding="utf-8")
        return _finish(folder, path, name, "text", text=text)
    if ext not in media.DEMUX:
        raise ProjectError("Attach audio, video with sound, or a TXT, MD, SRT or VTT file.")
    # Force the indicated local demuxer and never let a playlist select a
    # decoder or a network source. Only keep the first decoded audio stream.
    source, path = folder / ("upload." + ext), folder / "audio.wav"
    with source.open("xb") as out:
        shutil.copyfileobj(file.file, out, _MIB)
    video = ext in intent.VIDEO
    config.ensure_ffmpeg()
    sync = ["-af", "aresample=first_pts=0"] if video else []
    media._run(source, [*sync, "-c:a", "pcm_s24le", "-fs", str(MAX_AUDIO + _MIB), path], stop)
    source.unlink()
    return _finish(folder, path, name, "video" if video else "audio")


def _clip(folder, store, ref, stop):
    project = store.load(ref.project)
    clip = project.clip(ref.clip)
    if not clip.take or clip.status != "ok" or hidden(project.track(clip.track)):
        raise ProjectError("Choose a saved clip with a current take.")
    source = store.recording_path(clip.take)
    stamp = storage.stamp(source)
    if not stamp or sha256_file(source) != clip.take:
        raise ProjectError("The saved recording has changed. Reopen the timeline.")
    path = folder / "selection.wav"
    with sf.SoundFile(source) as audio:
        _, first, last = ranges._bounds(audio, clip, ref.model_dump(exclude_none=True))
        if (last - first) * audio.channels * 4 > MAX_AUDIO:
            raise ProjectError("Select a shorter part of the clip.")
        ranges._write_interval(audio, path, first, last, stop)
        start, end = first / audio.samplerate, last / audio.samplerate
    storage.unchanged(source, stamp)
    # Never describe a region using a transcript from the entire take.
    transcript = clip.checks.get("transcript") or {}
    text = ""
    if ref.rangeStart is None and transcript.get("take") == clip.take:
        text = transcript.get("text") or ""
    return _finish(folder, path, clip.name or clip.id, "clip", text=text, source_take=clip.take,
                   source_start_s=start, source_end_s=end, voice=policy.voice_of(clip, store.artifacts) or None)


def _basis(engine, name):
    return banks.rights(engine.root, engine.bank_name, [name])[name]["basis"]


def _recording(folder, workflow, ref, stop):
    engine = workflow.engine
    root = Path(engine.root).resolve()
    if isinstance(ref, Voice):
        name = ref.voice
        if name not in engine.bank or not (row := engine.pick_ref(name)):
            raise ProjectError("Select a saved voice with a usable reference.")
        relative = row["audio"]
        kind = "voice"
        extra = dict(voice=name, bank=engine.bank_name, basis=_basis(engine, name))
    else:
        rows, _ = workflow.shelf.view(ref.book, ref.chapter)
        if ref.line > len(rows) or not rows[ref.line - 1].get("res"):
            raise ProjectError("Choose a recorded line.")
        row = rows[ref.line - 1]
        relative = row["res"]["path"]
        name = f"Chapter {ref.chapter} · Line {ref.line}"
        kind, extra = "line", {}
    source = (root / relative).resolve()
    stamp = storage.stamp(source)
    if not source.is_relative_to(root) or not stamp or stamp[2] > MAX_AUDIO:
        raise ProjectError("The saved recording is unavailable.")
    if kind == "voice":
        extra.update(ref_id=row.get("id"), ref_digest=sha256_file(source))
    path = folder / "recording.wav"
    with sf.SoundFile(source) as audio:
        if audio.frames * audio.channels * 4 > MAX_AUDIO:
            raise ProjectError("Choose a shorter recording.")
        ranges._write_interval(audio, path, 0, audio.frames, stop)
    storage.unchanged(source, stamp)
    return _finish(folder, path, name, kind, text=row.get("text") or "", **extra)


def _bank_clip(workflow, source):
    """(voice details) of a saved voice's clip "bank:" + JSON [bank, voice, clip id], checked as attaching the voice is."""
    try:
        bank, name, clip_id = json.loads(source[len("bank:"):])
    except (ValueError, TypeError):
        raise ProjectError("Select a saved voice with a usable reference.") from None
    if not all(isinstance(x, str) and x for x in (bank, name, clip_id)):
        raise ProjectError("Select a saved voice with a usable reference.")
    engine = workflow.engine
    if bank != engine.bank_name:
        raise ProjectError("Switch to the voice bank this voice is in, then choose it again.")
    row = next((r for r in engine.bank.get(name) or [] if r.get("id") == clip_id), None) if name in engine.bank else None
    if not row:
        raise ProjectError("Select a saved voice with a usable reference.")
    root = Path(engine.root).resolve()
    recording = (root / row["audio"]).resolve()
    if not recording.is_relative_to(root) or not storage.stamp(recording):
        raise ProjectError("The saved recording is unavailable.")
    return dict(voice=name, bank=bank, basis=_basis(engine, name), ref_id=clip_id, ref_digest=sha256_file(recording))


def _project_clip(store, project_id, clip_id):
    """(clip details) of a project's clip, checked as attaching the clip is."""
    if not project_id:
        raise ProjectError("Choose a clip of an open project.")
    project = store.load(project_id)
    clip = project.clip(clip_id)
    if not clip.take or clip.status != "ok" or hidden(project.track(clip.track)):
        raise ProjectError("Choose a saved clip with a current take.")
    return dict(source_take=clip.take, voice=policy.voice_of(clip, store.artifacts) or None)


def _selection(folder, workflow, ref, stop):
    store = workflow.plans.store
    if ref.source.startswith("bank:"):
        kind, extra = "voice", _bank_clip(workflow, ref.source)
    elif ArtifactStore.valid_key(ref.source):
        kind, extra = "audio", {}
    else:
        kind, extra = "clip", _project_clip(store, ref.project, ref.source)
    from kakapo.studio.reference_api import resolve_selection

    try:
        key = resolve_selection(store.workspace, ref.project, ref.source, ref.start_s, ref.end_s)
    except ValueError as exc:
        raise ProjectError(str(exc) or "Choose the reference again.") from None
    if key != ref.key:
        raise ProjectError("The selection changed. Choose it again.")
    source = store.artifacts.path(key)
    stamp = storage.stamp(source)
    if not stamp or stamp[2] > MAX_AUDIO:
        raise ProjectError("Select a shorter part of the recording.")
    path = folder / ("selection" + source.suffix.lower())
    with source.open("rb") as raw, path.open("xb") as out:
        shutil.copyfileobj(raw, out, _MIB)
    storage.unchanged(source, stamp)
    item = _finish(folder, path, ref.name, kind, source_start_s=ref.start_s, source_end_s=ref.end_s,
                   selected_source=ref.source, selected_project=ref.project, transcript=ref.transcript, **extra)
    if item.digest != key:
        raise ProjectError(STALE)
    return item


class Registry:
    """Private bounded storage shared across workspaces in this Studio instance."""

    def __init__(self, workflow):
        self._workflow = workflow
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(2)
        self._stop = threading.Event()
        self._directory = None
        self._items = {}
        self._timer = None

    def close(self):
        with self._lock:
            self._stop.set()
            if self._timer:
                self._timer.cancel()
            self._items.clear()
            if self._directory:
                self._directory.cleanup()

    def remove(self, key):
        with self._lock:
            pair = self._items.pop(key, None)
            if pair:
                shutil.rmtree(pair[0].path.parent, ignore_errors=True)
            if not self._items and self._timer:
                self._timer.cancel()
                self._timer = None

    def _expire(self):
        with self._lock:
            self._timer = None
            self._purge()
            self._schedule()

    def _purge(self):
        now = time.monotonic()
        for key, (_, expires) in list(self._items.items()):
            if expires <= now:
                self.remove(key)

    def _schedule(self):
        if self._items and not self._timer:
            delay = min(expires for _, expires in self._items.values()) - time.monotonic()
            self._timer = threading.Timer(delay, self._expire)
            self._timer.daemon = True
            self._timer.start()

    def resolve(self, ids):
        with self._lock:
            self._purge()
            if len(ids) > MAX_REFERENCES or len(ids) != len(set(ids)):
                raise ProjectError(f"Select up to {MAX_REFERENCES} distinct attachments.")
            ordered = []
            for key in ids:
                item, _ = self._items.get(key, (None, None))
                try:
                    if not item or not storage.stamp(item.path) or sha256_file(item.path) != item.digest:
                        raise ProjectError(STALE)
                    if item.kind == "voice":
                        engine = self._workflow.engine
                        if item.bank != engine.bank_name or item.voice not in engine.bank or _basis(engine, item.voice) != item.basis:
                            raise ProjectError(STALE)
                except (KeyError, ValueError, OSError):
                    raise ProjectError(STALE) from None
                ordered.append(item)
            for item in ordered:
                self._items[item.id] = (item, time.monotonic() + IDLE_SECONDS)
            return ordered

    def add(self, source):
        with self._slots:
            with self._lock:
                if self._stop.is_set():
                    raise ProjectError(STALE)
                if self._directory is None:
                    self._directory = tempfile.TemporaryDirectory(prefix="kakapo-refs-")
                folder = Path(self._directory.name) / secrets.token_urlsafe(24)
                folder.mkdir(mode=0o700)
            try:
                if isinstance(source, UploadFile):
                    item = _upload(folder, source, self._stop)
                elif isinstance(source, Clip):
                    item = _clip(folder, self._workflow.plans.store, source, self._stop)
                elif isinstance(source, Selection):
                    item = _selection(folder, self._workflow, source, self._stop)
                else:
                    item = _recording(folder, self._workflow, source, self._stop)
                with self._lock:
                    if self._stop.is_set():
                        raise ProjectError(STALE)
                    self._purge()
                    if len(self._items) >= MAX_REFERENCES or item.size + sum(a.size for a, _ in self._items.values()) > MAX_TOTAL:
                        raise ProjectError("Remove unused attachments before adding more.")
                    self._items[item.id] = (item, time.monotonic() + IDLE_SECONDS)
                    self._schedule()
                    return item.public()
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise


async def _multipart(request):
    # Bound even a chunked upload before spooling. Only one file per request,
    # so a rejected file doesn't invalidate the other attachments in a drop.
    async def bounded():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD + 65536:
                raise HTTPException(413, "Attach a file up to 256 MiB.")
            yield chunk

    try:
        return await MultiPartParser(request.headers, bounded(), max_files=1, max_fields=0).parse()
    except (KeyError, MultiPartException, ValueError):
        raise HTTPException(400, "Attach a single file per upload.") from None


def mount(app, service):
    registry = Registry(service.workflow)
    router = APIRouter(prefix="/api/assistant/attachments")

    def pin(source):
        try:
            return registry.add(source)
        except intent.Problem as exc:
            raise HTTPException(422, exc.en) from None
        except ProjectError as exc:
            raise HTTPException(422, str(exc)) from None
        except (ValueError, TypeError, OSError, KeyError, RuntimeError, storage.Cancelled):
            raise HTTPException(422, "Cannot read this attachment. Choose a valid recording or UTF-8 text file.") from None

    @router.post("")
    async def upload(request: Request):
        form = await _multipart(request)
        try:
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise HTTPException(400, "Choose a file to attach.")
            return await run_in_threadpool(pin, file)
        finally:
            await form.close()

    @router.post("/reference")
    def reference(body: Clip | Voice | Line):
        return pin(body)

    @router.post("/selection")
    def selection(body: Selection):
        return pin(body)

    @router.get("/voices")
    def voices():
        return {"voices": sorted(service.workflow.engine.bank, key=str.casefold)}

    @router.delete("/{key}")
    def detach(key: str):
        registry.remove(key)
        return {"removed": True}

    app.include_router(router)
    return registry
