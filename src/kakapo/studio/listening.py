"""On-demand review of saved takes through a workspace’s local plugin pool."""

from __future__ import annotations

import math
from collections import OrderedDict
from pathlib import Path

from kakapo import audio_review
from kakapo.reviewer import identity, listener, manuscript, performance, speech, wording
from kakapo.runtime import protocol


def match(a, b):
    if not a or not b or len(a) != len(b):
        return None
    scale = math.hypot(*a) * math.hypot(*b)
    if not scale or not math.isfinite(scale):
        return None
    return sum(x * y for x, y in zip(a, b, strict=True)) / scale


def voice_clips(engine, line):
    voice = line.get("voice")
    if voice == "NARRATOR" and voice not in engine.bank:
        voice = engine.narrator() or voice
    return engine.bank.get(voice, [])


def references(engine, line):
    """Primary and supporting clips, in request order. Keep removed slots empty."""
    result = line.get("res") or {}
    ids = [result.get("ref_id")]
    ids.extend(r["id"] for r in result.get("more_refs") or [] if isinstance(r, dict) and r.get("id"))
    clips = voice_clips(engine, line)
    return tuple(next((r for r in clips if key and r.get("id") == key), {}) for key in ids)


def _other_voices(engine, line, chapter, ref, pos):
    """One used reference per nearby voice. Limit comparisons to the active chapter."""
    result = {}
    root = Path(engine.root).resolve()
    seen = {ref}
    for i in sorted(range(len(chapter)), key=lambda i: abs(i - pos)):
        row = chapter[i]
        voice = row.get("voice")
        if not voice or voice == line.get("voice") or voice in result:
            continue
        path = references(engine, row)[0].get("audio")
        if not path:
            continue
        path = (root / path).resolve()
        if path not in seen and path.is_relative_to(root) and path.is_file():
            result[voice] = path
            seen.add(path)
        if len(result) == 8:
            break
    return result


def mood_target(line):
    """Only a named mood can be compared with a categorical emotion score.

    Free-form directions replace the mood control during rendering. An auto
    mood or a placeholder neutral field in a words sheet is no target.
    """
    req = line.get("req") or line
    if (req.get("words") or "").strip():
        return None
    sheet = line.get("sheet") or {}
    moods = (req.get("mood"), line.get("mood"), None if "words" in sheet else sheet.get("mood"))
    return next((value for value in moods if value and value != "auto"), None)


def needs_delivery(line):
    """An acting direction still merits a human check when no classifier fits."""
    from kakapo import director

    req = line.get("req") or line
    moods = (req.get("mood"), line.get("mood"), (line.get("sheet") or {}).get("mood"))
    if any(m and m != "auto" for m in moods) or req.get("delivery_id"):
        return True
    words = req.get("words")
    return bool(words and not director.copies_dialogue(words, req["text"]))


class ListeningPass:
    """Reuse speaker anchors only within one read-only local review.

    Each performance still gets its own transcription, signal measurements and
    speaker checks. Only successful embeddings of reference clips are shared.
    One pass has a fixed project policy, with no persistent cache of voices.
    """

    def __init__(self, executor, project):
        self.executor = executor
        self.project = project
        self.ready = None
        self.references = OrderedDict()

    def run(self, models, missing, op, paths, needs=(), *, exclude=None, step=None, **options):
        if self.ready is None:
            self.executor.refresh()
            self.ready = self.executor.ready()
        ready = self.ready if exclude is None else set(self.ready) - {exclude}
        if exclude is not None and not ready:
            return []
        preference = {"step": step} if step is not None else {}
        choice = self.executor.local_choice(op, needs, ready, self.project, **preference)
        if not choice:
            missing[op] = "unavailable"
            return []
        plugin = choice.plugin.using(choice.variant)
        if plugin.id == exclude:
            return []
        try:
            # Position zero is always the take. Resolve the other positions
            # again if any backing file was replaced during this pass.
            keys = [None] * len(paths)
            if op == "embed_speaker/1":
                for i, path in enumerate(paths[1:], 1):
                    st = path.stat()
                    keys[i] = (plugin.id, str(choice.variant), path, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
            request = [i for i, key in enumerate(keys) if key not in self.references]
            items = [dict(key=f"listen-{i}", audio=str(paths[i]), **options) for i in request]
            response = self.executor.pool.run(plugin, op, items)
            fresh = response.get("items", [])
            if len(fresh) != len(items) or not all(t.get("ok") for t in fresh):
                missing[op] = "incomplete"
                return []
            # A worker may only hear the start of a clip. Do not infer lost
            # words, compare voices or cache an anchor from that prefix.
            # Quality alone supports explicitly labelled excerpt scores.
            if op != "score_quality/1" and any("truncated" in (v.get("flags") or ()) for v in fresh):
                models[op] = plugin.id
                missing[op] = "shorter_clip_needed"
                return []
            values = [self.references.get(k) for k in keys]
            for i, value in zip(request, fresh, strict=True):
                values[i] = value
                if keys[i] is not None and match(value.get("vector"), value.get("vector")) is not None:
                    self.references[keys[i]] = value
                    if len(self.references) > 64:
                        self.references.popitem(last=False)
        except protocol.Cancelled:
            raise
        except Exception as ex:
            missing[op] = type(ex).__name__
            return []
        models[op] = plugin.id
        return values

    def confirmation(self, path, seconds, primary, *, language="zh", source=None):
        """A missing second recognizer must never suppress the first recognizer's finding."""
        if not primary or seconds > 30 or (source and source.seconds > 30):
            return None
        models = {}
        paths = [path, source.path] if source else [path]
        try:
            rows = self.run(models, {}, "transcribe/1", paths, ["lang:" + language], exclude=primary, times=False, lang=language)
            if not rows:
                return None
            result = {"model": models["transcribe/1"]}
            for row, field in zip(rows, ("heard", "source")[:len(paths)], strict=True):
                text = row.get("text")
                if not isinstance(text, str) or not 0 < len(audio_review.tokens(text)) <= 3000:
                    return None
                result[field] = text.strip()
            return result
        except protocol.Cancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, protocol.WorkerError):
            return None
        return None


def transcription(value, seconds):
    """Use recognition even if an alignment is malformed. Never seek beyond the actual take."""
    segments = value.get("segments")
    if not isinstance(segments, list):
        raise ValueError("Missing transcript segments")
    text = " ".join(s["text"] for s in segments).strip()
    if len(audio_review.tokens(text)) > 3000:
        raise OverflowError("Transcript too long")
    try:
        words = [(w["text"], w["start"], w["end"]) for s in segments for w in s.get("words") or []]
        previous = 0
        for word, a, b in words:
            if not (isinstance(word, str) and type(a) in (int, float) and type(b) in (int, float)
                    and previous <= a <= b <= seconds + 0.25):
                return text, []
            previous = a
        return text, words
    except (ValueError, KeyError, TypeError):
        return text, []


def inspect_line(executor, engine, line, project, *, chapter=(), include_emotion=True, session=None):
    root = Path(engine.root).resolve()
    path = (root / line["res"]["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("This take is no longer available.")
    signal = audio_review.measure(path)
    pos = next((i for i, row in enumerate(chapter) if row is line), 0)
    cue = manuscript.cue_for(chapter, pos)
    emotion = cue.target if cue and cue.kind == "emotion" else None
    include_emotion = include_emotion or bool(emotion)
    requested = speech.requests_whisper((line.get("req") or line).get("words"))
    whisper = requested or bool(cue and cue.kind == "whisper")
    text = (line.get("req") or line)["text"]
    language = "zh" if any("\u4e00" <= c <= "\u9fff" for c in text) else "en"
    info = {"language": language}
    models = {}
    missing = {}
    slot, *extras = references(engine, line)
    ref = slot.get("audio")
    info["reference_text"] = slot.get("text")
    # Check every conditioning transcript for leakage. Keep a single identity
    # anchor so adding clips cannot inflate the intended voice's score.
    if extras:
        info["other_reference_texts"] = [r["text"] for r in extras if r.get("text")]
        if not all(extras):
            missing["reference"] = "incomplete"
    cast = {}
    voice_evidence = None
    if ref:
        ref = (root / ref).resolve()
        if not ref.is_relative_to(root) or not ref.is_file():
            ref = None
    if not signal.get("fault"):
        session = session or ListeningPass(executor, project)

        def run(op, paths, needs=(), **options):
            return session.run(models, missing, op, paths, needs, **options)

        rows = run("transcribe/1", [path], ["lang:" + language], words=True)
        if rows:
            try:
                info["heard"], info["words"] = transcription(rows[0], signal["seconds"])
            except OverflowError:
                missing["transcribe/1"] = "shorter_clip_needed"
            except (ValueError, KeyError, TypeError):
                missing["transcribe/1"] = "incomplete"
        pair = [path, ref] if ref else [path]
        mood = emotion or mood_target(line)
        scores = run("emotion/1", pair) if include_emotion else []
        if scores:
            info.update(mood=mood, scores=scores[0]["scores"], baseline=scores[1]["scores"] if ref else None)
            if mood and mood not in info["scores"]:
                missing["emotion/1"] = "mood_or_model_unavailable"
        if ref:
            others = _other_voices(engine, line, chapter, ref, pos)
            vectors = run("embed_speaker/1", pair + list(others.values()))
            if not vectors and others and missing.get("embed_speaker/1") != "unavailable":
                # A bad alternate reference must not disable the direct comparison.
                missing["cast"] = missing.pop("embed_speaker/1", "incomplete")
                vectors = run("embed_speaker/1", pair)
            if vectors:
                take = vectors[0].get("vector")
                info["similarity"] = match(take, vectors[1].get("vector"))
                for voice, entry in zip(others, vectors[2:]):
                    score = match(take, entry.get("vector"))
                    if score is not None:
                        cast[voice] = score
                if len(cast) < len(others):
                    missing.setdefault("cast", "incomplete")
                elif cast:
                    info["alternative"] = max(cast.values())
                if info["similarity"] is None:
                    missing["embed_speaker/1"] = "incomplete"
                if (cast and len(cast) == len(others) and "cast" not in missing
                        and models.get("embed_speaker/1") == identity.EMBEDDER and len(take or []) == identity.DIMENSION):
                    voice_evidence = identity.describe(info["similarity"], cast.values(), whisper=whisper)
    result = audio_review.review(signal, text, **info)
    if session and info.get("heard"):
        wording.triage(
            result, text, info["heard"], language,
            lambda: session.confirmation(path, signal["seconds"], models.get("transcribe/1")),
            narrated_laugh=bool(cue and cue.kind == "laughter"),
        )
    speech.acoustic_checks(path, signal, result, models, whisper=whisper)
    if cue:
        result["manuscript_cue"] = cue.source()
        result["direction_target"] = dict(kind=cue.kind, target=cue.target)
        for issue in result["issues"]:
            if not requested and issue["code"] == "voiced_whisper":
                issue.update(code="script_whisper", action="The preceding narration describes a whisper. Listen for ordinary speech here.")
            if emotion and issue["code"] == "delivery":
                issue["at_s"] = signal["leading_s"]
    if voice_evidence:
        result["cast_evidence"] = voice_evidence
        models["cast_evidence"] = identity.MODEL_ID
        # Keep a weak match on the listening list. When none of the cast
        # is convincing, do not direct the listener to the least bad match.
        if voice_evidence["state"] == "uncertain":
            for issue in result["issues"]:
                if issue["code"] == "cast":
                    issue.update(code="ambiguous_cast", at_s=signal["leading_s"],
                                 action="This take does not clearly match the assigned voice. Check it against the cast.")
    other = max(cast, key=cast.get) if any(x["code"] == "cast" for x in result["issues"]) else None
    report = {
        **result,
        "signal": signal,
        "models": models,
        "missing": missing,
        "heard": info.get("heard"),
        "similarity": info.get("similarity"),
        "scores": info.get("scores"),
        "emotion_deferred": not include_emotion and not signal.get("fault"),
        "cast_size": len(cast),
        "closer_voice": other,
    }
    if cue and cue.kind == "pace":
        performance.relative_pace(report, cue.target, text, ref, slot.get("text"))
    performance.continuity(report, performance.previous(chapter, pos), root)
    report["review"] = speech.performance(report, line, whisper=whisper, directed=needs_delivery(line))
    if not signal.get("fault"):
        direction = (line.get("req") or line).get("words") or mood_target(line)
        listener.attach(report["review"], project, path, script=text, direction=direction)
    # Both the chapter stream and replacement guard still consume the
    # compact take format. An abstaining acoustic model cannot clear a take.
    for check in ("artifacts", "whisper"):
        if check in report["review"]["missing"]:
            missing[check] = report["review"]["missing"][check]
    if report["status"] == "pass" and report["review"]["missing"]:
        report["status"] = "partial"
    return report
