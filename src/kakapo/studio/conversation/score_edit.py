"""Stage just the backing tracks and optional pan, independent of the chapter's speech writer."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace

from kakapo.project import mixdown
from kakapo.project.model import ProjectError, duration
from kakapo.project.store import hidden
from kakapo.studio import chapter_strip, edit_subjects
from kakapo.studio.narration import TakeChanged

from . import balance, chapter_auditions, preview
from .context import kind


def listening_view(project, lay):
    """Render the chapter's leveled speech at strip positions. Silent placeholders
    outside the selection retain their time and are never written back."""
    view = deepcopy(project)
    speech = chapter_strip.narration_track(view)
    speech.gain_db += lay["level_db"]
    if lay["estimated"]:
        speech.layout = "anchored"
        ids, speech.clips = speech.clips, []
        for cid, row in zip(ids, lay["lines"], strict=True):
            if row["audio"]:
                view.clip(cid).placement = dict(start_s=row["start_s"])
                speech.clips.append(cid)
    return view


def _merge(current, staged):
    """Preserve hidden narration versions, newly computed timing, review metadata and other project fields."""
    target = deepcopy(current)
    target.clips = {cid: target.clips[cid] for t in target.tracks if hidden(t) for cid in t.clips}
    # An older project may already have a visible track after narration.
    # Keep its exact order on Undo while retaining the live hidden takes.
    protected = {t.id: t for t in target.tracks if hidden(t)}
    if protected.keys() != {t.id for t in staged.tracks if hidden(t)}:
        raise TakeChanged
    target.tracks = [protected[t.id] if hidden(t) else deepcopy(t) for t in staged.tracks]
    for t in chapter_strip.shown(target):
        for cid in t.clips:
            if cid in target.clips:
                raise TakeChanged
            target.clips[cid] = deepcopy(staged.clip(cid))
    if "voice_pan" in staged.extra:
        target.extra["voice_pan"] = deepcopy(staged.extra["voice_pan"])
    else:
        target.extra.pop("voice_pan", None)
    return target


def _clock(project):
    """Only the derived join settings. Never store a playback-only track or narration history here."""
    clips = (project.clip(cid) for cid in chapter_strip.narration_track(project).clips)
    return project.sample_rate, {c.id: (c.placement.get("gap_s"), c.gain_db, c.extra.get(chapter_strip.PLACEHOLDER)) for c in clips}


def _set_clock(project, clock):
    project.sample_rate, rows = clock
    for cid, (gap, level, hold) in rows.items():
        clip = project.clip(cid)
        clip.gain_db = level
        for fields, name, value in ((clip.placement, "gap_s", gap), (clip.extra, chapter_strip.PLACEHOLDER, hold)):
            if value is None:
                fields.pop(name, None)
            else:
                fields[name] = value


def _preview_clock(bound, ch, view):
    """Restore omitted placeholders when a sparse listening view becomes a saved flow."""
    joined = view
    if chapter_strip.narration_track(view).layout != "flow":
        lay = chapter_strip.layout(bound.root, ch.lines, bound.engine.pace, bound.book.get("lang"))
        joined = chapter_strip.narrate(bound.store, bound.bid, ch.n, ch.lines, lay, bound.engine.pace, persist=False)
    if not joined or joined.id != ch.project.id:
        raise TakeChanged
    if chapter_strip.narration_track(joined).clips != chapter_strip.narration_track(ch.project).clips:
        raise TakeChanged
    return _clock(joined)


def commit(bound, stages, version, *, restore=None):
    """Validate every chapter and asset before the first save. Roll back a partial book write."""
    with bound.shelf.lock, bound.store.lock:
        chapters, _ = bound.read(version)
        writes, clocks = [], {}
        for ch in chapters:
            if not (edit := stages.get(ch.n)):
                continue
            edit.verify(bound)
            view = edit.before if restore is not None else edit.after
            updated = _merge(ch.project, view)
            # Saving settles cues against the hidden narration clock. On an
            # unopened chapter it can still have zero gaps. Undo restores it.
            if restore is None:
                clocks[ch.n] = _clock(ch.project)
                _set_clock(updated, _preview_clock(bound, ch, view))
            else:
                _set_clock(updated, restore[ch.n])
            writes.append((ch.project, updated))
        if len(writes) != len(stages):
            raise TakeChanged
        undo_log = []
        try:
            for prior, change in writes:
                undo_log.append(prior)
                bound.store.save(change)
            _, after = bound.read()
            return after, clocks
        except Exception:
            for original in reversed(undo_log):
                bound.store.save(original)
            raise


@dataclass
class Change:
    before: object
    after: object
    start: float
    end: float
    touched: list = field(default_factory=list)
    positions: int = 0
    hits: dict = field(default_factory=dict)
    measurements: dict[str, balance.Measurement | None] = field(default_factory=dict)

    def pending(self, cid):
        """Does approving this draft also modify an existing clip or its track?"""
        original = self.before.clips.get(cid)
        return original is not None and (original != self.after.clips.get(cid)
                                         or self.before.track(original.track) != self.after.track(original.track))

    def pending_ids(self):
        # After Apply we retain the earlier batch to understand references,
        # but an unchanged clip is no longer part of the next approval.
        return [cid for cid in self.touched if cid not in self.before.clips or self.pending(cid)]

    def pan_changes(self):
        previous = self.before.extra.get("voice_pan") or {}
        return [cid for cid, pan in (self.after.extra.get("voice_pan") or {}).items() if previous.get(cid) != pan]

    def has_changes(self):
        return bool(self.pending_ids() or self.pan_changes())

    def verify(self, bound):
        # A removed or replaced take is still required by the comparison and Undo.
        keys = {key for view in (self.before, self.after) for cid in self.touched
                if cid in view.clips for key in view.clip(cid).takes}
        keys.update(self.after.clip(cid).take for cid in self.pan_changes() if self.after.clip(cid).take)
        preview.verify_media(bound.store, keys, bound.say)

    def audition(self, bound, targets):
        store, t = bound.store, bound.say
        views = [(t("Before", "原混音"), self.before, store.times(self.before)),
                 (t("Preview mix", "预览混音"), self.after, store.times(self.after))]
        # A changed cue can be minutes into the chapter. Include the original
        # clock for deleted or muted cues and honour a follow-up's layer scope.
        starts, cues = [], []
        for _, view, times in views:
            playing = {track.id for track in mixdown.playing_tracks(view)}
            for cid in self.touched:
                clip = view.clips.get(cid)
                if (clip and clip.take and cid in times and clip.track in playing
                        and (not targets or kind(view, clip) in targets)):
                    starts.append(times[cid][0])
                    if kind(view, clip) in {"music", "effects"}:
                        cues.append(times[cid][0])
        if self.positions and not targets:
            previous = self.before.extra.get("voice_pan") or {}
            times = views[1][2]
            starts.extend(times[cid][0] for cid, pan in self.after.extra["voice_pan"].items()
                          if cid in times and previous.get(cid) != pan)
        at = max(0., min(starts, default=self.start) - 1.)
        # A long opening bed can otherwise fill the entire audition before
        # any new music or synchronized effects are heard.
        if cues and min(cues) >= at + 44:
            at = max(at, min(cues) - 1.)
        # Keep the same listening window for before, after and solo. When
        # the lead-in cuts a short line in half, start at its actual onset.
        # Never push a late change beyond the 45-second audition.
        times = views[1][2]
        focus = min(cues, default=at)
        for cid in chapter_strip.narration_track(self.after).clips:
            start, seconds = times.get(cid, (0., 0.))
            if start < at < start + seconds and at - start <= 6. and focus - start < 44.:
                at = start
                break
        length = max(3., min(self.end - at + 1., 45.))
        clips = []
        for label, view, times in views:
            if duration(times) > at:
                audio = preview.sample(view, store.artifacts, at, length)
                clips.append(bound.studio.listen(label, audio))
        if backing := self.backing(only=self.touched, targets=targets):
            solo, layers = backing
            try:
                audio = preview.sample(solo, store.artifacts, at, length, selected=layers)
                clips.append(bound.studio.listen(t("Backing alone", "仅听背景"), audio))
            except ProjectError:
                pass
        return at, length, clips

    def backing(self, *, only, targets=()):
        layers = {clip.track for cid in only if (clip := self.after.clips.get(cid))
                  and (not targets or kind(self.after, clip) in targets)}
        if not layers:
            return None
        solo = deepcopy(self.after)
        for track in solo.tracks:
            track.mute = track.id not in layers
            track.solo = False
        return solo, layers


def _unscoped(_instruction):
    """An audition's level revision is bound to its own clips. The words add no scope."""


@dataclass(frozen=True)
class Draft:
    bound: object
    stages: dict
    version: str
    description: str
    details: list
    warning: str = ""
    targets: frozenset[str] = frozenset()

    # The chapter draft (see drafts.py). Its revisions are typed level changes. It does not
    # extend with other edits: its stages are measured against the saved chapter they came from.
    kind = "chapter"
    can_revise = True
    stackable = False

    def summary(self):
        from . import drafts

        out = drafts.describe(self.kind, self.subjects(), revisable=True)
        out.update(action="score", title=self.description,
                   chapters=sorted(n for n, stage in self.stages.items() if stage.has_changes()))
        return out

    def revise(self, *, delta_db):
        return self.adjust(delta_db)

    def current(self, project=None):
        """True while the saved book and chapters are the ones this draft was made from."""
        try:
            with self.bound.shelf.lock, self.bound.store.lock:
                self.bound.read(self.version)
        except (TakeChanged, KeyError, OSError, ValueError):
            return False
        return True

    def view(self, project):
        """This draft's after-state of one saved chapter project, or None when it leaves that chapter unchanged."""
        if project is None:
            return None
        return next((stage.after for stage in self.stages.values() if stage.after.id == project.id), None)

    def revision(self):
        return preview.revision({str(n): preview.fingerprint(stage.after) for n, stage in sorted(self.stages.items())})

    def compare(self, chapter=None):
        """Listening samples of one changed chapter: the saved mix and this draft."""
        n = chapter or next((num for num, stage in self.stages.items() if stage.has_changes()), None)
        if not n:
            return []
        return self.stages[n].audition(self.bound, self.targets)[2]

    def state(self, *, pending=True):
        """Follow-ups can address just the clips from this audition, including after approval."""
        clips = {
            n: {cid for cid in edit.touched if cid in edit.after.clips and
                (not self.targets or kind(edit.after, edit.after.clip(cid)) in self.targets)}
            for n, edit in self.stages.items()
        }
        # The Level tool revises this audition with a typed change in dB.
        out = dict(kind="score", level=self.adjust, check_scope=_unscoped, version=self.version, clips=clips)
        if pending:
            out["draft"] = self
        return out

    def adjust(self, delta_db):
        """Change the level of this audition's layers by a typed amount. Nothing else changes."""
        t = self.bound.say
        targets = self.targets
        try:
            with self.bound.shelf.lock, self.bound.store.lock:
                self.bound.read(self.version)
        except TakeChanged:
            self.bound.req.ask("The chapter changed. Ask for a new preview.", "章节已变更，请重新请求预览。")
        revised = deepcopy(self.stages)
        count = 0
        tracks, adjusted = set(), set()
        first = None
        for n, edit in revised.items():
            for cid in edit.touched:
                if cid not in edit.after.clips:
                    continue
                clip = edit.after.clip(cid)
                layer = kind(edit.after, clip)
                if targets and layer not in targets:
                    continue
                first = first or n
                adjusted.add(layer)
                tracks.add(edit.after.track(clip.track).name)
                clip.gain_db = round(clip.gain_db + delta_db, 6)
                if not -60 <= clip.gain_db <= 24:
                    raise ProjectError.refused(t("Choose a smaller level change.", "请减小音量调整幅度。"))
                count += 1
        if not count:
            raise ProjectError.refused(t("Select a backing layer to adjust.", "请选择要调整的背景音层。"))
        total = sum(len(stage.pending_ids()) + len(stage.pan_changes()) for stage in revised.values())
        clips = "1 backing clip" if count == 1 else f"{count} backing clips"
        summary = t(f"Adjust the level of {clips}.", f"调整 {count} 个背景片段的音量。")
        if total > count:
            summary += t(f" Apply includes all {total} pending changes.", f" 应用时将包含全部 {total} 处待处理的改动。")
        else:
            summary += t(" Speech is unchanged.", " 语音未改变。")
        detail = t("Level change · ", "音量调整 · ") + ", ".join(sorted(tracks)) + f" · {delta_db:+g} dB"
        return replace(self, stages=revised, description=summary, targets=frozenset(adjusted),
                       details=[detail, *self.details]).offer(first)

    def subjects(self):
        items = []
        for ch in self.bound.chapters:
            if not (draft := self.stages.get(ch.n)):
                continue
            items.extend(edit_subjects.timeline(draft.before, draft.after, chapter=ch.n))
            moved = set(draft.pan_changes())
            saved = draft.before.extra.get("voice_pan") or {}
            for i, clip in enumerate(ch.clips):
                if clip.id in moved:
                    item = edit_subjects.voice_position(ch.n, i + 1, ch.lines[i].get("label"),
                                                        saved.get(clip.id, 0), draft.after.extra["voice_pan"][clip.id],
                                                        line=ch.lines[i])
                    # One subject per line: a line whose timing also changed carries its position change too.
                    same = next((x for x in items if x["kind"] == "line" and x.get("chapter") == ch.n
                                 and x.get("line_id") and x.get("line_id") == item.get("line_id")), None)
                    if same is None:
                        items.append(item)
                    elif item.get("controls"):
                        same["controls"] = [*same.get("controls", ()), *item["controls"]]
        return items

    def levels(self):
        """Build the card and model evidence from the same current faders, including on Apply."""
        t = self.bound.say
        names = {"music": ("Music", "配乐"), "ambience": ("Ambience", "环境声"), "effects": ("Sound effects", "音效")}
        details, warning = list(self.details), self.warning
        readings, faint = [], []
        for n, stage in self.stages.items():
            for layer, measurement in stage.measurements.items():
                name = t(*names[layer])
                row = dict(chapter=n, layer=layer)
                readings.append(row)
                if measurement is None:
                    row["sampled_clips"] = 0
                    details.append(t(f"Ch {n} · {name} · No audible speech and backing pair to measure",
                                     f"第 {n} 章 · {name} · 无法同时测量旁白和背景声"))
                    continue
                row.update(measurement.reading(stage.after))
                db = row["under_db"]
                if db < 0:
                    details.append(t(f"Ch {n} · {name} · {-db:g} dB above the narration",
                                     f"第 {n} 章 · {name} · 比旁白高 {-db:g} 分贝"))
                else:
                    details.append(t(f"Ch {n} · {name} · {db:g} dB under the narration",
                                     f"第 {n} 章 · {name} · 比旁白低 {db:g} 分贝"))
                if row["faint"] and name not in faint:
                    faint.append(name)
        if faint:
            labels = ", ".join(faint)
            note = t(f"{labels} may be hard to hear at this level. Raise it on the timeline if needed.",
                     f"{labels}在此音量下可能难以听清，可在时间轴上调高。")
            warning = " ".join(filter(None, (warning, note)))
        return details, warning, readings

    def offer(self, chapter=None):
        b, t = self.bound, self.bound.say
        n = chapter or next((num for num, stage in self.stages.items() if stage.has_changes()), None)
        if not n or not self.stages[n].has_changes():
            raise ProjectError.refused(t("Those mix settings are already in use.", "已在使用这些混音设置。"))
        scene = self.stages[n]
        at, length, audio = scene.audition(b, self.targets)
        check = chapter_auditions.check(b.store, n, scene.after, at, length, t)
        notes, warning, readings = self.levels()
        if readings:
            # Bound model context for long books. Include the auditioned chapter first.
            ordered = sorted(readings, key=lambda row: row["chapter"] != n)
            check["layer_levels"] = ordered[:12]
            if len(ordered) > 12:
                check["omitted_levels"] = len(ordered) - 12
        details = [t(f"Listening sample · chapter {n} from {at:.1f}s",
                     f"试听 · 第 {n} 章，从第 {at:.1f} 秒开始"), *notes, check["summary"]]
        return b.result(t("Listen before applying", "试听后再应用"), self.description, details=details,
                        warning=warning, audio=audio, confirm=t("Apply to timeline", "应用到时间线"),
                        auditions=chapter_auditions.choices(b, self.stages, self.version, n, at, length),
                        execute=self.apply, state=self.state(), subjects=self.subjects(), mix_check=check)

    def apply(self):
        b, t = self.bound, self.bound.say
        changes = {n: change for n, change in self.stages.items() if change.has_changes()}
        if not changes:
            raise ProjectError.refused(t("Those mix settings are already in use.", "已在使用这些混音设置。"))
        details, warning, _ = self.levels()
        saved, clocks = commit(b, changes, self.version)

        def undo():
            commit(b, changes, saved, restore=clocks)
            return b.result(t("Previous mix restored", "已恢复原混音"), self.description, refresh="book")

        current = {n: replace(change, before=deepcopy(change.after)) for n, change in self.stages.items()}
        return b.result(t("Applied to the book", "已应用到书中"), self.description, details=details,
                        warning=warning, refresh="book", undo=undo,
                        state=replace(self, stages=current, version=saved).state(pending=False))
