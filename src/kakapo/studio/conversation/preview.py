"""Audition real, revision-bound edits in the project mixer. Nothing here selects a model."""
from __future__ import annotations

import io
import math
from copy import deepcopy

import numpy as np
import soundfile as sf

from kakapo import book_project
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, hidden
from kakapo.reviewer import mix_stream
from kakapo.studio import edit_subjects
from kakapo.studio.timeline_plan import revision

from .feedback import Issue, Preflight


def fingerprint(project):
    # Saving an inverse gives the original data a fresh write time. Content is the revision.
    content = project.to_dict()
    content.pop("updated", None)
    return revision(content)


def verify(store, saved):
    current = store.load(saved.id)
    if fingerprint(saved) != fingerprint(current):
        raise ProjectError("The timeline changed. Ask for a new preview.")
    return current


def verify_media(store, keys, t):
    # The timeline revision contains the artifact IDs, not the current file bytes.
    try:
        for key in keys:
            if sha256_file(store.recording_path(key)) != key:
                raise ValueError
    except (KeyError, OSError, ValueError):
        raise ProjectError(t("The recording or preview changed. Request a fresh preview.",
                             "录音或试听文件已更改，请重新生成试听。")) from None


def wav(data, rate):
    buf = io.BytesIO()
    if not data.size or not np.isfinite(data).all():
        raise ProjectError("Cannot preview empty or non-finite audio.")
    sf.write(buf, data, rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def overlapping_dialogue(project, times, cid):
    """Dialogue tracks on the saved audition clock, excluding the selected layer."""
    at, seconds = times.get(cid, (0, 0))
    if not seconds:
        return set()
    return {track.id for track in mixdown.playing_tracks(project) if track.kind == "dialogue" and cid not in track.clips
            and any(key in times and project.clip(key).take and project.clip(key).status == "ok" and times[key][1] > 0
                    and times[key][0] < at + seconds and sum(times[key]) > at for key in track.clips)}


def audible(project):
    """Chapter transport keeps narration audible when a backing track is soloed."""
    if project.kind != book_project.KIND:
        return project
    view = deepcopy(project)
    speech = book_project.narration_track(view)
    if not speech:
        return view
    if not speech.solo:
        positions = view.extra.get("voice_pan", {})
        for cid in speech.clips:
            if isinstance(positions, dict) and cid in positions:
                amount = positions[cid]
                if type(amount) in (int, float) and -1 <= amount <= 1:
                    view.clip(cid).pan = amount
        speech.solo = any(track.solo for track in view.tracks)
    return view


def sample(project, artifacts, start=0.0, duration=24.0, *, selected=None):
    """Render only this interval, preserving offsets, trims, limiting, gain and stereo placement."""
    stream = mix_stream.Timeline(audible(project), artifacts, selected)
    a = max(0, round(start * stream.rate))
    b = min(stream.frames, a + round(min(duration, 45.0) * stream.rate))
    if a >= b:
        raise ProjectError("The requested clip lies outside the playing timeline.")
    guard = stream.rate // 4
    left = max(0, a - guard)
    raw = np.concatenate(list(stream.blocks(start=left, stop=min(stream.frames, b + guard))))
    return wav(mixdown.limit(raw, stream.rate)[a - left:b - left], stream.rate)


def _validate(old, new, store):
    """Even a faulty binding may not touch a locked clip or weaken a project policy."""
    if (old.id, old.policy, old.remote, old.extra) != (new.id, new.policy, new.remote, new.extra):
        raise ProjectError("The operation changed project settings. Cannot apply this preview.")
    for track in old.tracks:
        locked = track.extra.get(LOCKED) or hidden(track)
        if locked and new.track(track.id) != track:
            raise ProjectError("A protected track would change.")
        for cid in track.clips:
            clip = old.clip(cid)
            if (locked or clip.extra.get(LOCKED)) and clip != new.clip(cid):
                raise ProjectError("A protected clip would change.")
    for cid, clip in new.clips.items():
        if cid not in old.clips or old.clip(cid) != clip:
            if not math.isfinite(clip.gain_db) or not -60 <= clip.gain_db <= 24:
                raise ProjectError("The clip level is out of range.")
            if clip.take and not store.artifacts.exists(clip.take):
                raise ProjectError("The preview is no longer in the cache. Generate it again.")


class Edit:
    """A private before/after pair: the timeline draft (see drafts.py).

    Save and undo both compare under the project store's writer lock.
    """

    kind = "timeline"

    def __init__(self, studio, project, t):
        self.studio = studio
        self.store = studio.workflow.plans.store
        self.t = t
        self.before = project
        self.after = deepcopy(project)
        # Set by offer: the exact pair the approval is bound to, and what the card said.
        self.offered = None
        self.interval = None
        self.reviser = None
        # Timeline edits may add to this draft on a follow-up; other producers keep their own flow.
        self.stackable = False
        # Kept by timeline edits so a follow-up can extend this draft: one line per edit,
        # the clips whose media the apply must verify, where to audition, and the selected clip.
        self.lines = []
        self.affected = set()
        self.focus_at = None
        self.target = None
        # The change log that can rebuild this draft after a restart (draft_log.Log), or None when
        # part of it came from a producer that does not log its steps.
        self.log = None

    @property
    def can_revise(self):
        return self.reviser is not None

    def subjects(self):
        return edit_subjects.timeline(self.before, self.after, interval=self.interval)

    def summary(self):
        from . import drafts

        out = drafts.describe(self.kind, self.subjects(), revisable=self.can_revise, stackable=self.stackable)
        if self.offered:
            out.update(action=self.offered["action"], title=self.offered["title"])
        if len(self.lines) > 1:
            out["edits"] = len(self.lines)
        if self.log is not None:
            out["model_can"].append("draft_fork")
            if len(self.log.branches) > 1:
                out["model_can"].append("draft_switch")
                out["alternatives"] = self.log.listing()
        return out

    def revise(self, **change):
        if self.reviser is None:
            raise ProjectError.refused(self.t("This preview has no level to change.", "此预览没有可调整的音量。"))
        return self.reviser(**change)

    def current(self, project):
        """True while the saved project is exactly the one this offered draft was made from."""
        return (self.offered is not None and project is not None and getattr(project, "id", None) == self.before.id
                and fingerprint(project) == self.offered["before"])

    def view(self, project):
        """This draft's after-state of the saved project. Nothing here is saved."""
        return self.after if project is not None and project.id == self.before.id else None

    def revision(self):
        return fingerprint(self.after)

    def extended(self, project):
        """A new draft that starts from this one's after-state. This draft and its approval are unchanged."""
        edit = Edit(self.studio, project, self.t)
        edit.after = deepcopy(self.after)
        edit.stackable = True
        edit.lines = list(self.lines)
        edit.affected = set(self.affected)
        edit.focus_at = self.focus_at
        edit.target = self.target
        edit.log = self.log
        return edit

    def compare(self, at=0., length=24., *, extra=None):
        t = self.t
        out = []
        for label, p in [(t("Before", "原混音"), self.before), (t("Preview mix", "试听混音"), self.after)]:
            if self.store.duration_s(p) > at:
                out.append(self.studio.listen(label, sample(p, self.store.artifacts, at, length)))
        if extra:
            out.extend(extra)
        return out

    def offer(self, action, title, detail, *, target=None, details=(), audio=(), state=None, warning=None, confirm=None,
              interval=None):
        t = self.t
        old, new, store = self.before, self.after, self.store
        # Saving resolves timeline anchors. Include those changes before
        # disclosure, then bind approval to this exact pair of revisions.
        store.settle(new)
        _validate(old, new, store)
        if old == new:
            raise Preflight(t("This edit would not change the project.", "此操作不会更改当前项目。"), Issue.NO_CHANGE)
        before_stamp, after_stamp = fingerprint(old), fingerprint(new)
        self.interval = interval
        subjects = self.subjects()
        keep = {"action": action, "details": list(details), "audio": list(audio), "subjects": subjects}
        if warning:
            keep["warning"] = warning

        def apply():
            with store.lock:
                verify(store, old)
                store.settle(new)
                if fingerprint(old) != before_stamp or fingerprint(new) != after_stamp:
                    raise ProjectError(t("This preview changed. Request it again.", "此预览已更改，请重新预览。"))
                _validate(old, new, store)
                if target in old.clips:
                    verify_media(store, {old.clip(target).take, new.clip(target).take} - {None}, t)
                saved = store.save(new)
                stamp = fingerprint(saved)

            def undo():
                with store.lock:
                    if fingerprint(store.load(saved.id)) != stamp:
                        raise ProjectError(t("The project changed after this edit. Undo would overwrite newer work.", "项目已有新改动，撤销会覆盖它们。"))
                    _validate(saved, old, store)
                    if target in old.clips and old.clip(target).take and old.clip(target).take != saved.clip(target).take:
                        verify_media(store, [old.clip(target).take], t)
                    store.save(old)
                return dict(title=t("Undone", "已撤销"), detail=title, action="undo", refresh="project", project=old.id)

            result = dict(**keep, title=t("Applied to the timeline", "已应用到时间线"), detail=detail,
                          refresh="project", project=saved.id, undo=undo,
                          state=dict(target=target, revision=stamp, action=action))
            if target:
                result["clip"] = target
            return result

        if callable((state or {}).get("level")):
            self.reviser = state["level"]
        self.offered = dict(action=action, title=title, before=before_stamp, after=after_stamp)
        pending = dict(state or {}, target=target, revision=before_stamp, pending=True, draft=self)
        if target and pending.get("revise"):
            # A generated layer may only exist on the private audition timeline.
            pending["check_scope"] = lambda instruction: instruction.check(new, target)
        return dict(**keep, title=title, detail=detail, state=pending, confirm=confirm or t("Apply to timeline", "应用到时间线"), execute=apply)
