"""A user-directed reading of one saved line. No fault, preference or editorial decision is implied."""

from __future__ import annotations

from copy import deepcopy

from kakapo import book_project, books, director, marking, whisper_reviewer
from kakapo.project.artifacts import sha256_file
from kakapo.runtime import policy
from kakapo.runtime.executor import request_key

from . import edit_subjects, listening, take_repair, voice_audition
from .assistant_book_edit import Change, apply_changes
from .assistant_book_listen import _issues, _missing, _notes, _source_notes, _where, line_evidence
from .narration import TakeChanged, line_request

# Deliberately bounded, bilingual style vocabulary. The model chooses from it by name;
# nothing else reaches the renderer as a style prefix.
_STYLES = (
    ("light", "轻快"), ("playful", "俏皮"), ("relieved", "如释重负"), ("gentle", "温柔"), ("warm", "温暖"), ("soft", "轻声"),
    ("nervous", "紧张"), ("whispering", "全句耳语"), ("calm", "平静"), ("sad", "悲伤"), ("happy", "开心"), ("angry", "愤怒"),
    ("scared", "害怕"), ("excited", "兴奋"), ("surprised", "惊讶"), ("urgent", "急切"), ("firm", "坚定"), ("hesitant", "犹豫"),
    ("restrained", "克制"), ("serious", "严肃"), ("natural", "自然"), ("confident", "自信"), ("dry", "冷淡"),
    ("teasing", "戏谑"), ("sarcastic", "讽刺"),
)
STYLE_NAMES = tuple(en for en, _ in _STYLES)
_BY_NAME = {en: (en, zh) for en, zh in _STYLES}


def _direction(req, line):
    """The typed delivery styles, from the bounded vocabulary only."""
    styles = [_BY_NAME[name] for name in dict.fromkeys(req.styles) if name in _BY_NAME]
    if not 1 <= len(styles) <= 3 or len(styles) != len(set(req.styles)):
        req.ask("Choose one to three delivery styles from the list.", "请从列表中选择一到三种表演方式。")
    zh = director.lang_of(line["text"]) == "Chinese"
    words = ("，" if zh else ", ").join(pair[int(zh)] for pair in styles)
    if director.copies_dialogue(words, line["text"]):
        req.ask("Give a direction different from the dialogue.", "请用不同于台词的词语描述表演方式。")
    return words, ("whispering", "全句耳语") in styles


def _revision(bound, chapter, i, words):
    line = chapter.lines[i]
    request = line.get("req")
    if (not line.get("id") or not isinstance(request, dict) or line_request(line) != request
            or books.line_key(request) != line.get("key") or line["res"].get("edit")
            or any(request[k] != line.get(k) for k in ("text", "voice"))
            or (line.get("words", request["words"]) or "") != (request["words"] or "")
            or request["delivery_id"] or request["pitch"] is not None or request["volume"] is not None
            or request["mood"] not in (None, "", "auto") or request["mood2"]):
        bound.req.ask("Choose an unedited take with saved text direction controls. Manual settings are unchanged.",
                      "请选择保留文字表演指导设置、未经编辑的录音。手动设置保持不变。")
    revised = deepcopy(line)
    revised["words"] = revised["req"]["words"] = words
    if isinstance(revised.get("sheet"), dict):
        revised["sheet"]["words"] = words
    revised["key"] = books.line_key(revised["req"])
    if revised["key"] == line["key"]:
        bound.req.ask("This line already has that direction. Try a different delivery.", "这句已有相同指导，请试试另一种语气。")
    if any(j != i and other.get("key") in (line["key"], revised["key"]) for j, other in enumerate(chapter.lines)):
        bound.req.ask("This take is shared with another line. Choose a separate take first.", "此录音与其他行共享，请先选择独立录音。")
    return revised


def _record(bound, take, plugin, inputs):
    """Bind the sidecar to its model, request and audio path. Compare everything except style."""
    path = take.verify(bound.root)
    record = marking.speech_record(path)
    item = record.get("item")
    if (path.parent != bound.root / "studio/cache" or not take.record_digest or record.get("inputs", []) != inputs
            or not isinstance(item, dict) or not isinstance(item.get("direction"), dict)):
        raise TakeChanged
    settings = dict(worker=record.get("settings"), options=record.get("options"))
    key = request_key("speak/1", plugin, settings, item)[:16]
    # A take another speech model or other settings made is intact, only not this model's to re-perform: say which.
    if record.get("plugin") != plugin.id or record.get("key") != key or marking.speech_record_path(path).stem != "sp_" + key:
        bound.req.ask("Use the original local speech model and settings.", "请使用原录音的本地语音模型和设置。", setup=True)
    style = item["direction"].pop("style_text", "")
    if style != director.tidy_words(take.line["req"]["words"]):
        raise TakeChanged
    item["direction"].pop("strength", None)
    return settings, item


def _ids(audio):
    extra = audio.get("more_refs") or []
    if not isinstance(extra, list) or not all(isinstance(row, dict) and row.get("id") for row in extra):
        raise TakeChanged
    return [audio.get("ref_id"), *(row["id"] for row in extra)]


def _binding(bound, chapter, i, take, candidate=None):
    """Revalidate the rendered recording and the source clips at both approvals."""
    engine, line, audio = bound.engine, take.line, take.audio
    plugin = engine.plugin()
    if not (voice_audition.supports_audition(plugin) and engine.direction and engine.speech.facts().get("words")):
        bound.req.ask("Use a local model with text direction and nonzero strength.", "请使用支持文字表演指导的本地模型，并调高指导强度。", setup=True)
    voice = line["voice"]
    if voice == "NARRATOR" and voice not in engine.bank:
        voice = engine.narrator()
    ids = _ids(audio)
    refs = [voice_audition._clip(engine.bank, voice, key) for key in ids]
    paths = [(bound.root / ref["audio"]).resolve() for ref in refs]
    if any(not path.is_relative_to(bound.root) or not path.is_file() for path in paths):
        raise TakeChanged
    hashes = tuple(map(sha256_file, paths))
    inputs = list(dict.fromkeys(key for ref, key in zip(refs, hashes, strict=True) if ref.get("custom")))
    record = _record(bound, take, plugin, inputs)
    if candidate and (_ids(candidate.audio) != ids or _record(bound, candidate, plugin, inputs) != record):
        raise TakeChanged
    source = voice_audition._provenance(engine, voice, refs, plugin)
    if chapter.project.policy != "personal":
        report = policy.check_project(chapter.project, bound.store.artifacts, plugins=engine.speech.registry.plugins(),
                                      voices={voice: source})
        if source["basis"] == "unknown" or any(item["clip"] == chapter.clips[i].id for item in report["findings"]):
            bound.req.ask("Check this voice’s rights and model licence under the chapter policy.", "请按本章使用规则核对声音授权和模型许可。")
    return source, ids, hashes, engine.direction, take_repair.context(engine, chapter.lines, i)


# These listeners advise on interpretation. Missing or inconclusive technical
# checks and all other findings still prevent replacing a saved recording.
_SUBJECTIVE = {"emotion", "emotion/1", "whisper", "acting", "delivery"}
_ACTING = {"delivery", "voiced_whisper", "script_whisper"}


def _technical(report):
    return dict(checked=set(report["checked"]) - _SUBJECTIVE,
                models={k: v for k, v in report["models"].items() if k not in _SUBJECTIVE},
                missing=set(report["missing"]) - _SUBJECTIVE)


def _eligible(before, after):
    checked = _technical(after)
    if after["status"] == "partial" and not after["missing"]:
        return False
    if after["status"] == "check" and not after["issues"]:
        return False
    return (after["status"] in {"pass", "check", "partial"}
            and {"signal", "transcript", "speaker", "artifacts"} <= checked["checked"]
            and take_repair.rechecked(_technical(before), checked)
            and all(item["code"] in _ACTING and not item.get("retry") for item in after["issues"]))


def _review(bound, chapter, i, line, whisper=False):
    rows = list(chapter.lines)
    rows[i] = line
    result = listening.inspect_line(bound.workflow.plans, bound.engine, line, chapter.project, chapter=rows,
                                    include_emotion=listening.mood_target(line) is not None)
    # Composite directions such as "nervous, whispering" fall outside the
    # automatic whisper detector. This user explicitly requested one.
    if whisper and "whisper" not in result["checked"] and "whisper" not in result["missing"]:
        found = whisper_reviewer.inspect(bound.root / line["res"]["path"])
        if found is None:
            result["missing"]["whisper"] = "insufficient_signal"
        else:
            result["issues"].extend(found)
            result["checked"].append("whisper")
    return result


def perform(bound):
    req, say = bound.req, bound.say
    chapter, = bound.chapters
    indices = req.span(chapter.n, chapter.lines, default_selected=True)
    if len(indices) != 1:
        req.ask("Select one saved line for an alternate take.", "请选择已保存的一句台词进行试录。")
    i, = indices
    line = chapter.lines[i]
    match, speakers = req.speaker_filter(chapter.lines)
    if chapter.locked(i) or not line["res"] or len(speakers) > 1 or not match(line):
        req.ask("Choose an unlocked, unapproved line with a saved take for that speaker.",
                "请选择该说话人有录音、未锁定且未确认的台词。")
    words, whisper = _direction(req, line)
    original = bound.take(chapter, i)
    revised = _revision(bound, chapter, i, words)
    binding = _binding(bound, chapter, i, original)
    title = _where(bound, chapter, i) + " · " + (line.get("label") or line["voice"])
    direction = say("Delivery", "表演指导") + " · " + words
    audio = [dict(label=say("Original", "原录音"), url=bound.url(original.audio["path"]))]

    def check(version, *, candidate=None, restore=False):
        with bound.shelf.lock, bound.store.lock:
            (current,), _ = bound.read(version)
            if current.locked(i) or (not restore and _binding(bound, current, i, original, candidate) != binding):
                raise TakeChanged

    def select(change):
        with bound.shelf.lock, bound.store.lock:
            check(bound.version, candidate=change.candidate)
            version = apply_changes(bound, [change], bound.version)

        def undo():
            # Restoring the exact saved audio does not need a running model.
            with bound.shelf.lock, bound.store.lock:
                check(version, restore=True)
                apply_changes(bound, [change], version, undo=True)
            return bound.result(title, say("Original performance restored.", "已恢复原表演。"), refresh="book")

        return bound.result(title, say("Selected the new performance. The original is retained.", "已选用新表演，保留原录音。"),
                            details=[direction], refresh="book", undo=undo)

    def preview():
        check(bound.version)
        before = _review(bound, chapter, i, line)
        check(bound.version)
        revised["res"] = bound.workflow.narration.preview(original.line["req"], revised["req"], original.audio)
        candidate = take_repair.Take.capture(bound.root, revised)
        kept = chapter.project.extra.get(book_project.KEPT, {}).get(revised["key"])
        if (candidate.digest == original.digest or candidate.audio["path"] == original.audio["path"]
                or (kept and kept.get("take") != candidate.digest)):
            raise TakeChanged
        check(bound.version, candidate=candidate)
        after = _review(bound, chapter, i, revised, whisper)
        check(bound.version, candidate=candidate)
        pair = [*audio, dict(label=say("Alternate take", "备选录音"), url=bound.url(candidate.audio["path"]))]
        notes = [direction, line["text"], *_issues(after["issues"], say), *_missing(after, say)]
        if all(report.get("similarity") is not None for report in (before, after)):
            notes.append(say("Voice similarity", "声音相似度") + f" · {before['similarity']:.2f} → {after['similarity']:.2f}")
        evidence = [line_evidence(before), line_evidence(after)]
        if not _eligible(before, after):
            return bound.result(title, say("A technical check failed or is incomplete. Kept the original.",
                                           "技术检查未通过或不完整，已保留原录音。"), details=notes, audio=pair, evidence=evidence)
        notes.append(say("Checked words, voice and audio quality.", "已检查台词、说话人和音频质量。"))
        change = Change(chapter.n, i, line, revised, original, candidate)
        return bound.result(title, say("Compare both takes. Acting feedback is advisory. Only your choice changes the line.",
                                       "请对比试听，表演反馈仅供参考。确认选用后才会更改这一句。"),
                            details=notes, audio=pair, evidence=evidence, subjects=edit_subjects.lines([change]),
                            confirm=say("Use this take", "使用此录音"), execute=lambda: select(change))

    return bound.result(title, say("Preview one new reading with the same words, voice and references. The original stays selected.",
                                   "保留台词、声音和参考片段，生成一版新表演供试听。原录音仍被选用。"),
                        details=[direction, line["text"], *_source_notes(binding[0], say), *_notes(bound, chapter, [line])],
                        audio=audio, confirm=say("Preview performance", "试听新表演"), execute=preview)
