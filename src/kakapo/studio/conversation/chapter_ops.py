"""Book editor actions. Resolve scope and media from the saved chapter, never model IDs."""
from __future__ import annotations

from copy import copy, deepcopy
from typing import Literal

from fastapi import HTTPException
from pydantic import Field

from kakapo import book_project, books
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED
from kakapo.studio import chapter_strip, edit_subjects, scene_copy
from kakapo.studio.assistant_book_edit import Bound, Change, apply_changes
from kakapo.studio.book_scope import Scope, role
from kakapo.studio.chapter_review import cast_snapshot
from kakapo.studio.narration import TakeChanged, line_request
from kakapo.studio.take_repair import Take

from . import quantities, score_edit, selection
from .book_args import BookScope
from .context import kind, link
from .feedback import Issue, Preflight, TargetName
from .planning import Caller, Operation, Patch, caller
from .score_scene import Passage


class CastSelection(BookScope, Patch):
    speaker: str = Field(default=None, min_length=1, max_length=128, description=(
        "Saved character or narrator within the selection. Use the excerpt's speaker label. "
        "An assigned_voice can perform multiple roles. Specify the speaker for mixed selections."))


class Script(CastSelection):
    text: str = Field(default=None, min_length=1, max_length=4000, description="Proposed replacement for one whole line. Preserve exact supplied copy.")
    voice: str = Field(default=None, min_length=1, max_length=128, description="New voice assignment explicitly chosen by the user. Omit to keep current assignments.")
    direction: str = Field(default=None, min_length=1, max_length=300, description="Acting note for next generation")


class SavedTake(BookScope):
    number: int = Field(ge=1, description="Take number, starting at 1 for the original")


class Backing(BookScope, Patch):
    layer: Literal["music", "ambience", "effects", "recording"] = Field(description="Kind of existing backing track to adjust")
    name: TargetName = Field(default=None, min_length=1, max_length=160, description="Exact track name when ambiguous")
    gain_db: quantities.TrackLevel = Field(default=None, ge=-60, le=12, description="Absolute track level in dB. Omit when using gain_change_db.")
    gain_change_db: quantities.Gain = Field(default=None, ge=-24, le=24, description="Relative dB change, positive louder or negative quieter")
    mute: bool = Field(default=None, description="True to silence this track, false to unmute it")
    solo: bool = Field(default=None, description="True to solo this track, false to release its solo")


class Position(CastSelection):
    pan: quantities.Pan = Field(ge=-1, le=1, description="-1 left, 0 center, 1 right")


def _bind(chat, step):
    # The typed scope fields and the editor selection decide the lines. The words are not parsed.
    req = Scope.of(chat.ctx, step["op"], chat.previous, step, resolve_targets=caller(chat).can_resolve)
    try:
        return Bound(chat.studio, req)
    except (HTTPException, TakeChanged, OSError, KeyError):
        req.ask("Reopen the saved chapter and try again.", "请重新打开已保存的章节再试。")


def _lines(bound, speaker=None):
    """Words being inserted and the destination voice are never speaker filters."""
    req = bound.req
    targets = [(ch, i) for ch in bound.chapters for i in req.span(ch.n, ch.lines)]
    if speaker:
        # The typed speaker field is the authority. It must name a role in the saved script.
        wanted = role({"label": speaker})
        if not wanted:
            req.ask("Name the saved character to change.", "请指定要修改的角色名。")
        if not any(role(row) == wanted for chapter in bound.chapters for row in chapter.lines):
            raise Preflight(bound.say("Choose a character from the script.", "请选择文稿中的角色。"),
                            Issue.TARGET, field="speaker")
        targets = [(ch, i) for ch, i in targets if role(ch.lines[i]) == wanted]
    if not targets or (not speaker and len({role(c.lines[i]) for c, i in targets}) > 1):
        req.ask("Select one speaker or line in the script.", "请在台词中选择一名角色或一行。")
    if any(ch.locked(i) for ch, i in targets):
        req.ask("This includes a protected line. Select editable lines only.", "包含受保护的台词，请仅选择可编辑的行。")
    return targets


def _offer(bound, changes, title, summary, details, audio=None, *, extra_snapshot=None):
    t = bound.say
    lines = [change.after for change in changes]

    def snapshot():
        voices = {line["voice"] for line in lines}
        bank = {name: deepcopy(bound.engine.bank.get(name)) for name in voices}
        return cast_snapshot(bound.engine, lines), bank, extra_snapshot() if extra_snapshot else None

    cast = snapshot()
    bound.check()

    def apply():
        if cast != snapshot():
            raise TakeChanged
        version = apply_changes(bound, changes, bound.version)

        def undo():
            apply_changes(bound, changes, version, undo=True)
            return bound.result(t("Original lines restored", "已恢复原台词"), summary, refresh="book")

        return bound.result(t("Applied to script", "已应用到台词"), summary, details=details, undo=undo, refresh="book")

    return bound.result(title, summary, details=details, audio=audio or [], subjects=edit_subjects.lines(changes),
                        confirm=t("Apply", "应用"), execute=apply)


def _script(chat, steps):
    step = steps[0]
    b = _bind(chat, step)
    t, req = b.say, b.req
    origin = caller(chat)
    fields = {k: step[k] for k in ("voice", "text") if k in step}
    if origin is Caller.ASSISTANT and (voice := fields.get("voice")):
        fields["voice"] = selection.unique_label(voice, b.engine.bank) or voice
    targets = _lines(b, step.get("speaker"))
    if "direction" in step:
        fields["words"] = step["direction"]
    if origin is Caller.ASSISTANT and fields:
        # A full object can repeat optional values already in the inspector.
        # Only remove a field if it is identical on every affected request.
        fields = {k: v for k, v in fields.items()
                  if any(line_request(ch.lines[i]).get(k) != v for ch, i in targets)}
        if not fields:
            raise ProjectError.refused(t("Those settings are already in use.", "已在使用这些设置。"), code="no_change")
    if "text" in fields and (len(targets) != 1 or "\n" in fields["text"]):
        req.ask("Give the replacement for one whole line.", "请提供一整行的替换内容。")
    if voice := fields.get("voice"):
        # The voice field must name exactly one voice in the active library.
        if voice not in b.engine.bank or selection.names_in(voice, b.engine.bank) != {voice}:
            req.ask("Name a voice in your current voice library.", "请指定当前声音库中的声音。")
    if "words" in fields:
        if not b.engine.speech.facts().get("words"):
            return dict(action="setup", title=t("Style instructions unavailable", "不支持风格指令"),
                        detail=t("Choose a speech model with style instructions.", "请选择支持风格指令的语音模型。"),
                        links=[link(t, "models")])
    if not fields:
        req.ask("What should change in the script?", "需要修改哪项台词设置？")

    def edit(old, request, label, details):
        patch = {k: v for k, v in fields.items() if request.get(k) != v}
        if not patch:
            return {}, {}
        for field, value in patch.items():
            name = {"text": t("Text", "台词"), "words": t("Direction", "表演指导"), "voice": t("Voice", "声音")}[field]
            details.append(f"{label} · {name} · {request.get(field) or '—'} → {value}")
        if "voice" in patch:
            patch.update(ref_id=None, support_ref_id=None, delivery_id=None, delivery_strength=None)
            if request.get("ref_id") or request.get("delivery_id") or request.get("support_ref_id"):
                details.append(t("Voice and delivery pins will be cleared.", "将清除固定的声音和表演参考。"))
        return patch, patch

    return request_edits(b, targets, edit, t("Edit script", "编辑台词"))


def request_edits(b, targets, edit, title, *, extra_snapshot=None):
    """Stage new requests and corresponding inspector values as a single undoable change."""
    t, req = b.say, b.req
    # The chapter writer resolves takes by request within this chapter or this clip's history.
    # A request in another book must neither block this edit nor supply its audio.
    keys = {(ch.n, line.get("key")) for ch in b.chapters for line in ch.lines}
    details, changes = [], []
    for ch, i in targets:
        old = ch.lines[i]
        request = line_request(old)
        if (not old.get("key") or books.line_key(request) != old["key"]
                or any(old.get(k) != request[k] for k in ("voice", "text"))):
            req.ask("Save the generation settings first.", "请先保存生成设置。")
        label = t(f"Chapter {ch.n} · line {i+1}", f"第 {ch.n} 章 · 第 {i+1} 行")
        patch, inspector = edit(old, request, label, details)
        if not patch:
            continue
        new = {**old, **inspector, "req": dict(request, **patch), "res": None}
        new["req"] = line_request(new)
        key = new["key"] = books.line_key(new["req"])
        history = ch.clips[i].extra.get(book_project.MADE, {})
        if ((ch.n, key) in keys or key in ch.state["results"] or key in ch.project.extra.get(book_project.KEPT, {})
                or any(record.get("key") == key for record in history.values())):
            req.ask("A matching request already exists. Check the saved takes first.", "已有相同的生成请求，请先检查已有录音。")
        keys.add((ch.n, key))
        changes.append(Change(ch.n, i, old, new))
    if not changes:
        raise ProjectError.refused(t("Those settings are already in use.", "已在使用这些设置。"), code="no_change")
    return _offer(b, changes, title,
                  t(f"{len(changes)} line(s) will need recording. Existing takes are retained.",
                    f"{len(changes)} 行需要重新录制。保留现有录音。"), details, extra_snapshot=extra_snapshot)


def _take_index(b, ch, i):
    """Resolve available files once, even when browsing a long history."""
    line, clip = ch.lines[i], ch.clips[i]
    by_path = {}
    for index, digest in enumerate(clip.takes):
        made = clip.extra.get(book_project.MADE, {}).get(digest)
        if made and made.get("key") == line["key"]:
            if res := b.shelf.chapters._result(digest, made):
                by_path.setdefault(res["path"], []).append((index, digest, res))
    return by_path


def _capture(b, ch, i, entry, by_path):
    """Resolve only a real, same-request take of this exact clip. Never trust a history path alone."""
    line, clip = ch.lines[i], ch.clips[i]
    if (not isinstance(entry, dict) or entry.get("text") != line["text"]
            or not isinstance(entry.get("res"), dict) or not isinstance(entry["res"].get("path"), str)):
        return None
    for index, digest, res in by_path.get(entry["res"]["path"], ()):
        selected = copy(clip)
        selected.chosen = index
        if not scene_copy._record(b.store, selected, line):
            continue
        # A read only needs the verified media. Avoid copying the entire history
        # into each Take when listing a line with many alternatives.
        take = Take.capture(b.root, dict(res=res) if b.req.kind == "line_takes" else dict(line, res=res))
        if take.digest == digest:
            return take
    return None


def _take(chat, steps):
    step = steps[0]
    b = _bind(chat, step)
    req, t = b.req, b.say
    targets = _lines(b)
    if len(targets) != 1:
        req.ask("Select one line to change takes.", "请选择一行以切换录音。")
    ch, i = targets[0]
    line = ch.lines[i]
    history = line.get("takes")
    if not isinstance(history, list) or not line.get("res"):
        req.ask("This line has no saved alternatives.", "此行没有可切换的录音。")
    by_path = _take_index(b, ch, i)
    if step["op"] == "line_takes":
        audio = []
        for n, entry in enumerate(history, 1):
            if take := _capture(b, ch, i, entry, by_path):
                label = t(f"Take {n}", f"录音 {n}")
                if take.digest == ch.clips[i].take:
                    label += t(" · current", " · 当前")
                audio.append(dict(label=label, url=b.url(take.audio["path"])))
        if not audio:
            req.ask("No matching takes are available.", "没有可用的匹配录音。")
        return b.result(t("Saved takes", "已保存的录音"), line["text"], audio=audio)
    number = step["number"]
    original = b.take(ch, i)
    candidate = _capture(b, ch, i, history[number - 1], by_path) if number <= len(history) else None
    if (not candidate or candidate.digest == original.digest or not any(
            isinstance(x, dict) and x.get("res") == line["res"] for x in history)
            or sum(x.get("key") == line.get("key") for x in ch.lines) != 1):
        req.ask("Choose another saved take with the same words on an unshared line.",
                "请在非共享行上选择另一条文字相同的录音。")
    proposed = dict(line, res=candidate.audio)
    audio = [dict(label=label, url=b.url(take.audio["path"])) for label, take in (
        (t("Current", "当前录音"), original), (t(f"Take {number}", f"录音 {number}"), candidate))]
    return _offer(b, [Change(ch.n, i, line, proposed, original, candidate)], t("Switch take", "切换录音"),
                  t(f"Chapter {ch.n} · line {i+1} · take {number}", f"第 {ch.n} 章 · 第 {i+1} 行 · 录音 {number}"),
                  [line["text"]], audio)


def _backing_track(bound, view, step):
    req = bound.req
    layer = step["layer"]
    matches = [track for track in chapter_strip.shown(view)
               if track.clips and all(kind(view, view.clip(cid)) == layer for cid in track.clips)]
    track = matches[0] if len(matches) == 1 else None
    if name := step.get("name"):
        track = selection.unique_track(matches, name)
    if track is None:
        message = ("Choose one existing backing track by name. Mixed tracks need manual editing.",
                   "请按名称指定一条现有背景轨道。混合轨道需要手动编辑。")
        # The assistant can propose again from the saved track list. A unique layer can stand alone.
        if req.resolve_targets and matches and len(bound.chapters) == 1:
            raise Preflight(bound.say(*message), Issue.TARGET, field="name",
                            allow_implicit=len(matches) == 1, choices=selection.track_choices(matches))
        req.ask(*message)
    if any(x.extra.get(LOCKED) or x.extra.get("approved") for x in [track, *(view.clip(cid) for cid in track.clips)]):
        req.ask("This track contains protected material.", "此轨道包含受保护的内容。")
    return track


def _backing(b, chapter, stage, steps):
    # Track names are typed arguments. No name is matched against the request's words.
    tracks = selection.bind_tracks(steps, lambda step: _backing_track(b, stage.before, step))
    if len({track.id for track in tracks}) != len(tracks):
        b.req.ask("Combine settings for each track in one step.", "请将同一轨道的设置合并为一个步骤。")
    for step, track in zip(steps, tracks, strict=True):
        yield from _adjust_backing(b, chapter, stage, stage.after.track(track.id), step)


def _adjust_backing(b, chapter, stage, track, step):
    req, t = b.req, b.say
    if "gain_change_db" in step:
        level = round(track.gain_db + step["gain_change_db"], 6)
        if "gain_db" in step or not -60 <= level <= 12:
            req.ask("Choose one level or change that leaves the track between −60 and +12 dB.",
                    "请选择一种音量调整方式，调整后应在 −60 到 +12 分贝之间。")
        step = dict(step, gain_db=level)
    details = []
    for key, name in (("gain_db", t("Level (dB)", "音量 (dB)")), ("mute", t("Mute", "静音")), ("solo", t("Solo", "独奏"))):
        old = getattr(track, key)
        if key in step and old != step[key]:
            details.append(f"{track.name} · {name} · {old} → {step[key]}")
            setattr(track, key, step[key])
    if details:
        stage.touched.extend(track.clips)
    return details


def _mix(chat, steps):
    step = steps[0]
    b = _bind(chat, step)
    t, req = b.say, b.req
    pan = step.get("pan")
    selected = {}
    if pan is not None:
        targets = _lines(b, step.get("speaker"))
        for ch, i in targets:
            selected.setdefault(ch.n, []).append(i)
    else:
        for ch in b.chapters:
            indices = req.span(ch.n, ch.lines)
            if req.context.get("direct") or len(indices) != len(ch.lines) or not indices:
                req.ask("Track controls affect the whole chapter. Choose the chapter or edit a clip.",
                        "轨道设置影响整章，请选择整章或编辑单独的片段。")
            selected[ch.n] = indices

    stages, details = {}, []
    for ch in b.chapters:
        if ch.n not in selected:
            continue
        indices = selected[ch.n]
        layout = chapter_strip.layout(b.root, ch.lines, b.engine.pace, b.book.get("lang"))
        scene = Passage(ch, layout, tuple(indices))
        view = scene.view(b)
        stage = score_edit.Change(view, deepcopy(view), scene.start, scene.end)
        chapter = t(f"Chapter {ch.n}", f"第 {ch.n} 章")
        if pan is None:
            details.extend(f"{chapter} · {item}" for item in _backing(b, ch, stage, steps))
        else:
            positions = stage.after.extra.setdefault("voice_pan", {})
            if not isinstance(positions, dict):
                raise TakeChanged
            for i in indices:
                if not layout["lines"][i]["audio"]:
                    req.ask("Record the line before positioning it.", "请先录制台词，再调整声像。")
                cid = ch.clips[i].id
                if positions.get(cid, 0) != pan:
                    positions[cid] = pan
                    stage.positions += 1
                    details.append(f"{chapter} · {i+1} · {ch.lines[i].get('label') or ch.lines[i]['voice']} · {pan:g}")
        if stage.touched or stage.positions:
            stages[ch.n] = stage
    if not stages:
        req.ask("Those mix settings are already in use.", "已在使用这些混音设置。")
    b.check()
    action = t("Entire backing track · full chapter", "整条背景轨道 · 整章") if pan is None else t("Voice position", "人声定位")
    return score_edit.Draft(b, stages, b.version, action, details).offer()


MAX_LISTED = 24


def _tracks(chat, steps):
    b = _bind(chat, steps[0])
    details, t, count = [], b.say, 0
    for ch in b.chapters:
        for track in chapter_strip.shown(ch.project) if ch.project else ():
            roles = sorted({kind(ch.project, ch.project.clip(cid)) for cid in track.clips})
            state = [t(f"Chapter {ch.n}", f"第 {ch.n} 章"), track.name, *roles, f"{track.gain_db:g} dB"]
            if track.mute:
                state.append(t("Muted", "已静音"))
            if track.solo:
                state.append(t("Solo", "独奏"))
            details.append(" · ".join(state))
            count += 1
            # A reader needs what is on the track, not only that it exists.
            lines = {clip.id: i + 1 for i, clip in enumerate(ch.clips)}
            for cid in track.clips[:MAX_LISTED]:
                clip = ch.project.clip(cid)
                at = lines.get(clip.placement.get("anchor"))
                where = t(f"line {at}", f"第 {at} 行") if at else t("unanchored", "未锚定")
                details.append("  " + " · ".join([where, clip.name or kind(ch.project, clip), f"{clip.gain_db:g} dB"]))
            if len(track.clips) > MAX_LISTED:
                details.append("  " + t(f"and {len(track.clips) - MAX_LISTED} more", f"另有 {len(track.clips) - MAX_LISTED} 个"))
    return b.result(t("Backing tracks", "背景轨道"), t(f"{count} tracks", f"{count} 条轨道"), details=details)


def catalog(chat):
    tools = {
        "edit_script": Operation("Edit the manuscript. Replace one whole script line or set voice or acting notes on selected lines. "
                                 "Applying saves the script changes. Affected lines need new takes. Existing audio is retained.",
                                 Script, _script),
        "choose_take": Operation("Preview switching one selected line to another saved take with the same words.", SavedTake, _take),
        "line_takes": Operation("Audition saved takes for one selected line without switching takes.", BookScope, _take),
        "voice_position": Operation("Set stereo placement for one speaker's recorded lines in the chapter mix.", Position, _mix),
    }
    if not chat.ctx.get("direct"):
        tools["chapter_tracks"] = Operation("Read saved backing track names, levels, mute and solo for the chapter.", BookScope, _tracks, read_only=True)
        # A backing strip belongs to the saved chapter. The audition
        # owns its private layers until approved or dismissed.
        if not (chat.previous or {}).get("active_preview"):
            tools["backing_track"] = Operation("Set constant level, mute or solo for the full chapter, including pauses. Combine settings in one step per backing track.",
                                                Backing, _mix, transaction="chapter_backing")
    return tools
