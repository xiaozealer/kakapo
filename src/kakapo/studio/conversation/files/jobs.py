"""Short-lived native sessions. Approvals identify an existing, finished preview by opaque IDs."""
from __future__ import annotations

import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException

from kakapo import cancellation, llm

from . import media, storage
from .intent import Edit, Problem

PREFIX = "/api/assistant/files"
MAX_SESSIONS = 12
EXPIRY = 60 * 60


def _key():
    return secrets.token_urlsafe(18)


@dataclass
class Item:
    path: Path
    expected: tuple | None
    id: str = field(default_factory=_key)
    state: str = "queued"
    detail: str = ""
    render: media.Render | None = None
    saved: str | None = None
    project: str | None = None

    def check(self):
        storage.unchanged(self.path, self.expected)
        self.render.check()

    def view(self, session):
        row = dict(id=self.id, name=self.path.name, state=self.state, detail=self.detail)
        if self.saved:
            row["saved"] = self.saved
        if self.project:
            row["project"] = self.project
        if self.render:
            base = f"{PREFIX}/{session}/audio/{self.id}/"
            row.update(original=base + "original.wav", preview=base + "preview.wav",
                       ext=self.render.output.suffix[1:], review=self.render.review, report=self.render.report)
        return row


@dataclass
class Job:
    edit: Edit | None
    items: list[Item]
    lang: str
    planning: tuple[str, Edit | None] | None = None
    id: str = field(default_factory=_key)
    state: str = "working"
    stop: threading.Event = field(default_factory=threading.Event)
    folder: tempfile.TemporaryDirectory = field(default_factory=lambda: tempfile.TemporaryDirectory(prefix="kakapo-files-"))
    touched: float = field(default_factory=time.monotonic)

    def view(self):
        if self.edit:
            detail = self.edit.summary(self.lang)
        elif self.state == "working":
            detail = "正在规划…" if self.lang == "zh" else "Planning…"
        else:
            detail = "未生成试听" if self.lang == "zh" else "No preview prepared"
        return dict(id=self.id, state=self.state, detail=detail,
                    items=[item.view(self.id) for item in self.items])

    def selected(self, ids=None):
        if ids is None:
            return self.items
        selected = [item for item in self.items if item.id in ids]
        if not selected or len(selected) != len(ids):
            raise HTTPException(400, "Choose each item once from this preview.")
        return selected

    def idle(self):
        if self.state == "working":
            raise HTTPException(409, "Wait for the current operation or cancel it.")


class Files:
    def __init__(self, store):
        self.store = store
        self.jobs = {}
        self.lock = threading.RLock()
        self.worker = threading.Lock()
        self.threads = set()
        self.closed = False
        self.timer = None

    def _expire(self):
        # A native window may crash or close without DELETE. Never require another request to retire its files.
        with self.lock:
            for job in list(self.jobs.values()):
                if job.state != "working" and time.monotonic() - job.touched >= EXPIRY:
                    self.drop(job.id)
            self.timer = None
            if self.jobs and not self.closed:
                self.timer = threading.Timer(min(60, EXPIRY), self._expire)
                self.timer.daemon = True
                self.timer.start()

    def close(self):
        with self.lock:
            self.closed = True
            if self.timer:
                self.timer.cancel()
                self.timer = None
            for key in list(self.jobs):
                self.drop(key)
            workers = list(self.threads)
        for worker in workers:
            worker.join()

    def _get(self, key):
        job = self.jobs.get(key)
        if not job or (job.state != "working" and time.monotonic() - job.touched > EXPIRY):
            if job:
                self.drop(key)
            raise HTTPException(404, "This preview expired. Select the files again.")
        job.touched = time.monotonic()
        return job

    def poll(self, key):
        with self.lock:
            return self._get(key).view()

    def cancel(self, key):
        with self.lock:
            job = self._get(key)
            if job.state == "working":
                job.stop.set()
            return job.view()

    def drop(self, key):
        with self.lock:
            job = self.jobs.pop(key, None)
            if job:
                job.stop.set()
                if job.state != "working":
                    job.folder.cleanup()
            return {"discarded": True}

    def audio(self, key, cid, kind):
        if kind not in ("original", "preview"):
            raise HTTPException(404)
        with self.lock:
            item = self._get(key).selected([cid])[0]
            if not item.render:
                raise HTTPException(409, "Wait for a preview.")
            try:
                return item.render.audition(kind)
            except (Problem, OSError, RuntimeError):
                raise HTTPException(409, "Preview unavailable. Try again.") from None

    def preview(self, body):
        with self.lock:
            if self.closed:
                raise HTTPException(503)
            if bool(body.previous) == bool(body.paths):
                raise HTTPException(400, "Provide files or a previous preview.")
            previous = self._get(body.previous) if body.previous else None
            if previous:
                previous.idle()
            lang = body.lang or (previous.lang if previous else "en")
            paths = [i.path for i in previous.items] if previous else [Path(p) for p in body.paths]
            try:
                prior = previous.edit if previous else None
                if not llm.assistant_label():
                    raise Problem("Finder edits from a sentence need a chat model. Choose one in Studio's settings, "
                                  "or open the files in Studio and use its actions.",
                                  "用一句话编辑访达文件需要聊天模型。请在工作室设置中选择模型，或在工作室中打开文件并使用操作。")
                edit = None  # the model plans the edit from the request
            except Problem as problem:
                raise HTTPException(400, problem.in_language(lang)) from None
            if previous:
                # Never inherit an approval, a lossy intermediate or a newly replaced source.
                items = [Item(i.path, i.expected) for i in previous.items]
            else:
                if len(set(paths)) != len(paths):
                    raise HTTPException(400, "Select each file only once.")
                items = [Item(path, storage.stamp(path)) for path in paths]
            if len(self.jobs) >= MAX_SESSIONS:
                raise HTTPException(409, "Close an earlier preview and try again.")
            job = Job(edit, items, lang, planning=None if edit else (body.message, prior))
            self.jobs[job.id] = job
            if self.timer is None:
                self._expire()
            return self._start(job, items, "preview")

    def action(self, key, kind, request):
        with self.lock:
            job = self._get(key)
            job.idle()
            candidates = job.selected(request.items)
            if kind == "retry":
                items = [i for i in candidates if i.state in ("failed", "cancelled")]
            else:
                items = [i for i in candidates if i.render and i.state in ("ready", "saved", "opened")]
            if not items or (request.items and items != candidates):
                raise HTTPException(409, "Choose eligible files for this operation.")
            if kind == "save":
                if bool(request.path) == bool(request.directory) or (request.path and len(items) != 1):
                    raise HTTPException(400, "Choose a directory or one file destination.")
                if (request.directory_device is None) != (request.directory_inode is None):
                    raise HTTPException(400, "Choose the folder again.")
                try:
                    request = storage.approved_destination(request)
                except Problem as problem:
                    raise HTTPException(409, problem.in_language(job.lang)) from None
            return self._start(job, items, kind, request)

    def _start(self, job, items, kind, request=None):
        job.state = "working"
        job.stop.clear()
        for item in items:
            item.state, item.detail = "queued", ""
            if kind == "retry":
                # Retrying may read a replacement recording. A previous Save sheet, Open
                # approval or audition URL must never refer to its successor.
                shutil.rmtree(Path(job.folder.name) / item.id, ignore_errors=True)
                item.id = _key()
                item.expected = storage.stamp(item.path)
                item.render = item.saved = item.project = None
        worker = threading.Thread(target=self._run, args=(job, items, kind, request), daemon=True)
        self.threads.add(worker)
        worker.start()
        return job.view()

    def _run(self, job, items, kind, request):
        # A single decoder/encoder at a time, even when Finder sent several batches.
        acquired = False
        try:
            while not job.stop.is_set():
                if self.worker.acquire(timeout=0.1):
                    acquired = True
                    break
            if acquired and job.planning:
                from .planner import propose

                message, previous = job.planning
                try:
                    with cancellation.using(job.stop):
                        edit = propose(message, len(job.items), previous, job.lang)
                    with self.lock:
                        job.edit, job.planning = edit, None
                except cancellation.Stopped:
                    return
                except Exception as exc:
                    problem = exc if isinstance(exc, Problem) else Problem(
                        "The local assistant could not prepare an edit. Try again or check Models.",
                        "本机助手无法生成编辑方案。请重试或检查模型。")
                    with self.lock:
                        for item in items:
                            item.state, item.detail = "failed", problem.in_language(job.lang)
                    return
            for item in items:
                if job.stop.is_set():
                    break
                with self.lock:
                    item.state = "working"
                try:
                    self._one(job, item, kind, request)
                except storage.Cancelled:
                    break
                except Exception as exc:
                    if isinstance(exc, Problem):
                        issue = exc
                    elif kind == "save":
                        issue = Problem("Cannot save here. Choose another folder.", "无法在此保存。请选择其他文件夹。")
                    elif kind == "open":
                        issue = Problem("Could not open a new Studio project.", "无法新建工作室项目。")
                    else:
                        issue = Problem("Cannot process this file. Check access and free space.",
                                        "无法处理此文件。请检查访问权限和剩余空间。")
                    with self.lock:
                        item.state, item.detail = "failed", issue.in_language(job.lang)
                finally:
                    if kind in ("preview", "retry") and not item.render:
                        shutil.rmtree(Path(job.folder.name) / item.id, ignore_errors=True)
        finally:
            if acquired:
                self.worker.release()
            with self.lock:
                for item in items:
                    if item.state in ("working", "queued"):
                        item.state = "cancelled"
                if job.stop.is_set():
                    job.state = "cancelled"
                else:
                    job.state = "failed" if all(i.state == "failed" for i in job.items) else "ready"
                job.touched = time.monotonic()
                if job.id not in self.jobs:
                    job.folder.cleanup()
                self.threads.discard(threading.current_thread())

    def _one(self, job, item, kind, request):
        if kind in ("preview", "retry"):
            folder = Path(job.folder.name) / item.id
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
            render = media.render(item, folder, job.edit, job.lang, job.stop)
            storage.checkpoint(job.stop)
            storage.unchanged(item.path, item.expected)
            with self.lock:
                item.render, item.state = render, "ready"
            return
        item.check()
        if kind == "save":
            saved = storage.save(item, request, job.stop)
            with self.lock:
                item.saved, item.state = saved, "saved"
        else:
            project = item.project or storage.open_project(self.store, item, job.edit, job.stop)
            with self.lock:
                item.project, item.state = project, "opened"
