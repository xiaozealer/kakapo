"""Collect bounded, read-only facts for a local conversation. Never send files or raw project dictionaries."""
from __future__ import annotations

import math
import re
import unicodedata

from kakapo import book_memory, book_project
from kakapo.book_project import LINE_ID
from kakapo.ops.bindings import take_script
from kakapo.project.model import duration
from kakapo.project.store import LOCKED, hidden
from kakapo.reviewer.content import tokens, visible_segments
from kakapo.services import speak
from kakapo.studio import chapter_strip, scene_copy
from kakapo.studio.book_scope import Clarify, Scope

from . import results
from .context_pages import page, page_chars, record_chars, size, windows


def _row(line, i, take):
    text = str(line.get("text") or "")
    row = dict(line=i, speaker=str(line.get("label") or line.get("voice") or "")[:64],
               text=text[:record_chars()], recorded=bool(take))
    # The line number is its position now. The id is the line itself: it survives
    # text edits, re-recording and edits elsewhere in the chapter.
    if isinstance(lid := line.get(LINE_ID), str) and lid:
        row["line_id"] = lid[:24]
    if len(text) > len(row["text"]):
        row["truncated"] = True
    if voice := line.get("voice"):
        row["assigned_voice"] = str(voice)[:64]
    seconds = (take or {}).get("dur")
    if isinstance(seconds, (float, int)) and math.isfinite(seconds) and seconds > 0:
        row["take_seconds"] = round(seconds, 2)
        words = tokens(text)
        han = sum(bool(re.fullmatch(r"[\u3400-\u9fff]", word)) for word in words)
        if len(words) >= 4 and seconds >= 1 and han in {0, len(words)}:
            unit = "han_characters" if han else "words"
            row[f"approx_{unit}_per_minute"] = round(60 * len(words) / seconds)
    # Escaping template delimiters can expand one record past the wire budget.
    if size(row) + 1 > page_chars():
        row.update(text=row["text"][:record_chars() // 2], truncated=True)
    return row


def same_passage(rows, lines, indices):
    """Recheck the exact visible evidence before binding an inferred edit to saved takes."""
    return tuple(_row(lines[i], i + 1, lines[i].get("res")) for i in indices) == rows


def _plain(text):
    return unicodedata.normalize("NFKC", str(text or "")).casefold()


def _manuscript(shelf, bid, n, title, phrase=None):
    """A newly imported text can be discussed before script splitting or recording."""
    text = shelf.text(bid, n)
    facts = dict(view="manuscript", chapter=title[:160], chapter_number=n, recorded=False)
    if phrase:
        needle, body = _plain(phrase), _plain(text)
        pos = body.find(needle)
        return dict(facts, matches=body.count(needle),
                    excerpt_text=body[max(0, pos - 450):pos + len(needle) + 450] if pos >= 0 else "")
    if len(text) > page_chars():
        facts["coverage"] = "Only the opening excerpt is shown."
        text = text[:page_chars()]
    facts["text"] = text
    return facts


def kept_elsewhere(project):
    """A chapter's own lines: hidden from the timeline because they are edited in the book. Their clip count, so a
    reader is never told the chapter has no audio. Never a name, a lock reason or any other hidden track."""
    return [dict(clips=sum(cid in project.clips for cid in t.clips),
                 note="The chapter's lines. Edit them with the book tools, not the timeline.")
            for t in project.tracks if hidden(t) and t.extra.get(book_project.NARRATION) and t.clips][:4]


def backing_summary(project):
    """Describe saved, visible backing, including empty and muted tracks. Never send audio or take IDs."""
    tracks = []
    counts = {}
    for track in project.tracks:
        if hidden(track):
            continue
        clips = [project.clips[cid] for cid in track.clips if cid in project.clips and project.clips[cid].take]
        role = evidence_text(track.extra.get("layer"), 48) or evidence_text(track.kind, 48)
        counts[role] = counts.get(role, 0) + len(clips)
        if len(tracks) < 8:
            labels = [evidence_text(c.name or c.payload.get("prompt"), 72) for c in clips[:2]]
            tracks.append(dict(name=evidence_text(track.name, 60), role=role, clips=len(clips),
                               examples=[x for x in labels if x], muted=track.mute, solo=track.solo,
                               level_db=track.gain_db, locked=_locked(track),
                               contains_locked_clips=any(c.extra.get(LOCKED) for c in clips)))
    summary = dict(total_clips=sum(counts.values()), clips_by_role=counts, tracks=tracks,
                   more_tracks=sum(not hidden(t) for t in project.tracks) > len(tracks))
    if elsewhere := kept_elsewhere(project):
        summary["not_on_timeline"] = elsewhere
    return summary


def chapter(shelf, ctx, director, *, number=None, phrase=None, excerpt=None, pages=None, pace=None):
    """Read the open chapter, or the typed chapter number, without migration. Release both locks before inference."""
    req = Scope.of(ctx, "discussion")
    with shelf.lock, shelf.chapters.store.lock:
        book = shelf.get(ctx["book"])
        n = number if number is not None and not (ctx.get("direct") or ctx.get("_fixed_selection")) else ctx.get("chapter")
        if not n or not any(c["n"] == n for c in book["chapters"]):
            return {"view": "book", "status": "no saved chapter at that address"}
        title, project, _ = scene_copy._saved(shelf, ctx["book"], n)
        lines = []
        if project:
            director.bind(project)
            state, loose = shelf.chapters.read(project)
            lines = state.get("lines", [])
        if not lines:
            if excerpt:
                return dict(view="manuscript", chapter_number=n, status="This chapter has no saved script lines.")
            return _manuscript(shelf, ctx["book"], n, title, phrase)

        def row(i):
            line = lines[i - 1]
            return _row(line, i, state["results"].get(line.get("key")))

        if excerpt:
            first = excerpt.first
            stop = min(len(lines) + 1, first + excerpt.count)
            rows, more = page(row(i) for i in range(first, stop))
            facts = dict(chapter=title[:160], chapter_number=n, lines=len(lines), matches=[r["line"] for r in rows],
                         count=len(rows), excerpt=rows)
            if rows and any(r["recorded"] for r in rows):
                # The raw duration of a take excludes join gaps. The strip owns
                # the chapter clock. Only return timings for the requested page.
                saved = [dict(line, res=state["results"].get(line.get("key"))) for line in lines]
                layout = chapter_strip.layout(shelf.root, saved, pace, book.get("lang"))
                facts["timing"] = dict(duration_s=layout["duration_s"], estimated=layout["estimated"],
                                       starts_s=[layout["lines"][r["line"] - 1]["start_s"] for r in rows])
            if rows and rows[-1]["line"] < len(lines):
                facts["next_line"] = rows[-1]["line"] + 1
            if more:
                facts.update(partial=True, remaining=stop - first - len(rows))
            return facts
        if phrase:
            needle = _plain(phrase)
            matches = [i for i, row in enumerate(lines, 1)
                       if any(needle in _plain(row.get(key)) for key in ("text", "label", "scene"))]
            nearby = sorted({j for i in matches[:3] for j in (i - 1, i, i + 1) if 1 <= j <= len(lines)})
            return dict(chapter=title[:160], chapter_number=n, lines=len(lines), matches=matches[:12], count=len(matches),
                        excerpt=[_row(lines[i - 1], i, state["results"].get(lines[i - 1].get("key"))) for i in nearby])
        try:
            first, last = req.reference(n, lines)
        except Clarify:
            return {"view": "chapter", "status": "line reference could not be resolved"}
        if not 1 <= first <= last <= len(lines):
            return {"view": "chapter", "selection": "out of date"}
        # In automatic scope an unselected script is the chapter. A playhead is
        # only a hint, never a reason to conceal the rest of that chapter.
        if not (ctx.get("line") or ctx.get("startLine") or req.has_lines
                or ctx.get("enhance") == "scene") and first == last:
            lo, hi = 1, len(lines)
            scope = range(lo, hi + 1)
        else:
            lo, hi = max(1, first - 2), min(len(lines), last + 2)
            scope = range(first, last + 1)
        if len(lines) <= 12 and sum(len(line.get("text", "")) for line in lines) < 3000:
            lo, hi = 1, len(lines)

        chunks, overflow = windows(row(i) for i in range(lo, hi + 1))
        # Neighbours help disambiguate a short selection. They must never turn
        # a paged operation into a request to edit outside its selected span.
        if len(chunks) > 1 and first < last and (lo < first or hi > last):
            lo, hi = first, last
            chunks, overflow = windows(row(i) for i in range(lo, hi + 1))
        rows = chunks[0]
        more = len(chunks) > 1 or overflow
        if more and pages is not None:
            pages.extend(chunks)
        excerpt = lines[lo - 1:lo - 1 + len(rows)]
        facts = dict(chapter=title[:160], chapter_number=n, lines=len(lines), focus=[first, last], excerpt=rows)
        missing = [i for i in scope if not state["results"].get(lines[i - 1].get("key"))]
        if missing:
            facts["recording_gaps"] = dict(missing_lines=missing[:64], missing_count=len(missing),
                                            timing="Unrecorded lines have estimated timing.")
        facts["saved_backing"] = backing_summary(project)
        if more:
            facts["next_line"] = rows[-1]["line"] + 1
            if overflow:
                facts["overflow"] = True
        if loose:
            facts["warning"] = "Some takes are unconfirmed. Do not assume the recordings are current."
        if len(rows) != len(lines) or any(row.get("truncated") for row in rows):
            facts["coverage"] = "Only selected excerpts are shown. Do not infer events in unseen material."
        if notes := book_memory.recall(book, n, excerpt):
            facts["notes"] = [dict(speaker=row["speaker"][:64], note=row["note"][:160]) for row in notes[:4]]
        return facts


def _selected_text(clip, ctx, store):
    """Transcripts use source time. Waveform ranges start at the clip's trimmed zero."""
    transcript = clip.checks.get("transcript")
    current = isinstance(transcript, dict) and clip.take and transcript.get("take") == clip.take
    start = float(clip.trim.get("start_s") or 0.)
    end = clip.trim.get("end_s")
    partial = bool(start) or end is not None or "rangeStart" in ctx or "rangeEnd" in ctx
    # For a whole take use the same authored text as the phrase editor.
    if not partial and (words := take_script(clip)):
        return words[:page_chars() // 2]
    if current and "segments" in transcript:
        duration = store.take_dur(clip.take)
        if not duration:
            return ""
        last = min(duration, end) if end is not None else duration
        offset = start + ctx.get("rangeStart", 0)
        if "rangeEnd" in ctx:
            last = min(last, start + ctx["rangeEnd"])
        rows, invalid = visible_segments(transcript["segments"], offset, last - offset, duration)
        if invalid:
            return ""
        return " ".join(row["text"] for row in rows if row["complete"] and row["text"])[:page_chars() // 2]
    # Full-clip text has no word alignment. Do not impute it to a selection.
    if partial:
        return ""
    text = current and transcript.get("text")
    return text[:page_chars() // 2] if isinstance(text, str) else ""


def _locked(track):
    # Only disclose the state. Owner messages can contain private details.
    return bool(track.extra.get(LOCKED) or track.extra.get(book_project.NARRATION))


def _tracks(project):
    """Index the editor's saved routing once. Visible labels are not role classifiers."""
    protected = {c.track for c in project.clips.values() if c.extra.get(LOCKED)}
    tracks = {}
    for track in project.tracks:
        if hidden(track):
            continue
        item = dict(name=evidence_text(track.name, 90), kind=evidence_text(track.kind, 48),
                    layout=evidence_text(track.layout, 32), level_db=track.gain_db, mute=track.mute, solo=track.solo,
                    locked=_locked(track), contains_locked_clips=track.id in protected)
        if layer := evidence_text(track.extra.get("layer"), 48):
            item["layer"] = layer
        tracks[track.id] = item
    return tracks


def _clip(clip, track, focus):
    role = track.get("layer") or evidence_text(clip.extra.get("layer"), 48)
    if not role:
        role = track["kind"] if clip.kind == "audio" else evidence_text(clip.kind, 48)
    return dict(name=evidence_text(clip.name, 90), role=role, track=track["name"],
                selected=clip.id == focus, locked=track["locked"] or bool(clip.extra.get(LOCKED)))


def _controls(clip, times):
    values = dict(level_db=clip.gain_db, pan=clip.pan, clip_muted=clip.mute)
    if clip.id in times:
        start, duration = times[clip.id]
        values.update(start_s=round(start, 3), duration_s=round(duration, 3))
    if clip.status != "ok" or not clip.take:
        values["incomplete"] = True
    return values


def timeline(project, ctx, store, *, view="saved"):
    """Snapshot the open view. Totals cover all visible rows, even when details need paging."""
    times = store.times(project) if store is not None else None
    clips = []
    focus = ctx.get("clip")
    visible_tracks = _tracks(project)
    tracks, more_tracks = page(visible_tracks.values(), page_chars() // 3)
    for clip in project.clips.values():
        if clip.track not in visible_tracks:
            continue
        item = _clip(clip, visible_tracks[clip.track], focus)
        if times is not None:
            item.update(_controls(clip, times))
        if item["selected"]:
            item.update(takes=len(clip.takes),
                        trim_start=clip.trim.get("start_s"), trim_end=clip.trim.get("end_s"))
            if clip.take:
                item["current_take"] = clip.chosen + 1
            if text := _selected_text(clip, ctx, store):
                item["text"] = text
            if "rangeStart" in ctx:
                item["selection_seconds"] = [ctx["rangeStart"], ctx["rangeEnd"]]
        clips.append(item)
    facts = dict(project=evidence_text(project.name, 120), open_in_editor=True, view=view,
                 track_count=len(visible_tracks), clip_count=len(clips),
                 muted_tracks=sum(t["mute"] for t in visible_tracks.values()))
    if elsewhere := kept_elsewhere(project):
        facts["not_on_timeline"] = elsewhere
    if times is not None:
        facts.update(muted_clips=sum(c["clip_muted"] for c in clips),
                     sample_rate_hz=project.sample_rate, channels=project.channels)
        # Use the editor clock (gaps, overlap and trims), restricted to the public timeline.
        shown = {cid: t for cid, t in times.items() if project.clips[cid].track in visible_tracks}
        if len(shown) == len(clips) and all(d > 0 for _, d in shown.values()) and not any(c.get("incomplete") for c in clips):
            facts["timeline_duration_s"] = round(duration(shown), 3)
        else:
            facts["timing_incomplete"] = True
    selected = next((row for row in clips if row["selected"]), None)
    budget = page_chars() - size(facts) - size(tracks) - size(selected)
    others, more = page((row for row in clips if not row["selected"]), budget)
    visible = others
    next_clip = len(visible) + 1
    if selected:
        # An appended late selection must not advance the contiguous read cursor.
        index = clips.index(selected)
        if index <= len(visible):
            next_clip += 1
        visible.insert(index, selected)
    facts.update(clips=visible, tracks=tracks)
    if more or more_tracks:
        facts["coverage"] = "Partial timeline. Inspect before making claims about unseen items."
        if more_tracks:
            facts["next_track"] = len(tracks) + 1
        if more:
            facts["next_clip"] = next_clip
    return facts


def evidence_text(value, limit):
    """The same public boundary applies to a tool observation, a saved chat and later history."""
    if not isinstance(value, str):
        return ""
    value = results.redact(value)
    if not results.substance(value):
        return ""  # Nothing but private material.
    return value if limit is None else " ".join(value.split())[:limit]


def _inventory_page(rows, first, count):
    start = first - 1
    end = start + count if count else len(rows)
    visible, _ = page(rows[start:end], page_chars() // 2)
    position = start + len(visible)
    cursor = dict(next_first=position + 1, partial=True) if position < len(rows) else {}
    return visible, dict(first=first, total=len(rows), **cursor)


def timeline_page(project, ctx, query, store):
    """Expose visible placement metadata only. No take IDs, file paths or unselected transcripts."""
    tracks = _tracks(project)
    if query.source == "tracks":
        rows = list(tracks.values())
    else:
        times = store.times(project)
        rows = [dict(_clip(c, tracks[c.track], ctx.get("clip")), **_controls(c, times))
                for c in project.clips.values() if c.track in tracks]
    entries, info = _inventory_page(rows, query.first, query.count)
    if elsewhere := kept_elsewhere(project):
        info["not_on_timeline"] = elsewhere
    return dict(source=query.source, entries=entries, **info)


RECORDS = 100


def _scalar(value):
    if value is None or isinstance(value, bool):
        return True, value
    if isinstance(value, int):
        return True, value
    if isinstance(value, float):
        return math.isfinite(value), value
    if isinstance(value, str):
        return True, evidence_text(value, 400) or ""
    return False, None


def _record(item, depth=0):
    """One record of a structured read: string keys, JSON scalars, and one level of nested objects."""
    if not isinstance(item, dict):
        return None
    out = {}
    for key, value in list(item.items())[:32]:
        if not isinstance(key, str) or not key.isidentifier() or len(key) > 40:
            continue
        if isinstance(value, dict) and depth < 2:
            if (nested := _record(value, depth + 1)) is not None:
                out[key] = nested
            continue
        ok, clean = _scalar(value)
        if ok:
            out[key] = clean
    return out


def inspection(card):
    """Only the bounded human-readable part of a local report is evidence.

    Do not serialize cards. They can carry capabilities, links, private editor
    state, media paths and callbacks even when the operation is read-only.
    """
    if not isinstance(card, dict) or any(k in card for k in ("render", "execute", "undo", "command", "token", "confirm", "audio")):
        return {"status": "refused", "code": "no_evidence"}

    public = {k: text for k in ("title", "detail", "warning") if (text := evidence_text(card.get(k), 360))}
    if isinstance(card.get("view"), dict):
        # Which state a structured read shows: a pending draft or the saved state (views.py).
        public["view"] = _record(card["view"])
    if isinstance(records := card.get("records"), list):
        # Structured reads (list, read, measure): flat JSON records with handles, bounded here.
        kept = [row for item in records[:RECORDS] if (row := _record(item))]
        if kept:
            public["records"] = kept
            if type(card.get("next_first")) is int and card["next_first"] > 0:
                public.update(next_first=card["next_first"], partial=True)
    rows = card.get("details")
    if isinstance(rows, (list, tuple)):
        paged = "next_first" in card or "next_offset" in card
        limit = record_chars() if paged else 200
        details, _ = page((text for row in rows if (text := evidence_text(row, limit))), page_chars() if paged else 3600)
        for key in ("next_first", "next_offset"):
            if type(card.get(key)) is int and card[key] > 0:
                public[key] = card[key]
                public["partial"] = True
        if details:
            public["details"] = details
        if public and len(details) < len(rows):
            public["partial"] = True
    return public or {"status": "refused", "code": "no_evidence"}


def checked(facts, t):
    """Human-readable provenance from a completed read. Never take it from the model."""
    if facts["source"] not in ("inspect", "chapter") and results.failed(facts):
        return t("Lookup unavailable", "查询不可用")
    if facts["source"] == "inspect":
        if facts.get("status") not in (None, "ok"):
            return facts["label"] + t(" · unavailable", " · 不可用")
        return facts["label"]
    if facts["source"] == "chapter":
        n = facts.get("chapter_number")
        if not n:
            return t("Chapter unavailable", "章节不可用")
        address = t(f"Chapter {n}", f"第 {n} 章")
        if facts.get("status"):
            return t(f"Chapter {n} · no saved script", f"第 {n} 章 · 没有已保存的台词")
        matches = facts.get("matches", [])
        if isinstance(matches, int):
            where = t(f"manuscript matches: {matches}", f"原文匹配 {matches} 处")
        elif matches:
            if len(matches) > 8 and matches[-1] - matches[0] == len(matches) - 1:
                lines = f"{matches[0]}–{matches[-1]}"
            else:
                lines = ", ".join(map(str, matches))
            if facts["count"] > len(matches) or facts.get("partial"):
                lines += "…"
            where = t(f"lines {lines}", f"第 {lines} 行")
        else:
            where = t("no exact matches", "没有完全匹配的内容")
        return f"{address} · {where}"
    if facts["source"] in ("clips", "tracks"):
        name = t("Clips", "片段") if facts["source"] == "clips" else t("Tracks", "音轨")
        return f"{name} · {len(facts['entries'])} / {facts['total']}"
    if facts["source"] == "code":
        if facts.get("status") != "ok":
            return t("Program · stopped, nothing changed", "程序 · 已停止，未作更改")
        made = len(facts.get("assets", ()))
        return t(f"Program · {facts.get('calls', 0)} reads, {made} draft files",
                 f"程序 · 读取 {facts.get('calls', 0)} 次，{made} 个草稿文件")
    if facts["source"] == "review":
        if facts.get("status") not in (None, "ok"):
            return t("Review · unavailable, nothing changed", "审听 · 不可用，未作更改")
        state = (facts.get("view") or {}).get("state")
        return str(facts.get("title") or t("Review", "审听")) + (t(" · pending draft", " · 待确认草稿") if state == "draft" else "")
    if facts["source"] == "skill":
        return t("Guidance", "指南") + " · " + str(facts.get("skill", ""))
    if facts["source"] == "jobs":
        if facts.get("cancelled"):
            return t(f"Stop requested · {facts['cancelled']}", f"已请求停止 · {facts['cancelled']}")
        if facts.get("status") not in (None, "ok"):
            return t("Assistant jobs · nothing stopped", "助手任务 · 未停止任何任务")
        return t(f"Assistant jobs · {facts['total']}", f"助手任务 · {facts['total']}")
    if facts["source"] == "subagent":
        if facts.get("status") != "ok":
            return t("Subagent · stopped, nothing changed", "子代理 · 已停止，未作更改")
        if "chapters" in facts:
            return t(f"Chapter subagents · {len(facts['chapters'])} chapters, {facts.get('drafts', 0)} drafts",
                     f"章节子代理 · {len(facts['chapters'])} 章，{facts.get('drafts', 0)} 份草稿")
        return t(f"Reviewer subagent · {len(facts.get('findings', ()))} findings",
                 f"审阅子代理 · {len(facts.get('findings', ()))} 项发现")
    if facts["source"] == "goal":
        if facts.get("status") != "ok":
            return t("Goal · unchanged", "目标 · 未更改")
        return t("Goal · ", "目标 · ") + str(facts.get("goal", {}).get("status", ""))
    if facts["source"] == "stages":
        return t(f"Stage list · {len(facts['stages'])}", f"阶段列表 · {len(facts['stages'])}")
    if facts["source"] == "actions":
        n, m = len(facts["actions"]), len(facts["controls"])
        return t(f"Studio Actions · {n} tools and {m} editor controls", f"工作室操作 · {n} 个工具，{m} 个编辑器控件")
    title = t("Models", "模型") if facts["source"] == "models" else t("Voices", "声音")
    names = facts["local_names"]
    line = f"{title} ({facts['total']})"
    if names:
        line += " · " + ", ".join(names) + ("…" if facts["total"] > len(names) else "")
    return line


def inventory(studio, source, current, *, first=1, count=None):
    """Return only display names and selected roles, never voice references or model paths."""
    def label(value):
        if not isinstance(value, str) or "/" in value or "\\" in value:
            return ""
        return " ".join(value.split())[:100]

    if source == "voices":
        names = studio.workflow.engine.bank
        info = {}
    else:
        summary = studio.models() if studio.models else {}
        info = dict(chat=label(current))
        names = [x.get("label") for x in summary.get("llm", {}).get("options", ()) if x.get("available", True)]
        executor = studio.workflow.plans
        if hasattr(executor, "ready"):
            # A configured cloud service can be ready. Do not count it as local,
            # including when it appears again in the speech model picker.
            ready = executor.ready()
            selected = summary.get("speech", {}).get("current")
            for p in executor.registry.plugins():
                if p.id not in ready or not p.variant or p.remote or p.variant.network == "run":
                    continue
                names.append(p.name)
                if selected and speak.model_id(p) == selected:
                    info["speech"] = label(p.name)
    available = sorted({label(name) for name in names} - {""})
    contents = "saved voice presets, names only" if source == "voices" else "available local models"
    names, cursor = _inventory_page(available, first, count)
    return dict(source=source, contents=contents, selected=info, local_names=names, **cursor)
