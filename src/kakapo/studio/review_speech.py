"""Select local specialists through the existing runtime, preserving the active project's policy."""

from __future__ import annotations

import math
import re
import tempfile
from dataclasses import replace
from pathlib import Path
from statistics import median

import soundfile as sf

from kakapo import audio_review
from kakapo.reviewer import cleanup, content, speech, wording
from kakapo.runtime import protocol, select

from .listening import ListeningPass, match, transcription


def _quality_samples(takes, folder):
    """Extract short aligned probes locally. Some workers decode the entire file before applying offsets."""
    if max(t.seconds for t in takes) <= 30:
        return takes, []
    shortest = min(t.seconds for t in takes)
    if shortest < 24:
        return [], []
    starts = [round(f * (shortest - 8), 3) for f in (0.1, 0.5, 0.9)]
    samples = []
    for i, at in enumerate(starts):
        for j, take in enumerate(takes):
            with sf.SoundFile(take.path) as audio:
                audio.seek(round(at * audio.samplerate))
                excerpt = audio.read(8 * audio.samplerate, dtype="float32", always_2d=True)
                path = Path(folder) / f"excerpt_{i}_{j}.wav"
                sf.write(path, excerpt, audio.samplerate, subtype="FLOAT")
                samples.append(replace(take, path=path, seconds=8))
    return samples, starts


class Specialists:
    def __init__(self, executor, project, review):
        self.session = ListeningPass(executor, project) if executor else None
        self.review = review

    def run(self, op, recordings, needs=(), **options):
        report = self.review
        if not self.session:
            report.missing[op] = "unavailable"
            return []
        # An arbitrarily long recording must not exhaust the local inference worker's memory.
        if any(clip.seconds > (180 if op == "transcribe/1" else 30) for clip in recordings):
            report.missing[op] = "shorter_clip_needed"
            return []
        try:
            return self.session.run(report.models, report.missing, op, [x.path for x in recordings], needs, **options)
        except protocol.Cancelled:
            raise
        except (OSError, ValueError, RuntimeError, protocol.WorkerError):
            report.missing[op] = "unavailable"
            return []

    def recognize(self, recordings, language):
        need = "lang:" + language if language else select.DETECT
        values = self.run("transcribe/1", recordings, [need], words=True, lang=language)
        rows = []
        for take, value in zip(recordings, values):
            try:
                rows.append(transcription(value, take.seconds))
            except OverflowError:
                self.review.missing["transcribe/1"] = "shorter_clip_needed"
                return []
            except (ValueError, KeyError, TypeError):
                self.review.missing["transcribe/1"] = "incomplete"
                return []
        return rows

    def quality(self, audio, source):
        # Scores have a plugin-specific scale. A before/after pair is measured by one local model in the same call.
        takes = [audio, source] if source else [audio]
        with tempfile.TemporaryDirectory(prefix="voice-probe-") as tmp:
            probes, samples = _quality_samples(takes, tmp)
            if not probes:
                return self.review.require("quality", "matching_source_needed")
            values = self.run("score_quality/1", probes)
        if not values:
            return
        if not all(type(v.get("score")) in (int, float) and math.isfinite(v["score"]) for v in values):
            self.review.require("quality", "incomplete")
            return
        output = median(v["score"] for v in values[::len(takes)])
        prior = median(v["score"] for v in values[1::2]) if source else None
        flags = sorted({flag for v in values for flag in v.get("flags", [])})
        self.review.checked("quality", dict(score=output, source=prior, flags=flags, sample_starts_s=samples))
        if flags or samples:
            self.review.uncertain["quality"] = "partial_score"

    def performance(self, audio, reference, intent, info, *, conversion_source=None):
        # An unusable optional identity anchor must not suppress the target's
        # independent emotion check or cause unbounded reference decoding.
        if reference and reference.seconds > 30:
            self.review.require("speaker", "shorter_reference_needed")
            reference = None
        elif reference and audio_review.measure(reference.path).get("fault"):
            self.review.require("speaker", "insufficient_signal")
            reference = None
        if intent.mood:
            pair = [audio, reference] if reference else [audio]
            estimates = self.run("emotion/1", pair)
            if estimates and intent.mood in (estimates[0].get("scores") or {}):
                info.update(mood=intent.mood, scores=estimates[0]["scores"],
                            baseline=estimates[1].get("scores") if reference else None)
            else:
                self.review.require("emotion", "mood_or_model_unavailable")
        if reference:
            samples = [audio, reference]
            if conversion_source:
                if conversion_source.seconds > 30:
                    self.review.require("voice_change", "shorter_clip_needed")
                elif conversion_source.take == reference.take:
                    self.review.require("voice_change", "independent_reference")
                elif audio_review.measure(conversion_source.path).get("fault"):
                    self.review.require("voice_change", "insufficient_signal")
                else:
                    samples.append(conversion_source)
            pair = self.run("embed_speaker/1", samples)
            if pair:
                info["similarity"] = match(pair[0].get("vector"), pair[1].get("vector"))
                if info["similarity"] is None:
                    self.review.require("speaker", "incomplete")
                elif len(samples) == len(pair) == 3:
                    original = match(pair[2].get("vector"), pair[1].get("vector"))
                    if original is not None:
                        speech.conversion(self.review, original, info["similarity"])
            if len(samples) == 3:
                self.review.require("voice_change", "incomplete")

    def speech(self, audio, source, reference, signal, request, transcript):
        """Use a trusted script or the source ASR for comparison. Never score a transcript against itself."""
        review = self.review
        checks, intent = request.profile.checks, request.intent
        info = {}
        # A generation payload describes what should have been synthesized.
        # A transcription review must instead check the actual saved captions.
        default = audio.script or transcript
        if request.reviews_captions and not audio.edited:
            default = transcript
        preserve = "preservation" in checks
        pair = source if preserve else None
        if pair and not pair.aligned:
            review.uncertain["preservation"] = "verify_source_pair"
        saved = cleanup.saved_words(pair) if pair else (None, [])
        if pair and saved[0]:
            if len(audio_review.tokens(saved[0])) > 3000:
                review.require("source_words", "shorter_clip_needed")
                saved = (None, [])
            elif pair.aligned:
                default = saved[0]
        text = intent.expected_text or default
        language = intent.language
        if not language:
            hint = audio.language or (pair.language if pair else None)
            if hint and re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]+)*", hint):
                language = hint.split("-")[0].lower()
        if language is None and text:
            language = "zh" if re.search(r"[\u3400-\u9fff]", text) else "en"
        readings = None
        if preserve and not source:
            review.require("preservation", "source_needed")
        if not signal.get("fault"):
            if "transcript" in checks or (preserve and source):
                needs_spoken_terms = intent.terms and not request.reviews_captions
                if not text and not (preserve and source) and not needs_spoken_terms:
                    review.require("transcript", "script_needed")
                elif text and len(audio_review.tokens(text)) > 3000:
                    review.require("transcript", "shorter_clip_needed")
                else:
                    rows = self.recognize([audio, source] if preserve and source else [audio], language)
                    if rows:
                        heard, words = rows[0]
                        info.update(language=language, heard=heard, words=words)
                        if pair:
                            readings = rows
                            text = text or rows[1][0]
                        if not text:
                            review.checked("recognition", dict(heard=heard))
                            review.require("transcript", "script_needed")
                            info.pop("heard")
            if "quality" in checks:
                self.quality(audio, source)
            if "performance" in checks:
                self.performance(audio, reference, intent, info,
                                 conversion_source=pair if request.workflow == "voice_conversion" else None)
        else:
            if "quality" in checks:
                review.require("quality", "insufficient_signal")
            if intent.mood:
                review.require("emotion", "insufficient_signal")
        if "speaker" in checks and info.get("similarity") is None:
            review.require("speaker", "reference_or_model_needed")
        if "transcript" in checks and "heard" not in info:
            review.require("transcript", "recognition_unavailable")
        # Natural gaps in music, long recordings and final mixes are not performance faults.
        result = audio_review.review(signal, text or "", max_gap_s=1.2 if "performance" in checks else math.inf, **info)
        if (self.session and readings and pair.aligned and language and max(audio.seconds, pair.seconds) <= 30
                and cleanup.disputed_word(readings)):
            # Check both sides with one other plugin. Never use a different
            # transcript of just the output to dismiss a change to the source.
            second = self.session.confirmation(audio.path, audio.seconds, review.models.get("transcribe/1"),
                                               source=pair, language=language)
            cleanup.corroborate(review, readings, second)
        elif self.session and "performance" in checks and info.get("heard") and text:
            wording.triage(result, text, info["heard"], language,
                           lambda: self.session.confirmation(audio.path, audio.seconds, review.models.get("transcribe/1")))
        if "artifacts" in checks and audio.take:
            recording = request.workflow in {"recording", "cleanup", "transcript_edit", "podcast"}
            speech.acoustic_checks(audio.path, signal, result, review.models, whisper=intent.whisper, recording=recording)
        report = dict(result, signal=signal, heard=info.get("heard"), similarity=info.get("similarity"), scores=info.get("scores"))
        speech.add_speech(review, report, generated=audio.generated)
        if readings:
            cleanup.compare(review, pair, readings, saved, text)
        if preserve:
            review.require("preservation", "recognition_unavailable")
        if intent.whisper:
            review.require("whisper", "insufficient_signal")
        if "artifacts" in checks:
            review.require("artifacts", "dry_speech_needed" if not audio.take else "unsupported_audio")
        if "terms" in checks and request.reviews_captions:
            content.terms(review, intent.terms, transcript, basis="transcript")
        elif "terms" in checks:
            heard = info.get("heard", review.evidence.get("recognition", {}).get("heard"))
            content.terms(review, intent.terms, heard, basis="recognition")
        content.pace(review, text if result["differences"] == [] else None, signal, intent.min_rate)
