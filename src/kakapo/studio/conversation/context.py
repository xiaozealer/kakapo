"""Resolve editorial context from the open selection. No speech analysis, plugin setup or model loads on selection."""
from __future__ import annotations

import shutil

from kakapo.project.model import ProjectError, duration
from kakapo.project.store import LOCKED, hidden
from kakapo.studio import transcript_edit


def say(context):
    return lambda en, zh: zh if context.get("lang") == "zh" else en


def link(t, target):
    labels = {"actions": ("Browse Studio Actions", "浏览工作室操作"), "models": ("Open Models", "打开模型"), "voices": ("Open Voices", "打开声音库"),
              "review": ("Open Review", "打开审听"), "import": ("Import audio", "导入音频"),
              "exports": ("View exports", "查看导出"), "projects": ("Open projects", "打开项目"),
              "books": ("Open books", "打开书库"), "inspector": ("Open inspector", "打开检查器")}
    return dict(target=target, label=t(*labels[target]))


def kind(project, clip):
    """Explicit layer roles, then timeline routing. Names are shown to the model, never parsed here."""
    track = project.track(clip.track)
    role = track.extra.get("layer") or clip.extra.get("layer")
    if role in ("music", "ambience", "effects") or track.kind == "music" or clip.kind == "music":
        return role or "music"
    if clip.kind == "speech" or clip.checks.get("transcript"):
        return "speech"
    if track.kind in {"effects", "sfx", "ambience"} or clip.kind in {"effect", "sfx"}:
        return "effects" if track.kind != "ambience" else "ambience"
    return "speech" if track.kind == "dialogue" else "recording"


def editable(project, cid):
    c = project.clip(cid)
    t = project.track(c.track)
    if hidden(t) or t.extra.get(LOCKED) or c.extra.get(LOCKED):
        raise ProjectError("This layer is locked. Select an editable clip or ask to add a separate layer.")
    return c


def _items(t, rows, offered):
    """Each chip names the tool that does it; only a chip whose tool is bound for this selection is offered."""
    return [dict(label=t(en, zh), message=t(a, b), tool=tool) for en, zh, a, b, tool in rows if tool in offered]


def suggestions(store, context, offered):
    """Suggestion chips for the selection. `offered` is the set of tool names bound for it (Conversation.tools_for):
    the planner's operations, the assistant's tools and `task:<recipe>`. A chip without a tool is never shown."""
    t = say(context)
    if context.get("book"):
        rows = [("Pace", "语速", "Make this line 10% faster", "把这句话的语速加快10%", "pace"),
                ("Try a lighter take", "试读温柔版", "Try a lighter, more playful delivery for this line", "这句换成温柔一点的语气",
                 "performance"),
                ("Review delivery", "检查表演", "Review this line's delivery", "审听这句话的表演", "review"),
                ("Repair", "修复", "Repair this line", "修复这一行", "repair")]
        return dict(kind="book", suggestions=_items(t, rows, offered))
    if not context.get("project") or not context.get("clip"):
        return dict(kind="studio", suggestions=[])
    project = store.load(context["project"])
    clip = project.clip(context["clip"])
    role = kind(project, clip)
    track = project.track(clip.track)
    if hidden(track) or track.extra.get(LOCKED) or clip.extra.get(LOCKED):
        return dict(kind="locked", suggestions=[])
    if context.get("interval"):
        rows = [
            ("Lower 3 dB", "降低 3 dB", "Lower the selection by 3 dB", "把选区调低3分贝", "range"),
            ("Fade in", "淡入", "Fade in", "淡入", "range"),
            ("Fade out", "淡出", "Fade out", "淡出", "range"),
            ("Mute", "静音", "Mute the selection", "选区静音", "range"),
        ]
        if shutil.which("ffmpeg"):
            rows.append(("Clean up", "降噪", "Clean up the selection", "给选区降噪", "range"))
        return dict(kind=role, suggestions=_items(t, rows, offered))
    quieter = ("Lower 3 dB", "降低 3 dB", "Lower this clip by 3 dB", "把当前片段降低3分贝", "timeline_clip")
    fade = ("Fade out", "淡出", "Fade out this clip over 1 second", "让这个片段在末尾淡出1秒", "timeline_clip")
    left = ("Pan left", "偏左", "Pan this clip slightly left", "让这个片段稍微偏左", "timeline_clip")
    right = ("Pan right", "偏右", "Pan this clip slightly right", "让这个片段稍微偏右", "timeline_clip")
    loop = ("Loop to end", "循环到结尾", "Loop this layer to the end of the scene", "把这层循环到场景结束", "loop_layer")
    if role in ("music", "ambience", "effects"):
        times = store.times(project)
        start, length = times.get(clip.id, (0, 0))
        remaining = duration(times) - start
        rows = [quieter]
        if length > 1:
            rows.append(fade)
        if role != "effects" and clip.take and length >= .1 and length + .01 < remaining <= min(600, length * 512):
            rows.append(loop)
        if project.channels == 2:
            rows.extend([left, right])
        if role == "effects":
            if track.layout == "anchored" and not clip.placement.get("anchor") and start <= 86399.5:
                rows.append(("Move later", "稍后播放", "Move this clip 0.5 seconds later", "把这个片段推迟0.5秒",
                             "timeline_clip"))
        elif role == "ambience":
            rows.append(("Add ambience", "叠加环境音", "Add distant birds in the background", "给背景加上远处的鸟叫声", "sound"))
        else:
            rows.append(("Review music", "检查音乐", "Review this music clip", "审听这个音乐片段", "review"))
    else:
        rows = [("Clean up", "降噪", "Clean up this recording", "给这段录音降噪", "task:clean-up"),
                ("Transcribe", "转写", "Transcribe this clip", "转写这个片段", "task:transcribe"),
                ("Review delivery", "检查表演", "Review this clip's delivery", "审听这段表演", "review")]
        if transcript_edit.can_cut(clip):
            rows.append(("Find fillers", "检查口头禅", "Suggest filler cuts", "建议删掉口头禅", "cuts"))
    return dict(kind=role, suggestions=_items(t, rows, offered))


def capabilities(lang, context=None):
    t = say({"lang": lang})
    rows = [
        ("script", "book", "Audiobooks", "有声书", "Make the narrator 15% faster throughout this book, leave dialogue alone", "全书旁白提速15%，保留角色对白"),
        ("script", "book", "Sound design", "声音设计", "Enhance this chapter with sparse music and effects", "给本章加上少量配乐和音效"),
        ("voices", "", "Voice auditions", "声音试听", "Show available voices", "查看可用声音"),
        ("timeline", "clip", "Recordings & podcasts", "录音和播客", "Transcribe this recording", "转写这段录音"),
        ("timeline", "clip", "Dubbing", "配音", "Dub this clip into Mandarin", "把这段配音成中文"),
        ("timeline", "project", "Voiceover", "旁白录制", 'Say "Welcome back."', "说“欢迎回来。”"),
        ("timeline", "project", "Music", "音乐", "Add calm piano music for 12 seconds", "添加12秒轻柔的钢琴音乐"),
        ("timeline", "project", "Drama & effects", "广播剧和音效", "Add rain in the background", "加上雨声作为背景"),
        ("timeline", "clip", "Mixing", "混音", "Lower this clip by 3 dB", "把这个片段降低3分贝"),
        ("timeline", "project", "Batch & game dialogue", "批量和游戏对白", 'Add dialogue lines "Come in." and "Over here!"', "批量添加台词“请进。”“这边！”"),
        ("review", "book", "Reviewer", "审听", "Review this chapter", "审听本章"),
        ("review", "project", "Mix review", "混音检查", "Review the full mix", "审听整段混音"),
        ("exports", "", "Recent exports", "最近导出", "Show recent exports", "查看最近的导出"),
        ("exports", "book", "Chapter export", "章节导出", "Export this chapter as MP3", "将本章导出为 MP3"),
        ("exports", "project", "Exports", "导出", "Export this project as WAV", "把这个项目导出为 WAV"),
        ("studio", "", "Projects", "项目", 'Create a project called “Morning show”', '创建项目“早间节目”'),
        ("studio", "", "Local models", "本机模型", "Which models are ready?", "哪些模型可用？"),
    ]
    return [dict(workspace=w, requires=need, title=t(a, b), example=t(c, d)) for w, need, a, b, c, d in rows
            if not need or context is None or context.get(need)]
