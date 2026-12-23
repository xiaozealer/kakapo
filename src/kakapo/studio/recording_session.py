"""Bind a recording review to a clip, its current take and the times the listener approved.

Scans and short auditions do not create artifacts. A level edit becomes a new
take only after preview. Undo works after reopening the project, via the
corrected artifact's input and the normal take/transcript history.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import secrets
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

import soundfile as sf

from kakapo import recording_review as review
from kakapo.project.artifacts import sha256_file
from kakapo.project.mixdown import playing_tracks
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, hidden
from kakapo.reviewer.recordings import recording_result
from kakapo.runtime import protocol
from kakapo.studio.listening import ListeningPass

CHANGED = "The recording changed. Check the clip again before listening or saving."
EXPIRED = "This review expired. Check the clip again."
OP = "speaker_level"


@dataclass
class _Ticket:
    revision: bytes
    window: review.Window
    findings: list
    model: str | None
    previews: set = field(default_factory=set)


def _snapshot(store, project, clip):
    track = project.track(clip.track)
    if hidden(track) or track.extra.get(LOCKED):
        raise ProjectError("This track is locked.")
    if clip.mute:
        raise ProjectError("This clip is muted.")
    if track not in playing_tracks(project):
        raise ProjectError("This track is not playing in the current mix.")
    if track.kind not in {"dialogue", "reference"} or clip.kind != "audio" or clip.status != "ok" or not clip.take:
        raise ProjectError("Choose a finished recording on a speech or reference track.")
    path = store.recording_path(clip.take)
    st = path.stat()
    stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    # An unrelated take's old transcript can span hours. Only the active
    # transcript, controls and placement can affect this decision.
    current = dict(clip.to_dict(), checks=clip.checks.get("transcript"))
    fields = [project.id, project.created, project.policy, project.sample_rate, project.channels, track.to_dict(), current, store.times(project)[clip.id], stamp]
    return path, hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).digest()


def _undo_source(store, clip):
    record = store.artifacts.record(clip.take)
    inputs = record.get("inputs")
    if record.get("op") == OP and isinstance(inputs, list) and len(inputs) == 1 and inputs[0] in clip.takes and inputs[0] != clip.take:
        return inputs[0]
    return None


def _seed_transcript(clip, take):
    """Copy time-aligned words only when the corrected take has no transcript of its own."""
    history = clip.checks.get("transcript_history", {})
    if not isinstance(history, dict):
        raise ProjectError(CHANGED)
    if take in history:
        retained = history[take]
        if not isinstance(retained, dict) or retained.get("take") != take:
            raise ProjectError(CHANGED)
        return None  # add_take restores the verified history for these exact samples.
    current = clip.checks.get("transcript")
    return current if isinstance(current, dict) and current.get("take") == clip.take else None


def _identify(executor, project, source, window, path):
    """Only on explicit request. The installed local plugin is chosen by the project's runtime and policy."""
    if executor is None:
        return [], None
    models = {}
    with tempfile.TemporaryDirectory() as tmp:
        if window.start or window.end < source.frames:
            path = Path(tmp) / "trim.wav"
            review.write(source, path, window)
        result = ListeningPass(executor, project).run(models, {}, "diarize/1", [path])
        if not result:
            return [], None
    offset = window.start / source.samplerate
    turns = []
    for t in result[0].get("turns", []):
        if type(t.get("start")) not in (int, float) or type(t.get("end")) not in (int, float):
            return [], None
        turns.append(dict(start=t["start"] + offset, end=t["end"] + offset, speaker=t["speaker"]))
    return turns, models["diarize/1"]


def _select(items, index):
    if type(index) is not int or not 0 <= index < len(items):
        raise ProjectError("Choose a finding and a passage to hear.")
    return items[index]


def _passage(finding, body):
    scope = body.get("scope", "speaker")
    if scope == "speaker":
        return finding, None
    if scope != "passage" or not finding.gain_db:
        raise ProjectError("Choose a speaker or an individual passage.")
    index = body.get("example")
    region = _select(finding.regions, index)
    return replace(finding, first=region[0], regions=(region,)), index


class RecordingReview:
    def __init__(self, store, executor=None):
        self.store = store
        self.executor = executor
        self.pending = {}
        self.turns = {}

    def _remember(self, ticket):
        # Only region boundaries and measurements survive the scan, never audio
        # or transcript text. The project lock protects ticket changes too.
        while len(self.pending) >= 256:
            self.pending.pop(next(iter(self.pending)))
        key = secrets.token_urlsafe(24)
        self.pending[key] = ticket
        return key

    def request(self, pid, cid, action, body):
        try:
            return self._request(pid, cid, action, body)
        except ProjectError:
            raise
        except protocol.Cancelled as exc:
            raise ProjectError("Speaker identification stopped.") from exc
        except (KeyError, TypeError, ValueError, OverflowError, OSError, sf.LibsndfileError) as exc:
            raise ProjectError("Unable to read or save this recording.") from exc

    def _current(self, pid, cid, take, ticket=None):
        project = self.store.load(pid)
        clip = project.clip(cid)
        if clip.take != take:
            raise ProjectError(CHANGED)
        path, revision = _snapshot(self.store, project, clip)
        if ticket and ticket.revision != revision:
            raise ProjectError(CHANGED)
        return project, clip, path, revision

    def _request(self, pid, cid, action, body):
        take = body.get("take")
        key = body.get("ticket")
        with self.store.lock:
            ticket = self.pending.get(key) if isinstance(key, str) else None
            if action != "inspect" and ticket is None:
                raise ProjectError(EXPIRED)
            project, clip, path, revision = self._current(pid, cid, take, ticket)
        if action == "inspect":
            return self._inspect(project, clip, path, revision, body.get("identify") is True)
        if action == "undo":
            return self._undo(pid, clip, path, ticket, key)
        index = body.get("index")
        issue = _select(ticket.findings, index)
        finding, passage = _passage(issue, body)
        if action == "listen":
            at = _select(issue.examples(), body.get("example", 0))
            change = body.get("corrected") is True
            if change and not finding.gain_db:
                raise ProjectError("This finding requires a manual edit.")
            output = io.BytesIO()
            with sf.SoundFile(path) as source:
                review.write(source, output, ticket.window.excerpt(source.samplerate, at), finding if change else None)
            with self.store.lock:
                self._current(pid, cid, take, ticket)
                if change:
                    ticket.previews.add((index, passage))
            return output.getvalue()
        if action == "apply":
            if (index, passage) not in ticket.previews or not finding.gain_db:
                raise ProjectError("Preview the proposed level change before saving.")
            return self._apply(pid, clip, path, ticket, key, finding)
        raise ProjectError("Unknown recording review action.")

    def _inspect(self, project, clip, path, revision, identify):
        if sha256_file(path) != clip.take:
            raise ProjectError(CHANGED)
        transcript = clip.checks.get("transcript") or {}
        if not isinstance(transcript, dict) or transcript.get("take") != clip.take:
            transcript = {}
        rows = transcript.get("segments", [])
        model = None
        with sf.SoundFile(path) as source:
            if not 8000 <= source.samplerate <= 192000 or source.channels not in (1, 2):
                raise ProjectError("Choose a mono or stereo recording between 8 and 192 kHz.")
            window = review.Window.trimmed(source, clip.trim)
            trim = window.start / source.samplerate
            file_seconds = source.frames / source.samplerate
            with self.store.lock:
                cached = self.turns.get(revision)
            if identify:
                rows, model = _identify(self.executor, project, source, window, path)
            elif cached:
                rows, model = cached
            gain = project.track(clip.track).gain_db + clip.gain_db
            if project.channels == 2:
                gain += 10 * math.log10(1 + abs(clip.pan))
            estimated = bool(model or transcript.get("by"))
            report, findings = review.inspect(source, window, rows, gain, estimated=estimated)
            issues = [finding.describe(source.samplerate) for finding in findings]
        if identify and not model:
            report["speakers"] = "unavailable"
        ticket = _Ticket(revision, window, findings, model)
        with self.store.lock:
            self._current(project.id, clip.id, clip.take, ticket)
            if model:
                self._cache_turns(revision, (rows, model))
            undo = _undo_source(self.store, clip) is not None
            key = self._remember(ticket) if findings or undo else None
        result = dict(ticket=key, issues=issues, undo=undo, model=model, **report)
        start = self.store.times(project)[clip.id][0]
        result["review"] = recording_result(project.id, clip.id, clip.take, result, start, trim, rows, file_seconds)
        return result

    def _cache_turns(self, revision, turns):
        # Reopening the inbox or confirming a gain-only change must not launch
        # the model again. Keep only its time labels, never words or audio.
        while len(self.turns) >= 16:
            self.turns.pop(next(iter(self.turns)))
        self.turns[revision] = turns

    def _apply(self, pid, clip, path, ticket, key, finding):
        # Rendering and measuring take place outside the project lock. Validate
        # again after both steps, before adding any artifact to the workspace.
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "leveled.wav"
            with sf.SoundFile(path) as source:
                rate = source.samplerate
                review.write(source, wav, review.Window(0, source.frames), finding)
            measured = review.verify(wav, path, finding)
            if sha256_file(path) != clip.take:
                raise ProjectError(CHANGED)
            with self.store.lock:
                # Inactive transcripts can change during rendering without
                # affecting the preview. Read the latest history under lock.
                _, clip, _, _ = self._current(pid, clip.id, clip.take, ticket)
                if self.pending.get(key) is not ticket:
                    raise ProjectError(EXPIRED)
                artifacts = self.store.artifacts
                parent = artifacts.record(clip.take)
                args = dict(sample_rate=rate, frames=finding.regions, gain_db=finding.gain_db, ramp_s=review.RAMP_S, diarizer=ticket.model)
                new_take = artifacts.put(wav, name=f"{clip.name or 'Recording'} · levels.wav", origin="made", op=OP, inputs=[clip.take], args=args, licence=parent.get("licence"), move=True)
                record = artifacts.record(new_take)
                if new_take == clip.take or record.get("op") != OP or record.get("inputs") != [clip.take]:
                    raise ProjectError("These samples already belong to a different recording.")
                # A repeat render reuses the cached WAV rather than replacing
                # it. Verify those bytes before switching back to this take.
                if new_take in clip.takes and sha256_file(self.store.recording_path(new_take)) != new_take:
                    raise ProjectError(CHANGED)
                saved, updated = self.store.add_take(pid, clip.id, new_take, transcript=_seed_transcript(clip, new_take))
                if turns := self.turns.get(ticket.revision):
                    self._cache_turns(_snapshot(self.store, saved, updated)[1], turns)
                del self.pending[key]
        return dict(take=new_take, measured=measured)

    def _undo(self, pid, clip, path, ticket, key):
        previous = _undo_source(self.store, clip)
        if not previous:
            raise ProjectError("This clip has no level change to undo.")
        original = self.store.recording_path(previous)
        if sha256_file(original) != previous or sha256_file(path) != clip.take:
            raise ProjectError(CHANGED)
        with self.store.lock:
            self._current(pid, clip.id, clip.take, ticket)
            if self.pending.get(key) is not ticket:
                raise ProjectError(EXPIRED)
            saved, updated = self.store.choose_take(pid, clip.id, clip.takes.index(previous))
            if turns := self.turns.get(ticket.revision):
                self._cache_turns(_snapshot(self.store, saved, updated)[1], turns)
            del self.pending[key]
        return dict(take=previous)
