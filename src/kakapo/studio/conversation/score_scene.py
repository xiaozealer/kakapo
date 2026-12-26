"""Render short passages on their own clock, then attach editable stems to the original line IDs."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import groupby
from types import SimpleNamespace

from kakapo import book_memory
from kakapo.cinematic import plan, reading, render
from kakapo.project.model import Project, Track
from kakapo.project.store import hidden_last
from kakapo.studio import backing, chapter_strip, scene_alignment
from kakapo.studio.assistant_book_sound import scene_indices
from kakapo.studio.book_scope import role
from kakapo.studio.narration import TakeChanged

from .score_edit import listening_view


@dataclass(frozen=True)
class Passage:
    chapter: object
    layout: dict
    indices: tuple[int, ...]
    layers: frozenset[str] | None = None

    @property
    def start(self):
        return self.layout["lines"][self.indices[0]]["start_s"]

    @property
    def end(self):
        last = self.layout["lines"][self.indices[-1]]
        return last["start_s"] + last["dur_s"]

    @property
    def scope(self):
        return self.chapter.n, self.indices[0] + 1, self.indices[-1] + 1

    def score(self, director, book, layers, *, force_music=False, direction=None, production_brief=""):
        ch = self.chapter
        lines = []
        for i in self.indices:
            row, src, clip = self.layout["lines"][i], ch.lines[i], ch.clips[i]
            actor = role(src)
            req = src.get("req") or {}
            emotion = req.get("mood") or ""
            delivery = req.get("words") or src.get("words") or ""
            speaker = "N" if actor == "narrator" else (actor or "?")
            a = row["start_s"] - self.start
            words = scene_alignment.saved_words(clip, src["text"], row["dur_s"])
            lines.append(plan.Line(clip.id, speaker, src["text"], a, a + row["dur_s"],
                                   emotion="" if emotion == "auto" else str(emotion), intent=str(delivery), timings=words))
        cast = book_memory.recall(book, ch.n, [ch.lines[i] for i in self.indices])
        notes = [str(item["note"])[:140] for item in cast[:5]]
        director = director.bind(ch.project)
        mood, brief = direction() if direction and "music" in layers else ("auto", "")
        palette = director.palette(lines, notes) if "music" in layers and mood == "auto" and not production_brief else None
        return reading.read(lines, director.ask, notes=notes, layers=layers, force_music=force_music,
                            palette=palette, music_mood=mood, brief=brief, production_brief=production_brief)

    def view(self, bound):
        ch = self.chapter
        view = chapter_strip.narrate(bound.store, bound.bid, ch.n, ch.lines, self.layout, bound.engine.pace, persist=False)
        return listening_view(view, self.layout)

    def _dialogue(self, bound, target, positions):
        """Give the isolated mixer a copy. No project or take history is created for the speech."""
        ch = self.chapter
        speech = Track("t1", "Dialogue")
        scene = Project(target.id, target.name, policy=target.policy, tracks=[speech], extra=deepcopy(target.extra))
        for index in self.indices:
            src = ch.clips[index]
            if bound.take(ch, index).digest != src.take:
                raise TakeChanged
            clip = deepcopy(target.clip(src.id))
            clip.track = speech.id
            clip.placement = dict(start_s=self.layout["lines"][index]["start_s"] - self.start)
            clip.gain_db += self.layout["level_db"]
            clip.pan = positions.get(src.id, clip.pan)
            scene.clips[clip.id] = clip
            speech.clips.append(clip.id)
        return scene

    def render(self, bound, brief, layers, sparse, target, verify, effects):
        artifacts = bound.store.artifacts
        scene = self._dialogue(bound, target, target.extra.get("voice_pan") or {})
        media = SimpleNamespace(times=bound.store.times(scene), project=scene, verify=verify)
        spec = SimpleNamespace(align="effects" in layers, mood=brief.mood, setting=brief.setting)
        resolved = scene_alignment.recover(bound.workflow.plans, media, bound.store, brief.lines, spec)
        verify()
        info = render.arrange(scene, artifacts, brief.lines, mood=brief.mood, setting=brief.setting,
                              chapter=self.chapter.n, resolved=resolved, layers=layers,
                              highlights=brief.highlights if sparse else None, occupied_effects=effects)
        render.protect(scene, artifacts, info)
        return scene, info

    def attach(self, scene, info, target, tracks, level, *, hits=None):
        """Fold each kind of newly rendered layer onto one compatible track per chapter."""
        clips = []
        onsets = {e["clip"]: [self.start + t for t in e["hits_s"]] for e in info.get("effects", ())}
        for tid in info["layers"]:
            source = scene.track(tid)
            layer = source.extra["layer"]
            if layer not in tracks:
                track = backing.empty(target, source.kind, layer)
                if track is None:
                    track = Track(target.next_track_id(), source.name, source.kind,
                                  extra={"layer": layer, "assistant_score": True})
                    target.tracks.append(track)
                tracks[layer] = track
            track = tracks[layer]
            for cid in source.clips:
                clip = deepcopy(scene.clip(cid))
                clip.track, clip.id = track.id, target.next_clip_id()
                if hits is not None and onsets.get(cid):
                    hits[clip.id] = onsets[cid]
                clip.placement["start_s"] += self.start
                clip.gain_db = level
                clip.extra["layer"] = layer
                target.clips[clip.id] = clip
                track.clips.append(clip.id)
                clips.append(clip.id)
        hidden_last(target)
        return clips


def scheduled(scenes, requested, affected, protected):
    """Keep unrelated layers continuous, splitting only the affected beds at protected lines."""
    allowed = frozenset(requested)
    limited = allowed.intersection(affected)
    for scene in scenes:
        excluded = {i for i in scene.indices if (scene.chapter.n, i) in protected}
        if not excluded:
            yield replace(scene, layers=allowed)
            continue
        if remaining := allowed - limited:
            yield replace(scene, layers=remaining)
        for omit, run in groupby(scene.indices, excluded.__contains__):
            if not omit:
                yield replace(scene, indices=tuple(run), layers=limited)


def passages(bound, *, need_audio=True):
    """Never bridge a missing or protected line. Split long scenes at a performance boundary."""
    planned, skipped = [], 0
    for ch in bound.chapters:
        if not ch.lines:
            skipped += 1
            continue
        lay = chapter_strip.layout(bound.root, ch.lines, bound.engine.pace, bound.book.get("lang"))
        indices = scene_indices(bound, ch)
        if not need_audio:
            # Rendering is bounded. Existing tracks may span several render
            # windows, so judge containment against the entire selected range.
            planned.append(Passage(ch, lay, tuple(indices)))
            continue
        run = []
        for i in indices:
            row = lay["lines"][i]
            unusable = not row["audio"] or row["dur_s"] > render.MAX_DURATION or ch.locked(i)
            if run and (unusable or len(run) >= 20 or row["start_s"] + row["dur_s"] - lay["lines"][run[0]]["start_s"] > 90):
                planned.append(Passage(ch, lay, tuple(run)))
                run = []
            if unusable:
                skipped += 1
            else:
                run.append(i)
        if run:
            planned.append(Passage(ch, lay, tuple(run)))
    return planned, skipped
