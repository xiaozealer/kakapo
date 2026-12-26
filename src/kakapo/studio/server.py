"""Audiobook Studio: a local web app that turns text into multi-voice audio in the voices of the bank.

- Sample chapter: a held-out episode with its lines and speakers from the pipeline, and the real recording of every line
  for comparison.
- Your own chapter: paste text; the local LLM splits it into narration and dialogue lines and assigns a speaker and a mood
  per line (rule-based split when the LLM is unavailable). Characters without a voice of their own are read by the
  narrator until you give them one: by hand under Speakers, or there with Cast Automatically (casting/cast.py), which
  casts the characters who have no voice yet and leaves the others as they are. Splitting never casts by itself.
- Direct: the LLM reads the story around each line and picks the narrator's real clip to copy the delivery from (director.py).
- Per line: change speaker, mood or reference clip, edit text, (re)generate, play. Generate all, export MP3.
- Cast: the discovered voices with their reference clips. Add a voice by uploading recordings of one speaker, or by
  recording in the page (microphone, unprocessed WAV takes that can be played, saved or discarded first): they are
  cut into short clips at pauses (optionally without background music) by `kakapo addvoice` in the pipeline's
  environment, and the voice can then be chosen per line, and by automatic casting when a gender is given.
- While a line is generated the page shows its progress and can stop it; the speech model is unloaded when idle or on request.
- Edit Recording (per line): change how a generated line is spoken, or its words, without generating it again:
  dots.tts.edit (its plugin's worker, services/edit.py) makes emotion (a kind and strength, or described in words), pitch and speed changes
  over chosen words, adds or shortens pauses, replaces, inserts or deletes words, and cleans up the sound, several at
  once; a note in words is turned into proposed edits by the LLM (speech_edit.py). Every edit is a new take of the line.
- Models: choose the speech model (any speak/1 plugin that clones a voice, bundled or added: VoxCPM2, Fish Audio Drama 3
  on a Mac, IndexTTS 2.0, ...) and the LLM in the page; the choice is remembered. Every line is made by that plugin's
  worker (services/speak.py). The page's controls follow the facts of the model's manifest (/api/info `facts`,
  services/speak.facts), never its name.
- Several speakers in one recording: the upload (or a recording made in the page) is searched for its speakers, each is
  shown with a sample, and every speaker you name becomes a voice (pipeline/speakers.py, then addvoice per speaker).
- A bank from an audiobook: choose the audio files (or a folder on this machine) and a name; the audiobook steps run in
  the background (pipeline/buildbank.py) with progress, can be stopped and continued, and end as a new voice bank.
- Voice banks (tts/banks.py): the audiobook's voices are the default bank. A new bank starts empty (add voices by
  recording or uploading); banks can be switched, saved to one file, loaded from a file and deleted. Any voice can be
  removed from a bank: one added in the studio is deleted, an audiobook voice is hidden and can be restored. A bank
  without a voice named NARRATOR has one of its voices read the narration.
- Books (books.py, ebook.py): open an ebook (EPUB, TXT, Markdown, HTML, DOCX, FB2, RTF/DOC/ODT, PDF, MOBI/AZW3), review
  its chapters (which are read, their titles; cover, copyright and contents unticked), then work chapter by chapter: a
  chapter's lines are saved on the server after every change, and splitting, casting, generating and exporting run as a
  background job with progress per book, chapter and line. Pause or Stop at any time; running it again continues where it
  stopped, also after a failure, a reload or a restart. A failed line is recorded and the rest go on; every generated line
  is heard by speech recognition and marked "check" when it differs from its text or has speech that is not in it (the
  job's lines as they are made, the page's own when the chapter is saved or opened). Characters keep their voice from
  chapter to chapter. Each chapter exports as an MP3 with the book's tags and cover, at audiobook loudness.
- Nothing is loaded when the studio starts: the speech model loads on the first line, the LLM on the first split or
  direct, the transcript files when the sample chapter is shown.

The server only listens on localhost by default: it has no authentication and can read audio files of the workspace.
Without a phone key it refuses to listen anywhere else (listen()), and answers no request passed on from elsewhere.
Phone access (the iPhone app, ios/, on the same Wi-Fi): with a key in studio/custom/phone_key (scripts/make_iphone.sh
writes one and builds it into the app), the studio also listens on the local network, and answers a request from any
other computer only when it brings the key (header X-Kakapo-Key, or ?key=). Delete the file to stop it.
Usage: kakapo studio [--port 8770]      then open http://localhost:8770
"""
import argparse
import contextlib
import hashlib
import hmac
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from kakapo import __version__, books, config, director, exports, feedback, llm, llm_builtin, memory, script, speech_edit
from kakapo.runtime.progress import current as current_progress
from kakapo.script import MOODS
from kakapo.settings import WorkspaceSettings
from kakapo.storage import read_json, write_json
from kakapo.studio import generation_settings
from kakapo.studio.casting import CastReq
from kakapo.studio.narration import Narration
from kakapo.studio.page import PAGE, WEB, HashedAssets, MissingBundle, studio_html
from kakapo.studio.workspace_lock import WorkspaceBusy, hold_workspace, process_alive
from kakapo.tts import degree, joining

STARTED = round(time.time(), 3)  # when this studio started: one that answers with another time was restarted (Kakapo.app then loads the page again)

class RefClipsReq(BaseModel):
    n: int  # clips of a voice the speech model is given for a line, the line's own first (1-5)


class BatchReq(BaseModel):
    n: int  # lines of a chapter the speech model makes at once (one of its manifest's batch choices)


class IdleUnloadReq(BaseModel):
    seconds: float  # unload the speech model after this long without a line; 0 = never


class DirectionReq(BaseModel):
    strength: float  # 0-1: how strongly every line's direction is applied (tts/degree.py)


class ParseReq(BaseModel):
    text: str
    voices: list[str] | None = None  # (no longer used: splitting does not cast; kept so an older page's request is still accepted)



class DirectReq(BaseModel):
    book_id: str | None = None
    chapter: int | None = None
    lines: list[dict]  # the whole text: [{label, voice, text}], for context
    nums: list[int]  # 1-based numbers of the lines to direct now (one passage)
    mode: str | None = None  # how the direction reaches the model (director.MODES); left out: as the speech model takes it (facts `direct`)


class EditReq(BaseModel):
    path: str  # the take being edited (relative to the workspace, as /api/tts gave it)
    text: str  # its words
    ops: list[dict] = []  # speech_edit.clean_op
    enhance: bool = False
    options: dict = {}  # speech_edit.options
    instructions: list[str] | None = None  # written by hand, one per pass (the page's code view): used instead of ops
    voice: str | None = None  # the line's voice and reference clip: speaker guidance then keeps the voice of its real clips
    ref_id: str | None = None
    job: str | None = None


class EditPlanReq(BaseModel):
    text: str
    note: str


class LazyJson:
    """A JSON file of the workspace that is read the first time something asks for it ({} when the file is missing)."""

    def __init__(self, path):
        self.path, self._data = path, None

    @property
    def data(self):
        if self._data is None:
            self._data = read_json(self.path, {})
        return self._data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def __getitem__(self, key):
        return self.data[key]

    def __contains__(self, key):
        return key in self.data


def build_engine():
    """The speech engine. Creating it loads no model: the speech plugin's worker starts when the first line is made."""
    from kakapo.tts.engine import SpeechEngine

    return SpeechEngine()


LEVELS = f"loudnorm=I={joining.TARGET_LUFS:g}:TP=-3:LRA=11"  # an exported chapter, after its lines are levelled: ACX-style, about -20 dB loudness, peaks at most -3 dB


def default_checker(pool=None):
    """What checks a book's generated lines: a speech_models.Scorer, whose transcribe asks the "judge" step's plugin
    worker (Paraformer-zh by default; services/steps.py), when KAKAPO_CHECK_LINES is not 0 and a plugin makes that
    step here (set up, its worker not failed); else None, and the lines are not checked (an optional check: said once in
    the log). The model lives in that worker, shared with Studio Review when using the same recogniser."""
    if os.environ.get("KAKAPO_CHECK_LINES", "1") == "0":
        return None
    try:
        from kakapo.services import steps

        if steps.plugin("judge") is not None:
            from kakapo.speech_models import Scorer

            return Scorer(judge_pool=pool)
        why = steps.why_not("judge")
    except Exception as ex:  # the plugins cannot be read
        why = f"its plugin cannot be asked ({type(ex).__name__}: {ex})"
    print(f"line check: not made here ({why}); a book's generated lines are not checked", flush=True)
    return None


PHONE_KEY = "studio/custom/phone_key"
# what /audio serves: recordings, exports and a project's reference video; not the workspace's settings, keys or text
MEDIA = {".wav", ".mp3", ".flac", ".m4a", ".m4b", ".aac", ".ogg", ".oga", ".opus", ".aif", ".aiff", ".webm", ".mp4", ".mov"}
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


LOCAL_NAMES = ("127.0.0.1", "localhost", "::1")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def host_name(host: str) -> str:
    """The name in a Host header, without its port: "127.0.0.1:8770" -> "127.0.0.1", "[::1]:8770" -> "::1"."""
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def own_names():
    """The names this computer's own browser may call the studio by: the loopback ones, and those listed in
    KAKAPO_HOSTS (comma separated) for a studio reached through a forwarder that keeps its own name."""
    more = [h.strip().lower() for h in os.environ.get("KAKAPO_HOSTS", "").split(",") if h.strip()]
    return (*LOCAL_NAMES, *more)


FORWARDED = ("x-forwarded-for", "forwarded", "x-real-ip")  # what a proxy adds to a request it passes on


def passed_on(request) -> bool:
    """Whether a request says it was passed on for another computer (a proxy's headers). Such a request is not this
    computer asking, whatever address it comes from: a forwarder (tailscale serve, a tunnel) passes on others' requests,
    and a page whose name was pointed at 127.0.0.1 may send these headers itself. It needs the phone key."""
    return any(h in request.headers for h in FORWARDED)


def foreign_request(request) -> str | None:
    """Why a request is not the studio's own page or app asking, or None. The studio has no sign-in on this computer,
    so a page of any website open in its browser could otherwise ask it for things:
    - a request from this computer under another name (a web page whose name was pointed at 127.0.0.1) is refused;
    - a request that changes something and comes from another site's page (its Origin is not the studio's) is refused.
    The iPhone app and scripts send no Origin, and are let through as before (the phone still needs its key).
    A request passed on from elsewhere (passed_on) is checked by its key instead of its name."""
    host = request.headers.get("host") or ""
    if request.client and request.client.host in LOOPBACK and not passed_on(request):
        name = host_name(host)
        if name not in own_names() and not name.endswith(".localhost"):
            return "this studio answers this computer only as 127.0.0.1 or localhost"
    if request.method.upper() not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin is not None:
            try:
                theirs = urllib.parse.urlsplit(origin).netloc.lower()
            except ValueError:
                theirs = ""
            if not theirs or theirs != host.strip().lower():
                return "this studio takes changes only from its own page"
        elif (request.headers.get("sec-fetch-site") or "").lower() == "cross-site":
            return "this studio takes changes only from its own page"
    return None


def listen(host, key) -> dict:
    """uvicorn's address arguments: {"host", "proxy_headers"}. With a phone key the studio listens on the local network
    (0.0.0.0 in place of the default 127.0.0.1); without one it never does, as it has no other sign-in (SystemExit).
    uvicorn would otherwise take a request's address from its X-Forwarded-For header when it comes from 127.0.0.1."""
    if key and host == "127.0.0.1":  # the iPhone app on this Wi-Fi, with its key
        host = "0.0.0.0"
    if not key and host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"The studio has no sign-in, so it listens on {host} only with a phone key ({PHONE_KEY}, "
                         "made by scripts/make_iphone.sh): without one, leave out --host.")
    return {"host": host, "proxy_headers": False}


def phone_key():
    """The key the iPhone app brings (in the workspace), or None: then the studio is for this computer only."""
    try:
        key = (config.workspace() / PHONE_KEY).read_text().strip()
    except OSError:
        return None
    return key or None


def create_app(engine, sample_ep="", builder=None, splitter=None, bank_builder=None, editor=None, line_checker="auto", designer=None,
               key=None):
    """The web app around one speech engine. sample_ep: the episode shown as the sample chapter ("" = none).
    The commands run in the background, each with a stand-in in the tests:
    builder       builds an uploaded voice (default: `kakapo addvoice` in the pipeline's environment)
    splitter      finds the speakers of a recording (default: `kakapo speakers` in the diarization environment)
    bank_builder  builds a voice bank from an audiobook (default: `kakapo buildbank` in the pipeline's environment)
    editor        edits a line's recording (default: services/edit.py's EditService, an edit_speech/1 plugin's worker in
                  the pool of the plan jobs, in the speech engine's GPU lane)
    designer      designs voices from a spec file (default: `kakapo design --spec` in the pipeline's environment)
    line_checker  hears a book's generated lines: an object with transcribe(path) (default: default_checker())
    key           the phone's key (phone_key()): a request from another computer is answered only with it (401 otherwise)"""
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        conversation_service.turns.close()
        conversation_service.attachments.close()
        if native_files := getattr(app.state, "files", None):
            native_files.close()
        voice_jobs.close()
        workflow.close()
        editor.close()
        engine.close()  # never leave the model's process behind when the server stops
        plans.pool.stop_all()
        try:
            llm.unload()
        except Exception as ex:  # the studio still stops
            print(f"could not unload the chat model: {ex}", flush=True)

    app = FastAPI(title="Audiobook Studio", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def own_page_only(request: Request, call_next):
        """No other website's page may drive the studio through this computer's browser (foreign_request)."""
        why = foreign_request(request)
        if not why and not key and passed_on(request):  # without a phone key the studio is this computer's only
            why = "this studio answers this computer only: a request passed on from elsewhere needs a phone key"
        if why:
            return JSONResponse({"detail": why}, status_code=403)
        return await call_next(request)

    from kakapo.studio import jobs_api
    # projects, tracks, clips, artifacts (docs/design/CONTRACTS.md section 5), and plans run on them by plugins
    # one pool of plugin workers for plan jobs and the audiobook's lines (services/speak.py): one worker per model
    plans = jobs_api.mount(app, engine.root, gpu_lock=getattr(engine, "lock", None), pool=engine.speech.pool if hasattr(engine, "speech") else None)
    from kakapo.studio import book_bridge_api
    # a chapter opened as a project (book_bridge.py), in the same project store
    app.include_router(book_bridge_api.make_router(engine.root, pace=lambda: engine.pace, store=plans.store))
    from kakapo.studio.conversation import files
    files.mount(app, plans.store)
    from kakapo.studio import chapter_strip_api
    # the timeline strip under a chapter's lines (chapter_strip.py): its layout and the chapter's own tracks
    app.include_router(chapter_strip_api.make_router(engine.root, pace=lambda: engine.pace, store=plans.store))
    from kakapo.studio.archive_api import make_router as make_archive_router
    app.include_router(make_archive_router(engine.root, store=plans.store))  # a project as one .vsproj file, and duplicates
    from kakapo.studio import models_api
    model_controls = models_api.mount(app, engine, on_plugins_changed=plans.refresh)

    if key:
        @app.middleware("http")
        async def phone_only_with_key(request: Request, call_next):
            """This computer as always; anyone else only with the key (the studio has no other sign-in)."""
            if request.client and request.client.host in LOOPBACK and not passed_on(request):
                return await call_next(request)
            given = request.headers.get("x-kakapo-key") or request.query_params.get("key") or ""
            if hmac.compare_digest(given.encode(), key.encode()):
                return await call_next(request)
            return JSONResponse({"detail": "this studio needs its phone key"}, status_code=401)
    P, CACHE = engine.root, engine.cache
    takes = feedback.Record(P)  # what was made and what became of it; never sent anywhere
    if editor is None:
        from kakapo.services.edit import EditService

        # loads nothing until the first edit; one worker with a project's Change the Words steps (the plan jobs' pool),
        # which makes room for itself as every plugin worker does (memory.py)
        editor = EditService(P, pool=plans.pool, registry=lambda: plans.registry)
    # the models that load on demand, so each makes room for the next (memory.py): unloaded only when in the way. The
    # speech model's worker is a resident of the plugins' pool, named by its plugin's id (runtime/pool.py)
    # the chat model in this process (llm_builtin.py: a folder of the user's own, or when its plugin's worker cannot start);
    # a bundled chat plugin's worker is a resident of its own, named by the plugin's id (llm.py, runtime/pool.py)
    memory.register("llm", llm_builtin.loaded, lambda: llm_builtin.need_gb(llm_builtin.loaded_path()), llm_builtin.unload, last_used=lambda: llm_builtin.LAST_USED["t"])
    loading = threading.Lock()
    direct_stop = threading.Event()  # set by /api/direct/cancel while a passage is being directed
    from kakapo.studio import books_api, exports_api, voices_api
    from kakapo.studio.book_workflow import BookWorkflow
    from kakapo.studio.voice_jobs import VoiceJobs

    voice_jobs = VoiceJobs(engine, designer)
    TAGS = LazyJson(os.path.join(P, "outputs/asr_tags.json"))  # read when first needed, not at start-up
    VREP = LazyJson(os.path.join(P, "work/sel/voices.json"))
    MAN = LazyJson(os.path.join(P, "work/episodes_all.json"))


    def url_of(path):
        return "/audio?path=" + urllib.request.quote(os.path.relpath(os.path.join(P, path), P))  # clip paths are absolute or relative to the workspace


    # The desktop app and browser use the same origin, workspace and API. Vite emits a
    # head fragment with content-hashed assets. Keep /next/ working for bookmarks.
    if (WEB / "assets").is_dir():
        app.mount("/next/assets", HashedAssets(directory=WEB / "assets"), name="studio-assets")

    @app.get("/", response_class=HTMLResponse)
    @app.get("/next/", response_class=HTMLResponse)
    def index():
        try:
            return studio_html()
        except MissingBundle as ex:
            return HTMLResponse(str(ex), status_code=503)

    @app.get("/icon.svg")
    def icon():  # the page's icon in a browser tab and in an app window
        return FileResponse(PAGE.with_name("icon.svg"), media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


    def in_workspace(full):  # a real path inside the workspace (not a folder beside it whose name starts the same)
        return full.startswith(os.path.realpath(P) + os.sep)

    @app.get("/audio")
    def audio(path: str):
        """A recording of the workspace: only audio (and video) files, never its settings or keys."""
        full = os.path.realpath(os.path.join(P, path))
        if not in_workspace(full) or os.path.splitext(full)[1].lower() not in MEDIA or not os.path.isfile(full):
            raise HTTPException(404)
        return FileResponse(full, headers={"Cache-Control": "no-store"})


    @app.get("/api/info")
    def info():
        from kakapo.tts.engine import DELIVERY_ALPHA, MOOD_STRENGTH  # the engine module is loaded by now (build_engine)

        fx = engine.speech.facts()  # what the speech model's manifest says it takes: the page decides its controls by these
        name, version = engine.shown()
        proof = getattr(app.state, "files_proof", None)
        return {**({"filesProof": proof} if proof else {}),
                **({"launchId": app.state.launch_id} if getattr(app.state, "launch_id", None) else {}),
                "engine": name, "model": engine.exp, "version": version, "speech": engine.version, "facts": fx,
                "status": engine.status(), "started": STARTED, **voices_api.voice_summary(engine, VREP, url_of),
                "first_person": TAGS.get("first_person") if engine.meta["audiobook"] else None, "moods": MOODS, "llm": llm.ready(),
                "gap_same": engine.pace["gap_same"], "gap_change": engine.pace["gap_change"],
                "defaults": {"delivery_strength": DELIVERY_ALPHA, "mood_strength": MOOD_STRENGTH},
                # how strongly every line's direction is applied (a share of what the line asks for), and the step that is
                # for a model directed in words (tts/degree.py)
                "direction": direction(), "direction_level": degree.level(direction()), "direction_default": config.DIRECTION,
                # how many clips of a voice the model hears for a line (shown when its manifest's refs max is above 1)
                "ref_clips": getattr(engine, "ref_clips", None), "ref_clips_default": config.REF_CLIPS, "ref_clips_max": config.REF_CLIPS_MAX,
                # how many lines of a chapter it makes at once (null when its manifest has no batch option)
                "batch": batch_now(fx) if fx["batch"] else None, "batch_default": (fx["batch"] or {}).get("default"),
                "batches": (fx["batch"] or {}).get("choices"),
                # seconds without a line after which the speech model is unloaded (0: never)
                "idle_unload_s": getattr(engine, "idle_unload_s", None), "idle_unload_default": config.IDLE_UNLOAD_S,
                # what the speech model has an input for, from its manifest's [op.x]
                "controls": {k: fx[k] for k in ("speed", "pitch", "hold")},
                # the sounds a line can start with, as the model takes them (events vocab), and how each is shown (events labels)
                "sounds": sounds(fx), "sound_labels": fx["sound_labels"]}

    def batch_now(fx=None):
        """Lines of a chapter the speech model makes at once: Batch under Models when it is one of the model's batch
        choices, else the model's own default; 1 for a model with no batch option."""
        return generation_settings.batch_now(engine, fx)

    def sounds(fx=None):
        return director.sounds_for((fx or engine.speech.facts())["sounds"])  # the director's markers the model has

    def direction():
        return float(getattr(engine, "direction", 1.0))  # an engine without the setting applies direction as it is asked

    def update_generation(**values):
        try:
            return generation_settings.set_preferences(engine, **values)
        except ValidationError as ex:
            raise HTTPException(400, ex.errors()[0]["msg"]) from None

    @app.post("/api/direction")
    def set_direction(r: DirectionReq):
        return update_generation(direction=r.strength)

    @app.post("/api/idle_unload")
    def set_idle_unload(r: IdleUnloadReq):
        return update_generation(idle_unload_s=r.seconds)

    @app.post("/api/ref_clips")
    def set_ref_clips(r: RefClipsReq):
        return update_generation(ref_clips=r.n)

    @app.post("/api/batch")
    def set_batch(r: BatchReq):
        return update_generation(batch=r.n)

    @app.get("/api/sample")
    def sample(n: int = 40):
        ep = sample_ep
        if not engine.meta["audiobook"] or not engine.bank or ep not in MAN or ep not in TAGS.get("labels", {}):
            return {"title": "", "lines": []}  # the sample chapter belongs to the audiobook's voices
        sents, labs = read_json(os.path.join(P, MAN[ep]["sentences"]), []), TAGS["labels"][ep]
        lines = []
        for s, l in zip(sents, labs):
            v = l if l in engine.bank else engine.narrator()
            if lines and lines[-1]["label"] == l and s["start"] - lines[-1]["end"] < 0.8 and len(lines[-1]["text"]) + len(s["text"]) <= 90:
                lines[-1].update(text=lines[-1]["text"] + s["text"], end=s["end"])
            else:
                lines.append({"label": l, "voice": v, "text": s["text"], "start": s["start"], "end": s["end"], "mood": "auto"})
            if len(lines) > n:
                break
        lines = lines[:n]
        for x in lines:
            x["orig"] = f"/api/orig?ep={ep}&start={x['start']:.2f}&end={x['end']:.2f}"
        return {"title": f"Held-out episode {ep} (never used for training)", "lines": lines}


    @app.get("/api/orig")
    def orig(ep: str, start: float, end: float):
        if ep not in MAN:
            raise HTTPException(404)
        out = os.path.join(CACHE, f"orig_{ep}_{start:.2f}_{end:.2f}.wav")
        if not os.path.exists(out):
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}",
                            "-i", os.path.join(P, MAN[ep]["src"]), "-ac", "1", "-ar", "24000", out], check=True)
        return FileResponse(out)

    narration = Narration(engine, takes, url_of, voice_jobs.bank_busy)
    narration.mount(app)

    # ---------------- editing a line's recording (dots.tts.edit)
    @app.get("/api/edit/info")
    def edit_info():
        """Every edit and option the model offers, with their limits; whether the editing model is installed."""
        return {**speech_edit.info(), "available": editor.available, "status": editor.status()}

    @app.post("/api/edit/compile")
    def edit_compile(r: EditReq):
        """The instructions the model would be given (one per pass) and the words it would say; for instructions written
        by hand, also the edits they make. Checks the edits; nothing is generated."""
        try:
            if r.instructions is not None:
                return speech_edit.compile_code(r.text, r.instructions)
            return speech_edit.compile_edit(r.text, r.ops, r.enhance)
        except speech_edit.EditError as ex:
            raise HTTPException(400, str(ex)) from ex

    ANCHOR_CLIPS = 8

    def voice_anchor(voice, ref_id):
        """The real recordings speaker guidance keeps the voice of: the line's reference clip and the voice's most typical
        other clips (own_sim), 8 in all. Anchored to them instead of the generated take, edits stayed closer to the real
        voice (CAM++ to 12 held-out clips: +0.10 on average, 4 of 4 cases; docs/VERIFIED.md). None (the take's own voice)
        for a voice with no clips, a variant that does not take them (the makers' PyTorch runtime always uses the
        source's own voice print: its manifest says so), or an uploaded recording."""
        if not voice or not editor.takes("speaker_audio"):
            return None
        clips = [c for c in engine.bank.get(voice, []) if c.get("audio") and os.path.isfile(os.path.join(P, c["audio"]))]
        first = [c for c in clips if c.get("id") == ref_id]
        rest = sorted((c for c in clips if c.get("id") != ref_id), key=lambda c: -float(c.get("own_sim") or 0))
        pick = (first + rest)[:ANCHOR_CLIPS]
        return [os.path.join(P, c["audio"]) for c in pick] or None

    @app.post("/api/edit")
    def edit(r: EditReq):
        """A new take of the line: its recording at `path`, changed as the edits say."""
        from kakapo.services.edit import NOT_INSTALLED, NotInstalled
        from kakapo.services.edit import Cancelled as EditCancelled

        full = os.path.realpath(os.path.join(P, r.path))
        if not full.startswith(os.path.realpath(P) + os.sep) or not os.path.isfile(full):
            raise HTTPException(400, "the line's recording is gone; generate it again")
        if not editor.available:
            raise HTTPException(400, NOT_INSTALLED)
        if reason := voice_jobs.bank_busy():
            raise HTTPException(409, reason)
        anchor = voice_anchor(r.voice, r.ref_id)
        try:
            out = editor.edit(full, r.text.strip(), r.ops, r.enhance, r.options, job=r.job, instructions=r.instructions, speaker_audio=anchor)
        except speech_edit.EditError as ex:
            raise HTTPException(400, str(ex)) from ex
        except EditCancelled as ex:
            raise HTTPException(409, "cancelled") from ex
        except NotInstalled as ex:
            raise HTTPException(400, str(ex)) from ex
        except Exception as ex:
            raise HTTPException(500, f"editing failed: {ex}") from ex
        return {**out, "url": url_of(out["path"]) + f"&t={int(time.time())}", "path": os.path.relpath(out["path"], P), "anchor_clips": len(anchor or [])}

    @app.post("/api/edit/plan")
    def edit_plan(r: EditPlanReq):
        """A note in words -> proposed edits on the line (the local LLM), for the page to show before anything is made."""
        if not r.text.strip() or not r.note.strip():
            raise HTTPException(400, "a line and a note are needed")
        if not ensure_llm():
            raise HTTPException(503, "the local LLM is not available; add the edits by hand")
        try:
            return speech_edit.plan_note(r.text.strip(), r.note)
        except speech_edit.EditError as ex:
            raise HTTPException(400, str(ex)) from ex

    # ---------------- text -> lines (LLM with rule fallback)
    def ensure_llm():
        """True when the chat model is loaded (loads it on first use; one loader at a time)."""
        if llm.ready():
            return True
        # room for the chat model: what is in the way is unloaded (a line being made finishes first)
        memory.make_room(*llm.room(), wait=True)
        with loading:
            try:
                llm.ensure()
            except Exception as ex:
                print("LLM not available:", ex, flush=True)
        return llm.ready()


    @app.post("/api/parse")
    def parse(r: ParseReq):
        """Text -> lines with speaker and mood. Nothing is cast here: a character without a voice of their own is read by
        the narrator, and is listed in `unknown`, until the user gives them a voice (Speakers in the page; /api/cast does it
        automatically when asked)."""
        if not r.text.strip():
            return {"lines": [], "method": "none", "unknown": [], "cast": {}}
        say = lambda m: print(m, flush=True)
        if not engine.bank:
            raise HTTPException(400, "this voice bank has no voices yet: add one first")
        lines, method = script.split_text(r.text, engine.bank, ensure_llm=ensure_llm, alias=engine.aliases(), log=say, narrator=engine.narrator())
        unknown = sorted({l["label"] for l in lines if (l["label"] not in engine.bank or l["label"] == engine.narrator()) and l["label"] not in ("NARRATOR", "OTHER")})
        return {"lines": lines, "method": method, "unknown": unknown, "cast": {}}

    @app.post("/api/cast")
    def recast(r: CastReq):
        """Give the characters of a chapter who have no voice yet a voice, only when the user asks for it (Cast
        Automatically). A character whose lines already have a voice keeps it; in a book, one who has a voice in the book
        gets that voice; the others (new characters) are cast by the LLM from the given voices (None: the whole bank),
        apart from the voices already speaking in the chapter. everyone: every character is cast again instead (Cast
        Everyone Again; in a book, what they get is their voice in the book from then on). Returns the voice of every line,
        what casting chose (`cast`) and what the book gave (`kept`)."""
        from kakapo.studio.casting import cast_chapter

        return cast_chapter(r, engine, shelf, ensure_llm, save=True)


    # ---------------- export + custom voices


    @app.post("/api/direct")
    def direct(r: DirectReq):
        """The director: how each line should be spoken, from the story around it, as the speech model takes it: in words, by the
        narrator's real clip to copy, or by a mood. `mode` in the answer says which; "" for a model with none of them, whose lines
        are left as they are without asking the chat model. A page that sends "clips" for every model not directed in words still
        gets what its model takes."""
        if r.mode not in (None, *director.MODES):
            raise HTTPException(400, "mode must be one of " + ", ".join(director.MODES))
        fx = engine.speech.facts()
        mode = fx["direct"]
        if r.mode == "words" and mode != "words":
            raise HTTPException(400, "the director's words are for a speech model directed in words: choose one under Models")
        if r.mode not in (None, "words") and mode == "words":
            raise HTTPException(400, "this speech model is directed in words: the director writes words for each line (mode \"words\")")
        if not mode:
            return {"sheets": {}, "stopped": False, "story": None, "model": None, "mode": mode}
        if not ensure_llm():
            raise HTTPException(503, llm.why_not())
        nums = [n for n in r.nums if 1 <= n <= len(r.lines)]
        direct_stop.clear()
        story = story_of(r.lines)  # the whole text read once (kept in the cache): who is who and where the story goes
        if r.book_id and r.chapter is not None and r.book_id != books.OWN:
            from kakapo.book_memory import context
            book = books_api.require_book(shelf, r.book_id, r.chapter)
            story = context(story, book, r.chapter, [r.lines[i - 1] for i in nums])
        sheets = director.direct(r.lines, [nums], engine.bank, log=lambda m: print("direct:", m, flush=True), should_stop=direct_stop.is_set, mode=mode,
                                 story=story, sounds=None if mode == "clips" else sounds(fx), facts=fx)
        loaded = llm.loaded_path()
        return {"sheets": sheets, "stopped": direct_stop.is_set(), "story": story, "model": loaded.name if loaded else None, "mode": mode}

    def story_of(lines):
        """The director's summary of the whole text (director.summarize), made once per text and kept in the audio cache."""
        # Reusing a summary from a different model would silently mix two Directors.
        identity = llm.selection_identity()
        source = [identity, [[x.get("label") or x.get("voice"), x.get("text")] for x in lines]]
        key = hashlib.sha1(json.dumps(source, ensure_ascii=False).encode()).hexdigest()[:16]
        path = os.path.join(CACHE, f"story_{key}.json")
        if os.path.exists(path):
            return read_json(path, None)
        story = director.summarize(lines, log=lambda m: print("direct:", m, flush=True))
        if story and identity == llm.selection_identity():
            write_json(path, story, sync=False)
        return story

    @app.post("/api/direct/cancel")
    def cancel_direct():
        """Stop directing: no further LLM request is made, and the passage being directed returns the lines decided so far."""
        direct_stop.set()
        return {"ok": True}

    shelf = books.Shelf(P, store=plans.store)
    library = exports.Library(P, shelf, gaps=lambda voices: joining.line_gaps(voices, engine.pace))
    workflow = BookWorkflow(shelf, engine, plans, narration, voice_jobs, takes,
                            checker=default_checker(plans.pool) if line_checker == "auto" else line_checker,
                            ensure_llm=ensure_llm, story_of=story_of, batch_now=batch_now, levels=LEVELS)
    voice_controls = voices_api.mount(app, engine, shelf=shelf, jobs=voice_jobs, editor=editor, url_of=url_of, ensure_llm=ensure_llm, narration=narration, plans=plans,
                     builder=builder, splitter=splitter, bank_builder=bank_builder)
    book_controls = books_api.mount(app, workflow, library, url_of, studio=lambda: conversation_service)
    from kakapo.studio import conversation
    conversation_service = conversation.mount(app, workflow, url_of, models=model_controls, voices=voice_controls, books=book_controls,
                                              exports=library)
    exports_api.mount(app, engine, shelf, library, takes, url_of, in_workspace, LEVELS)

    # ---------------- the model: progress, stop, memory
    @app.get("/api/desktop/update-ready")
    def update_ready():
        # Read only. Neither a browser nor a plugin can request an install over HTTP.
        busy = (workflow.runner.busy() or voice_jobs.bank_busy() or voice_jobs.processes or voice_jobs.design_lock.locked()
                or plans.has_unfinished_jobs() or model_controls[0].updating() or loading.locked()
                or engine.lock.locked() or engine.progress or editor.progress)
        return {"ready": not busy}

    @app.get("/api/progress")
    def progress():
        """The line being generated (stage, fraction, seconds so far) and the state of the speech model."""
        p = engine.progress or editor.progress
        if p:
            p = dict(p)
            detail = current_progress(p)
            p = {"job": p["job"], "stage": p["stage"], "frac": p["frac"], "elapsed_s": detail["elapsed_seconds"],
                 "expected_s": round(p["expected_s"], 1) if p.get("expected_s") else None, "progress": detail}
        return {"progress": p, "status": engine.status(), "edit": editor.status()}

    @app.post("/api/cancel")
    def cancel():
        """Stop the line being generated; the model stays loaded."""
        return {"ok": True, "cancelled": bool(engine.cancel() or editor.cancel())}

    @app.post("/api/unload")
    def unload():
        """Free memory now: the speech model (loaded again on the next line) and the chat model."""
        engine.unload()
        editor.unload()
        llm.unload()
        return {"ok": True, "status": engine.status()}

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__, "engine": engine.model_name, "voices": len(engine.voices()), "started": STARTED}

    return app


def watch_parent(pid, on_gone, every=2.0):
    """Calls on_gone() once process `pid` has ended (checked every `every` seconds, in a daemon thread). Kakapo.app
    starts its own studio with KAKAPO_PARENT_PID set to itself: a studio left by an app that crashed or was force
    quit stops by itself, models and all, instead of answering the next app with old code."""
    def watch():
        while process_alive(pid):
            time.sleep(every)
        on_gone()

    t = threading.Thread(target=watch, name="watch-parent", daemon=True)
    t.start()
    return t


@contextlib.contextmanager
def locked_workspace(*, mode, port=None, launch_id=None):
    """Own the workspace before enter_workspace() can migrate any models."""
    root = config.workspace()
    if not root.is_dir():
        raise SystemExit(f"workspace folder not found: {root} (set KAKAPO_WORKSPACE or run from the workspace)")
    with hold_workspace(root / "work", mode=mode, port=port, launch_id=launch_id):
        os.environ["KAKAPO_WORKSPACE"] = str(root)  # resolve relative paths before chdir
        config.enter_workspace()
        config.ensure_ffmpeg()
        _restore_settings(root)
        yield root


def _restore_settings(root):
    saved = WorkspaceSettings(root).read()  # the models last chosen in the studio
    if saved.get("llm_path") and "KAKAPO_LLM_PATH" not in os.environ:  # the chat model's folder chosen under Models
        os.environ["KAKAPO_LLM_PATH"] = saved["llm_path"]
    if saved.get("speech") and "KAKAPO_SPEECH" not in os.environ:  # the speech model chosen under Models, while it is there
        from kakapo.runtime import registry
        from kakapo.services import speak as speak_service

        if saved["speech"] in [c["id"] for c in speak_service.choices(registry.load(workspace=root), root) if c["available"]]:
            os.environ["KAKAPO_SPEECH"] = saved["speech"]
    if isinstance(saved.get("direction"), (int, float)) and "KAKAPO_DIRECTION" not in os.environ:  # the strength set in the studio
        os.environ["KAKAPO_DIRECTION"] = str(saved["direction"])
    if isinstance(saved.get("ref_clips"), int) and "KAKAPO_REF_CLIPS" not in os.environ:  # Voice clips set in the studio
        os.environ["KAKAPO_REF_CLIPS"] = str(saved["ref_clips"])
    batch = saved.get("batch", saved.get("drama_batch"))  # Batch set in the studio (kept as "drama_batch" before 2026-12-08)
    if isinstance(batch, int) and "KAKAPO_BATCH" not in os.environ:
        os.environ["KAKAPO_BATCH"] = str(batch)
    if isinstance(saved.get("idle_unload_s"), (int, float)) and "KAKAPO_IDLE_UNLOAD_S" not in os.environ:  # Unload when idle
        os.environ["KAKAPO_IDLE_UNLOAD_S"] = str(saved["idle_unload_s"])


def configured_app(root, *, key=None, sample_ep=None):
    """Call inside locked_workspace. Only the explicit server mode passes a phone key."""
    if sample_ep is None:
        held_out = read_json(os.path.join(root, "work/sel/voices.json"), {}).get("test_eps") or []
        sample_ep = held_out[-1] if held_out else ""
    return create_app(build_engine(), sample_ep, key=key)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo studio", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this machine only)")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--sample_ep", default=None, help="episode shown as the sample chapter (default: the first held-out episode, if any)")
    ap.add_argument("--launch-id", help=argparse.SUPPRESS)  # non-secret launch.sh session marker
    args = ap.parse_args(argv)
    try:
        with locked_workspace(mode="launcher" if args.launch_id else "server", port=args.port, launch_id=args.launch_id) as root:
            _serve(root, args)
    except WorkspaceBusy as exc:
        print(exc, flush=True)
        raise SystemExit(73) from None


def _serve(root, args):
    key = phone_key()
    where = listen(args.host, key)
    args.host = where["host"]
    import socket

    family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    with socket.socket(family) as listener:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        listener.setsockopt(socket.SOL_SOCKET, exclusive if exclusive is not None else socket.SO_REUSEADDR, 1)
        try:
            listener.bind((args.host, args.port))
        except OSError:
            raise SystemExit(f"Cannot bind Studio to {args.host} on port {args.port}. Check the address or select a free port.") from None
        # Keep the original socket through startup, including the Windows exclusive bind.
        args.port = listener.getsockname()[1]
        app = configured_app(root, key=key, sample_ep=args.sample_ep)
        app.state.launch_id = args.launch_id
        _run_server(app, args, key, where, listener)


def _run_server(app, args, key, where, listener):
    import uvicorn

    service = uvicorn.Server(uvicorn.Config(app, port=args.port, log_level="warning", **where))
    shown = "localhost" if args.host in ("127.0.0.1", "0.0.0.0", "localhost") else args.host
    print(f"Kakapo is running at http://{shown}:{args.port}  (open it in your browser; Ctrl-C stops it)", flush=True)
    if key and args.host == "0.0.0.0":
        print(f"The iPhone app can reach it on this network ({PHONE_KEY}); other computers need the key.", flush=True)
    parent = os.environ.get("KAKAPO_PARENT_PID", "").strip()
    if parent.isdigit():
        # A signal to ourselves would terminate Python immediately on Windows.
        def gone():
            print(f"The app that started this studio (process {parent}) has ended: stopping.", flush=True)
            service.should_exit = True

        watch_parent(int(parent), gone)
    service.run(sockets=[listener])


if __name__ == "__main__":
    main()
