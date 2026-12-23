"""Complete and plan recipe steps from typed values. Nothing here reads a request's words.

A step is {"intent": recipe, "clip": clip id or None, "params": {...}}. `plan(intent_id, clip_id, params)`
returns {plan, preview, runnable} without running anything. The answer has the shape the editor shows:
{"reply": {"en", "zh"}, "proposals": [...], "question": None | {"en", "zh"}, "used": "model" | "rules"}.
"""
from __future__ import annotations

from .language_request import TARGET_PARAMS


def needed(param: dict) -> bool:
    """Whether a parameter must come from the user: a target language always (asking beats guessing which), any other
    parameter only when it has no default and is not marked optional."""
    if param.get("type") == "lang" and param.get("name") in TARGET_PARAMS:
        return True
    if param.get("optional") or param.get("required") is False:
        return False
    return param.get("default") in (None, "") and (param.get("required") is True or param.get("type") in ("text", "longtext", "number"))


def title(it, lang):
    t = (it.get("title") or {}).get(lang) or (it.get("title") or {}).get("en") or it["id"]
    return str(t).replace("…", "").strip()


def label(p, lang):
    return str((p.get("label") or {}).get(lang) or (p.get("label") or {}).get("en") or p.get("name"))


def _clip_name(project, cid):
    c = ((project or {}).get("clips") or {}).get(cid) or {}
    return c.get("name") or cid


def nothing_matches(intents) -> dict:
    can = [it for it in intents if it.get("available", True)] or list(intents)
    en = ", ".join(title(it, "en") for it in can)
    zh = "、".join(title(it, "zh") for it in can)
    return {"en": "Nothing I can do matches that." + (f" I can: {en}." if can else " No tasks are set up yet."),
            "zh": "没有能做这件事的功能。" + (f"我能做的有：{zh}。" if can else "还没有可用的功能。")}


def question_for(missing: dict, project: dict) -> dict:
    it = missing["intent"]
    if missing["what"] == "clip":
        kinds = it.get("kinds") or []
        clips = [(cid, c) for cid, c in ((project or {}).get("clips") or {}).items() if not kinds or c.get("kind") in kinds]
        names_en = ", ".join(f"{c.get('name') or cid} ({cid})" for cid, c in clips[:8])
        names_zh = "、".join(f"{c.get('name') or cid}（{cid}）" for cid, c in clips[:8])
        if not clips:
            return {"en": f"{title(it, 'en')} works on a clip, and this project has none it can use. Import some audio first.",
                    "zh": f"「{title(it, 'zh')}」需要一个片段，这个项目里还没有能用的片段。请先导入音频。"}
        return {"en": f"Which clip should I use for {title(it, 'en')}? Choose one on the timeline or name it: {names_en}.",
                "zh": f"「{title(it, 'zh')}」要用哪个片段？请在时间线上选一个，或说出它的名字：{names_zh}。"}
    p = missing["param"]
    if p.get("type") == "lang":
        return {"en": f"Which language should I use for {title(it, 'en')}?",
                "zh": f"「{title(it, 'zh')}」要用哪种语言？"}
    if missing["intent"]["id"] == "add-speech" or p.get("name") in ("text", "words"):
        return {"en": "What should be said? Put the words in quotes.", "zh": "要说什么？请把要说的话放在引号里。"}
    if p.get("type") == "number":
        return {"en": f"What {label(p, 'en').lower()} should I use for {title(it, 'en')}?",
                "zh": f"「{title(it, 'zh')}」的{label(p, 'zh')}是多少？"}
    return {"en": f"For {title(it, 'en')}, what should the {label(p, 'en').lower()} be?",
            "zh": f"「{title(it, 'zh')}」的{label(p, 'zh')}是什么？"}


def complete_step(it, clip, params, project, clip_id, *, named=None):
    """One step with its clip and every parameter settled: (step, None), or (None, what is missing).

    `clip` is a typed clip, `named` one the caller resolved some other way; otherwise the selection,
    or the only usable clip."""
    if it.get("needs") == "clip":
        kinds = it.get("kinds") or []
        clips = (project or {}).get("clips") or {}
        usable = [cid for cid, c in clips.items() if not kinds or c.get("kind") in kinds]
        if clip and clip not in usable:
            return None, {"intent": it, "what": "clip"}
        selected = clip_id if clip_id in usable else None  # the selected clip, when this task can work on its kind
        clip = clip or named or selected
        if not clip:
            clip = usable[0] if len(usable) == 1 else None
        if not clip:
            return None, {"intent": it, "what": "clip"}
    else:
        clip = None
    out = {}
    for p in it.get("params") or []:
        name = p.get("name")
        if name in params and params[name] not in (None, ""):
            out[name] = params[name]
        elif needed(p):
            return None, {"intent": it, "what": "param", "param": p}
        elif "default" in p:
            out[name] = p["default"]
    return {"intent": it, "clip": clip, "params": out}, None


def finish(steps, project, plan, used, missing=None) -> dict:
    """The answer: each step planned (nothing runs), or the question, or the sentence that nothing matches."""
    if missing:
        return {"reply": question_for(missing, project), "proposals": [], "question": question_for(missing, project), "used": used}
    proposals, problems = [], []
    for s in steps:
        it = s["intent"]
        try:
            answer = plan(it["id"], s["clip"], s["params"]) or {}
        except Exception as ex:  # a recipe or the plan route refused: say so, do not guess a plan
            msg = getattr(ex, "detail", None) or getattr(ex, "message", None) or str(ex) or type(ex).__name__
            problems.append((it, str(msg)))
            continue
        proposals.append({"intent": it["id"], "clip": s["clip"], "params": s["params"], "plan": answer.get("plan") or [],
                          "preview": answer.get("preview") or [], "runnable": bool(answer.get("runnable"))})
    if problems:
        proposals = []  # A partial plan would silently omit part of the request.
    names = {"en": [title(s["intent"], "en") + (f" on {_clip_name(project, s['clip'])}" if s["clip"] else "") for s in steps
                    if any(p["intent"] == s["intent"]["id"] for p in proposals)],
             "zh": [title(s["intent"], "zh") + (f"（{_clip_name(project, s['clip'])}）" if s["clip"] else "") for s in steps
                    if any(p["intent"] == s["intent"]["id"] for p in proposals)]}
    if proposals:
        en = ("Here is the plan: " + ", then ".join(names["en"]) + ". Nothing runs until you approve it.")
        zh = ("计划如下：" + "，然后".join(names["zh"]) + "。你确认之后才会开始。")
        if not all(p["runnable"] for p in proposals):
            en += " Some steps cannot run yet; the preview says what is missing."
            zh += " 有些步骤还不能运行，预览里写了缺什么。"
    else:
        en, zh = "", ""
    for it, msg in problems:
        en += f" {title(it, 'en')} could not be planned: {msg}"
        zh += f" 「{title(it, 'zh')}」无法生成计划：{msg}"
    return {"reply": {"en": en.strip(), "zh": zh.strip()}, "proposals": proposals, "question": None, "used": used}
