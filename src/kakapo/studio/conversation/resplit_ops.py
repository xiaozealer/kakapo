"""Re-split a chapter in memory first. The chapter runner's reset would discard edits before review."""
from __future__ import annotations

from copy import deepcopy
from difflib import SequenceMatcher

from kakapo import book_project, books
from kakapo.project.model import ProjectError
from kakapo.studio import book_snapshot, chapter_strip
from kakapo.studio.narration import TakeChanged, line_request
from kakapo.studio.timeline_plan import revision

from . import chapter_ops


def _reconcile(bound, chapter, proposed):
    """Carry matching saved lines over verbatim. Never drop or reassign a recorded performance."""
    t = bound.say
    if not proposed or len(proposed) > 1000:
        raise ProjectError.refused(t("Review this manuscript in Script.", "请在脚本中核对书稿。"))
    old = chapter.state["lines"]
    known = bound.book.get("characters", {})
    bank = bound.engine.bank
    lines = []
    for item in proposed:
        line = {k: item[k] for k in ("text", "label", "voice", "mood") if k in item}
        if known.get(line["label"]) in bank:
            line["voice"] = known[line["label"]]
        if not line["text"].strip() or line["voice"] not in bank:
            raise ProjectError.refused(t("Review the speaker assignments first.", "请先核对角色分配。"))
        request = line_request(line)
        lines.append(dict(line, req=request, key=books.line_key(request)))

    def keys(rows):
        return [(x.get("label"), x["text"]) for x in rows]

    keep = set()
    for i, j, count in SequenceMatcher(None, keys(old), keys(lines), autojunk=False).get_matching_blocks():
        for offset in range(count):
            lines[j + offset] = deepcopy(old[i + offset])
            keep.add(i + offset)
    if any(c.takes and i not in keep for i, c in enumerate(chapter.clips)):
        raise ProjectError.refused(t("The new split would detach recorded takes. Review the lines manually.",
                             "重新拆分将移除已有录音，请手动核对台词。"))
    if lines == old:
        raise ProjectError(t("The speaker split is unchanged.", "角色拆分没有变化。"))
    return lines, len(keep)


def propose(chat, steps):
    b = chapter_ops._bind(chat, steps[0])
    t, n = b.say, chat.ctx["chapter"]
    if b.numbers != [n]:
        raise ProjectError.refused(t("Choose one chapter.", "请选择一章。"))
    chapter = b.chapters[0]
    old = deepcopy(chapter.state)

    def snapshot():
        # Hold both owner locks, in this order, only for reads and writes.
        _, _, project = book_snapshot.editable(b.workflow, b.bid, n)
        current = b.shelf.chapters.find(b.bid, n)
        if (not current or not project or project.id != chapter.project.id or current.id != project.id
                or project.extra.get(book_project.KEPT) or project.extra.get("voice_pan")
                or any(track.clips for track in chapter_strip.shown(project))):
            raise ProjectError.refused(t("Review saved takes and backing layers in Script first.", "请先在脚本中检查保留的录音和背景音。"))
        source = b.shelf.text(b.bid, n)
        before = b.shelf.text_before(b.bid, n)
        if not source.strip() or len(source) > 200_000:
            raise TakeChanged
        # Bound.read already checks script, active takes, anchors and locks.
        # Guard the other takes too, without including derived gains/gaps written by strip refreshes.
        takes = [(c.id, c.takes, c.chosen, c.extra.get(book_project.MADE)) for c in book_project.narration_clips(project)]
        return source, before, revision([takes, source, before, b.engine.bank, b.engine.narrator()])

    with b.shelf.lock, b.store.lock:
        b.read(b.version)
        source, before, stamp = snapshot()
    title = t("Preview a new speaker split", "预览重新拆分的角色")
    detail = chapter.project.name

    def check(expected):
        b.read(expected[0])
        if snapshot()[2] != expected[1]:
            raise TakeChanged

    def save(expected, state):
        with b.shelf.lock, b.store.lock:
            check(expected)
            with book_snapshot.edit_scripts(b.shelf, b.bid, [chapter]):
                b.shelf.put_state(b.bid, n, deepcopy(state))
                return b.read()[1], snapshot()[2]

    def render(cancel):
        def progress(*_):
            if cancel.is_set():
                raise ProjectError(t("Cancelled.", "已取消。"))

        def prepare():
            with b.shelf.lock, b.store.lock:
                check((b.version, stamp))
            progress()
            rows, method = b.workflow.split(source, list(b.book.get("characters", {})), None, progress, before)
            progress()
            with b.shelf.lock, b.store.lock:
                check((b.version, stamp))
                return *_reconcile(b, chapter, rows), method

        lines, kept, method = b.guard(prepare)()
        new = dict(old, lines=lines, method=method, split=None)
        details = [f"{i} · {x['label']} · {x['voice']} · {x['text']}" for i, x in enumerate(lines, 1)]

        def execute():
            saved = save((b.version, stamp), new)

            def undo():
                save(saved, old)
                return b.result(t("Restored script", "已恢复脚本"), detail, refresh="book")

            return b.result(t("Speaker split updated", "已更新角色拆分"), detail, refresh="book", undo=undo)

        return b.result(title, detail, details=details, confirm=t("Apply split", "应用拆分"), execute=execute,
                        warning=t(f"Keep {kept} of {len(chapter.lines)} lines. Other unrecorded edits are replaced.",
                                  f"保留原 {len(chapter.lines)} 行中的 {kept} 行。其余未录音的编辑将被替换。"))

    return b.result(title, detail, confirm=t("Analyze chapter", "分析章节"), render=render,
                    warning=t("Uses the saved manuscript. Check the new lines before applying.",
                              "使用已保存的书稿。应用前请核对新台词。"))
