"""Resolve a scene on the saved chapter clock from the typed scope and the editor selection, never from words."""

from __future__ import annotations

from kakapo.cinematic import foley
from kakapo.cinematic.dsp import fade, frames
from kakapo.cinematic.plan import Plan

from . import chapter_strip


def scene_indices(bound, chapter, *, previous=None):
    """Return contiguous zero-based indices from the editor's selection or typed lines, never from words."""
    req, lines = bound.req, chapter.lines
    indices = req.span(chapter.n, lines)
    if req.inferred:
        from .conversation.reference import same_passage
        if not same_passage(req.inferred, lines, indices):
            req.ask("The passage changed. Preview the saved lines again.", "片段已更改，请重新试听已保存的台词。")
    if previous is not None and not req.has_lines:
        return req.check_selection(previous)
    return indices


# Built-in procedural textures: the sound tool's typed choice, with its English and Chinese labels.
_BEDS = {
    "wind": ("Breeze", "微风声"),
    "rain": ("Rain", "雨声"),
    "river": ("Flowing water", "流水声"),
    "room": ("Room tone", "室内环境声"),
    "train": ("Train ambience", "列车环境声"),
}


_FOLLOW = {"quieter", "crowd-edit", "sound-edit"}


def bed_names():
    """Describe what the procedural renderer can actually reproduce."""
    textures = {
        "wind": "gentle gusts of airy stereo noise",
        "rain": "a dense wash of rain",
        "river": "a steady wash of flowing water",
        "room": "steady indoor room tone without any distinct sound source",
        "train": "low rhythmic rolling noise inside a carriage",
    }
    return {key: f"{name} ({textures[key]})" for key, (name, _) in _BEDS.items()}


def _synthesize(bound, chapter, indices, name, seconds):
    seed = int(bound.version[:8], 16)
    if name == "wind":
        return fade(foley.wind(frames(seconds), seed), .15, .22)
    # The bed the model or the editor chose names the room; Studio reads no place from the text.
    setting = name if name in {"room", "train"} else "outdoors"
    rest = [dict(start_s=0, end_s=seconds, ambience="river")] if name == "river" else []
    return foley.ambience(Plan([], [], rest, setting, name == "rain"), frames(seconds), seed)


def _revise(req, layer):
    """Only the previous layer may change, by the typed relative level."""
    if req.delta_db is None:
        req.ask("Choose a relative level change for the previous sound.", "请为刚才的声音指定相对音量变化。")
    return layer.revised(req, layer.seconds, -req.delta_db)


def ambience(bound):
    from . import assistant_book_effect as effect
    req = bound.req
    ch, = bound.chapters
    if not ch.lines:
        req.ask("Save this chapter first.", "请先保存本章。")
    follow = req.kind in _FOLLOW
    prior = req.prior
    if follow:
        indices = list(range(prior["first"], prior["last"] + 1))
        if (prior["version"] != bound.version or prior["chapter"] != ch.n
                or scene_indices(bound, ch, previous=indices) != indices
                or (req.context.get("direct") and indices != [req.context.get("line", 0) - 1])):
            req.ask("Choose the sound again on the current chapter.", "请在当前章节重新选择声音。")
    else:
        indices = scene_indices(bound, ch)
        if not req.has_lines and not req.auto and req.context.get("enhance") not in {"chapter", "scene"}:
            indices = req.span(ch.n, ch.lines, default_selected=True)
    if not indices or any(not ch.lines[i]["res"] for i in indices):
        req.ask("Record all lines of this scene before synchronizing the layer.", "请先生成所选场景的全部台词，再同步环境声。")
    if any(ch.locked(i) for i in indices) or any(t.solo for t in ch.project.tracks):
        req.ask("Check locked lines and solo tracks before adding ambience.", "请先检查锁定的台词和独奏音轨。")
    for i in indices:
        bound.take(ch, i)
    lay = chapter_strip.layout(bound.root, ch.lines, bound.engine.pace, bound.book.get("lang"))
    start, end = lay["lines"][indices[0]], lay["lines"][indices[-1]]
    available = end["start_s"] + end["dur_s"] - start["start_s"]
    if follow:
        layer = _revise(req, prior["plan"])
        return effect.propose(bound, ch, indices, lay, layer, previous=prior.get("change"))

    seconds = round(available, 6)
    if not .2 <= seconds <= 600:
        req.ask("Choose a passage between 0.2 seconds and 10 minutes long.", "请选择 0.2 秒到 10 分钟的片段。")
    if req.kind == "sound":
        layer = effect.described(req, ch.lines, seconds)
    else:
        # A built-in texture is a typed choice of the sound tool. Its level is adjusted after the preview.
        name = req.bed
        if name not in _BEDS:
            req.ask("Choose a built-in texture or generate the described sound.", "请选择内置环境声，或生成所描述的声音。")
        layer = effect.Layer(name, req.say(*_BEDS[name]), seconds)
        wave = _synthesize(bound, ch, indices, name, layer.render_seconds)
        return effect.propose(bound, ch, indices, lay, layer, wave=wave)
    return effect.propose(bound, ch, indices, lay, layer)
