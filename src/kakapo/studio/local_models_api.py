"""Models used where the user keeps them, over HTTP. Only from this computer (plugins_api.require_local). mount(...) adds

    POST   /api/models/local/inspect       {folder}: what the folder is and whether it can be used here, from its metadata.
                                           Nothing is written, hashed, started or asked of the network. `token` names the
                                           answer for add (15 minutes, this process)
    POST   /api/models/local/add           {token, name?, language?}: hashes the files in a job, then lists the model. {id, job};
                                           job null when it was added before and has not changed
    POST   /api/models/local/{id}/test     a job: runs it once on a built-in sample; result {task, text?, audio?}
    GET    /api/models/local/{id}/sample   the audio of the last test
    POST   /api/models/local/{id}/recheck  a job: hashes the files again. The same bytes make a changed model ready
    POST   /api/models/local/{id}/locate   {folder}, a job: the same bytes in another place. The id, its roles and takes stay
    DELETE /api/models/local/{id}          forgets it; the folder is left as it is. 409 while something uses it

The jobs are the set-up jobs (GET /api/plugins/jobs/{job}); `result` has what a finished one answers. What the models are
kept in is runtime/external.py; what a folder is, runtime/local_inspect.py. GET /api/models/local is in plugins_api.py.
"""
from __future__ import annotations

import json
import secrets
import shutil
import threading
import time
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from kakapo.runtime import discovery, external
from kakapo.runtime import local_inspect as li
from kakapo.runtime import setup as su
from kakapo.settings import WorkspaceSettings

TOKEN_S, TOKENS_MOST = 15 * 60, 50
SAMPLE_LANGUAGE = "en"  # studio/samples/local_test.wav
SAID = {"en": "Hello. This is a test of the voice you added.", "zh": "你好，这是你添加的声音。", "es": "Hola. Esta es una prueba de voz.",
        "fr": "Bonjour. Ceci est un essai de voix.", "de": "Hallo. Das ist ein Test der Stimme.", "pt": "Olá. Este é um teste de voz.",
        "it": "Ciao. Questa è una prova della voce.", "nl": "Hallo. Dit is een test van de stem.", "ru": "Привет. Это проверка голоса.",
        "uk": "Привіт. Це перевірка голосу.", "pl": "Cześć. To jest próba głosu.", "tr": "Merhaba. Bu bir ses denemesi.",
        "ar": "مرحبا. هذا اختبار للصوت.", "he": "שלום. זה מבחן קול.", "hi": "नमस्ते। यह आवाज़ का परीक्षण है।", "vi": "Xin chào. Đây là bài thử giọng nói.",
        "th": "สวัสดี นี่คือการทดสอบเสียง", "ko": "안녕하세요. 목소리 시험입니다.", "ja": "こんにちは。これは声のテストです。", "el": "Γεια σας. Αυτή είναι μια δοκιμή φωνής."}


class Folder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder: str = Field(..., max_length=4096)


class Add(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(..., max_length=100)
    name: str | None = Field(None, max_length=200)
    language: str | None = Field(None, max_length=3)


class TranscriptionChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool = Field(strict=True)


class Empty(BaseModel):
    """The page sends the same body to each action; a folder means something only to locate."""
    folder: str | None = None


def built(p) -> str:
    """The runtime build a test counts for: a new version of the runtime asks for a new test."""
    return json.dumps(discovery.runtime_build(p), sort_keys=True, default=str)


def tested(p, record) -> bool:
    was = record.get("tested")
    return bool(was) and p.variant is not None and was.get("build") == built(p)


def state(p, ws) -> dict:
    """{state, problem, tested} of a model used in place, with no path in it."""
    st, problem = external.state(p, ws)
    if st == "ready" and not su.state(p, ws, discover=False)["ready"]:
        st = "needs_runtime"
    record = external.get(p.id, ws)
    result = {"state": st, "problem": problem, "tested": record is not None and tested(p, record)}
    if record and record["task"] == "listening":
        from kakapo.services import steps

        result["transcription"] = steps._saved(ws).get("asr") == p.id
    return result


def sentence(p, ws) -> str:
    """Something for the voice to say in its language: a known sentence, else letters it has."""
    lang = (p.manifest.op("speak/1").languages or ("en",))[0]
    if lang in SAID:
        return SAID[lang]
    try:
        vocab = json.loads((Path(external.get(p.id, ws)["folder"]) / "vocab.json").read_text(encoding="utf-8"))
        letters = [c for c in vocab if len(c) == 1 and c.isalpha()]
    except (OSError, ValueError, TypeError):
        letters = []
    if not letters or set("thisatest") <= set(letters):
        return SAID["en"]
    return " ".join("".join(letters[i:i + 4]) for i in range(0, min(len(letters), 24), 4))


def mount(router, ws, jobs, reg, *, require_local, in_use=None, pool=None, budget=None):
    """Add the routes to plugins_api's router. reg(): the registry now. in_use(plugin): why it cannot go, or None.
    pool(): the worker pool a test runs in (default: the studio's steps')."""
    tokens, adding, lock = {}, {}, threading.Lock()

    def workers():
        from kakapo.services import steps

        return pool() if pool is not None else steps.pool()

    def refreshed():
        from kakapo.services import steps

        steps.refresh()

    def known(pid, request):
        require_local(request)
        try:
            record = external.get(pid, ws)
        except external.InUse as ex:
            raise HTTPException(409, str(ex)) from None
        if record is None:
            raise HTTPException(404, "This local model is not in Kakapo.")
        return record

    def loaded(pid):
        p = reg().get(pid)
        if p is None or p.variant is None:
            raise HTTPException(409, "This model cannot run on this computer.")
        return p

    def look(folder):
        try:
            return li.inspect(folder, ws, registry=reg())
        except li.BadFolder as ex:
            raise HTTPException(400, str(ex)) from None

    def same_folder(found):
        for pid, r in external.records(ws).items():
            if external.same(r["real"], found.real) and r["family"] == found.family:
                yield pid, r

    def used(p) -> str | None:
        """Why it cannot be forgotten now: a role or a step uses it, or it is running."""
        if in_use is not None and (why := in_use(p)):
            return why
        if workers().runs(p):
            return "This model is processing a request."
        saved = WorkspaceSettings(ws).read()
        if saved.get("speech") == p.id:
            return "This is the chosen speech model. Choose another one under Models first."
        if p.id in (saved.get("steps") or {}).values():
            return "A step uses this model. Choose another one for it first."
        return None

    @router.post("/api/models/local/inspect")
    def inspect(body: Folder, request: Request):
        from kakapo import memory

        require_local(request)
        f = look(body.folder)
        audio = f.task in ("speech", "listening")
        actions = [] if f.status != "ready" else ["add"] if audio else ["chat"]
        token = None
        if actions:
            token = secrets.token_urlsafe(24)
            with lock:
                now = time.monotonic()
                for t in [t for t, (_, until) in tokens.items() if until < now] + list(tokens)[:max(0, len(tokens) - TOKENS_MOST)]:
                    tokens.pop(t, None)
                tokens[token] = (f, now + TOKEN_S)
        room = memory.budget_gb() if budget is None else budget() if callable(budget) else budget
        try:
            existing = next((pid for pid, _ in same_folder(f)), None)
        except external.InUse as ex:
            raise HTTPException(409, str(ex)) from None
        return {"token": token, "status": f.status, "problem": f.problem, "missing": f.missing, "folder": f.folder, "revisions": f.revisions,
                "name": f.name, "origin": f.origin, "task": f.task, "family": f.family, "runtime": f.runtime, "runtime_name": f.runtime_name,
                "runtime_ready": f.status == "ready" and li.runtime_ready(f, ws, reg()), "languages": f.languages,
                "needs_language": f.needs_language, "bytes": f.bytes,
                "hardware": memory.hardware(f.memory_gb, room) if f.memory_gb else None, "actions": actions, "existing": existing}

    @router.post("/api/models/local/add")
    def add(body: Add, request: Request):
        require_local(request)
        with lock:
            found, until = tokens.get(body.token, (None, 0))
        if found is None or until < time.monotonic():
            raise HTTPException(409, "Choose the folder again. This check has expired.")
        if found.task not in ("speech", "listening"):
            raise HTTPException(400, "Choose this model as a chat model instead.")
        if not li.current(found):
            raise HTTPException(409, "The folder changed after it was checked. Choose it again.")
        language = (body.language or "").strip().lower()
        if found.needs_language and not li.LANGUAGE.fullmatch(language):
            raise HTTPException(400, "Choose a language supported by this model.")
        name = li.clean_name(body.name or "") or found.name
        with lock:
            try:
                for pid, r in same_folder(found):
                    if external.status(r)[0] == "ready":
                        return {"id": pid, "job": None}
            except external.InUse as ex:
                raise HTTPException(409, str(ex)) from None
            if (was := adding.get(found.real)) and jobs.busy(was["id"]):
                return was

            pid = li.new_id(found.family)

            def work(progress, stop):
                files = li.hash_files(found.real, found.files, stop, lambda frac: progress(frac, "hashing"))
                if not li.current(found):
                    raise ValueError("The folder changed while it was being checked. Try again.")
                if stop():
                    raise su.Stopped
                kept = li.register(found, files, ws, plugin_id=pid, name=name, language=language)
                refreshed()
                return {"id": kept}

            out = {"id": pid, "job": jobs.start_task(pid, name, work)}
            adding[found.real] = out
            return out

    def rehash(pid, found, where):
        """Whether the files of `found` are the model's bytes; then they are where it is from now on."""
        def work(progress, stop):
            files = li.hash_files(found.real, found.files, stop, lambda frac: progress(frac, "hashing"))
            if stop():
                raise su.Stopped
            record = external.get(pid, ws)
            if record is None:
                raise ValueError("This local model is not in Kakapo.")
            if external.content_digest(files) != record["digest"]:
                raise ValueError(where)
            external.update(pid, ws, folder=found.folder, real=found.real, origin=found.origin, files=files, bytes=found.bytes)
            refreshed()
            return {"id": pid}

        return work

    def usable(folder):
        found = look(folder)
        if found.status != "ready" or not found.files:
            raise HTTPException(400, (found.problem or {"en": "This folder is not an audio model."})["en"])
        return found

    @router.post("/api/models/local/{pid}/transcription")
    def transcription(pid: str, body: TranscriptionChoice, request: Request):
        """Use a tested local recognizer for ASR only. Leave the speech quality judge alone."""
        from kakapo.services import steps

        require_local(request)
        with jobs.lock:
            record = known(pid, request)
            if record["task"] != "listening":
                raise HTTPException(400, "Choose a transcription model.")
            if body.active:
                p = loaded(pid)
                now = state(p, ws)
                if now["state"] != "ready" or not now["tested"] or steps.refusal(p, "asr"):
                    raise HTTPException(409, "Test this transcription model before choosing it.")
            with WorkspaceSettings(ws).edit() as settings:
                choices = settings.setdefault("steps", {})
                if not isinstance(choices, dict):
                    raise HTTPException(409, "Check the workspace model choices.")
                if body.active:
                    choices["asr"] = pid
                elif choices.get("asr") == pid:
                    del choices["asr"]
                else:
                    raise HTTPException(409, "The transcription model has changed. Refresh the library.")
        refreshed()
        return {"active": body.active}

    @router.post("/api/models/local/{pid}/recheck")
    def recheck(pid: str, request: Request, body: Empty | None = None):
        record = known(pid, request)
        found = usable(record["folder"])
        return {"job": jobs.start_task(pid, record["name"], rehash(pid, found, "These files are different. Add the folder as a new model."))}

    @router.post("/api/models/local/{pid}/locate")
    def locate(pid: str, body: Folder, request: Request):
        record = known(pid, request)
        found = usable(body.folder)
        return {"job": jobs.start_task(pid, record["name"], rehash(
            pid, found, "This folder holds different files. Choose the same model, or add this one as a new model."))}

    @router.post("/api/models/local/{pid}/test")
    def test(pid: str, request: Request, body: Empty | None = None):
        record = known(pid, request)
        p = loaded(pid)
        now = state(p, ws)
        if now["state"] != "ready":
            raise HTTPException(409, now["problem"]["en"] if now["problem"] else f"Install the runtime of {p.name} first.")

        def work(progress, stop):
            progress(0.1, "testing")
            build, out = built(p), sample_path(pid)
            out.parent.mkdir(parents=True, exist_ok=True)
            fresh = out.with_name("testing.wav")
            fresh.unlink(missing_ok=True)
            hears = p.manifest.serves("transcribe/1")
            if hears:
                shutil.copyfile(resources.files("kakapo") / "studio" / "samples" / "local_test.wav", fresh)
                op, item = "transcribe/1", {"key": "test", "audio": str(fresh), "times": False}
                if SAMPLE_LANGUAGE in (p.manifest.op(op).languages or ()):
                    item["lang"] = SAMPLE_LANGUAGE
            else:
                lang = (p.manifest.op("speak/1").languages or ("en",))[0]
                op, item = "speak/1", {"key": "test", "text": sentence(p, ws), "lang": lang, "seed": 0, "voice": {"preset": "default"}, "out": str(fresh)}
            run_id, done = f"local-test-{secrets.token_hex(4)}", threading.Event()

            def watch():  # Stop reaches a run the worker is making, too
                while not done.wait(0.25):
                    if stop() and workers().cancel(p, run_id):
                        return

            threading.Thread(target=watch, daemon=True).start()
            try:
                r = workers().run(p, op, [item], should_stop=stop, run_id=run_id)
                got = next(iter(r.get("items") or []), {})
                if not got.get("ok"):
                    raise ValueError((got.get("error") or {}).get("message") or "The model gave no answer.")
                if hears:
                    result = {"task": "listening", "text": str(got.get("text") or "").strip()}
                    if not result["text"]:
                        raise ValueError("The model heard no words in the test recording.")
                else:
                    from kakapo.runtime.verify import faults
                    from kakapo.runtime.verify import look as listen

                    if wrong := faults(listen(fresh)):
                        raise ValueError(f"The test recording is {wrong[0]}.")
                    fresh.replace(out)
                    result = {"task": "speech", "audio": f"/api/models/local/{pid}/sample?v={time.time_ns()}"}
            except Exception:
                if stop():
                    raise su.Stopped from None
                raise
            finally:
                done.set()
                fresh.unlink(missing_ok=True)
            external.update(pid, ws, tested={"at": datetime.now(UTC).isoformat(timespec="seconds"), "build": build})
            return result

        return {"job": jobs.start_task(pid, record["name"], work)}

    def sample_path(pid) -> Path:
        return Path(ws) / "work" / "plugin_cache" / pid / "sample.wav"

    @router.get("/api/models/local/{pid}/sample")
    def sample(pid: str, request: Request):
        known(pid, request)
        if not (path := sample_path(pid)).is_file():
            raise HTTPException(404, "Test this model first.")
        return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    def detach(pid) -> dict:
        """Forget it. What Kakapo made for it (its worker's cache) goes; the user's folder is not touched."""
        p = reg().get(pid)
        with jobs.lock:
            if any(j["plugin"] == pid and j["state"] == "running" for j in jobs.jobs.values()):
                raise HTTPException(409, "Stop the current check of this model first.")
            if p is not None and p.variant is not None and (why := used(p)):
                raise HTTPException(409, why)
            try:
                record = external.forget(pid, ws)
            except OSError as ex:
                raise HTTPException(409, str(ex)) from None
        if record is None:
            raise HTTPException(404, "This local model is not in Kakapo.")
        if p is not None and p.variant is not None:
            workers().stop(p)
        shutil.rmtree(Path(ws) / "work" / "plugin_cache" / pid, ignore_errors=True)
        refreshed()
        return record

    @router.delete("/api/models/local/{pid}")
    def remove(pid: str, request: Request):
        known(pid, request)
        return {"removed": pid, "kept": detach(pid)["folder"]}

    def listing(caches) -> dict:
        """What GET /api/models/local adds: the models used in place, and those found in the Hugging Face caches."""
        from kakapo import config

        try:
            records, damaged = external.records(ws), None
        except external.InUse as ex:
            records, damaged = {}, str(ex)
        r, rows = reg(), []
        for pid, rec in records.items():
            p = r.get(pid)
            st, problem = external.status(rec)
            now = state(p, ws) if p is not None and p.variant is not None else {"state": st, "problem": problem, "tested": False}
            rows.append({"id": pid, "name": rec["name"], "folder": rec["folder"], "task": rec["task"], "family": rec["family"],
                         "runtime": rec["runtime"], "bytes": rec["bytes"], "origin": rec["origin"], "languages": rec["languages"], **now,
                         "tested_at": (rec.get("tested") or {}).get("at") if now["tested"] else None,
                         "in_use": bool(p is not None and p.variant is not None and used(p)), "job": jobs.last(pid)})
        added = {rec["real"]: pid for pid, rec in records.items()}
        found = [{"folder": f.folder, "repo": f.origin["repo"], "revision": f.origin["revision"], "name": f.name, "task": f.task,
                  "family": f.family, "bytes": f.bytes, "complete": f.status == "ready", "missing": f.missing, "added": added.get(f.real)}
                 for f in li.snapshots(dict.fromkeys([*caches, config.hub_dir(), config.models_dir() / "hub"]), ws, registry=r) if f.origin]
        return {"external": rows, "snapshots": found, "problem": damaged}

    router.local_listing, router.detach_local = listing, detach
    return router
