"""Run a local review/1 plan. Results describe evidence only. Repairs belong to preview/undo flows."""

from __future__ import annotations

import io
import math
import tempfile
from threading import BoundedSemaphore

import soundfile as sf

from kakapo import audio_review, recording_review
from kakapo.project.model import ProjectError
from kakapo.reviewer import Review, approach, content, dropouts, masking, mastering, music_break, timeline
from kakapo.reviewer import listener as acoustic_listener
from kakapo.reviewer.recordings import add_recording
from kakapo.runtime import protocol

from .review_media import Media, options
from .review_request import MixRef, Request
from .review_speech import Specialists
from .score_session import MIX_NEEDED, ScoreEdits, offer


def _recording(review, audio, rows, checks):
    with sf.SoundFile(audio.path) as handle:
        window = recording_review.Window(0, handle.frames)
        levels, issues = recording_review.inspect(handle, window, rows, audio.gain_db, estimated=bool(audio.transcript.get("by")))
        data = dict(levels, issues=[i.describe(handle.samplerate) for i in issues])
    # Keep a quiet-speaker observation even if the recording editor cannot
    # safely offer a gain change on this clip.
    if not audio.level_editable:
        for issue in data["issues"]:
            if issue["code"] == "quiet":
                issue["gain_db"] = 0.0
    add_recording(review, data, speakers="balance" in checks, hum="hum" in checks)


def _compare(review, audio, source, signal, checks):
    if "alignment" in checks:
        if not source:
            review.require("alignment", "source_needed")
        else:
            shift, length = audio.start - source.start, audio.seconds - source.seconds
            review.checked("alignment", dict(start_delta_s=shift, length_delta_s=length))
            if abs(shift) > 0.04 or abs(length) > 0.04:
                review.flag("stem_alignment", "alignment", "Align the stem and its source on the timeline.",
                            at=0, start_delta_s=shift, length_delta_s=length, action="repair")
    # A conditioning voice sample can be much louder than a whisper. Compare levels
    # only against a performance explicitly chosen for the same scene.
    if "continuity" in checks and source and not signal.get("fault"):
        anchor = audio_review.measure(source.path)
        if not anchor.get("fault"):
            jump = signal["rms_db"] - anchor["rms_db"]
            review.checked("continuity", dict(level_delta_db=jump))
            if abs(jump) > 10:
                review.flag("level_jump", "continuity", "Compare the level with the previous performance.",
                            at=signal["leading_s"], difference_db=jump)
    if "continuity" in checks:
        review.require("continuity", "previous_performance_needed")


def _captions(review, audio, request):
    """Keep saved captions separate from the intended words and recognition results."""
    rows, invalid = content.transcript_rows(audio)
    transcript = content.transcript_text(rows) if not invalid else None
    checks = request.profile.checks
    if "segments" in checks:
        content.segments(review, rows, invalid, speakers=request.intent.speakers, labels="speakers" in checks,
                         need_text=request.reviews_captions)
    expected = request.intent.script or (audio.script if audio.edited else None)
    if request.reviews_captions and transcript and expected:
        matches = audio_review.tokens(transcript) == audio_review.tokens(expected)
        review.evidence["segments"]["matches_script"] = matches
        if not matches:
            review.flag("caption_mismatch", "segments", "Compare the saved captions with the expected words.")
    # An invalid label may overlap a usable one. A subset cannot authorize
    # a speaker-specific gain proposal or establish what the clip says.
    return (None if invalid else rows), transcript


def _approach_issue(media, effect, speech):
    """The measured handoff must correspond to the audible pair on the timeline."""
    if not speech:
        return "reply_needed"
    for handle, stem in ((media.request.target, effect), (media.request.source, speech)):
        clip = media.project.clip(handle.clip)
        if clip.take != handle.take or clip.track not in media.playing or stem.gain_db <= -60:
            return "playing_stems_needed"
        if stem.modified or clip.pan or media.project.channels != 2:
            return "unaltered_stems_needed"
    if abs(effect.start - speech.start) * media.project.sample_rate >= .5:
        return "matching_clocks_needed"


def _evaluate(media, executor):
    request, intent = media.request, media.request.intent
    audio = media.resolve(request.target)
    source = media.resolve(request.source, "source")
    anchor = media.resolve(request.reference, "reference")
    target = dict(project=media.project.id, revision=request.revision, **request.target.model_dump(),
                  start_s=audio.start, trim_s=audio.trim, seconds=audio.seconds)
    for role in ("source", "reference"):
        if ref := getattr(request, role):
            target[role] = ref.model_dump()
    review = Review(request.workflow, target)
    for name in request.profile.judgment:
        review.uncertain[name] = "listen_in_context"
    if intent.brief:
        review.uncertain["brief"] = "compare_with_brief"
    checks = request.profile.checks
    rows, transcript = _captions(review, audio, request)
    if "translation" in checks:
        original = intent.source_text
        if not original and source:
            source_rows, invalid = content.transcript_rows(source)
            original = content.transcript_text(source_rows) if not invalid else None
        elif not original and request.workflow == "translation":
            # For text translation the selected clip can supply the original.
            # A dub's own captions cannot establish what the source said.
            original = transcript
        translated = intent.expected_text or audio.script
        content.translation(review, original, translated)
        if request.workflow == "translation":
            content.terms(review, intent.terms, translated, basis="translation")
            return review.result()

    signal = audio_review.measure(audio.path)
    # Every audio workflow needs to surface signal faults, including
    # diarization when a silent file still carries historical speaker labels.
    listener = Specialists(executor, media.project, review)
    listener.speech(audio, source, anchor, signal, request, transcript)
    if "preservation" in checks and not signal.get("fault"):
        dropouts.inspect(review, audio, source)
    if "duration" in checks:
        timeline.timing(review, audio, signal, intent, sync="sync" in checks, source=source)
    if "joins" in checks:
        timeline.joins(review, audio, source, levels=media.edit_history(audio, source))
    if "balance" in checks or "hum" in checks:
        if signal.get("fault"):
            for name in ("balance", "hum"):
                if name in checks:
                    review.require(name, "insufficient_signal")
        else:
            _recording(review, audio, rows, checks)
    if "loudness" in checks:
        mastering.inspect(review, audio.path, intent.target_lufs)
    if "stereo" in checks:
        clip = media.project.clip(request.target.clip) if audio.take else None
        timeline.stereo(review, audio.path, intent.side, pan=clip.pan if clip else 0, channels=media.project.channels)
    if intent.approach_from:
        if reason := _approach_issue(media, audio, source):
            review.require("approach", reason)
        else:
            approach.inspect(review, audio.path, source.path, side=intent.approach_from)
    if media.mix_peak is not None:
        mastering.bus(review, media.mix_peak, media.project)
        for path, window, start, clip in media.stereo_inputs:
            timeline.routed_input(review, path, window, start, clip, media.project.channels == 1)
    if "masking" in checks:
        if audio.take:
            review.require("masking", "mix_needed")
        else:
            masking.inspect(review, media.project, media.store.artifacts)
    if "music_break" in checks and intent.music_break_clip:
        music_break.inspect(review, media.project, media.store.artifacts, media.times, intent.music_break_clip)
    if "masking" in checks and not audio.take:
        offer(review, media)
    _compare(review, audio, source, signal, checks)
    report = review.result()
    if audio.take and not signal.get("fault"):
        acoustic_listener.attach(report, media.project, audio.path,
                                 script=(intent.expected_text or audio.script) if "performance" in checks else None,
                                 direction=intent.mood or intent.brief,
                                 background=request.workflow in {"recording", "podcast", "cleanup", "dubbing"})
    return report


def _audition(media, role, at):
    if type(at) not in (int, float) or not math.isfinite(at) or at < 0:
        raise ProjectError("Choose a time in this recording.")
    if role == "context" and media.request.intent.approach_from:
        effect = media.resolve(media.request.target)
        speech = media.resolve(media.request.source, "source")
        if _approach_issue(media, effect, speech):
            raise ProjectError("Choose aligned footsteps and dialogue to hear them together.")
        if at > min(effect.seconds, speech.seconds) + .001:
            raise ProjectError("Choose a time in this recording.")
        return media.listen_mix(effect.start + at)
    if role not in ("target", "reference", "source") or not getattr(media.request, role):
        raise ProjectError("Choose the output, its source or a reference to play.")
    if role == "target" and isinstance(media.request.target, MixRef):
        return media.listen_mix(at)
    audio = media.resolve(getattr(media.request, role), role)
    if at > audio.seconds + 0.001:
        raise ProjectError("Choose a time in this recording.")
    with sf.SoundFile(audio.path) as source:
        start = max(0, round((at - 2) * source.samplerate))
        source.seek(start)
        data = source.read(source.samplerate * 8, dtype="float32", always_2d=True)
        out = io.BytesIO()
        sf.write(out, data, source.samplerate, format="WAV", subtype="PCM_16")
        return out.getvalue()


class Reviewer:
    """One project analysis at a time keeps large mix and inference buffers bounded."""

    def __init__(self, store, executor=None):
        self.store = store
        self.executor = executor
        self.slot = BoundedSemaphore(1)
        self.score_edits = ScoreEdits()

    def choices(self, pid):
        return options(self.store, pid)

    def request(self, pid, body, *, audition=False, score=None, duck=None):
        if (score is not None and duck is not None) or (audition and (score is not None or duck is not None)):
            raise ProjectError(MIX_NEEDED)
        action = duck if duck is not None else score
        approval = None
        if action == "apply":
            body = dict(body)
            approval = body.pop("approval", None)
        if audition:
            body = dict(body)
            role, at = body.pop("role", "target"), body.pop("at_s", 0)
        request = Request.parse(body)
        if not self.slot.acquire(blocking=False):
            raise ProjectError("A project review is running. Try again when it finishes.")
        try:
            with tempfile.TemporaryDirectory(prefix="kakapo-review-") as tmp:
                media = Media(self.store, pid, request, tmp)
                if action is not None:
                    return self.score_edits.request(media, action, approval, duck=duck is not None)
                result = _audition(media, role, at) if audition else _evaluate(media, self.executor)
                media.verify()
                return result
        except ProjectError:
            raise
        except protocol.Cancelled as exc:
            raise ProjectError("The review stopped.") from exc
        except (ValueError, TypeError, KeyError, OverflowError, OSError, sf.LibsndfileError) as exc:
            raise ProjectError("Unable to read this output. Check its audio and transcript.") from exc
        finally:
            self.slot.release()
