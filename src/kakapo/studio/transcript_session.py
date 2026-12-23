"""Apply an auditioned transcript edit as a new take. The client supplies segment IDs, never audio offsets."""

import hashlib
import io
import json
import tempfile
from pathlib import Path

import soundfile as sf

from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio import transcript_edit as edit

CONFLICT = "This take already has a different edit history. Choose it from the take list to review it."


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _current(store, pid, cid, take):
    project = store.load(pid)
    clip = project.clip(cid)
    track = project.track(clip.track)
    if track.extra.get(LOCKED):
        raise ProjectError(str(track.extra[LOCKED]))
    if clip.kind != "audio" or clip.status != "ok":
        raise ProjectError("Choose a finished recording for a transcript edit.")
    if not clip.take or clip.take != take:
        raise ProjectError("The selected take changed. Open the transcript again.")
    # Include the clock, transcript and ordering even when the audio bytes are unchanged.
    revision = _digest([pid, cid, take, clip.trim, clip.checks.get("transcript"), track.id, track.layout, track.clips, clip.placement])
    return clip, revision, track.layout == "flow" and track.clips[-1:] != [cid]


def _write(source, target, spans, start=0, stop=None):
    def read(offset, count):
        source.seek(offset)
        return source.read(count, dtype="float32", always_2d=True)

    subtype = source.subtype if source.subtype in {"PCM_16", "PCM_24", "FLOAT"} else "FLOAT"
    with sf.SoundFile(target, "w", samplerate=source.samplerate, channels=source.channels, format="WAV", subtype=subtype) as output:
        for block in edit.blocks(read, spans, source.samplerate, start=start, stop=stop):
            output.write(block)


def _previous(clip):
    """A past cut list is just a starting selection. It never carries approval."""
    history = clip.checks.get("transcript_history") or {}
    if not isinstance(history, dict) or not history:
        return None
    fingerprint = _digest(clip.checks["transcript"])
    for key in reversed(clip.takes):
        previous = history.get(key)
        mapping = previous.get("source_map") if isinstance(previous, dict) else None
        if not isinstance(mapping, dict) or mapping.get("source") != clip.take or mapping.get("transcript_sha256") != fingerprint:
            continue
        actions = mapping.get("selection")
        if not isinstance(actions, dict) or set(actions) != {"remove", "restarts", "pauses"}:
            continue
        try:
            edit.plan(clip, **actions)
        except ValueError:
            continue
        return actions
    return None


def _transcript(clip, key, mapping, kept, selection):
    """A repeat render must not overwrite edits to captions on the same audio."""
    history = clip.checks.get("transcript_history", {})
    if not isinstance(history, dict):
        raise ProjectError(CONFLICT)
    if key in history:
        old = history[key]
        saved = old.get("source_map") if isinstance(old, dict) else None
        if not isinstance(saved, dict) or old.get("take") != key or any(saved.get(k) != v for k, v in mapping.items()):
            raise ProjectError(CONFLICT)
        return None  # Let add_take restore the saved transcript, including user corrections.
    tr = clip.checks["transcript"]
    source_map = dict(mapping, selection=selection, transcript_sha256=_digest(tr))
    return dict(lang=tr.get("lang"), by=tr.get("by"), segments=kept, source_map=source_map)


def _apply(store, pid, clip, revision, source, spans, kept, selection):
    # Do not hold the project lock while reading and processing a long recording.
    with tempfile.TemporaryDirectory() as temp:
        wav = Path(temp) / "edit.wav"
        _write(source, wav, spans)
        if sha256_file(store.recording_path(clip.take)) != clip.take:
            raise ProjectError("The selected take changed. Open the transcript again.")
        with store.lock:
            clip, fresh, _ = _current(store, pid, clip.id, clip.take)
            if revision != fresh:
                raise ProjectError("The transcript changed. Preview these cuts again.")
            parent = store.artifacts.record(clip.take)
            mapping = dict(source=clip.take, frames=spans, sample_rate=source.samplerate)
            key = store.artifacts.put(wav, name=f"{clip.name or 'Recording'} · edit.wav", origin="made", op="cut", inputs=[clip.take], args=mapping, licence=parent.get("licence"), move=True)
            record = store.artifacts.record(key)
            if record.get("op") != "cut" or record.get("inputs") != [clip.take] or record.get("args") != mapping:
                raise ProjectError(CONFLICT)
            if key in clip.takes and sha256_file(store.recording_path(key)) != key:
                raise ProjectError("The selected take changed. Open the transcript again.")
            transcript = _transcript(clip, key, mapping, kept, selection)
            _, updated = store.add_take(pid, clip.id, key, transcript=transcript)
            return dict(take=updated.take, chosen=updated.chosen, previous=clip.chosen)


def _request(store, pid, cid, action, body):
    if action == "undo":
        with store.lock:
            clip, _, _ = _current(store, pid, cid, body.get("take"))
            tr = clip.checks.get("transcript") or {}
            source = (tr.get("source_map") or {}).get("source")
            if tr.get("take") != clip.take or source not in clip.takes or source != body.get("source"):
                raise ProjectError("The selected take changed. Open the transcript again.")
            edit.require_untrimmed(clip)
            _, restored = store.choose_take(pid, cid, clip.takes.index(source))
            return dict(take=restored.take)
    clip, revision, ripple = _current(store, pid, cid, body.get("take"))
    if action == "inspect":
        hints = edit.suggestions(clip)
        segments = [{k: r.get(k) for k in ("id", "start", "end", "text", "speaker")} for r in clip.checks["transcript"]["segments"]]
        return dict(revision=revision, ripple=ripple, hints=hints, segments=segments, previous=_previous(clip))
    if body.get("revision") != revision:
        raise ProjectError("The transcript changed. Preview these cuts again.")
    selection = {k: body.get(k, []) for k in ("remove", "restarts", "pauses")}
    plan = edit.plan(clip, **selection)
    token = _digest([revision, plan["cuts"]])
    with sf.SoundFile(store.recording_path(clip.take)) as source:
        rate = source.samplerate
        spans = edit.source_map(plan, rate, source.frames)
        kept = edit.remap(plan, spans, rate)
        if action == "preview":
            length = spans[-1]["dest"] + spans[-1]["end"] - spans[-1]["start"]
            for cut, span in zip(plan["cuts"], spans[1:], strict=True):
                cut["join_s"] = span["dest"] / rate
                cut["marks"] = []  # No keyword highlights: the whole removed text is shown for the check.
            return dict(approval=token, cuts=plan["cuts"], before_s=source.frames / rate, after_s=length / rate)
        if body.get("approval") != token:
            raise ProjectError("Preview these cuts before saving or listening.")
        if action == "listen":
            index = body.get("index")
            if type(index) is not int or not 0 <= index < len(plan["cuts"]):
                raise ProjectError("Choose a cut to hear.")
            center = spans[index + 1]["dest"]
            buf = io.BytesIO()
            _write(source, buf, spans, max(0, center - rate * 3), center + rate * 3)
            return buf.getvalue()
        if action == "apply":
            if any(c["attention"] for c in plan["cuts"]) and body.get("confirm") is not True:
                raise ProjectError("Check the highlighted wording before saving.")
            return _apply(store, pid, clip, revision, source, spans, kept, selection)
        raise ProjectError("Unknown transcript action.")


def request(store, pid, cid, action, body):
    try:
        return _request(store, pid, cid, action, body)
    except ProjectError:
        raise
    except (KeyError, OSError, sf.LibsndfileError) as ex:
        raise ProjectError("Unable to read or save this recording.") from ex
    except ValueError as ex:
        raise ProjectError(str(ex)) from ex
