"""Starter voices for a voice bank that has none: a narrator, a woman and a man.

A newcomer cannot hear a line until the bank has a voice, and not everyone wants to record their own first. So a speech
model set up here that designs voices (design_voice/1: a voice from a description, with no clip) makes three, each one
take from a fixed description, sentence and seed. They are synthetic: no recording of a person is used, and none is
shipped with the studio. Each is kept as any designed voice is (its card says `designed`, so no basis of use is asked
for), with `starter: true`, its gender and age for casting, and the narrator chosen as the bank's narrator.

A model that speaks only in voices of its own (Kokoro) makes them too: each starter voice is one of the model's voices
of its sex, saying the same sentence, and keeps that voice in the chapter's lines.

This is not Design a Voice… (casting/design.py), which describes a character, hears every take, scores it and makes
clips of each mood. Here nothing is heard or scored. The one check is the take's pitch against the voice's sex
(design.pitch_problem): a take that fails it is made again with the next seed, and after TRIES the last one is kept
with `flag: "pitch"`. The user hears the voices in the cast and can delete or replace any of them.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import time

OP = "design_voice/1"
SEED = 11
TRIES = 3  # seeds tried for a voice whose take runs away or whose pitch is the other sex's

# gender and age as the voice cards have them (casting/cards.py); a name is the voice's name in the bank
VOICES = (
    {"key": "narrator", "narrator": True, "gender": "男", "age": "中年", "name": {"en": "Narrator", "zh": "旁白"},
     "description": {"en": "A man in his forties with a warm, low, steady voice. He speaks clearly and without hurry, like the narrator of a documentary.",
                     "zh": "四十多岁的男性，声音温暖、低沉、平稳，吐字清晰，语速从容，像纪录片的旁白。"},
     "text": {"en": "Good evening, and welcome. Tonight we begin with a small story, and we will take our time telling it.",
              "zh": "晚上好，欢迎收听。今晚我们从一个小故事讲起，慢慢地把它讲完。"}},
    {"key": "woman", "gender": "女", "age": "青年", "name": {"en": "Emma", "zh": "小雅"},
     "description": {"en": "A woman in her late twenties with a bright, friendly, natural voice. She speaks at an easy, conversational pace.",
                     "zh": "二十多岁的女性，声音明亮、亲切、自然，像平常聊天一样，语速适中。"},
     "text": {"en": "Hi, it's good to be here. I had the best idea on the way over, and I can't wait to tell you about it.",
              "zh": "嗨，很高兴来到这里。我在来的路上想到一个特别好的主意，等不及要告诉你了。"}},
    {"key": "man", "gender": "男", "age": "青年", "name": {"en": "James", "zh": "小林"},
     "description": {"en": "A man in his late twenties with a relaxed, clear, friendly voice. He speaks at an easy, conversational pace.",
                     "zh": "二十多岁的男性，声音放松、清晰、亲切，像平常聊天一样，语速适中。"},
     "text": {"en": "Sure, that sounds good to me. Give me a minute to think it over, and then we can get started.",
              "zh": "好啊，我觉得可以。让我想一分钟，然后我们就开始吧。"}},
)


class StarterError(Exception):
    """The starter voices could not be made; the message is a sentence for the user."""


def designs(p) -> bool:
    """Whether a plugin can make a starter voice here: protocol 1, a variant for this computer, and design_voice/1."""
    return p.manifest.protocol == 1 and p.variant is not None and p.manifest.serves(OP)


def makes(p) -> bool:
    """Whether a plugin can make the starter voices here: it designs(), or it narrates in voices of its own."""
    from kakapo.services import speak

    return designs(p) or (speak.narrates(p) and speak.own_voices(p.manifest.op(speak.OP)))


def _order(p):
    return (p.manifest.catalogue.get("order", 1e9), p.name.lower(), p.id)


def designer(registry, workspace=None, prefer=None, ready=None):
    """The plugin that makes the starter voices here, or None: one that makes() them and is set up (ready(p), default
    runtime/setup.state's "ready"); the one named `prefer` (the speech model in use) first, then a chapter's speech model
    before a model kept for designing, one that designs before one of its own voices, then by the Models sheet's order."""
    from kakapo.services import speak

    if ready is None:
        from kakapo.runtime import setup

        def ready(p):
            try:
                return bool(setup.state(p, workspace)["ready"])
            except Exception:
                return False
    have = sorted((p for p in registry.plugins() if makes(p) and (p.source != "external" or p.id == prefer) and ready(p)),
                  key=lambda p: (p.id != prefer, not speak.narrates(p), not designs(p), *_order(p)))
    return have[0] if have else None


def offer(registry):
    """The plugin to set up for starter voices when none that designs is: a chapter's speech model that also designs
    (one download then speaks the lines too), the smallest first; else one that speaks in voices of its own; else any
    that designs. None when none runs here."""
    from kakapo.services import speak

    can = sorted((p for p in registry.plugins() if makes(p) and p.source != "external"),
                 key=lambda p: (not speak.narrates(p), not designs(p), p.variant.size_mb, *_order(p)))
    return can[0] if can else None


def missing(bank, lang) -> list:
    """The starter voices the bank does not have yet (by their names in `lang`)."""
    return [v for v in VOICES if v["name"][lang] not in bank]


def _own_voice(engine, plugin, v, lang):
    """The model's own voice for the starter voice `v`: of its sex and of the language, one that no voice of the bank
    speaks in yet when there is one."""
    from kakapo.services import speak

    voice = plugin.manifest.op(speak.OP).voice
    pool = [p for p in voice.presets if not p.lang or p.lang == lang] or list(voice.presets)
    sex = engine.GENDER[v["gender"]]
    pool = [p for p in pool if p.gender == sex] or pool
    used = set(engine.presets(plugin.id, voice.presets, voice.default_preset, lang).values())
    return next((p for p in pool if p.id not in used), pool[0])


def make(engine, plugin, run, lang="en", log=print, pitch=None) -> dict:
    """Make the starter voices the bank lacks and put them in it. engine: the SpeechEngine (its bank, folders and
    narrator); plugin: designer()'s; run(plugin, items) -> the items' results (services/speak.py
    SpeakService.design): design_voice/1 items, or speak/1 items for a model of its own voices; lang: "en" or "zh", the
    language of the names, descriptions and sentences; pitch(path) -> the take's median f0 in Hz (default design.pitch; None when it cannot be measured). Returns {"voices": [{name, key,
    seed, flag}], "narrator": the bank's narrator after, "model": the plugin's name}. Raises StarterError when a voice
    could not be made at all; the voices made before it are kept."""
    from kakapo.casting import design
    from kakapo.tts.base import portable

    lang = "zh" if lang == "zh" else "en"
    if pitch is None:
        def pitch(path):
            try:
                return design.pitch(path)
            except Exception as ex:  # no pitch, no check: the take is kept as it is
                log(f"starter voices: the pitch of {os.path.basename(path)} could not be measured ({type(ex).__name__}: {ex})")
                return None
    had_narrator = engine.narrator()
    made, narrator = [], None
    for v in missing(engine.bank, lang):
        name, text, desc = v["name"][lang], v["text"][lang], v["description"][lang]
        folder = engine.voice_dir(name)
        os.makedirs(folder, exist_ok=True)
        cid = "starter_" + hashlib.sha1(f"{name}|{text}".encode()).hexdigest()[:12]
        dst, tmp = os.path.join(folder, cid + ".wav"), os.path.join(folder, cid + ".take.wav")
        kept, why = None, "it made nothing"
        own = None if plugin.manifest.serves(OP) else _own_voice(engine, plugin, v, lang)
        if own:
            desc = {"en": f"{own.label}, one of {plugin.name}'s own voices.", "zh": f"{plugin.name} 自带的声音：{own.label}。"}[lang]
        try:
            for k in range(TRIES):
                seed = SEED + 7919 * k
                said = {"voice": {"preset": own.id}, "direction": {}} if own else {"description": desc}
                r = run(plugin, [{"key": f"{cid}-{k}", **said, "text": text, "lang": lang, "seed": seed, "out": os.path.abspath(tmp)}])[0]
                if not r.get("ok"):
                    err = r.get("error") or {}
                    why = err.get("message") or "the take failed"
                    if (err.get("data") or {}).get("reason") == "runaway":
                        log(f"starter voices: {name}, seed {seed}: the take ran on past its words; the next seed is tried")
                        continue
                    raise StarterError(f"{plugin.name} could not make the voice {name}: {why}")
                f0 = pitch(tmp)
                flag = "pitch" if not own and design.pitch_problem(f0, v["gender"], v["age"]) else None
                shutil.move(tmp, dst)
                kept = {"seed": seed, "flag": flag, "f0": round(f0, 1) if f0 else None, "dur": float((r.get("audio") or {}).get("dur") or 0.0)}
                log(f"starter voices: {name}, seed {seed}: {kept['dur']:.1f} s, median pitch {kept['f0']} Hz" + (" (not this voice's sex: the next seed is tried)" if flag and k + 1 < TRIES else ""))
                if not flag:
                    break
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if kept is None:
            raise StarterError(f"{plugin.name} could not make the voice {name}: {why}")
        _level(dst, log)
        import soundfile as sf

        ref = {"id": cid, "audio": portable(dst, engine.root), "text": text, "dur": round(sf.info(dst).duration, 2), "src": "designed starter",
               "emotion": "neutral", "emotion_score": 0, "own_sim": 1.0}
        card = {"profile": {"gender": v["gender"], "age": v["age"], "identity": "", "personality": [], "speech": "", "summary": desc},
                "sound": {}, "custom": True,
                "designed": {"model": plugin.id, "description": desc, "seed": kept["seed"], "anchor": cid, "book": None, "title": None, "character": name,
                             "extra": None, "lang": lang, "flag": kept["flag"], "moods": [], "made": time.strftime("%Y-%m-%d"), "starter": True}}
        engine.add_custom_clips(name, [ref], card)
        if own:
            engine.set_preset(plugin.id, name, own.id)  # its lines are said in the voice this clip lets the user hear
        made.append({"name": name, "key": v["key"], "seed": kept["seed"], "flag": kept["flag"]})
        if v.get("narrator"):
            narrator = name
    if narrator and (had_narrator is None or had_narrator not in engine.bank) and "NARRATOR" not in engine.bank:
        engine.set_narrator(narrator)  # a bank that had no voice: narration is read by the starter narrator
    return {"voices": made, "narrator": engine.narrator(), "model": plugin.name}


def _level(path, log):
    """The clip at the level the bank's voices are kept at (pipeline/addvoice.py), in place; left as it is when that fails."""
    try:
        from kakapo.pipeline.addvoice import apply_gain, voice_gain

        g = voice_gain([path])
        if g:
            apply_gain(path, g)
    except Exception as ex:
        log(f"starter voices: {os.path.basename(path)} was not levelled ({type(ex).__name__}: {ex})")
