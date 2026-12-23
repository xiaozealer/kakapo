"""Editing a line's recording: the studio's side. What the page offers (info), and a note in words turned into proposed
edits by the local LLM (plan_note), for the page to show on the line to be checked and changed before anything is made.

The edits themselves are edit_speech/1's (CONTRACTS.md section 8): kinds over character offsets into the line's text.
Checking them against the line and the model's limits, turning them into the model's tagged instructions in passes,
reading instructions written by hand, and the model's settings are dots.tts.edit's own language, kept once, in its
plugin folder (plugins/dots.tts-edit/lowering.py, standard library only): its worker lowers every item with it, and
this module loads the same file, so the page's checks and the instruction it shows are the ones the model is given.
Its names (EditError, compile_edit, compile_code, parse_instruction, plan_passes, options, ...) are this module's too.
services/edit.py sends the edits to the plugin's worker.
"""
import importlib.util
import json
import sys
from pathlib import Path

LOWERING = Path(__file__).resolve().parent / "plugins" / "dots.tts-edit" / "lowering.py"


def _lowering():
    """The plugin's lowering.py, loaded once by path (one module, so its EditError is this module's)."""
    name = "kakapo._dots_edit_lowering"
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, LOWERING)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod


_L = _lowering()
EditError = _L.EditError
EMOTIONS, EMOTION_LEVELS, PITCH_SEMITONES = _L.EMOTIONS, _L.EMOTION_LEVELS, _L.PITCH_SEMITONES
PAUSE_ACTIONS, PAUSE_LEVELS, RATE_MIN, RATE_MAX = _L.PAUSE_ACTIONS, _L.PAUSE_LEVELS, _L.RATE_MIN, _L.RATE_MAX
SPAN_KINDS, POINT_KINDS, TEXT_KINDS, SAY_KINDS = _L.SPAN_KINDS, _L.POINT_KINDS, _L.TEXT_KINDS, _L.SAY_KINDS
OPTIONS, ODE_METHODS, DEFAULT_SEED, DESC_MAX, MAX_PASSES = _L.OPTIONS, _L.ODE_METHODS, _L.DEFAULT_SEED, _L.DESC_MAX, _L.MAX_PASSES
clean_op, check, plan_passes, compile_edit = _L.clean_op, _L.check, _L.plan_passes, _L.compile_edit
parse_instruction, compile_code, options = _L.parse_instruction, _L.compile_code, _L.options
model_rate, user_rate, rate_factor = _L.model_rate, _L.user_rate, _L.rate_factor


def info():
    """What the page needs to offer every edit and option."""
    return {"emotions": list(EMOTIONS), "emotion_levels": list(EMOTION_LEVELS), "pitch": list(PITCH_SEMITONES),
            "pause_actions": list(PAUSE_ACTIONS), "pause_levels": list(PAUSE_LEVELS), "rate": [RATE_MIN, RATE_MAX],
            "options": {k: {"min": lo, "max": hi, "default": d} for k, (lo, hi, d) in OPTIONS.items()},
            "ode_methods": list(ODE_METHODS), "seed": DEFAULT_SEED, "desc_max": DESC_MAX}


# ---------------- a note in words -> proposed edits (local LLM)
PLAN_PROMPT = """Turn a director's note on one recorded line into edits for a speech-editing model, which changes how the recording is spoken (and can change its words) and keeps the voice.

The edits:
- "emotion" over some words: "type" (one of: {emotions}) with "level" 1-3 (1 slight, 3 strong) for a plain emotion, or "desc" for anything more specific: the audible delivery (pitch, energy, pace, breathiness, trembling, a smile, softness, tension) in 3-8 English words for an English line or 4-16 Chinese characters for a Chinese one, e.g. "bright and cheerful delivery", "tense, trembling breath", "低沉而带有哀伤感", "轻快明亮的带笑语气"; not a bare "sad tone".
- "pitch" over some words: "semitones" one of -9, -7, -5, 5, 7, 9.
- "rate" over some words: "factor" 0.55-0.99 slower or 1.01-1.95 faster.
- "pause" before a word: "act" "ins" (add) or "red" (shorten), "level" 1-3.
- "replace" some words with "text"; "delete" some words; "insert" "text" before a word.

"words": the words of the line the edit covers, copied exactly (pause and insert: the word it goes before, "" for the end; the whole line for an edit over all of it). Edits of different kinds may cover the same words (sadder and slower: emotion and rate), two of the same kind may not. Only what the note asks; fields an edit does not use are "" or 0.
"cannot": the part of the note no edit can do (another person's voice, an accent, a sound effect), in a few words, else "".
"summary": the plan in a few words, in the note's language.

The line: {line}
The note: {note}"""


RETRY = """

Your previous answer was {answer}
These edits could not be made: {problems}
Answer again with edits that can all be made: merge edits over the same words into one (an emotion "desc" that also says the pace, not an emotion and a rate)."""


def plan_schema():
    from kakapo import llm

    op = llm.obj({"kind": {"type": "string", "enum": list(SPAN_KINDS + POINT_KINDS)}, "words": {"type": "string"},
                  "type": {"type": "string", "enum": [""] + list(EMOTIONS)}, "level": {"type": "integer"}, "desc": {"type": "string"},
                  "semitones": {"type": "integer"}, "factor": {"type": "number"}, "act": {"type": "string", "enum": ["", "ins", "red"]},
                  "text": {"type": "string"}})
    return llm.obj({"edits": {"type": "array", "items": op}, "cannot": {"type": "string"}, "summary": {"type": "string"}})


def _place(line, words, kind, taken):
    """Where the quoted words are in the line: (start, end), the first place not already used; None when not found."""
    if kind in POINT_KINDS and not words.strip():
        return len(line), len(line)
    w = words.strip()
    if not w:
        return None
    k = line.find(w)
    while k >= 0 and any(a < k + len(w) and k < b for a, b in taken):
        k = line.find(w, k + 1)
    if k < 0:
        k = line.lower().find(w.lower())
    if k < 0:
        return None
    return (k, k) if kind in POINT_KINDS else (k, k + len(w))


def ops_from_plan(line, edits):
    """The LLM's edits as checked operations; an edit that cannot be placed or made is reported, not guessed."""
    ops, dropped, taken = [], [], {}
    for x in edits or []:
        kind = x.get("kind")
        where = _place(line, str(x.get("words") or ""), kind, taken.get(kind, []) if kind in SPAN_KINDS else [])
        if where is None:
            dropped.append(f"{kind}: “{x.get('words', '')}” is not in the line")
            continue
        op = {"kind": kind, "start": where[0], "end": where[1]}
        if kind == "emotion":
            if str(x.get("desc") or "").strip():
                op["desc"] = x["desc"].strip()
            else:
                op.update(type=x.get("type") or "calm", level=min(3, max(1, int(x.get("level") or 2))))
        elif kind == "pitch":
            st = int(x.get("semitones") or 0)
            op["semitones"] = min(PITCH_SEMITONES, key=lambda s: (abs(s - st), -abs(s))) if st else 5
        elif kind == "rate":
            f = round(float(x.get("factor") or 1.0), 2)
            op["factor"] = 0.99 if 0.99 < f <= 1.0 else 1.01 if 1.0 < f < 1.01 else min(RATE_MAX, max(RATE_MIN, f))
        elif kind == "pause":
            op.update(act=x.get("act") or "ins", level=min(3, max(1, int(x.get("level") or 2))))
        elif kind in ("replace", "insert"):
            op["text"] = str(x.get("text") or "")
        try:  # the rules of the editor itself: edits of different kinds on the same words are made in passes
            plan_passes(line, ops + [op])
        except EditError as ex:
            dropped.append(f"{kind}: {ex}")
            continue
        ops.append(op)
        if kind in SPAN_KINDS:
            taken.setdefault(kind, []).append(where)
    return ops, dropped


def plan_note(line, note):
    """A note in words -> {"ops", "summary", "cannot", "dropped"}: proposed edits for the page to show on the line."""
    from kakapo import llm

    if not note.strip():
        raise EditError("the note is empty")
    prompt = PLAN_PROMPT.format(emotions=", ".join(EMOTIONS), line=line, note=note.strip())
    a = llm.ask(prompt, schema := plan_schema(), max_tokens=900)
    ops, dropped = ops_from_plan(line, a.get("edits"))
    if dropped:  # once more, told what could not be made (e.g. two edits over the same words: one has to say both)
        again = llm.ask(prompt + RETRY.format(answer=json.dumps(a.get("edits"), ensure_ascii=False), problems="; ".join(dropped)), schema, max_tokens=900)
        ops2, dropped2 = ops_from_plan(line, again.get("edits"))
        if len(dropped2) < len(dropped):
            a, ops, dropped = again, ops2, dropped2
    return {"ops": ops, "summary": str(a.get("summary") or "").strip(), "cannot": str(a.get("cannot") or "").strip(), "dropped": dropped}
