"""Resolve review handles inside one project snapshot. Keep auditions and analysis read-only."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf

from kakapo import recording_review
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, hidden
from kakapo.reviewer import CONTRACT, mix_stream
from kakapo.reviewer.profiles import PROFILES

from .recording_session import OP as LEVEL_OP
from .review_request import MixRef

STALE = "The project changed. Refresh the list and review the current take."
# The export mixer materializes its buffers. Reject oversized renders before any allocation.
MAX_FRAMES = 30_000_000


class StaleReview(ProjectError):
    """The client must refresh its snapshot before it can trust the last result."""


def _revision(project):
    # The persisted 'updated' clock has one-second resolution. Same-second edits still invalidate results.
    content = json.dumps(project.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def _level_editable(track, clip, playing):
    return (playing and not track.extra.get(LOCKED) and track.kind in {"dialogue", "reference"}
            and clip.kind == "audio")


def _processing_input(store, key):
    """The first input of a conversion is speech. Further inputs can be voice references."""
    record = store.artifacts.record(key)
    inputs = record.get("inputs")
    if record.get("op") in {"enhance/1", "convert_voice/1", LEVEL_OP} and isinstance(inputs, list) and inputs:
        return inputs[0]
    return None


def _originals(store, clip, transcript):
    """Offer same-clip sources only. The user chooses whether to review a pair."""
    if len(clip.takes) < 2:
        return {}
    choices = {}
    try:
        key = _processing_input(store, clip.take)
    except KeyError:
        key = None
    if key in clip.takes and key != clip.take:
        choices["preservation"] = key
    mapping = transcript.get("source_map")
    if isinstance(mapping, dict) and mapping.get("source") in clip.takes and mapping["source"] != clip.take:
        choices["joins"] = mapping["source"]
    return choices


def _choices(store, project):
    times = store.times(project)
    audible = {track.id for track in mixdown.playing_tracks(project)}
    for clip in project.clips.values():
        track = project.track(clip.track)
        if hidden(track) or not clip.take or clip.status != "ok":
            continue
        start, length = times.get(clip.id, (0, 0))
        playing = track.id in audible and not clip.mute
        transcript = clip.checks.get("transcript")
        active = isinstance(transcript, dict) and transcript.get("take") == clip.take
        yield dict(clip=clip.id, name=clip.name or track.name, kind=track.kind, take=clip.take, start_s=start,
                   duration_s=length, takes=clip.takes, playing=playing, level_editable=_level_editable(track, clip, playing),
                   transcript=active, originals=_originals(store, clip, transcript if active else {}))


def options(store, pid):
    project = store.load(pid)
    profiles = {name: dict(checks=list(p.checks), mix=p.mix, judgment=list(p.judgment)) for name, p in PROFILES.items()}
    return dict(contract=CONTRACT, revision=_revision(project), clips=list(_choices(store, project)), profiles=profiles)


@dataclass
class Audio:
    path: Path
    start: float
    trim: float
    seconds: float
    transcript: dict
    generated: bool
    take: str | None = None
    script: str | None = None
    gain_db: float = 0.0
    level_editable: bool = False
    language: str | None = None
    aligned: bool = False
    modified: bool = False
    edited: bool = False
    file_seconds: float | None = None


def validate_handles(project, request):
    """Validate both sides without opening media. Run at preview and again on the approved snapshot."""
    for handle in (request.target, request.source, request.reference):
        if handle is None or isinstance(handle, MixRef):
            continue
        clip = project.clip(handle.clip)
        if (hidden(project.track(clip.track)) or clip.status != "ok" or handle.take not in clip.takes
                or (handle is request.target and handle.take != clip.take)):
            raise StaleReview(STALE)
    playing = {track.id for track in mixdown.playing_tracks(project)}
    # A role can appear on a second track. Match the actual recording, including copies.
    if isinstance(request.target, MixRef):
        comparisons = {h.take for h in (request.reference, request.source) if h}
        if any(c.track in playing and not c.mute and c.take in comparisons for c in project.clips.values()):
            raise ProjectError("Choose an independent source or voice reference outside the audible mix.")
    return playing


class Media:
    def __init__(self, store, pid, request, folder):
        self.store = store
        self.request = request
        self.folder = Path(folder)
        self.project = store.load(pid)
        self.stamps = {}
        self._check_revision(self.project)
        self.playing = validate_handles(self.project, request)
        self.times = store.times(self.project)
        self.mix_peak = None
        self.stereo_inputs = []

    def _check_revision(self, project):
        if _revision(project) != self.request.revision:
            raise StaleReview(STALE)

    def _read(self, key):
        if key in self.stamps:
            return self.stamps[key][0]
        try:
            file = self.store.recording_path(key)
        except KeyError:
            raise ProjectError("The recording is no longer available.") from None
        stamp = file.stat()
        if sha256_file(file) != key:
            raise StaleReview(STALE)
        self.stamps[key] = file, stamp
        return file

    def verify(self):
        self._check_revision(self.store.load(self.project.id))
        for key, (file, before) in self.stamps.items():
            try:
                current = self.store.recording_path(key)
                now = current.stat()
            except (OSError, KeyError, ProjectError):
                raise StaleReview(STALE) from None
            if current != file or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                now.st_dev, now.st_ino, now.st_mtime_ns, now.st_ctime_ns, now.st_size
            ):
                raise StaleReview(STALE)

    def _aligned_source(self, clip, handle, path):
        """Only a timing-preserving operation may share the current trim with its input.

        This runs for both analysis and listening, including a source-only audition.
        A previous cut or an arbitrary reference may use a different sample clock.
        """
        target = self.request.target
        if ("preservation" not in self.request.profile.checks or isinstance(target, MixRef)
                or target.clip != clip.id or target.take != clip.take):
            return False
        if _processing_input(self.store, target.take) != handle.take:
            return False
        before, after = sf.info(path), sf.info(self._read(target.take))
        return before.frames * after.samplerate == after.frames * before.samplerate

    def edit_history(self, audio, source):
        """Trace a cut through later level corrections, within this clip's own takes.

        A copied transcript map alone cannot authorize differences in samples.
        Only a trace ending at the matching cut can explain later gain changes.
        """
        data = audio.transcript.get("source_map")
        if not source or not isinstance(data, dict) or data.get("source") != source.take:
            return None
        takes = set(self.project.clip(self.request.target.clip).takes)
        key, levels = audio.take, []
        while key in takes:
            takes.remove(key)
            try:
                record = self.store.artifacts.record(key)
                args, inputs = record.get("args"), record.get("inputs")
                if not isinstance(args, dict) or not isinstance(inputs, list) or len(inputs) != 1:
                    return None
                if record.get("op") == "cut":
                    if inputs[0] == source.take and all(data.get(k) == args.get(k) for k in ("source", "sample_rate", "frames")):
                        return levels
                    return None
                key = inputs[0]
                if record.get("op") != LEVEL_OP or not isinstance(key, str) or key not in takes:
                    return None
                levels.append((self._read(key), args))
            except StaleReview:
                raise
            except (KeyError, OSError, ProjectError):
                return None
        return None

    def resolve(self, handle, role="target"):
        if handle is None:
            return None
        if isinstance(handle, MixRef):
            return self._mix()
        clip = self.project.clip(handle.clip)
        track = self.project.track(clip.track)
        active = clip.take == handle.take
        path = self._read(handle.take)
        aligned = role == "source" and self._aligned_source(clip, handle, path)
        trim = clip.trim if active or aligned else {}
        with sf.SoundFile(path) as audio:
            if audio.channels not in (1, 2) or not 8000 <= audio.samplerate <= 192000:
                raise ProjectError("Choose a mono or stereo recording between 8 and 192 kHz.")
            window = recording_review.Window.trimmed(audio, trim)
            file_seconds = audio.frames / audio.samplerate
            seconds = (window.end - window.start) / audio.samplerate
            offset = window.start / audio.samplerate
            cropped = window.start != 0 or window.end != audio.frames
            if trim.get("fade_out_s"):
                if window.end - window.start > MAX_FRAMES:
                    raise ProjectError("Choose a shorter clip to review the fade.")
                data, rate = mixdown.read_take(path, trim)
                path = self.folder / f"{role}.wav"
                sf.write(path, data, rate, subtype="FLOAT")
            elif cropped:
                path = self.folder / f"{role}.wav"
                recording_review.write(audio, path, window)
        transcript = clip.checks.get("transcript") if active else (clip.checks.get("transcript_history") or {}).get(handle.take)
        if not isinstance(transcript, dict) or transcript.get("take") != handle.take:
            transcript = {}
        origin = self.store.artifacts.record(handle.take)
        # A payload describes the full generated take. Timed captions can still
        # supply expected words when the user trims to complete segments.
        said = clip.payload.get("said")
        script = said.get(handle.take) if isinstance(said, dict) else None
        edited = isinstance(script, str) and bool(script.strip()) and not cropped
        if not edited and active:
            script = clip.payload.get("text")
        language = transcript.get("lang") or clip.payload.get("lang")
        gain = track.gain_db + clip.gain_db
        if self.project.channels == 2:
            gain += 10 * math.log10(1 + abs(clip.pan))
        return Audio(path, self.times[clip.id][0], offset, seconds, transcript,
                     origin.get("op") in {"speak", "speak/1", "design_voice", "design_voice/1"}, handle.take,
                     script.strip() if isinstance(script, str) and not cropped else None, gain_db=gain,
                     level_editable=active and _level_editable(track, clip, track.id in self.playing and not clip.mute),
                     language=language if isinstance(language, str) else None, aligned=aligned,
                     modified=cropped or bool(trim.get("fade_out_s")), edited=edited, file_seconds=file_seconds)

    def _validate_mix(self):
        project = self.project
        seconds = self.store.duration_s(project)
        if seconds <= 0:
            raise ProjectError("Choose a project with audio.")
        stream = seconds * project.sample_rate > MAX_FRAMES
        count = 0
        for track in mixdown.playing_tracks(project):
            for clip in mixdown.unmuted_clips(project, track):
                cid = clip.id
                if hidden(track) or clip.status != "ok" or not clip.take:
                    raise ProjectError("Finish or mute the missing tracks before reviewing the mix.")
                file = self._read(clip.take)
                with sf.SoundFile(file) as audio:
                    window = recording_review.Window.trimmed(audio, clip.trim)
                    if audio.channels > 2:
                        raise ProjectError("Choose mono or stereo clips for the mix.")
                    if audio.channels == 2 and (project.channels == 1 or abs(clip.pan) == 1):
                        self.stereo_inputs.append((file, window, self.times[cid][0], clip))
                    stream |= window.end - window.start > MAX_FRAMES
                count += 1
        if not count:
            raise ProjectError("Unmute a track with audio before reviewing the mix.")
        return stream

    def listen_mix(self, at):
        self._validate_mix()
        return mix_stream.excerpt(self.project, self.store.artifacts, at)

    def _mix(self):
        project = self.project
        stream = self._validate_mix()
        path = self.folder / "output.wav"
        self.mix_peak = mix_stream.Peak()
        if stream:
            _, duration = mix_stream.render(project, self.store.artifacts, path, meter=self.mix_peak)
            return Audio(path, 0.0, 0.0, duration, {}, False)
        mix = mixdown.mix(project, self.store.artifacts, apply_limit=False)
        self.mix_peak.observe(mix.audio)
        # Same 24-bit quantization and limiter as the project's WAV export. Never create an export.
        sf.write(path, mixdown.limit(mix.audio, mix.sample_rate), mix.sample_rate, subtype="PCM_24")
        return Audio(path, 0.0, 0.0, mix.duration_s, {}, False)
