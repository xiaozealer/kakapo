"""Local listening, voice audition and guarded single-line repair for the book assistant."""

from __future__ import annotations

from collections import Counter

from kakapo import book_memory
from kakapo.reviewer import listener
from kakapo.runtime import protocol

from . import chapter_review, listening, take_repair, voice_audition
from .narration import TakeChanged


def _where(bound, ch, i):
    return bound.say(f"Chapter {ch.n}, line {i + 1}", f"第 {ch.n} 章第 {i + 1} 行")


def _notes(bound, ch, lines):
    return [f"{row['speaker']} · {row.get('subject') or row['kind']} · {row['note']}"
            for row in book_memory.recall(bound.book, ch.n, lines)]


def _memory(bound):
    say = bound.say
    notes = []
    for ch in bound.chapters:
        cast = book_memory.cast(ch.lines)
        notes.extend(f"{ch.n} · {name} → {', '.join(actors)}" for name, actors in cast.items())
        notes.extend(_notes(bound, ch, ch.lines))
    return bound.result(say("Cast and saved directions", "角色和已保存的指导"),
                        say("Current assignments and active notes for this selection.", "所选范围的角色分配和有效备注。"),
                        details=list(dict.fromkeys(notes))[:32])


def _source_notes(source, say):
    notes = [say("Recording basis", "录音依据") + " · " + str(source["basis"])]
    if source["check_models"]:
        notes.append(say("Check model licences", "请检查模型许可") + " · " + ", ".join(source["check_models"]))
    if source["breeze"]:
        notes.append(say("Check the Breeze use restrictions in Voices.", "请在声音库查看 Breeze 的使用限制。"))
    return notes


def _audition(bound):
    engine, say = bound.engine, bound.say
    candidates = bound.targets(single=True)
    if len({line["voice"] for ch, i in candidates for line in (ch.lines[i],)}) != 1:
        bound.req.ask("Select one speaker or line for the audition.", "请指定一位说话人或选中一行试听。")
    ch, i = candidates[0]
    line = ch.lines[i]
    voice = line["voice"]
    references = listening.voice_clips(engine, line)
    wanted = (line.get("res") or {}).get("ref_id") or (line.get("req") or {}).get("ref_id")
    ref = next((r for r in references if r.get("id") and (not wanted or r["id"] == wanted)
                and chapter_review.stamp(bound.root, r.get("audio"))), None)
    current = []
    if line["res"]:
        current.append(dict(label=say("Current take", "当前录音"), url=bound.url(bound.take(ch, i).audio["path"])))
    if ref:
        current.append(dict(label=say("Voice reference", "声音参考"), url=bound.url(ref["audio"])))
    title = f"{_where(bound, ch, i)} · {voice}"
    try:
        plugin = engine.plugin()
    except (ValueError, RuntimeError):
        plugin = None
    if not ref or not voice_audition.supports_audition(plugin) or voice not in engine.bank:
        return bound.result(title, say("A new audition needs a local reference voice and compatible speech model.",
                                       "新试听需要有效的本地参考声音和兼容的语音模型。"), audio=current)
    text = line["text"].strip()
    if not 1 <= len(text) <= 240:
        bound.req.ask("Select a short line of up to 240 characters.", "请选择不超过 240 个字的短句。")
    request = voice_audition.AuditionReq(
        bank=engine.bank_name, voice=voice, ref_id=ref["id"], plugin=plugin.id, text=text,
        context=dict(book=bound.bid, chapter=ch.n, line=line["id"]),
    )
    version = chapter_review.stamp(bound.root, ref["audio"])

    def play():
        bound.check()
        if version != chapter_review.stamp(bound.root, ref["audio"]):
            raise TakeChanged
        result = voice_audition.audition(bound.workflow.narration, bound.workflow.plans, request, shelf=bound.shelf)
        bound.check()
        source = result["source"]
        notes = _source_notes(source, say)
        notes.extend(_issues(result["review"].get("findings", ()), say))
        notes.extend(_missing(result["review"], say))
        return bound.result(title, say("Listen for identity and delivery. Casting is unchanged.", "请听音色和表达，角色分配保持不变。"),
                            audio=[*current, dict(label=result["model"], url=result["url"])], details=notes, report=result["review"])

    return bound.result(title, say("Generate a local audition of the saved line without recasting.", "用已保存的台词在本地生成试听，不改动角色分配。"),
                        details=[text, *_notes(bound, ch, [line])], audio=current, confirm=say("Generate audition", "生成试听"), execute=play)


_LABELS = {
    "repeated_line": ("Repeated words", "台词重复"), "reference_audio": ("Reference heard", "混入参考音频"),
    "words": ("Wording differs", "台词不符"), "silent": ("Silence", "静音"), "voice": ("Voice mismatch", "声音不符"),
    "script_whisper": ("Missed whisper", "未按指示耳语"), "voiced_whisper": ("Whisper too voiced", "耳语发声过重"),
    "delivery": ("Check the emotion", "核对情绪"), "ambiguous_cast": ("Uncertain speaker", "说话人不确定"),
    "click": ("Possible click", "疑似爆音"), "hidden_clipping": ("Possible clipping", "疑似削波"),
    "cast": ("Check the speaker", "检查说话人"), "pause": ("Check pause", "检查停顿"),
    "saturation": ("Distortion", "失真"), "clipping": ("Clipping", "削波"), "rushed": ("Rushed", "语速过快"),
}


def line_evidence(report):
    return dict(workflow="audiobook", checked=list(report.get("checked", ())), missing=list(report.get("missing", ())),
                findings=[{k: issue[k] for k in ("code", "at_s") if k in issue} for issue in report["issues"][:8]],
                similarity=report.get("similarity"))


def _issues(issues, say):
    for issue in issues:
        code = issue["code"]
        label = say(*_LABELS[code]) if code in _LABELS else code.replace("_", " ")
        at = issue.get("at_s")
        yield f"{at:.2f} s · {label}" if isinstance(at, (int, float)) else label


def _missing(report, say):
    if report.get("missing"):
        yield say("Unavailable checks", "未完成检查") + " · " + ", ".join(report["missing"])


def _review(bound):
    say, workflow = bound.say, bound.workflow
    selected = bound.targets()

    def inspect():
        bound.check()
        before = [chapter_review.snapshot(bound.engine, ch.lines) for ch in bound.chapters]
        state = dict(kind="review", version=bound.version, book=bound.bid, origin=bound.req.context.get("chapter"), flags=[])
        sessions, details, flagged, unavailable = {}, [], [], Counter()
        checked = partial = 0
        for ch, i in selected:
            line = ch.lines[i]
            where = _where(bound, ch, i)
            if not line["res"]:
                details.append(where + say(" · Audio missing", " · 缺少录音"))
                continue
            if ch.n not in sessions:
                sessions[ch.n] = listening.ListeningPass(workflow.plans, ch.project)
            try:
                take = bound.take(ch, i)
                report = listening.inspect_line(workflow.plans, bound.engine, line, ch.project, chapter=ch.lines,
                                                include_emotion=False, session=sessions[ch.n])
            except TakeChanged:
                raise
            except (ValueError, OSError, RuntimeError, protocol.WorkerError):
                details.append(where + say(" · Check unavailable", " · 无法检查"))
                continue
            checked += 1
            if note := listener.summary(report.get("review", {}), say):
                details.append(where + " · " + note)
            if report.get("missing") or not {"speaker", "transcript"}.issubset(report["checked"]):
                partial += 1
                unavailable.update(report.get("missing", {}).keys())
                unavailable.update({"speaker", "transcript"} - set(report["checked"]))
            if report["issues"]:
                state["flags"].append((ch.n, i))
                details.append(where + " · " + ", ".join(_issues(report["issues"], say)))
                flagged.append((where, take))
        # Earlier recordings can change while later lines are being checked.
        # Publish only links to the exact saved takes heard by the listener.
        audio = []
        for where, take in flagged:
            take.verify(bound.root)
            audio.append(dict(label=where, url=bound.url(take.audio["path"])))
        bound.check()
        if before != [chapter_review.snapshot(bound.engine, ch.lines) for ch in bound.chapters]:
            raise TakeChanged
        if unavailable:
            details.insert(0, say("Unavailable checks", "未完成检查") + " · " + ", ".join(sorted(unavailable)))
        count = len(state["flags"])
        return bound.result(say(f"{count} lines flagged", f"标记了 {count} 行"),
                            say(f"Checked {checked}/{len(selected)} lines. {partial} checks were partial. No takes changed.",
                                f"检查了 {checked}/{len(selected)} 行，其中 {partial} 行仅完成部分检查。未改动录音。"),
                            evidence=[dict(workflow="audiobook", checked_lines=checked, selected=len(selected),
                                           flagged=count, partial=partial, missing=list(unavailable))],
                            details=details, audio=audio, state=state)

    return bound.result(say("Review saved takes", "检查已保存的录音"),
                        say(f"Check {len(selected)} lines with available local listeners. Keep all audio unchanged.",
                            f"使用可用的本地检查工具评估 {len(selected)} 行，保留全部原录音。"),
                        execute=inspect, confirm=say("Run local review", "开始本地检查"))


def _repair(bound, repairs):
    req, say, workflow = bound.req, bound.say, bound.workflow
    previous = req.prior
    if req.flagged:
        # The typed flag chooses among the lines the latest review of this exact version flagged.
        if previous.get("kind") != "review" or previous.get("version") != bound.version:
            req.ask("Review this chapter first or specify one line.", "请先检查本章或指定一行。")
        flagged = set(previous["flags"])
        targets = [(ch, i) for ch, i in bound.targets() if (ch.n, i) in flagged]
    else:
        targets = bound.targets(single=True)
    if len(targets) != 1:
        req.ask("Specify one line to repair. Other takes will stay unchanged.", "请指定一行进行修复，其他录音将保持原样。")
    ch, i = targets[0]
    if ch.locked(i) or not ch.lines[i]["res"]:
        req.ask("Choose an unlocked line with a saved take.", "请选择有录音且未锁定的行。")
    original = bound.take(ch, i)
    line = ch.lines[i]
    address = (bound.bid, ch.n, i)
    cast = take_repair.context(bound.engine, ch.lines, i)
    title = _where(bound, ch, i)
    audio = [dict(label=say("Original", "原录音"), url=bound.url(original.audio["path"]))]

    def select(key):
        with bound.shelf.lock, bound.store.lock:
            bound.read(bound.version)
            selected = repairs.redeem(address, key, preview=False)
            _, version = bound.read()

        def undo():
            with bound.shelf.lock, bound.store.lock:
                bound.read(version)
                repairs.redeem(address, selected["ticket"], preview=False)
            return bound.result(title, say("Original take restored.", "已恢复原录音。"), refresh="book")

        return bound.result(title, say("The approved take is now selected.", "已选用确认的录音。"), undo=undo, refresh="book")

    def preview():
        bound.check()
        report = listening.inspect_line(workflow.plans, bound.engine, line, ch.project, chapter=ch.lines,
                                        include_emotion=listening.mood_target(line) is not None)
        bound.check()
        offer = repairs.offer(address, original, report, cast, requested=True)
        issues = [*_issues(report["issues"], say), *_missing(report, say)]
        if not offer:
            return bound.result(title, say("No verified repair is available. Kept the original.", "暂无可验证的修复方案，已保留原录音。"),
                                details=issues, audio=audio, evidence=[line_evidence(report)])
        candidate = repairs.redeem(address, offer["ticket"], preview=True)
        bound.check()
        pair = [*audio, dict(label=say("Candidate", "候选录音"), url=candidate["url"])]
        evidence = [line_evidence(report), line_evidence(candidate["review"])]
        if not candidate.get("ticket"):
            after = candidate["review"]
            return bound.result(title, say("The candidate did not clear the checks. Kept the original.", "候选录音未通过复查，已保留原录音。"),
                                details=[*_issues(after["issues"], say), *_missing(after, say)], audio=pair, evidence=evidence)
        return bound.result(title, say("The new take passed rechecking. Compare before replacing this line.",
                                       "新录音已通过复查，请对比试听后再替换这一行。"), details=issues, audio=pair, evidence=evidence,
                            confirm=say("Use this take", "使用此录音"), execute=lambda: select(candidate["ticket"]))

    return bound.result(title, say("Check this line and audition a local repair only when supported. Approval comes after listening.",
                                   "先检查这一行，仅在支持修复时生成本地试听，听过后再确认。"),
                        confirm=say("Check and preview", "检查并预览"), execute=preview, audio=audio)


def listen(bound, repairs):
    if bound.req.kind == "memory":
        return _memory(bound)
    if bound.req.kind == "audition":
        return _audition(bound)
    if bound.req.kind == "review":
        return _review(bound)
    return _repair(bound, repairs)
