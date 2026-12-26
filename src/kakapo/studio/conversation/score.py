"""Optional sound design inside the book. Audition and commit share the same staged clips."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from functools import cache
from typing import Literal

from pydantic import Field

from kakapo.cinematic import plan, reading
from kakapo.project.store import LOCKED
from kakapo.studio import chapter_strip
from kakapo.studio.assistant_book_edit import Bound
from kakapo.studio.book_scope import Scope, role
from kakapo.studio.narration import TakeChanged

from . import balance
from .context import kind
from .planning import Args
from .score_edit import Change, Draft
from .score_request import Intent
from .score_scene import passages

__all__ = ("propose",)


def _under(layer):
    return Field(default=None, ge=balance.NEAREST_DB, le=balance.FARTHEST_DB, description=(
        f"With a new {layer} layer, how prominent it is: its distance below the narration in decibels. Studio measures the "
        f"narration and the new sound and sets the level to match. A smaller number is louder. Default {balance.UNDER_DB:g}."))


class Score(Args):
    music_mood: Literal[reading.MUSIC_DIRECTION] = Field(default=None, description=reading.MUSIC_GUIDE)
    layers: list[Literal["music", "ambience", "effects"]] = Field(
        default=None, min_length=1, max_length=3,
        description="Backing layers to add in a new score, or with change, the existing layers to change.")
    change: Literal["remove", "mute", "lower"] = Field(default=None, description=(
        "Change existing backing clips of the named layers in the selection instead of adding a score."))
    change_db: float = Field(default=None, ge=-24, le=0, description="With change lower, the level change in dB.")
    place_voices: bool = Field(default=None, description="With a new score, also spread the characters across the stereo field.")
    sparse_music: bool = Field(default=None, description="With new layers, restrict music to emotional highlights. Default false.")
    soft_backing: bool = Field(default=None, description="With new layers, lower their initial mix by 4 dB. Default false.")
    music_under_db: float = _under("music")
    ambience_under_db: float = _under("ambience")
    effects_under_db: float = _under("effects")


def _summarize(t, scene, info):
    prefix = t(f"Ch {scene.chapter.n} · ", f"第 {scene.chapter.n} 章 · ")
    details = []
    if info["music"]:
        arcs = " → ".join(f'{event["mood"]} {event["start_s"] + scene.start:.1f}s' for event in info["music"])
        details.append(prefix + t("Music · ", "配乐 · ") + arcs)
    for event in info["effects"]:
        times = ", ".join(f"{time + scene.start:.2f}s" for time in event["hits_s"])
        origin = t("word timing", "词级时间") if event["source"] == "aligned" else t("estimated", "估计")
        if times:
            details.append(prefix + f'{event["effect"]} · {times} ({origin})')
    if info["breaks"]:
        at = ", ".join(f'{x["start_s"] + scene.start:.1f}s' for x in info["breaks"])
        details.append(prefix + t("Backing drops · ", "背景让位 · ") + at)
    return details


def _scope(bound, scenes):
    t = bound.say
    chapters = {s.chapter.n for s in scenes}
    if len(chapters) > 1:
        count = len({(s.chapter.n, i) for s in scenes for i in s.indices})
        return t(f"{len(chapters)} included chapters · {count} lines", f"已选 {len(chapters)} 章 · {count} 行")
    n = scenes[0].chapter.n
    lines = {i + 1 for scene in scenes for i in scene.indices}
    first, last = min(lines), max(lines)
    if first == last:
        return t(f"Chapter {n} · line {first}", f"第 {n} 章 · 第 {first} 行")
    if last - first + 1 != len(lines):
        return t(f"Chapter {n} · {len(lines)} selected lines", f"第 {n} 章 · 已选 {len(lines)} 行")
    return t(f"Chapter {n} · lines {first}–{last}", f"第 {n} 章 · 第 {first}–{last} 行")


def _coverage(bound, scenes, intent):
    """The same saved intervals appear before rendering and on the audition."""
    if scenes[0].layers is None:
        return []
    t = bound.say
    spans = defaultdict(list)
    names = {"music": t("Music", "配乐"), "ambience": t("Ambience", "环境声"), "effects": t("Effects", "音效")}
    for scene in scenes:
        n, first, last = scene.scope
        for layer in sorted(scene.layers):
            spans[n, layer].append(str(first) if first == last else f"{first}–{last}")
    details = [t(f"Ch {n} · {names[key]} · lines ", f"第 {n} 章 · {names[key]} · 行 ") + ", ".join(parts)
               for (n, key), parts in sorted(spans.items())]
    for layer in sorted(set(intent.layers) - {key for _, key in spans}):
        details.append(t(f"{names[layer]} · no eligible lines", f"{names[layer]} · 没有适用的行"))
    return details


def _outline(bound, scenes, intent, first, layers):
    """Show the known cues and the rest of the work without pre-rendering a whole book."""
    t = bound.say
    details = []
    if len(scenes) > 1:
        count = len(scenes)
        details.append(t(f"Render preview will check all {count} passages. Final cues may change after alignment.",
                         f"生成试听时会检查全部 {count} 个片段。提示点会根据实际对齐结果调整。"))
        if scenes[0].layers is None:
            details.extend(_scope(bound, [scene]) for scene in scenes)
    if not first:
        return details, False
    opening = scenes[0]
    events = plan.plan(first.lines, opening.end - opening.start, first.mood, first.setting)
    arc = []
    prefix = t("Opening passage · ", "首个片段 · ") if len(scenes) > 1 else ""
    if "ambience" in layers:
        details.append(prefix + t("Ambience · ", "环境声 · ") + ("rain" if events.rain else first.setting))
    if "effects" in layers:
        lines = {row.id: i + 1 for row, i in zip(first.lines, opening.indices, strict=True)}
        labels = [t(f"line {lines[spot.line]} · {spot.effect}", f"第 {lines[spot.line]} 行 · {spot.effect}")
                  for spot in events.effects]
        if labels:
            details.append(prefix + t("Possible effects · ", "候选音效 · ") + " → ".join(labels))
    if "music" in layers:
        if first.automatic_music or intent.force_music:
            arc = [part.mood for part in events.music if not intent.sparse or part.line in first.highlights]
        if arc:
            changes = " → ".join(arc)
            details.append(prefix + t("Music direction · ", "配乐方向 · ") + first.mood
                           + (f" ({changes})" if changes and changes != first.mood else ""))
        else:
            details.append(t("The opening stays unscored. Try continuous music to include it.",
                             "开场保留原声。如需在这里加入配乐，请尝试连续配乐。"))
    return details, bool(arc)


def _warnings(bound, skipped, ignored, fallback, scenes):
    t = bound.say
    messages = []
    if any(s.layout["estimated"] for s in scenes):
        messages.append(t("Unrecorded lines stay silent in this preview. Timing is estimated.",
                          "试听时未录制的台词保持静音，时间为估算值。"))
    if skipped:
        messages.append(t(f"Skipped unrecorded or protected passages ({skipped}).", f"已跳过未录制或受保护的片段（{skipped} 处）。"))
    if ignored:
        messages.append(t("Existing layers are preserved where they overlap.", "与现有音层重叠的部分保留原样。"))
    if fallback:
        messages.append(t("Some layers used script cues only because the local Director could not complete every check.",
                          "本地导演未完成全部分析，部分音层仅依据脚本提示生成。"))
    return " ".join(messages)


def _present(bound, scenes, changes, details, skipped, ignored, fallback=False, *, effects_only=False):
    t = bound.say
    bound.check()
    stages = {n: c for n, c in changes.items() if c.touched or c.positions}
    warning = _warnings(bound, skipped, ignored, fallback, scenes)
    if not stages:
        if effects_only and not ignored:
            return bound.result(t("No sound cues found", "未找到声音提示"),
                                t("I couldn’t match a supported sound to an event in the recorded narration. Select a line and describe the sound to add.",
                                  "未能在录制的旁白中匹配到支持的音效。可选中一句台词并描述要添加的声音。"), warning=warning)
        return bound.result(t("No layers changed", "没有更改音层"),
                            t("No matching editable clips or supported cues in this selection.", "所选范围没有匹配的可编辑片段或支持的提示。"),
                            warning=warning, details=details)
    count = sum(len(c.touched) for c in stages.values())
    pans = sum(c.positions for c in stages.values())
    summary = _scope(bound, scenes) + t(f" · {count} backing clip" + ("s" if count != 1 else ""), f" · {count} 个背景片段")
    if pans:
        summary += t(f" · {pans} positioned lines", f" · {pans} 行声像定位")
    return Draft(bound, stages, bound.version, summary, details, warning).offer()


def _existing(bound, scenes, intent, skipped):
    """Avoid ripple deletes. Partial selection only includes completely contained anchored clips."""
    t = bound.say
    request = bound.req
    # A follow-up revises the previous preview's clips unless the editor selection names a passage.
    explicit = any(request.context.get(k) for k in ("line", "startLine", "endLine"))
    previous = request.prior
    pinned = None
    if not explicit and previous.get("kind") in {"score", "ambience"}:
        if previous.get("version") != bound.version:
            request.ask("The chapter changed. Ask for a new preview.", "章节已变更，请重新请求预览。")
        if previous["kind"] == "score":
            pinned = previous["clips"]
        elif previous.get("change"):
            pinned = {previous["chapter"]: previous["change"].touched}
        else:
            pinned = {previous["chapter"]: {previous.get("clip")}}
    ignored, stages, details = 0, {}, []
    action = {"mute": t("Mute", "静音"), "remove": t("Remove", "移除"), "lower": t("Lower", "调低")}[intent.verb]
    for scene in scenes:
        ch = scene.chapter
        if ch.n not in stages:
            original = scene.view(bound)
            stages[ch.n] = Change(original, deepcopy(original), scene.start, scene.end)
        change = stages[ch.n]
        view = change.after
        times = bound.store.times(view)
        entire = len(scene.indices) == len(ch.lines)
        for track in chapter_strip.shown(view):
            targets = []
            for cid in list(track.clips):
                if pinned is not None and cid not in pinned.get(ch.n, ()):
                    continue
                c = view.clip(cid)
                start, length = times.get(cid, (0, 0))
                if cid in change.touched or kind(view, c) not in intent.layers:
                    continue
                if not entire and (start >= scene.end or start + length <= scene.start):
                    continue
                if (c.extra.get(LOCKED) or track.extra.get(LOCKED) or track.extra.get("approved") or c.extra.get("approved")
                        or (not entire and (start < scene.start - .001 or start + length > scene.end + .001))
                        or (intent.verb == "remove" and (track.layout != "anchored" or any(
                            other.placement.get("anchor") == cid for other in view.clips.values())))):
                    ignored += 1
                    continue
                targets.append(cid)
            if not targets:
                continue
            if intent.verb == "mute":
                if track.mute or len(targets) != len(track.clips):
                    ignored += 1
                    continue
                track.mute = True
            if pinned is not None and not change.touched:
                change.start = min(times.get(cid, (scene.start, 0))[0] for cid in targets)
            for cid in targets:
                c = view.clip(cid)
                details.append(f"{action} · {ch.n} · {track.name} · {c.name or cid}")
                if intent.verb == "remove":
                    track.clips.remove(cid)
                    del view.clips[cid]
                elif intent.verb == "lower":
                    c.gain_db = round(c.gain_db + intent.level, 6)
                    if not -60 <= c.gain_db <= 24:
                        bound.req.ask("Choose a smaller level change.", "请减小音量调整幅度。")
                change.touched.append(cid)
            if track.extra.get("assistant_score") and not track.clips:
                view.tracks.remove(track)
    return _present(bound, scenes, stages, details, skipped, ignored)


def _placement(change, scene, seats):
    ch = scene.chapter
    positions = change.after.extra.get("voice_pan", {})
    if not isinstance(positions, dict):
        return
    for i in scene.indices:
        actor, clip = role(ch.lines[i]), ch.clips[i]
        if actor in seats and clip.id not in positions and not clip.pan and not ch.locked(i):
            positions[clip.id] = seats[actor]
            change.positions += 1
    if change.positions:
        change.after.extra["voice_pan"] = positions


def _kept(bound, scene, layers):
    t = bound.say
    if not layers:
        return []
    names = [t(*label) for layer, label in (("ambience", ("ambience", "环境声")), ("music", ("music", "配乐")))
             if layer in layers]
    return [_scope(bound, [scene]) + t(" · Kept existing ", " · 保留已有") + " · ".join(names)] if names else []


def _occupied(bound, original, scene):
    times = bound.store.times(original)
    # Music and ambience are continuous beds. Discrete effects only
    # reserve their own intervals on this passage's local render clock.
    beds, effects = set(), []
    for track in chapter_strip.shown(original):
        for cid in track.clips:
            if cid not in times:
                continue
            start, duration = times[cid]
            if start >= scene.end or start + duration <= scene.start:
                continue
            layer = kind(original, original.clip(cid))
            if layer == "effects":
                effects.append((start - scene.start, start + duration - scene.start))
            else:
                beds.add(layer)
    return beds, effects


def _settle(bound, stages, intent, verify):
    for change in stages.values():
        groups = defaultdict(list)
        for cid in change.touched:
            clip = change.after.clip(cid)
            groups[clip.extra["layer"]].append(clip)
        for layer, clips in groups.items():
            wanted = intent.under.get(layer, balance.UNDER_DB) - intent.level
            change.measurements[layer] = balance.settle(bound.store, change.after, clips, wanted, verify=verify)


def _render(bound, scenes, intent, skipped, analyze, opening, first, cancel):
    stages, details, ignored, fallback = stage(bound, scenes, intent, analyze, opening, first, cancel)
    return _present(bound, scenes, stages, details, skipped, ignored, fallback,
                    effects_only=intent.layers == ("effects",))


def stage(bound, scenes, intent, analyze, opening, first, cancel, *, progress=None):
    """Stage ordinary editable clips. The caller owns the revision-checked commit or audition."""
    t = bound.say
    tracks, stages, details = defaultdict(dict), {}, _coverage(bound, scenes, intent)
    ignored, fallback = 0, False
    roles = sorted({role(line) for ch in bound.chapters for line in ch.lines} - {"narrator", ""})
    seats = {actor: (-1 if i % 2 == 0 else 1) * (.16 + .05 * ((i // 2) % 3)) for i, actor in enumerate(roles)}

    def verify():
        if cancel.is_set():
            raise ValueError(t("Cancelled. No chapter was changed.", "已取消，未改动任何章节。"))

    bound.check()
    for index, scene in enumerate(scenes):
        verify()
        if progress:
            progress(index, len(scenes))
        n = scene.chapter.n
        if n not in stages:
            original = opening if scene is scenes[0] else scene.view(bound)
            stages[n] = Change(original, deepcopy(original), scene.start, scene.end)
        change = stages[n]
        change.start = min(change.start, scene.start) if change.touched or change.positions else scene.start
        change.end = max(change.end, scene.end)
        if intent.spatial:
            _placement(change, scene, seats)
        beds, effects = _occupied(bound, change.before, scene)
        requested = scene.layers or intent.layers
        layers = set(requested) - beds
        preserved = beds.intersection(requested)
        ignored += len(preserved)
        details.extend(_kept(bound, scene, preserved))
        if not layers:
            continue
        if any(track.solo for track in change.before.tracks):
            bound.req.ask("Turn off saved solo tracks first so the new layers will be audible.", "请先关闭已保存的独奏，以便听到新音层。")
        brief = first if scene is scenes[0] and first is not None else analyze(scene, layers)
        verify()
        fallback |= brief.fallback
        if "music" in layers and not (intent.force_music or brief.automatic_music):
            layers.remove("music")
            details.append(t(f"Ch {n} · No clear emotional turn. Music left out.", f"第 {n} 章 · 暂无明显情感转折，未加配乐。"))
        isolated, info = scene.render(bound, brief, layers, intent.sparse, change.after, verify, effects)
        ignored += info.get("overlaps", 0)
        verify()
        ids = scene.attach(isolated, info, change.after, tracks[n], intent.level, hits=change.hits)
        change.touched.extend(ids)
        if "ambience" in layers and "ambience" in tracks[n]:
            where = "rain" if info["rain"] else info["setting"]
            details.append(t(f"Ch {n} · Ambience · {where}", f"第 {n} 章 · 环境声 · {where}"))
        if "effects" in layers and not info["effects"]:
            details.append(_scope(bound, [scene]) + t(" · No new sound effects", " · 未添加新音效"))
        details.extend(_summarize(t, scene, info))
    verify()
    _settle(bound, stages, intent, verify)
    if any(c.touched for c in stages.values()):
        details.append(t("The new layers duck against recorded speech. Check timing and mood by ear.",
                         "新音层随录制的语音自动降低音量。请试听时机和情绪。"))
    return stages, details, ignored, fallback


def _prepare(studio, request, choice):
    intent = Intent.typed(request, choice)
    request.place_cues = intent.verb == "create" and not intent.spatial
    bound = Bound(studio, request)
    scenes, skipped = passages(bound, need_audio=intent.verb == "create")
    if not scenes:
        request.ask("Record or unlock the selected lines first.", "请先录制或解锁所选台词。")
    return bound, intent, scenes, skipped


def propose(studio, text, ctx, previous, director, *, choice=None, resolve_targets=False):
    # The typed arguments and the editor selection decide what changes. The user's words
    # only reach the Director as a musical brief.
    request = Scope.of(ctx, "score", previous, resolve_targets=resolve_targets)
    t = request.say
    choice = choice or {}

    @cache
    def direction():
        # Bind the Director to a real chapter before asking, once per request.
        return (choice.get("music_mood") or reading.music_direction(text, director.ask)), text

    def analyze(scene, available):
        return scene.score(director, bound.book, available, force_music=intent.force_music,
                           direction=direction if intent.explicit_music else None)

    try:
        bound, intent, scenes, skipped = _prepare(studio, request, choice)
        if intent.verb != "create":
            return _existing(bound, scenes, intent, skipped)
        opening = scenes[0].view(bound)
        beds, _ = _occupied(bound, opening, scenes[0])
        available = scenes[0].layers or intent.layers
        layers = set(available) - beds
        kept = _kept(bound, scenes[0], beds.intersection(available))
        if len(scenes) == 1 and not (layers or intent.spatial):
            bound.check()
            return bound.result(t("Already on the timeline", "时间轴上已有所需音层"),
                                t("Existing clips cover the requested layers. You can adjust them in place.",
                                  "现有片段已覆盖所需音层，可直接调整。"), details=kept,
                                warning=_warnings(bound, skipped, len(kept), False, scenes))
        first = analyze(scenes[0], layers) if layers else None
        bound.check()
        requested_layers = layers if len(scenes) == 1 else intent.layers
        if scenes[0].layers is not None and len(scenes) > 1:
            requested_layers = set().union(*(s.layers for s in scenes))
        actions = [t(*labels) for key, labels in {"music": ("Sparse music" if intent.sparse else "Music", "少量配乐" if intent.sparse else "配乐"),
                   "ambience": ("Ambience", "环境声"), "effects": ("Synchronized effects", "同步音效")}.items() if key in requested_layers]
        if intent.spatial:
            actions.append(t("Character positions", "角色定位"))
        details = [" · ".join(actions), t("Existing takes and manual layers stay in place.", "现有录音和手动音层保持不变。")]
        if "music" in requested_layers:
            details.insert(1, t("Built-in instrumental cues · No vocals or external music model",
                                "内置纯音乐片段 · 无人声，不调用其他音乐模型"))
        if requested_layers:
            wanted = sorted({intent.under.get(key, balance.UNDER_DB) - intent.level for key in requested_layers})
            span = f"{wanted[0]:g}" if len(wanted) == 1 else f"{wanted[0]:g}–{wanted[-1]:g}"
            details.append(t(f"New backing clips · set {span} dB under the measured narration",
                             f"新背景片段 · 按实测旁白音量低 {span} 分贝"))
        details.extend(kept)
        details.extend(_coverage(bound, scenes, intent))
        outline, has_music = _outline(bound, scenes, intent, first, layers)
        warning = _warnings(bound, skipped, len(kept), first and first.fallback, scenes)
        if len(scenes) == 1 and layers == {"music"} and not intent.spatial and not has_music:
            return bound.result(t("No score to render", "暂无可生成的配乐"),
                                t("No music cues fit this selection. Try continuous music or a wider passage.",
                                  "所选范围没有合适的配乐提示。请尝试连续配乐或扩大选择范围。"),
                                details=kept, warning=warning)
        details.extend(outline)

        def generate(cancel):
            return bound.guard(lambda: _render(bound, scenes, intent, skipped, analyze, opening, first, cancel))()

        return bound.result(t("Preview sound design", "预览声音设计"), _scope(bound, scenes), details=details,
                            warning=warning,
                            confirm=t("Render preview", "生成试听"), render=generate)
    except TakeChanged:
        request.ask("The chapter changed. Reopen it for a fresh preview.", "章节已变更，请重新打开以获取预览。")
