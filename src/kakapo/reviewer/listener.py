"""Advisory acoustic evidence for one bounded take. No model can mark or replace a take here."""
from __future__ import annotations

import json

import soundfile as sf

from kakapo import config, llm, moss_audio

DELIVERY = (("joyful", "喜悦"), ("sad", "悲伤"), ("angry", "愤怒"), ("neutral", "平静"))
BACKGROUND = (("neither half", "未听到"), ("first half", "前半段"), ("second half", "后半段"), ("both halves", "前后两段"))


def public_evidence(values):
    """Only categorical outcomes can enter an assistant turn."""
    allowed = {
        "delivery": (*dict(DELIVERY), "unclear"),
        "words": ("consistent", "possible_difference", "unclear"),
        "fit": ("consistent", "possible_conflict", "unclear"),
        "background": (*dict(BACKGROUND), "unclear"),
    }
    return dict(advisory=True, **{k: values[k] for k, options in allowed.items() if values.get(k) in options})


def _choice(scores, labels):
    best = max(scores)
    return labels[scores.index(best)] if scores.count(best) == 1 else "unclear"


def _listen(provider, path, script, direction, background):
    with sf.SoundFile(path) as audio:
        sr = audio.samplerate
        if not (8000 <= sr <= 192000 and 1 <= audio.channels <= 8 and .32 * sr <= len(audio) <= moss_audio.MAX_SEC * sr):
            return None
        samples = moss_audio.waveform(audio.read(dtype="float32"), sr)

    checks = {}
    if script:
        checks["delivery"] = moss_audio.QUESTION + script, "ABCD"
        checks["words"] = moss_audio.MATCH + script, "AB"
        if direction:
            pair = json.dumps(dict(script=script, direction=direction), ensure_ascii=False, separators=(",", ":"))
            checks["fit"] = moss_audio.DIRECT + pair, "ABC"
    if background:
        checks["background"] = moss_audio.BED, "ABCD"
    scores = provider.listen(samples, checks)
    result = {"advisory": True}
    if script:
        result["delivery"] = _choice(scores["delivery"], [en for en, _ in DELIVERY])
        result["words"] = _choice(scores["words"], ("consistent", "possible_difference"))
        if direction:
            result["fit"] = _choice(scores["fit"], ("consistent", "possible_conflict", "unclear"))
    if background:
        result["background"] = _choice(scores["background"], [en for en, _ in BACKGROUND])
    return result


def attach(report, project, path, *, script=None, direction=None, background=False):
    """Use only the reviewer permitted by this project. Preserve independent checks and their decisions."""
    if getattr(project, "policy", None) != "personal" or not (script or background):
        return
    try:
        provider = llm.reviewer_completion(project)
        folder = getattr(provider, "folder", None)
        if not folder or not llm.can_listen(folder):
            return
        script = script.strip() if isinstance(script, str) else ""
        direction = direction.strip() if isinstance(direction, str) else ""
        if not (script or background):
            return
        heard = None
        if len(script) <= 660 and len(direction) <= 470:
            heard = _listen(provider, path, script, direction, background)
        if heard:
            report["evidence"]["listening"] = heard
            report["checked"].append("listening")
            report["models"]["listening"] = "Director 4B" if moss_audio.metadata(folder) else config.llm_label(folder)
            report["uncertain"]["listening"] = "experimental_listening"
        else:
            report["missing"]["listening"] = "select_one_short_take"
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        report["missing"]["listening"] = "audio_reviewer_unavailable"
    if report["recommendation"] == "accept":
        report["recommendation"] = "ask"


def summary(report, t):
    heard = report.get("evidence", {}).get("listening")
    if not heard:
        return ""
    parts = []
    if "delivery" in heard:
        label = heard["delivery"]
        parts.append(t(label, dict(DELIVERY).get(label, "无法确定情绪")))
        if heard["words"] == "possible_difference":
            parts.append(t("check wording against the script", "请核对原文"))
        if heard.get("fit") == "possible_conflict":
            parts.append(t("check the acting direction", "请核对表演要求"))
    if "background" in heard:
        label = heard["background"]
        parts.append(t(f"background voices · {label}", "背景人声 · " + dict(BACKGROUND).get(label, "无法确定")))
    name = (report.get("models") or {}).get("listening") or ""
    return t(f"{name} listening estimate".strip(), f"{name} 试听参考".strip()) + " · " + " · ".join(parts)
