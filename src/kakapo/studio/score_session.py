"""Local score auditions and a reversible, explicitly approved music take.

Only the approval digest survives preview. Saving recreates both the score and
the audition and verifies the same input records, mix and cue before committing.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.reviewer import Review, ducking, masking, mix_stream, music_break, score_edit
from kakapo.runtime import policy
from kakapo.tts import banks
from kakapo.tts.base import portable

from .review_media import STALE, StaleReview, _revision
from .review_request import MixRef

PREVIEW = "Preview the music break again before saving."
PREVIEW_DUCK = "Preview the quieter music again before saving."
MIX_NEEDED = "Choose a full mix with dialogue masking and no requested music break."
CONFLICT = "This audio already has a different origin. The music take was not changed."


def _prior(store, project, edit):
    record = store.artifacts.record(edit.take)
    inputs = record.get("inputs") or []
    if (record.get("op") == edit.op and record.get("origin") == "made" and not record.get("received")
            and record.get("args") == edit.args and isinstance(inputs, list) and len(inputs) == 1 and inputs[0] != edit.take
            and inputs[0] in project.clip(edit.clip).takes and store.artifacts.exists(inputs[0])):
        return inputs[0]
    return None


def offer(review, media):
    """Surface a manual reason without suppressing a real overlap finding."""
    duck = not media.request.intent.music_break_clip
    evidence = review.evidence.get("masking" if duck else "music_break")
    if not evidence or not isinstance(media.request.target, MixRef):
        return None
    project, store = media.project, media.store
    if duck:
        detected = any(row["code"] == "masked_dialogue" for row in review.findings)
        edit, reason = ducking.plan(project, store.artifacts, media.times, review)
    else:
        detected = not evidence["clear"]
        edit, reason = score_edit.plan(project, store.artifacts, media.times, evidence)
    if edit and policy.voice_of(project.clip(edit.clip), store.artifacts):
        edit, reason = None, "editable_score_needed"
    prior = _prior(store, project, edit) if edit else None
    if edit and duck and not prior and store.artifacts.record(edit.take).get("op") == ducking.OP:
        # A duck with unverifiable provenance cannot be stacked or undone.
        edit, reason = None, "manual_mix_needed"
    if not edit:
        if detected:
            evidence["repair"] = dict(state="blocked", reason=reason or "manual_mix_needed")
        return None
    if not detected and not prior:
        return None
    score = project.clip(edit.clip)
    repair = dict(state="undo" if prior else "preview", clip=edit.clip,
                  name=score.name or project.track(score.track).name, fade_s=edit.fade / edit.rate)
    if duck:
        repair.update(start_s=edit.at / edit.rate, end_s=(edit.at + edit.end - edit.start) / edit.rate,
                      reduction_db=edit.reduction_db)
        if prior and evidence["below_target_windows"]:
            review.uncertain["masking"] = "listen_in_context"
    evidence["repair"] = repair
    return edit


def _bank_inputs(assets, dependencies):
    """Book speech may name a bank WAV by digest without copying it to the project.

    Verify its bytes under the active voice on each preview and commit. No
    filename supplied by a project or archive is used to locate a recording.
    """
    root = Path(assets.workspace).resolve()
    name = banks.active(root)
    active, _ = banks.visible_clips(*banks.read_clips(root, name))
    rights = banks.rights(root, name)
    for voice, keys in dependencies.items():
        missing = keys.copy()
        for ref in active.get(voice, []):
            try:
                path = (root / portable(ref["audio"], root)).resolve()
                if path.is_relative_to(root) and path.is_file():
                    missing.discard(sha256_file(path))
            except (OSError, RuntimeError, KeyError, TypeError, ValueError):
                continue
            if not missing:
                break
        if missing:
            raise StaleReview(STALE)
    return [name, {v: [rights.get(v), sorted(keys)] for v, keys in dependencies.items()}]


def _snapshot(media, edit, *, detached=()):
    """Bind approval to the request, playing voices and upstream rights without retaining content."""
    assets = media.store.artifacts
    voices = {policy.voice_of(c, assets) for c in media.project.clips.values() if c.track in media.playing}
    voices.discard("")
    rights = policy.bank_voices(assets) if voices else {}
    digest = hashlib.sha256()
    facts = [media.request.model_dump(), edit.op, edit.args, {v: rights.get(v) for v in voices}]
    digest.update(json.dumps(facts, sort_keys=True).encode())
    pending = deque(sorted(media.stamps))
    seen = set()
    references = {}
    while pending:
        key = pending.popleft()
        if key in seen:
            continue
        seen.add(key)
        record = assets.record(key)
        digest.update(json.dumps(record, sort_keys=True).encode())
        for source in record.get("inputs") or []:
            if not assets.valid_key(source):
                continue
            if source in media.stamps or assets.exists(source):
                pending.append(source)
            elif (key, source) in detached:
                digest.update(json.dumps(["detached", key, source]).encode())
            else:
                args = record.get("args")
                voice = args.get("voice") if isinstance(args, dict) else None
                if (record.get("received") or record.get("origin") != "legacy" or not isinstance(voice, str)
                        or not voice or not str(record.get("name")).startswith("sp_")):
                    raise StaleReview(STALE)
                references.setdefault(voice, set()).add(source)
    if references:
        digest.update(json.dumps(_bank_inputs(assets, references), sort_keys=True).encode())
    return digest.digest()


def _inspect(media):
    report = Review(media.request.workflow, {})
    if line := media.request.intent.music_break_clip:
        music_break.inspect(report, media.project, media.store.artifacts, media.times, line)
    else:
        masking.inspect(report, media.project, media.store.artifacts)
    return report


def _verified(media, edit, report, replacement):
    if edit.op == ducking.OP:
        return ducking.verified(report, media.project, media.store.artifacts, replacement=replacement)
    corrected = Review(media.request.workflow, {})
    music_break.inspect(corrected, media.project, media.store.artifacts, media.times, edit.line,
                        replacement=replacement)
    result = corrected.evidence.get("music_break")
    return result and result["clear"] and result["max_rms_dbfs"] is None


def _excerpt(media, edit, replacement=None):
    if edit.op == ducking.OP:
        return mix_stream.duck_excerpt(media.project, media.store.artifacts, edit.span, replacement=replacement)
    return mix_stream.excerpt(media.project, media.store.artifacts, edit.at / edit.rate, replacement=replacement,
                              protect=edit.span)


def _verify_origin(media, edit, key, existing):
    parent = media.store.artifacts.record(edit.take)
    if existing and (existing.get("origin") != "made" or existing.get("received")
                     or existing.get("op") != edit.op or existing.get("args") != edit.args
                     or existing.get("key") != key or existing.get("plugin")
                     or existing.get("inputs") != [edit.take] or existing.get("licence") != parent.get("licence")
                     or existing.get("dur") != parent.get("dur")
                     or sha256_file(media.store.recording_path(key)) != key):
        raise ProjectError(CONFLICT)
    return parent


@dataclass(frozen=True)
class _Approval:
    snapshot: bytes
    key: str
    original: bytes
    preview: bytes


class ScoreEdits:
    """Called inside Reviewer's one-at-a-time review slot."""

    def __init__(self):
        self.pending = {}

    def request(self, media, action, approval, *, duck):
        request = media.request
        if duck:
            if (action not in ("current", "preview", "apply", "undo") or not isinstance(request.target, MixRef)
                    or "masking" not in request.profile.checks or request.intent.music_break_clip):
                raise ProjectError(MIX_NEEDED)
        elif action not in ("preview", "apply", "undo") or not request.intent.music_break_clip:
            raise ProjectError("Choose a line and review the music break first.")
        ticket = self.pending.get(approval) if isinstance(approval, str) else None
        if action == "apply" and (not ticket or ticket[0] < time.monotonic()):
            raise ProjectError(PREVIEW_DUCK if duck else PREVIEW)
        media._validate_mix()
        report = _inspect(media)
        edit = offer(report, media)
        if not edit or edit.op != (ducking.OP if duck else score_edit.OP):
            raise StaleReview(STALE)
        if action == "current":
            audio = _excerpt(media, edit)
            media.verify()
            return audio
        if bool(_prior(media.store, media.project, edit)) != (action == "undo"):
            raise StaleReview(STALE)
        if action == "undo":
            return self._undo(media, edit)
        before = _snapshot(media, edit)
        if ticket and ticket[1].snapshot != before:
            raise StaleReview(STALE)
        path = media.folder / "score.wav"
        edit.write(media._read(edit.take), path)
        override = (edit.clip, path)
        if not _verified(media, edit, report, override):
            raise ProjectError(score_edit.UNVERIFIED)
        project, store = media.project, media.store
        original = _excerpt(media, edit)
        preview = _excerpt(media, edit, override)
        if original == preview:
            raise ProjectError(score_edit.UNVERIFIED)
        key = sha256_file(path)
        fingerprint = _Approval(before, key, hashlib.sha256(original).digest(), hashlib.sha256(preview).digest())
        with store.lock, store.artifacts.locked_record(key) as existing:
            media.verify()
            if before != _snapshot(media, edit):
                raise StaleReview(STALE)
            parent = _verify_origin(media, edit, key, existing)
            if action == "preview":
                while len(self.pending) >= 64:
                    self.pending.pop(next(iter(self.pending)))
                token = secrets.token_urlsafe(24)
                self.pending[token] = (time.monotonic() + 900, fingerprint)
                return preview, token
            if ticket[1] != fingerprint:
                raise StaleReview(STALE)
            if not existing:
                name = "Quieter music.wav" if duck else "Music break.wav"
                stored = store.artifacts.put(path, origin="made", name=name, op=edit.op,
                                             inputs=[edit.take], args=edit.args, licence=parent.get("licence"), move=True)
                if stored != key:
                    raise ProjectError(score_edit.UNVERIFIED)
            saved, updated = store.add_take(project.id, edit.clip, key)
            del self.pending[approval]
            result = dict(clip=updated.id, take=updated.take, revision=_revision(saved))
            if duck:
                result["reduction_db"] = edit.reduction_db
            else:
                result["clear"] = True
            return result

    def _undo(self, media, edit):
        store, project = media.store, media.project
        prior = _prior(store, project, edit)
        if not prior:
            raise StaleReview(STALE)
        # A take from an untrusted history cannot direct a switch. Recreate the
        # edit from the exact prior score and require a byte-for-byte match.
        path = media.folder / "verify.wav"
        edit.write(media._read(prior), path)
        if sha256_file(path) != edit.take:
            raise StaleReview(STALE)
        with store.lock, store.artifacts.locked_record(edit.take):
            media.verify()
            if _prior(store, project, edit) != prior:
                raise StaleReview(STALE)
            saved, updated = store.choose_take(project.id, edit.clip, project.clip(edit.clip).takes.index(prior))
            return dict(clip=updated.id, take=updated.take, revision=_revision(saved))
