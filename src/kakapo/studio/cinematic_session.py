"""Audition a local soundtrack without writing takes, then add it as editable tracks.

Each audition authorizes one exact mix for a short time. Retain digests and
track handles in memory, never dialogue, rendered samples or filesystem paths.
"""

from __future__ import annotations

import json
import secrets
import tempfile
import time
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import ClassVar

import numpy as np
import soundfile as sf
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from kakapo import llm
from kakapo.cinematic import acoustics, direction
from kakapo.cinematic.dsp import RATE
from kakapo.cinematic.levels import dialogue_gain, master_gain
from kakapo.cinematic.plan import ACTIONS, ARCS, LAYERS, SETTINGS, Line, Sound, Spot, script_hash
from kakapo.cinematic.render import MAX_LINES, OP, arrange, protect, review_mix
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore, hidden
from kakapo.runtime import policy, protocol

from . import backing
from .requests import body_of, project_call
from .review_media import STALE, Media, StaleReview, _revision
from .review_request import Fields, Key, Term
from .review_request import Request as ReviewRequest
from .scene_alignment import recover, saved_words
from .score_session import CONFLICT, _snapshot

LIMIT = "Use a scene of 2–90 seconds with up to 32 dialogue clips and short source files."
EXPIRED = "This score preview expired. Preview it again."
INCOMPLETE = "Finish all the clips before scoring the scene."
NO_DIRECTOR = "The local Director could not read this scene. Choose the music yourself."


class SceneRequest(Fields):
    revision: Key
    op: ClassVar[str] = "direction"

    @property
    def args(self):
        return self.model_dump()


class Brief(SceneRequest):
    mood: Term
    setting: Term
    clear: Term | None = None
    anchor: Term | None = None
    effect: Term | None = None
    align: bool = False
    balance: bool = False
    op: ClassVar[str] = OP


@dataclass(frozen=True)
class Audition:
    pid: str
    brief: Brief
    snapshot: bytes
    current: str
    candidate: str
    tracks: str
    resolved: tuple[Spot, ...]
    expires: float
    # Where the model heard the editor's cue in its line (acoustics.locate), reused on apply.
    located: Sound | None = None


@dataclass(frozen=True)
class Undo:
    token: str
    revision: str
    layers: list[str]
    muted: list[str]
    gains: dict[str, float]
    reused: set[str]

    def details(self):
        return dict(undo=self.token, revision=self.revision, layers=len(self.layers), balanced=len(self.gains))


def _dialogue(project, times):
    if project.channels != 2 or project.sample_rate != RATE:
        raise ProjectError("Choose a stereo project at 44.1 kHz.")
    if project.reference or project.extra.get("link") or any(t.solo or hidden(t) or t.extra.get(LOCKED) for t in project.tracks):
        raise ProjectError("Use an unlocked audio project and turn off solo.")
    if (len(project.clips) > 80 or len(project.tracks) > 32 or not times
            or not 2 <= max(s + d for s, d in times.values()) <= 90):
        raise ProjectError(LIMIT)
    if (sum(len(t.clips) for t in project.tracks) != len(project.clips)
            or len(times) != len(project.clips) or len({t.id for t in project.tracks}) != len(project.tracks)
            or any(c not in project.clips or project.clips[c].track != t.id for t in project.tracks for c in t.clips)):
        raise ProjectError(INCOMPLETE)
    lines, mute = [], []
    for track in project.tracks:
        if track.mute or not track.clips:
            continue
        if track.kind in {"music", "effects"}:
            mute.append(track.id)
        elif track.kind == "dialogue":
            lines.extend(track.clips)
        else:
            raise ProjectError("Mute the reference first.")
    if not 1 <= len(lines) <= MAX_LINES:
        raise ProjectError("Use one to 32 playing dialogue clips.")
    if any(c.status != "ok" or not c.take or times[c.id][1] <= 0 for c in project.clips.values()):
        raise ProjectError(INCOMPLETE)
    return sorted(lines, key=lambda cid: times[cid][0]), mute


def _line(clip, timing, brief=None):
    start, seconds = timing
    payload = clip.payload
    scene = payload.get("scene") or {}
    if not isinstance(scene, dict):
        raise ProjectError("Check the scene directions on the dialogue clips.")
    said = payload.get("said")
    text = said.get(clip.take) if isinstance(said, dict) else None
    text = text or payload.get("text") or ""
    # The script and its actions may fall outside an edited clip.
    if clip.trim.get("start_s") or clip.trim.get("end_s") is not None:
        text, scene = "", {}
    if not isinstance(text, str) or len(text) > 1600:
        raise ProjectError("Split a long dialogue clip into shorter lines.")
    narrator = str(payload.get("speaker") or "").casefold() in ("narrator", "旁白")
    role = scene.get("role") or ("N" if narrator else "M")
    silence = scene.get("silence") is True
    no_music = bool(brief and brief.clear == clip.id) or scene.get("no_music") is True
    cue = brief.effect if brief and brief.anchor == clip.id else scene.get("cue")
    timings = ()
    marks = scene.get("alignment")
    if isinstance(marks, dict) and marks.get("take") == clip.take and marks.get("script") == script_hash(text):
        timings = marks.get("words")
    if not timings:
        timings = saved_words(clip, text, seconds)
    muted = scene.get("muted") or ()
    if not isinstance(muted, (list, tuple)) or not set(muted) <= set(LAYERS):
        raise ProjectError("Check the scene directions on the dialogue clips.")
    return Line(clip.id, role, text, start, start + seconds, str(scene.get("emotion") or "")[:256],
                str(scene.get("intent") or "")[:512], cue, timings, silence, no_music=no_music,
                hushed=scene.get("hushed") is True, muted=tuple(muted))


def _script(project, rows):
    """Share only consecutive numbers, anonymous parts and current spoken text.

    A missing or trimmed line can change the whole reading. Leave those scenes
    to the editor. Never pass a clip title, voice name or direction to chat.
    """
    cast, script = {}, []
    for row in rows:
        clip = project.clip(row.id)
        if min(clip.gain_db, project.track(clip.track).gain_db) <= -60:
            continue
        text = " ".join(row.text.split())
        said = clip.payload.get("said")
        if not text or (said is not None and (not isinstance(said, dict) or not said.get(clip.take))):
            return []
        name = str(clip.payload.get("speaker") or row.role)
        role = "NARRATOR" if row.role == "N" else cast.setdefault(name, chr(65 + len(cast)) if len(cast) < 26 else "OTHER")
        script.append((role, text))
    return script if len(script) >= 2 and sum(len(text) for _, text in script) <= 4096 else []


def _direction(media, lines, request):
    project = media.project
    rows = [_line(project.clip(cid), media.times[cid]) for cid in lines]
    script = _script(project, rows)
    complete = llm.local_completion(project) if script else None
    if not complete:
        raise ProjectError(NO_DIRECTOR)
    for cid in lines:
        media._read(project.clip(cid).take)
    before = _approval(media, request)
    try:
        mood = direction.suggest(script, complete)
        place = direction.setting(script, complete)
    except Exception as exc:
        # A worker error can include its prompt or model path.
        raise ProjectError(NO_DIRECTOR) from exc
    with media.store.lock:
        media.verify()
        if before != _approval(media, request):
            raise StaleReview(STALE)
    return dict(suggestion=mood, setting=place)


def _locate(project, rows, brief):
    """A manual cue sits on its line. With a local chat model, the model quotes where in the line it is heard."""
    row = next((r for r in rows if r.id == brief.anchor and r.text.strip()), None)
    complete = llm.local_completion(project) if row else None
    if not complete:
        return None
    try:
        return acoustics.locate(row.text, brief.effect, complete)
    except Exception:
        # A worker error can include its prompt or model path. The cue stays on its line.
        return None


def _stage(media):
    """Bound source decoding independently of timeline length and trim."""
    private = ProjectStore(media.folder)
    total_bytes = total_seconds = 0
    for clip in media.project.clips.values():
        key = clip.take
        path = media.store.recording_path(key)
        total_bytes += path.stat().st_size
        if total_bytes > 256 * 1024**2:
            raise ProjectError(LIMIT)
        path = media._read(key)
        source = sf.info(path)
        total_seconds += source.duration
        if (not 8000 <= source.samplerate <= 192000 or source.channels not in (1, 2)
                or not 0 < source.duration <= 120 or total_seconds > 540):
            raise ProjectError(LIMIT)
        if private.artifacts.put(path, share=True) != key:
            raise StaleReview(STALE)
    if private.times(media.project) != media.times:
        raise StaleReview(STALE)
    return private


def _blocked(report, peak):
    if peak > mixdown.CEILING or any(i["code"] == "true_peak" for i in report["findings"]):
        return "peak"
    if {"masking", "loudness", "music_break", "stereo"} & report["missing"].keys():
        return "missing"
    if any(i["code"] in {"masked_dialogue", "dialogue_cancellation", "music_over_line", "phase"} for i in report["findings"]):
        return "overlap"
    return None


def _approval(media, brief):
    """Imported private auditions carry a voice reference digest without its recording."""
    project, assets = media.project, media.store.artifacts
    detached = set()
    if project.policy == "personal" and project.extra.get("training_allowed") is False:
        for key in media.stamps:
            record = assets.record(key)
            args = record.get("args") or {}
            if (record.get("received") and record.get("op") == "speak/1"
                    and isinstance(args, dict) and args.get("scope") == "local_evaluation"
                    and args.get("training_allowed") is False):
                detached.update((key, k) for k in record.get("inputs") or [] if assets.valid_key(k))
    return _snapshot(media, brief, detached=detached)


def _level_dialogue(project, assets, rows):
    """Work on the audition copy. Preserve the track faders and any silent edits."""
    original = {}
    for row in rows:
        clip = project.clip(row.id)
        track = project.track(clip.track)
        if min(clip.gain_db, track.gain_db) <= -60:
            continue
        wave, rate = mixdown.read_take(assets.path(clip.take), clip.trim)
        if not np.isfinite(wave).all():
            raise ProjectError("One of the clips contains invalid audio.")
        wave = mixdown.resample(wave, rate, RATE)
        if np.max(np.abs(wave), initial=0) < 1e-5:
            continue
        original[row.id] = clip.gain_db
        gain = dialogue_gain(wave, RATE, clip.pan, row.quiet()) - track.gain_db
        clip.gain_db = float(np.clip(gain, -60, 24))
    return original


def _render(private, project, rows, brief, resolved, current_digest):
    # The same recording and brief should sound identical across independent
    # imports. Four harmony rotations alone can repeat an entire archived stem.
    seed = int(current_digest[:16], 16) + 1
    assets = private.artifacts
    gains = _level_dialogue(project, assets, rows) if brief.balance else {}
    info = arrange(project, assets, rows, mood=brief.mood, setting=brief.setting, chapter=seed,
                   resolved=resolved, performance=np.random.default_rng(seed))
    if not info["music"]:
        raise ProjectError("Leave at least one spoken passage for the music to follow.")
    if brief.anchor and not any(v["line"] == brief.anchor and v["clip"] for v in info["effects"]):
        raise ProjectError("Choose a sound cue outside the silence.")
    info["layers"] = [backing.route(project, project.track(tid)).id for tid in info["layers"]]
    private.settle(project)
    protect(project, assets, info)
    if gains:
        trim = master_gain(project, assets, private.workspace / "level.wav")
        for cid in gains:
            clip = project.clip(cid)
            clip.gain_db = round(float(np.clip(clip.gain_db + trim, -60, 24)), 3)
        for tid in info["layers"]:
            project.track(tid).gain_db = trim
        gains = {cid: db for cid, db in gains.items() if project.clip(cid).gain_db != db}
    mix = mixdown.mix(project, assets)
    if not np.isfinite(mix.audio).all():
        raise ProjectError("One of the clips contains invalid audio.")
    path = private.workspace / "preview.wav"
    sf.write(path, mix.audio, RATE, subtype="PCM_24")
    report = review_mix(project, assets, info, path)
    evidence = report["evidence"]
    masking = evidence.get("masking", {})
    summary = dict(music=[(v["mood"], round(v["start_s"], 2)) for v in info["music"]],
                   effects=[(v["effect"], round(v["start_s"], 2)) for v in info["effects"] if v["clip"]],
                   aligned=sum(bool(v["clip"]) and v["source"] == "aligned" for v in info["effects"]),
                   recognized=sum(any(v["line"] == spot.line and v["effect"] == spot.effect and v["clip"]
                                      for v in info["effects"]) for spot in resolved),
                   breaks=[round(v["start_s"], 2) for v in info["breaks"] if "music" in v["muted"]], rain=info["rain"],
                   avoided=len(info["ducking"]), dips=masking.get("below_target_windows"),
                   margin=masking.get("median_margin_db"), loudness=evidence.get("loudness"),
                   layers=len(info["layers"]), balanced=len(gains), blocked=_blocked(report, mix.peak_before_limit))
    return path, info["layers"], summary, gains


def _publish(store, private, project, layers):
    """Reusing unrelated provenance on a matching content hash is unsafe."""
    keys = {project.clip(cid).take for tid in layers for cid in project.track(tid).clips}
    with ExitStack() as stack:
        fresh = {}
        for key in sorted(keys):
            old = stack.enter_context(store.artifacts.locked_record(key))
            rec = private.artifacts.record(key)
            if old is None:
                fresh[key] = rec
                continue
            if (old.get("received") or any(old.get(k) != rec[k] for k in (
                    "origin", "op", "args", "inputs", "plugin", "licence", "key", "dur", "sample_rate", "channels"))
                    or sha256_file(store.recording_path(key)) != key):
                raise ProjectError(CONFLICT)
        for key, rec in fresh.items():
            value = store.artifacts.put(private.artifacts.path(key), origin="made", op=OP, args=rec["args"],
                                        name=rec["name"], licence=rec["licence"], share=True)
            if value != key:
                raise StaleReview(STALE)
        store.save(project)


def _remember(table, key, item):
    table.pop(key, None)
    while len(table) >= 32:
        table.pop(next(iter(table)))
    table[key] = item


class SceneSession:
    def __init__(self, reviewer):
        self.store = reviewer.store
        self.executor = reviewer.executor
        self.slot = reviewer.slot
        self.pending = {}
        self.undo = {}

    def choices(self, pid):
        project = self.store.load(pid)
        revision = _revision(project)
        previous = self.undo.get(pid)
        if previous and previous.revision == revision:
            return previous.details()
        times = self.store.times(project)
        lines, muted = _dialogue(project, times)
        labels = [dict(id=cid, name=(project.clip(cid).name or cid)[:70], start=times[cid][0]) for cid in lines]
        mood, setting = project.extra.get("mood"), project.extra.get("setting")
        rows = [_line(project.clip(cid), times[cid]) for cid in lines]
        # Mood and setting suggestions come from the chat model (Suggest a direction); Studio reads none from the script.
        can_direct = bool(_script(project, rows)) and llm.local_completion(project) is not None
        mood = mood if mood in ARCS else "mystery"
        setting = setting if setting in SETTINGS else "room"
        return dict(revision=revision, lines=labels, muted=len(muted), moods=list(ARCS), settings=list(SETTINGS), effects=list(ACTIONS),
                    mood=mood, setting=setting, can_direct=can_direct,
                    balance=project.extra.get("chapter_excerpt") is True)

    def request(self, pid, action, body):
        if not self.slot.acquire(blocking=False):
            raise ProjectError("A project review is running. Try again when it finishes.")
        try:
            with tempfile.TemporaryDirectory(prefix="kakapo-scene-") as tmp:
                return self._process(pid, action, body, tmp)
        except ProjectError:
            raise
        except protocol.Cancelled as exc:
            raise ProjectError("The word timing pass stopped.") from exc
        except (ValueError, TypeError, KeyError, OverflowError, OSError, sf.LibsndfileError) as exc:
            raise ProjectError("Check the scene settings and source audio.") from exc
        finally:
            self.slot.release()

    def _process(self, pid, action, body, tmp):
        token = body.get("approval")
        if action in ("preview", "direction"):
            try:
                brief = (Brief if action == "preview" else SceneRequest).model_validate(body)
            except ValidationError:
                raise ProjectError("Choose a mood, setting and optional dialogue line.") from None
            if action == "preview" and (brief.mood not in ARCS or brief.setting not in SETTINGS):
                raise ProjectError("Choose a known mood and setting.")
        elif set(body) != {"approval"} or not isinstance(token, str):
            raise ProjectError(EXPIRED)
        elif action == "undo":
            return self._undo(pid, token, tmp)
        else:
            ticket = self.pending.get(token)
            if (action not in ("current", "apply") or not ticket or ticket.pid != pid
                    or ticket.expires < time.monotonic()):
                raise ProjectError(EXPIRED)
            brief = ticket.brief
        request = ReviewRequest.parse(dict(contract="review/1", revision=brief.revision, workflow="drama", target={"mix": True}))
        media = Media(self.store, pid, request, tmp)
        lines, muted = _dialogue(media.project, media.times)
        if not policy.check_project(media.project, self.store.artifacts)["ok"]:
            raise ProjectError("Resolve the project’s rights checks before scoring it.")
        if action == "direction":
            return _direction(media, lines, brief)
        if brief.clear and brief.clear not in lines:
            raise ProjectError("Choose a playing dialogue line for the music break.")
        if (brief.anchor or brief.effect) and (brief.anchor not in lines or brief.effect not in ACTIONS):
            raise ProjectError("Choose a sound and the dialogue line it belongs to.")
        private = _stage(media)
        before = _approval(media, brief)
        current = media.resolve(request.target).path
        original = sha256_file(current)
        if action == "current":
            media.verify()
            if ticket.snapshot != before or ticket.current != original:
                raise StaleReview(STALE)
            return current.read_bytes(), None

        project = deepcopy(media.project)
        rows = [_line(project.clip(cid), media.times[cid], brief) for cid in lines]
        located = _locate(project, rows, brief) if action == "preview" else ticket.located
        rows = [replace(r, inferred_sound=located) if located and r.id == brief.anchor else r for r in rows]
        for tid in muted:
            project.track(tid).mute = True
        resolved = recover(self.executor, media, private, rows, brief) if action == "preview" else ticket.resolved
        candidate, layers, summary, gains = _render(private, project, rows, brief, resolved, original)
        state = Audition(pid, brief, before, original, sha256_file(candidate), _revision(project),
                         resolved, time.monotonic() + 900 if action == "preview" else ticket.expires, located)
        with self.store.lock:
            media.verify()
            if before != _approval(media, brief):
                raise StaleReview(STALE)
            if action == "preview":
                approval = secrets.token_urlsafe(24)
                _remember(self.pending, approval, state)
                return candidate.read_bytes(), dict(summary, approval=approval)
            if ticket != state or state.expires < time.monotonic():
                raise StaleReview(STALE)
            if summary["blocked"]:
                raise ProjectError("Address the mix warnings before adding tracks.")
            _publish(self.store, private, project, layers)
            reused = set(layers).intersection(t.id for t in media.project.tracks)
            previous = Undo(secrets.token_urlsafe(24), _revision(project), layers, muted, gains, reused)
            _remember(self.undo, pid, previous)
            self.pending = {k: item for k, item in self.pending.items() if item.pid != pid}
            return previous.details()

    def _undo(self, pid, token, tmp):
        previous = self.undo.get(pid)
        if not previous or token != previous.token:
            raise ProjectError(EXPIRED)
        request = ReviewRequest.parse(dict(contract="review/1", revision=previous.revision, workflow="drama", target={"mix": True}))
        media = Media(self.store, pid, request, tmp)
        project = media.project
        for clip in project.clips.values():
            if self.store.recording_path(clip.take).stat().st_size > 256 * 1024**2:
                raise StaleReview(STALE)
            media._read(clip.take)
        with self.store.lock:
            media.verify()
            for tid in previous.layers:
                track = project.track(tid)
                for cid in track.clips:
                    del project.clips[cid]
                if tid in previous.reused:
                    track.clips.clear()
                    track.gain_db = 0.  # Empty neutral lane before the optional mastering trim.
                else:
                    project.tracks.remove(track)
            for tid in previous.muted:
                project.track(tid).mute = False
            for cid, gain in previous.gains.items():
                project.clip(cid).gain_db = gain
            self.store.save(project)
            del self.undo[pid]
            return dict(revision=_revision(project))


def make_router(reviewer):
    scene = SceneSession(reviewer)
    router = APIRouter()
    headers = {"Cache-Control": "no-store"}

    @router.get("/api/projects/{pid}/cinematic")
    def choices(pid: str):
        return JSONResponse(project_call(scene.choices, pid), headers=headers)

    def process(pid, action, body):
        try:
            return scene.request(pid, action, body)
        except StaleReview as exc:
            raise HTTPException(409, str(exc)) from None

    @router.post("/api/projects/{pid}/cinematic/{action}")
    async def score(pid: str, action: str, request: Request):
        result = await run_in_threadpool(project_call, process, pid, action, await body_of(request))
        if isinstance(result, tuple):
            data, summary = result
            meta = {"X-Scene-Score": json.dumps(summary, separators=(",", ":"), allow_nan=False)} if summary else {}
            return Response(data, media_type="audio/wav", headers={**headers, **meta})
        return JSONResponse(result, headers=headers)

    return router
