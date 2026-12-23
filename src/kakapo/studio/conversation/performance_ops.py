"""Direction edits for the saved cast, using the active speech plugin's declared controls."""
from __future__ import annotations

from copy import deepcopy
from typing import Literal

from pydantic import Field, create_model

from kakapo import book_memory, books, director
from kakapo.studio.book_scope import role
from kakapo.studio.chapter_review import stamp
from kakapo.studio.narration import TakeChanged, line_request

from .chapter_ops import CastSelection as Selection
from .chapter_ops import _bind, _lines, request_edits
from .planning import Args, Operation


class Copy(Args):
    destination: Literal["line", "same_speaker", "chapter"] = Field(
        description="Copy within this chapter to one line, all other lines by the source speaker or all other lines.")
    target_line: int = Field(default=None, ge=1, description="One-based target number for a single line only")


class NoteSlot(Selection):
    kind: Literal[book_memory.KINDS] = Field(description="Category of the character note to save or stop inheriting")
    subject: str = Field(default=None, min_length=1, max_length=64, description="Pronunciation term or related person. Omit for other kinds.")


class Note(NoteSlot):
    note: str = Field(min_length=1, max_length=160, description="Exact note supplied by the author")


def _capabilities(engine):
    """Style instructions do not imply support for named moods or strength."""
    speech = engine.speech
    fx = dict(speech.facts())
    plugin = speech.find() if hasattr(speech, "find") else None
    if plugin and plugin.manifest.serves("speak/1"):
        operation = plugin.manifest.op("speak/1")
        if operation.voice is None or "clone" not in operation.voice.modes:
            fx["refs"] = 0
        else:
            fx["needs_text"] = operation.voice.needs_text
        direction = operation.direction
        for key in ("mood", "strength"):
            fx[key] = direction.get(key, "none") != "none"
    return fx


def _controls(fx):
    """Expose only slide ranges and choices the current renderer can honor."""
    fields = {"reset": (bool, Field(default=None, description="Return performance sliders to defaults. Use alone."))}
    for key, lo, hi, help_text in (
        ("speed", .5, 1.5, "Next take speed multiplier. 1 is normal, higher is faster."),
        ("pitch", -40, 100, "Pitch target in percent relative to the voice"),
        ("volume", -12, 12, "Target dB relative to the voice"),
        ("hold", 1, 4, "Last syllable duration multiplier"),
    ):
        if fx.get(key):
            fields[key] = (float, Field(default=None, ge=lo, le=hi, description=help_text))
    if fx.get("mood", fx.get("mix")):
        fields["mood"] = (Literal["auto", *director.MOODS], Field(default=None, description="Primary mood. Replaces words or a delivery clip."))
        if fx.get("strength", fx.get("mix")):
            fields["mood_strength"] = (float, Field(default=None, ge=.1, le=1, description="Intensity of an explicit non-neutral mood"))
    if fx.get("words"):
        fields["direction"] = (str, Field(default=None, min_length=1, max_length=300, description="Acting words. Replaces mood or delivery clip."))
    if fx.get("mix"):
        moods = tuple(m for m in director.MOODS if m != "neutral")
        fields["mood2"] = (Literal["none", *moods], Field(default=None, description="Second mood to blend"))
        fields["mood_mix"] = (float, Field(default=None, ge=.1, le=.5, description="Fraction of the blend assigned to mood2"))
    sounds = director.sounds_for(fx.get("sounds") or [])
    if sounds:
        fields["sound"] = (Literal["none", *sounds], Field(default=None, description="Vocal gesture at the start of the line"))
    if fx.get("refs") and not fx.get("presets"):
        fields["reference"] = (int, Field(default=None, ge=1, description="One-based voice reference clip number for the assigned voice"))
    if fx.get("delivery"):
        fields["delivery_reference"] = (int, Field(default=None, ge=1, description="Delivery clip number from 1. Replaces mood or words."))
        if fx.get("strength", fx.get("mix")):
            fields["delivery_strength"] = (float, Field(default=None, ge=0, le=1, description="Influence of the delivery reference from 0 to 1"))
    return create_model("Performance", __base__=Selection, **fields)


def _selection(chat, steps):
    step = steps[0]
    b = _bind(chat, step)
    targets = _lines(b, step.get("speaker"))
    return b, targets


def _voice(b, name):
    # A script may use the narrator role until a specific voice is picked.
    return b.engine.narrator() if name == "NARRATOR" and name not in b.engine.bank else name


def _inspect(chat, steps):
    b, targets = _selection(chat, steps)
    t = b.say
    details = []
    for ch, i in targets[:50]:
        line = ch.lines[i]
        request = line_request(line)
        values = [f"{key}={value}" for key, value in request.items()
                  if value is not None and key not in {"text", "voice", "ref_id", "support_ref_id", "delivery_id"}]
        refs = b.engine.bank.get(_voice(b, line["voice"]), [])
        for field in ("ref_id", "support_ref_id", "delivery_id"):
            if request.get(field):
                number = next((n for n, r in enumerate(refs, 1) if r.get("id") == request[field]), "?")
                values.append(f"{field.removesuffix('_id')} #{number}")
        details.append(f"{ch.n}.{i+1} · {line['voice']} · " + ", ".join(values))
    return b.result(t("Performance settings", "表演设置"),
                    t(f"Next take · showing {len(details)} of {len(targets)} lines",
                      f"下次生成 · 显示 {len(details)}/{len(targets)} 行"), details=details)


# Inspector keys differ from persisted synthesis fields. Keep both synchronized
# so a browser autosave after Apply reproduces the same request fingerprint.
_INSPECTOR = {"mood_mix": "mix", "mood_strength": "mstr", "delivery_strength": "dstr", "gain_db": "gain"}


def _patch(b, request, fields, fx):
    ask = b.req.ask
    values = fields.copy()
    reset = values.pop("reset", False)
    if reset:
        if values:
            ask("Reset the sliders separately.", "请单独重置滑块。")
        values.update(speed=1., pitch=None, volume=None, gain_db=0., hold=1., delivery_strength=None,
                      mood_strength=None, mood_mix=.3 if request.get("mood2") else 0.)
    if "direction" in values:
        if "mood" in fields or "delivery_reference" in fields:
            ask("Choose one type of direction.", "请选择一种表演指导方式。")
        words = director.tidy_words(values.pop("direction"))
        if not words:
            ask("Enter an acting direction.", "请输入表演指导。")
        values.update(words=words, mood="auto", mood2=None, mood_mix=0., mood_strength=None,
                      delivery_id=None, delivery_strength=None)
    if "mood" in fields:
        if "delivery_reference" in values:
            ask("Choose a mood or a delivery clip.", "请选择情绪或表演参考片段。")
        values.update(delivery_id=None, delivery_strength=None, words=None)
    if "delivery_reference" in values:
        values.update(mood="auto", mood2=None, mood_mix=0., mood_strength=None, words=None)
    for key, field in (("reference", "ref_id"), ("delivery_reference", "delivery_id")):
        if key not in values:
            continue
        number = values.pop(key)
        clips = b.engine.bank[_voice(b, request["voice"])]
        ref = clips[number-1] if number <= len(clips) else {}
        clip_id = ref.get("id")
        if (not clip_id or not stamp(b.root, ref.get("audio"))
                or sum(r.get("id") == clip_id for group in b.engine.bank.values() for r in group) != 1):
            ask("Choose an available clip of the assigned voice.", "请选择指定声音下可用的参考片段。")
        if field == "ref_id" and fx.get("needs_text") and not str(ref.get("text") or "").strip():
            ask("Choose a reference with a transcript.", "请选择有转写文本的参考片段。")
        if request.get("support_ref_id") and field == "ref_id":
            ask("Edit this pinned pair in the inspector.", "请在检查器中修改已固定的双参考片段。")
        values[field] = clip_id
    if not reset:
        active = {**request, **values}
        if "delivery_strength" in fields and not active.get("delivery_id"):
            ask("Choose a delivery clip first.", "请先选择表演参考片段。")
        if values.get("mood2") == "none":
            values["mood2"] = None
        mood = active.get("mood")
        blend = values.get("mood2", request.get("mood2"))
        if not mood or mood in ("neutral", "auto") or active.get("delivery_id") or active.get("words"):
            if any(k in fields for k in ("mood_strength", "mood2", "mood_mix")):
                ask("Set a primary mood before blending.", "混合前请先选择主要情绪。")
            if "mood" in fields:
                values.update(mood2=None, mood_mix=0., mood_strength=None)
        elif blend == mood:
            ask("Choose two different moods.", "请选择两种不同的情绪。")
        elif not blend and "mood_mix" in fields:
            ask("Choose a second mood to blend.", "请选择要混合的第二种情绪。")
        elif "mood2" in fields:
            values.setdefault("mood_mix", (request.get("mood_mix") or .3) if blend else 0.)
    return {k: v for k, v in values.items() if request.get(k) != v}


def _performance(chat, steps):
    b, targets = _selection(chat, steps)
    fields = {k: v for k, v in steps[0].items() if k not in ("speaker", "op")}
    return _change(b, targets, fields, b.say("Change next performance", "调整下次表演"))


# The inspector's "Use for All Lines" copies sliders, never a voice, text,
# mood, reference, prompt or seed. Keep unrelated settings on each target.
_SLIDERS = ("speed", "pitch", "volume", "hold", "mood_strength", "delivery_strength")


def _copy(chat, steps):
    step = steps[0]
    b = _bind(chat, step)
    req, number, destination = b.req, chat.ctx["line"], step["destination"]
    if b.numbers != [chat.ctx.get("chapter")] or number > len(b.chapters[0].lines):
        req.ask("Select a source line in this chapter.", "请在本章选择一条源台词。")
    ch = b.chapters[0]
    source = ch.lines[number - 1]
    original = line_request(source)
    if books.line_key(original) != source.get("key") or any(original[k] != source.get(k) for k in ("voice", "text")):
        req.ask("Save the source line's settings first.", "请先保存源台词的设置。")
    if (destination == "line") != ("target_line" in step):
        req.ask("Specify a number only for a single destination line.", "请仅在指定单行时提供目标行号。")
    if destination == "line" and step["target_line"] > len(ch.lines):
        req.ask("Choose a line in this chapter.", "请选择本章中的一行。")
    speaker = role(source)
    if destination == "same_speaker" and not speaker:
        req.ask("Assign the source speaker first.", "请先确定源台词的说话人。")
    targets = [(ch, i) for i, row in enumerate(ch.lines) if i != number - 1
               and (destination != "same_speaker" or role(row) == speaker)
               and (destination != "line" or i + 1 == step["target_line"])]
    if not targets:
        req.ask("Select a different line in this chapter.", "请在本章选择另一行。")
    if any(ch.locked(i) for _, i in targets):
        req.ask("Choose editable destinations. A target line is protected.", "请选择可编辑的目标行。所选台词包含受保护内容。")

    schema = _controls(_capabilities(b.engine))
    keys = step.get("controls") or [k for k in _SLIDERS if k in schema.model_fields]
    fields = {key: original[key] for key in keys}
    schema.model_validate({key: v for key, v in fields.items() if v is not None})
    if "volume" in fields:
        if not -12 <= original["gain_db"] <= 12:
            req.ask("Check the source loudness first.", "请先检查源台词的响度。")
        fields["gain_db"] = original["gain_db"]
    title = b.say(f"Copy performance from line {number}", f"复制第 {number} 行的表演设置")
    return _change(b, targets, fields, title, source=original)


def _strengths(request):
    if request.get("delivery_id"):
        return {"delivery_strength"}
    if request.get("mood") not in (None, "auto", "neutral") and not request.get("words"):
        return {"mood_strength"}
    return set()


def _change(b, targets, fields, title, *, source=None):
    names = {ch.lines[i]["voice"] for ch, i in targets}
    voices = {_voice(b, name) for name in names}
    if not voices.issubset(b.engine.bank) or len(voices) > 1 and {"reference", "delivery_reference"} & fields.keys():
        b.req.ask("Choose one assigned voice from the active bank.", "请选择当前声音库中的一个已分配声音。")

    fx = _capabilities(b.engine)

    def snapshot():
        return (getattr(b.engine, "version", None), deepcopy(_capabilities(b.engine)),
                {name: _voice(b, name) for name in names}, [deepcopy(b.engine.bank.get(v)) for v in sorted(voices - names)],
                [stamp(b.root, ref.get("audio")) for voice in sorted(voices) for ref in b.engine.bank.get(voice, [])])

    def edit(old, request, label, details):
        active = fields
        if source is not None:
            # Copy strength only between compatible controls. Never clear a
            # character's delivery reference to make another line's mood fit.
            common = _strengths(source) & _strengths(request)
            active = {k: v for k, v in fields.items() if not k.endswith("_strength") or k in common}
        patch = _patch(b, request, active, fx)
        inspector = {_INSPECTOR.get(key, key): value for key, value in patch.items()}
        if {"mood", "mood2", "delivery_id", "sound", "words"} & patch.keys():
            inspector["sheet"] = None
        for field, value in patch.items():
            def display(v):
                if v is None:
                    return "—"
                if field in ("ref_id", "delivery_id"):
                    return next((f"#{i}" for i, r in enumerate(b.engine.bank[_voice(b, old["voice"])], 1) if r.get("id") == v), "?")
                return str(v)
            details.append(f"{label} · {field} · {display(request.get(field))} → {display(value)}")
        return patch, inspector

    return request_edits(b, targets, edit, title, extra_snapshot=snapshot)


def _notes(chat, steps):
    b, targets = _selection(chat, steps)
    t, step = b.say, steps[0]
    ch, i = targets[0]
    roles = book_memory.cast([c.lines[j] for c, j in targets])
    if len(b.chapters) != 1 or len(roles) != 1:
        b.req.ask("Choose one chapter and one character.", "请选择一章和一个角色。")
    speaker = next(iter(roles))
    entries = book_memory.recall(b.book, ch.n, [ch.lines[i]])
    if step["op"] == "read_direction_notes":
        details = [" · ".join(filter(None, (r["kind"], r.get("subject"), r["note"]))) for r in entries]
        return b.result(t("Current direction notes", "当前表演笔记"), speaker, details=details)
    stop = step["op"] == "stop_direction_note"
    subject, note = step.get("subject", ""), step.get("note", "")
    active = next((r for r in entries if r["kind"] == step["kind"]
                   and r.get("subject", "").casefold() == subject.casefold()), None)
    if stop and (not active or active["chapter"] == ch.n):
        b.req.ask("Select an active inherited note.", "请指定从前章继承的有效笔记。")
    voice = book_memory.cast(ch.lines)[speaker]
    if len(voice) != 1 or _voice(b, voice[0]) not in b.engine.bank:
        b.req.ask("Check this character’s voice assignment first.", "请先检查角色的声音分配。")
    draft = deepcopy(b.book)
    change = book_memory.remember(draft, ch.n, speaker, step["kind"], note, subject=subject, voice=voice[0], stop=stop)
    if not change:
        b.req.ask("This note is already saved.", "这条笔记已保存。")
    summary = t(f"{speaker} · from chapter {ch.n} onward", f"{speaker} · 从第 {ch.n} 章起")
    previous = active["note"] if active else "—"
    details = [" · ".join(filter(None, (step["kind"], subject, previous + " → " + (note or "—"))))]
    bank, actor = b.engine.bank_name, _voice(b, voice[0])

    def write(expected, book):
        with b.shelf.lock, b.store.lock:
            b.read(expected)
            if (b.workflow.runner.uses(b.bid, include_queue=True)
                    or bank != b.engine.bank_name or _voice(b, voice[0]) != actor or actor not in b.engine.bank):
                raise TakeChanged
            previous_book = b.shelf.get(b.bid)
            b.shelf.save(book)
            try:
                return b.read()[1]
            except Exception:
                b.shelf.save(previous_book)
                raise

    def apply():
        after = write(b.version, draft)

        def undo():
            write(after, b.book)
            return b.result(t("Note restored", "已恢复笔记"), summary, refresh="book")

        return b.result(t("Note saved", "已保存笔记"), summary, undo=undo, refresh="book")

    title = t("Stop inherited note", "停止沿用笔记") if stop else t("Remember direction", "记住表演指导")
    return b.result(title, summary, details=details, confirm=t("Apply", "应用"), execute=apply)


def catalog(chat):
    fx = _capabilities(chat.studio.workflow.engine)
    tools = {
        "inspect_performance": Operation("Read next-take settings and reference numbers for up to 50 selected lines.", Selection, _inspect, read_only=True,
                                         external=False, label_zh="查看表演设置"),
        "set_performance": Operation("Set next-take controls for one speaker's selected lines. Existing audio stays unchanged.",
                                     _controls(fx), _performance, label_zh="调整表演设置"),
        "read_direction_notes": Operation("Read current and inherited notes for one character.", Selection, _notes, read_only=True, external=False,
                                         label_zh="查看角色笔记"),
    }
    if not chat.ctx.get("direct"):
        sliders = tuple(k for k in _SLIDERS if k in tools["set_performance"].fields.model_fields)
        if (sliders and chat.ctx.get("line") and chat.ctx.get("chapter") and not chat.ctx.get("dirty")
                and not chat.ctx.get("startLine") and not chat.ctx.get("endLine") and chat.ctx.get("enhance") in (None, "auto")):
            fields = create_model("CopyPerformance", __base__=Copy,
                                  controls=(list[Literal[sliders]], Field(default=None, min_length=1, max_length=len(sliders),
                                                                         description="Omit to copy all compatible sliders")))
            tools["copy_performance"] = Operation(
                "Copy performance sliders from this line to a line, speaker or chapter. Voice assignments and acting notes stay intact.",
                fields, _copy, external=False, label="Copy performance settings", label_zh="复制表演设置")
        tools["remember_direction_note"] = Operation("Save an exact character note from this chapter onward. Existing audio stays intact.",
                                                     Note, _notes, external=False, label_zh="保存角色笔记")
        tools["stop_direction_note"] = Operation("End a character note inherited from an earlier chapter here. Earlier chapters keep it.",
                                                 NoteSlot, _notes, external=False, label_zh="停止沿用笔记")
    return tools
