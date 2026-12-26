"""Bind an assistant action to the saved book. Write through the book owner, never a copied project."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from kakapo import book_project, books, marking
from kakapo.project.store import LOCKED
from kakapo.runtime import protocol
from kakapo.tts.engine import Cancelled

from . import book_snapshot, chapter_review, chapter_strip, edit_subjects, listening, scene_copy
from .book_scope import role
from .narration import TakeChanged, line_request
from .pace_repair import PaceEdit
from .take_repair import Take

# The speech speeds tried for a model that declares no [op.x] speed range.
UNDECLARED_SPEED = (.5, 1.5)


def digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Saved:
    n: int
    project: object
    clips: list
    state: dict
    lines: list

    def locked(self, index):
        return bool(chapter_review.disposition(self.project, self.clips[index], self.lines[index]))

    def signature(self, root):
        if not self.project:
            return None
        # Strip refreshes settle anchors and chapter loudness. Neither changes
        # the user's saved performance or the relative location of a sound.
        project = self.project
        shown = chapter_strip.shown(project)
        layers = []
        for track in shown:
            for cid in track.clips:
                clip = project.clip(cid).to_dict()
                placed = clip["placement"]
                if placed.get("anchor"):
                    clip["placement"] = {k: v for k, v in placed.items() if k != "start_s"}
                layers.append(clip)
        files = [(c.take, c.status, c.extra.get(LOCKED), c.extra.get("approved"),
                  chapter_review.stamp(root, (line["res"] or {}).get("path")))
                 for c, line in zip(self.clips, self.lines, strict=True)]
        return digest([project.id, project.policy, project.remote, project.extra.get("voice_pan"), project.extra.get(chapter_review.DECISIONS),
                       self.lines, files, [t.to_dict() for t in shown], layers])


class Bound:
    """Server-private revision and operation context. Never deserialize an action from the client."""

    def __init__(self, studio, request, *, running_job=False):
        self.running_job = running_job
        self.studio = studio
        self.req = request
        self.say = request.say
        self.workflow = studio.workflow
        self.engine = self.workflow.engine
        self.shelf = self.workflow.shelf
        self.store = self.shelf.chapters.store
        self.root = Path(self.shelf.root).resolve()
        self.bid = request.context["book"]
        self.url = studio.url_of
        with self.shelf.lock, self.store.lock:
            self.book = self.shelf.get(self.bid)
            self.numbers = request.chapters(self.book)
            self.chapters, self.version = self.read()
        if not any(ch.lines for ch in self.chapters):
            request.ask("Save the chapter’s script and speaker assignments first.", "请先保存章节的台词和角色分配。")

    def read(self, expected=None):
        """Call under the shelf lock followed by the project lock. Avoid Shelf.state's migration on preview."""
        req, shelf = self.req, self.shelf
        book = shelf.get(self.bid)
        chapters = []
        for n in self.numbers:
            chapter = shelf.chapter(book, n)
            if (req.context.get("locked") or any(item.get("locked") or item.get("approved") for item in (book, chapter))):
                req.ask("The book or chapter is locked or approved.", "书籍或章节已锁定或已通过审核。")
            if req.context.get("dirty") or req.context.get("unsaved"):
                req.ask("Save your chapter changes before continuing.", "请先保存章节的更改。")
            if self.workflow.runner.uses(self.bid, n, include_queue=True) and not (
                    self.running_job and self.workflow.runner.owns_current(self.bid, n)):
                req.ask("Wait for the queued chapter job to finish.", "请等待章节任务完成。")
            _, project, clips = scene_copy._saved(shelf, self.bid, n)
            if not project:
                chapters.append(Saved(n, None, [], {}, []))
                continue
            # The narration track belongs to the book. Its standard timeline
            # lock authorizes only changes through the chapter state writer.
            track = book_project.narration_track(project)
            if (not track or project.extra.get(LOCKED) or project.extra.get("approved") or track.extra.get("approved")
                    or track.extra.get(LOCKED) not in (book_project.OWN_LOCKED, book_project.NARRATION_LOCKED)):
                raise TakeChanged
            state, loose = shelf.chapters.read(project)
            if loose or len(clips) != len(state["lines"]):
                raise TakeChanged
            lines = [dict(x, res=state["results"].get(x.get("key"))) for x in state["lines"]]
            chapters.append(Saved(n, project, clips, state, lines))
        version = digest([book, self.engine.pace, [ch.signature(self.root) for ch in chapters]])
        if expected is not None and version != expected:
            raise TakeChanged
        return chapters, version

    def check(self):
        with self.shelf.lock, self.store.lock:
            self.read(self.version)

    def result(self, title, detail, **data):
        result = dict(action="book-" + self.req.kind, title=title, detail=detail, **data)
        if self.req.kind == "repair" and "execute" in data and len(data.get("audio") or ()) == 2:
            result["auditionRequired"] = 2
        for field in ("execute", "undo"):
            if field in data:
                result[field] = self.guard(data[field])
        return result

    def guard(self, action):
        def run(*args):
            try:
                return action(*args)
            except Cancelled as exc:
                raise ValueError(self.say("Cancelled.", "已取消。")) from exc
            except (KeyError, OSError, HTTPException, TakeChanged, protocol.WorkerError, RuntimeError) as exc:
                raise ValueError(self.say(
                    "The saved chapter, recording or local service changed. Request a new preview.",
                    "保存的章节、录音或本地服务已变化，请重新预览。")) from exc
        return run

    def take(self, chapter, i):
        line = chapter.lines[i]
        clip = chapter.clips[i]
        if not scene_copy._record(self.store, clip, line) or not line["res"]:
            raise TakeChanged
        original = Take.capture(self.root, line)
        if original.digest != clip.take:
            raise TakeChanged
        return original

    def targets(self, *, single=False):
        req = self.req
        match, roles = req.speaker_filter([line for ch in self.chapters for line in ch.lines])
        selected = []
        for ch in self.chapters:
            indices = req.span(ch.n, ch.lines, default_selected=single and not roles and not req.has_lines)
            selected.extend((ch, i) for i in indices if match(ch.lines[i]))
        if not selected:
            req.ask("No saved lines match that speaker and range.", "指定的说话人和范围内没有已保存的台词。")
        return selected


@dataclass
class Change:
    chapter: int
    i: int
    before: dict
    after: dict
    original: Take | None = None
    candidate: Take | None = None

    def prepare(self, bound, factor):
        if not self.original or self.candidate:
            return
        refs = listening.references(bound.engine, self.before)
        clips = [r.get("audio") for r in refs]
        after = PaceEdit("ratio", 1, factor, factor).preview(bound.root, self.original, bound.url, clips=clips)
        candidate = Take.capture(bound.root, after)
        if candidate.digest == self.original.digest:
            raise TakeChanged
        self.after, self.candidate = after, candidate

    def write(self, bound, state, undo):
        line = self.before if undo else self.after
        key = line["key"]
        if self.original:
            self.original.verify(bound.root)
            path = self.candidate.verify(bound.root)
            arts = bound.shelf.chapters.arts
            if not undo and arts.exists(self.candidate.digest):
                record = arts.record(self.candidate.digest)
                source = marking.speech_record(path)
                if (record.get("origin") != "legacy" or record.get("name") != path.name
                        or record.get("plugin") != (source.get("plugin") or "unknown")
                        or record.get("inputs") != source.get("inputs", [])):
                    raise TakeChanged
            state["results"][key] = deepcopy(line["res"])
            # Checks attach to the actual audio. Undo recovers the original
            # checks from the chapter's take-indexed history.
            state["checks"].pop(key, None)
        state["lines"][self.i] = {k: deepcopy(v) for k, v in line.items() if k != "res"}


def apply_changes(bound, changes, version, *, undo=False):
    """Preflight every chapter before saving any. Roll back failed multi-chapter writes."""
    shelf = bound.shelf
    # ArtifactStore.locked_record holds its store-wide lock through each
    # dependent put. Keep provenance checks atomic with every chapter save.
    candidate = next((change.candidate for change in changes if change.candidate), None)
    records = shelf.chapters.arts.locked_record(candidate.digest) if candidate else nullcontext()
    with shelf.lock, bound.store.lock, records:
        current, _ = bound.read(version)
        before = {ch.n: ch.state for ch in current}
        pending = {}
        for change in changes:
            if change.chapter not in pending:
                pending[change.chapter] = deepcopy(before[change.chapter])
            change.write(bound, pending[change.chapter], undo)
        with book_snapshot.edit_scripts(shelf, bound.bid, (ch for ch in current if ch.n in pending)):
            for n, state in pending.items():
                shelf.put_state(bound.bid, n, state)
            _, after = bound.read()
    return after


def _pace_item(change, say):
    def short(value, limit):
        text = " ".join(value.split())
        return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"

    line = change.before
    speaker = say("Narrator", "旁白") if role(line) == "narrator" else line.get("label") or line["voice"]
    return dict(chapter=change.chapter, line=change.i + 1, label=f"{short(speaker, 24)} · {short(line['text'], 52)}")


def pace(bound):
    req, say = bound.req, bound.say
    factor = req.factor()
    changes, counts, skipped = [], Counter(), Counter()
    seen = {ch.n: Counter(line.get("key") for line in ch.lines) for ch in bound.chapters}
    recorded = []
    for ch, i in bound.targets():
        line = ch.lines[i]
        key = line.get("key")
        if ch.locked(i):
            skipped[say("locked", "已锁定")] += 1
            continue
        if (not key or not line.get("text") or not line.get("req") or line_request(line) != line["req"]
                or books.line_key(line["req"]) != key or any(line["req"].get(k) != line.get(k) for k in ("text", "voice"))):
            skipped[say("incomplete generation settings", "生成设置不完整")] += 1
            continue
        change = Change(ch.n, i, line, {})
        if line["res"]:
            if seen[ch.n][key] > 1:
                skipped[say("shared request", "多行共享同一录音请求")] += 1
                continue
            src = bound.take(ch, i)
            history = line.get("takes") or []
            length = bound.store.take_dur(src.digest)
            if (src.verify(bound.root).parent != bound.root / "studio/cache" or not length or not 1 <= length <= 30
                    or not isinstance(history, list) or any(not isinstance(r, dict) or not isinstance(r.get("res"), dict)
                                                           or not r["res"].get("path") for r in history)):
                skipped[say("unsupported take or history", "不支持的录音或版本历史")] += 1
                continue
            change.original = src
            recorded.append(change)
        else:
            if not bound.engine.speech.facts().get("speed"):
                skipped[say("model lacks speed control for unrecorded lines", "模型无法设置未录制台词的语速")] += 1
                continue
            speed = round(line["req"]["speed"] * factor, 3)
            request = dict(line["req"], speed=speed)
            new_key = books.line_key(request)
            low, high = bound.engine.speech.facts().get("speed_range") or UNDECLARED_SPEED
            if (not low <= speed <= high or new_key in seen[ch.n] or new_key in ch.state["results"]
                    or new_key in ch.project.extra.get(book_project.KEPT, {})):
                skipped[say("speed out of range or matching take exists", "语速超出范围或已有相同设置的录音")] += 1
                continue
            change.after = dict(line, speed=speed, req=request, key=new_key)
        counts[ch.n] += 1
        changes.append(change)
    def line_count(n):
        return f"{n} line" if n == 1 else f"{n} lines"

    detail = [say(f"Chapter {n} · {line_count(num)}", f"第 {n} 章 · {num} 行") for n, num in counts.items()]
    detail += [say(f"Skipped {v} · {k}", f"跳过 {v} 行 · {k}") for k, v in skipped.items()]
    unsplit = sum(not c.lines for c in bound.chapters)
    if unsplit:
        detail.append(say(f"{unsplit} chapters have no saved lines.", f"{unsplit} 章没有已保存的台词。"))
    if not changes:
        return bound.result(say("No eligible lines", "没有可调整的台词"), " · ".join(detail))
    example = []
    options = {}
    if recorded:
        if not shutil.which("ffmpeg"):
            req.ask("Install FFmpeg to preview a change to saved takes.", "请安装 FFmpeg 以预览已有录音的语速变化。")

        def pair(change):
            # Keep this exact take for Apply. A repeated audition must also verify both cached files.
            change.prepare(bound, factor)
            change.original.verify(bound.root)
            change.candidate.verify(bound.root)
            return [dict(label=say("Original", "原录音"), url=bound.url(change.original.audio["path"])),
                    dict(label=say(f"Preview {factor:g}×", f"预览 {factor:g}×"), url=bound.url(change.candidate.audio["path"]))]

        first = recorded[0]
        example = pair(first)
        if len(recorded) > 1:
            from .conversation.auditions import Auditions

            @bound.guard
            def load(index):
                if type(index) is not int or not 0 <= index < len(recorded):
                    req.ask("Choose a recorded line in this preview.", "请从本次预览中选择已录制的台词。")
                bound.check()
                samples = pair(recorded[index])
                bound.check()
                return samples

            options["auditions"] = Auditions("line", [_pace_item(change, say) for change in recorded], 0, load)
        else:
            detail.insert(0, say(f"Example from chapter {first.chapter}, line {first.i + 1}.",
                                 f"示例来自第 {first.chapter} 章第 {first.i + 1} 行。"))
    bound.check()

    def apply():
        bound.check()
        for change in recorded:
            change.prepare(bound, factor)
        if len(recorded) < len(changes) and not bound.engine.speech.facts().get("speed"):
            raise TakeChanged
        after = apply_changes(bound, changes, bound.version)

        def undo():
            apply_changes(bound, changes, after, undo=True)
            return bound.result(say("Original pace restored", "已恢复原语速"), summary, refresh="book")

        return bound.result(say("Pace updated", "已调整语速"), summary, details=detail, refresh="book", undo=undo)

    roles = sorted({x.before.get("label") or x.before.get("voice") for x in changes})
    summary = []
    if recorded:
        takes = "1 recorded take" if len(recorded) == 1 else f"{len(recorded)} recorded takes"
        summary.append(say(f"{takes} at {factor:g}×.", f"{len(recorded)} 条已有录音按 {factor:g}× 调速。"))
    if pending := len(changes) - len(recorded):
        summary.append(say(f"Set {factor:g}× speed on {line_count(pending)} awaiting recording.", f"{pending} 行待录制台词按 {factor:g}× 调速。"))
    summary = " ".join(summary)
    detail.insert(0, say("Speakers · ", "说话人 · ") + ", ".join(roles[:12]))
    return bound.result(say(f"Adjust pace on {line_count(len(changes))}", f"调整 {len(changes)} 行的语速"), summary,
                        details=detail, audio=example, subjects=edit_subjects.lines(changes),
                        confirm=say("Apply pace", "应用语速"), execute=apply, **options)
