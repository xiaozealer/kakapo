"""What the page and the director may ask of the model in use for each operation (docs/design/CONTRACTS.md section 6),
and a lowering report (section 2) said as plain sentences.

    view(reg, {"speak": "openbmb.voxcpm2"})            -> {"speak": {"plugin": ..., "direction": {...}, ...}}
    view(reg, {"speak": select.choose(...)})           -> the same, with "auto": true and the choice's reason
    sentence(result["lowering"], "en")                 -> "Applied the style words and the strength. Left out the second mood."

Both are pure: nothing is read but what they are given.
"""
from __future__ import annotations

import re

DIRECTION = ("style_text", "mood", "exemplar", "events", "strength", "takes")   # the controls speak/1 defines

# a control (or part of one) of a lowering report -> how a listener calls it
WORDS = {
    "style_text": ("the style words", "风格描述"),
    "mood": ("the mood", "情绪"),
    "mood.primary": ("the mood", "情绪"),
    "mood.intensity": ("the mood's strength", "情绪强度"),
    "mood.secondary": ("the second mood", "第二种情绪"),
    "mood.mix": ("the mix of the two moods", "两种情绪的混合"),
    "exemplar": ("the example clip", "示范片段"),
    "events": ("the sounds", "声音"),
    "strength": ("the strength", "强度"),
    "takes": ("the takes", "多次生成"),
    "pace": ("the pace", "语速"),
    "pitch": ("the pitch", "音调"),
    "spans": ("the marked words", "标出的词语"),
}
# sounds and what they may be spoken as, for the Chinese sentence
SOUNDS = {
    "sigh": "叹气", "laugh": "笑声", "laughing": "笑声", "hesitation": "迟疑", "uhm": "迟疑", "hush": "嘘声", "shh": "嘘声",
    "gasp": "倒吸一口气", "breath": "呼吸", "pause": "停顿", "a pause": "停顿", "cough": "咳嗽", "cry": "哭声", "sob": "抽泣",
    "words": "文字", "a word": "文字",
}


def _name(plugin):
    return getattr(plugin, "manifest", plugin)


def _one(reg, chosen):
    """The capability view of one chosen plugin: a plugin id, a registry Plugin, or a select.Choice."""
    auto, reason = False, None
    if hasattr(chosen, "reason") and hasattr(chosen, "plugin"):  # a select.Choice
        auto, reason, chosen = bool(getattr(chosen, "auto", True)), chosen.reason, chosen.plugin
    if chosen is None:
        return None
    plugin = reg.get(chosen) if isinstance(chosen, str) else chosen
    if plugin is None:
        return None
    return plugin, auto, reason


def view(reg, chosen: dict) -> dict:
    """{op: capabilities} for each operation in `chosen` ({op: plugin id | Plugin | select.Choice | None}); an operation
    whose plugin is unknown or does not serve it maps to None."""
    out = {}
    for op, c in chosen.items():
        got = _one(reg, c)
        if got is None:
            out[op] = None
            continue
        plugin, auto, reason = got
        m = _name(plugin)
        o = m.op(op)
        if o is None:
            out[op] = None
            continue
        variant = plugin.variant if hasattr(plugin, "variant") else m.variants[0]  # a bare Manifest: its first variant
        v = {"plugin": m.id, "name": m.name, "about": {"en": m.about.en, "zh": m.about.zh},
             "memory_gb": variant.memory_gb if variant is not None else None, "languages": list(o.languages)}
        if o.voice is not None:
            v["voice"] = {"modes": list(o.voice.modes), "refs": {"min": o.voice.refs_min, "max": o.voice.refs_max}}
        if o.name == "speak" or any(s != "none" for s in o.direction.values()):
            v["direction"] = {k: o.direction.get(k, "none") for k in DIRECTION}
            v["events"] = list(o.events) if o.direction.get("events", "none") != "none" else []
        v["options"] = dict(o.options)
        v["licence"] = {"commercial_use": m.licence.commercial_use, "outputs": m.licence.outputs}
        v["auto"] = auto
        v["reason"] = dict(reason) if reason else None
        out[op] = v
    return out


# ---------------- a lowering report as sentences
def _words(control, lang):
    i = 0 if lang == "en" else 1
    if control in WORDS:
        return WORDS[control][i]
    head = control.split(".")[0]
    if head in WORDS:
        return WORDS[head][i]
    if head == "x":  # the escape hatch, namespaced by plugin id
        return ("the model's own settings", "模型自己的设置")[i]
    return control.replace("_", " ").replace(".", " ") if lang == "en" else control


def _join(items, lang):
    items = list(dict.fromkeys(items))
    if lang != "en":
        return items[0] if len(items) == 1 else "、".join(items[:-1]) + "和" + items[-1]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


SPOKEN_AS = re.compile(r"^\s*(?:the\s+|a\s+)?(.+?)\s+(?:spoken|said|made|rendered)\s+as\s+(.+?)\s*\.?\s*$", re.I)


def _approximated(control, how, lang):
    """One sentence for a control that was approximated: "Spoke the sigh as a pause." from "sigh spoken as a pause"."""
    how = str(how or "").strip()
    m = SPOKEN_AS.match(how)
    if m:
        what, as_ = m.group(1), m.group(2)
        if lang == "en":
            return f"Spoke the {what} as {as_}."
        if what.lower() in SOUNDS and as_.lower() in SOUNDS:
            return f"把{SOUNDS[what.lower()]}说成了{SOUNDS[as_.lower()]}。"
    if lang == "en":
        return f"Came close to {_words(control, lang)}" + (f": {how.rstrip('.')}." if how else ".")
    return f"{_words(control, lang)}只做到了近似" + (f"（{how.rstrip('.')}）。" if how else "。")


def sentence(lowering, lang="en") -> str:
    """What the model did with a line's direction, in plain sentences in English ("en") or Chinese ("zh"), e.g. "Applied
    the style words and the strength. Spoke the sigh as a pause. Left out the second mood." "" for no report."""
    if not lowering:
        return ""
    lang = "en" if lang != "zh" else "zh"
    applied = [_words(c, lang) for c in lowering.get("applied") or []]
    approx = lowering.get("approximated") or {}
    if isinstance(approx, (list, tuple)):
        approx = dict.fromkeys(approx, "")
    dropped = [_words(c, lang) for c in lowering.get("dropped") or []]
    parts = []
    if applied:
        parts.append(f"Applied {_join(applied, lang)}." if lang == "en" else f"用上了{_join(applied, lang)}。")
    parts += [_approximated(c, how, lang) for c, how in approx.items()]
    if dropped:
        parts.append(f"Left out {_join(dropped, lang)}." if lang == "en" else f"没有用上{_join(dropped, lang)}。")
    return (" " if lang == "en" else "").join(parts)
