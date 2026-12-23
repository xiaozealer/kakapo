"""Index a chapter draft on its real mix clock. Preparing a menu does not render audio."""
from __future__ import annotations

from kakapo.project.model import ProjectError, duration

from . import mix_audio, preview, review
from .auditions import Auditions
from .context import kind


def _chapter(bound, number, stage):
    t = bound.say
    before, after = stage.before, stage.after
    old, new = bound.store.times(before), bound.store.times(after)
    names = {"music": t("Music", "配乐"), "ambience": t("Ambience", "环境声"),
             "effects": t("Effect", "音效")}
    clips, positions = stage.pending_ids(), stage.pan_changes()
    cues = []
    for group, cid in enumerate(clips):
        # Removed clips exist only on the original clock.
        view, times = (after, new) if cid in after.clips else (before, old)
        if cid not in times:
            continue
        clip = view.clip(cid)
        role = kind(view, clip)
        category = names.get(role, t("Backing", "背景"))
        name = (clip.name or view.track(clip.track).name or "").strip()[:84]
        label = f"{category} · {name}" if name and name.casefold() != category.casefold() else category
        if cid not in after.clips:
            label = t("Remove · ", "移除 · ") + label
        elif after.track(clip.track).mute:
            label = t("Mute · ", "静音 · ") + label
        hits = stage.hits.get(cid) or [times[cid][0]]
        for i, at in enumerate(hits, 1):
            title = label if len(hits) == 1 else f"{label} · {i}/{len(hits)}"
            cue = dict(at=round(at, 4), label=title)
            # Multiple strikes belong to one change even when another sound
            # starts between them. No project or media identifiers are exposed.
            if len(hits) > 1:
                cue["group"] = group
            if i == 1:
                cue["change"] = label
            cues.append(cue)
    if positions:
        # The listening view omits unfinished takes. Keep the script's original numbering.
        chapter = next(ch for ch in bound.chapters if ch.n == number)
        lines = {clip.id: i for i, clip in enumerate(chapter.clips, 1)}
        for cid in positions:
            if cid in new and cid in lines:
                text = t(f"Voice position · line {lines[cid]}", f"人声定位 · 第 {lines[cid]} 行")
                cues.append(dict(at=round(new[cid][0], 4), label=text, change=text))
    return dict(chapter=number, duration=max(duration(old), duration(new)), changes=len(clips) + len(positions),
                cues=sorted(cues, key=lambda item: item["at"]))


def check(store, chapter, project, start, length, t):
    """Keep an excerpt's measured speech balance scoped when the listener moves elsewhere."""
    end = min(start + length, store.duration_s(project))
    result = review.dialogue_margin(store, project, start, max(0., end - start), t)
    where = t(f"Chapter {chapter} · {start:.1f}–{end:.1f} s", f"第 {chapter} 章 · {start:.1f}–{end:.1f} 秒")
    return dict(result, chapter=chapter, start_s=start, end_s=end, summary=where + " · " + result["summary"])


def _full(bound, stage):
    t, assets = bound.say, bound.store.artifacts
    audio = []
    for label, project in ((t("Before", "原混音"), stage.before), (t("Preview mix", "预览混音"), stage.after)):
        audio.append(bound.studio.listen(label, mix_audio.Track(preview.audible(project), assets)))
    if solo := stage.backing(only=stage.pending_ids()):
        view, layers = solo
        try:
            track = mix_audio.Track(preview.audible(view), assets, selected=layers)
        except ProjectError:
            # Removing a layer can leave no audible backing. Both mixes remain playable.
            return audio
        audio.append(bound.studio.listen(t("Backing alone", "仅听背景"), track))
    return audio


def choices(bound, stages, version, chapter, start, length):
    """The audition focus and the scope of Apply are intentionally independent."""
    items = [_chapter(bound, n, stage) for n, stage in stages.items() if stage.has_changes()]
    selected = next((i for i, item in enumerate(items) if item["chapter"] == chapter), None)
    if selected is None:
        return None
    item = items[selected]
    item["sample"] = dict(start=start, end=min(item["duration"], start + length))
    if (len(items) == 1 and len(item["cues"]) < 2 and not start and item["duration"] <= length):
        return None

    def load(index):
        stage = stages[items[index]["chapter"]]
        with bound.shelf.lock, bound.store.lock:
            bound.read(version)
            stage.verify(bound)
            return _full(bound, stage)

    return Auditions("mix", items, selected, bound.guard(load))
