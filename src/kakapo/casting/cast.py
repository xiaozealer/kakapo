"""Automatic casting: give every character of a new text that has no voice of its own a fitting voice from the bank.

1. Profile (LLM): from the character's lines and the narration that mentions them: gender, age band, identity, personality,
   way of speaking (same form as the voice cards). A book job gives the lines and mentions from the whole book (every
   chapter split so far, and up to 40 sentences of its text that name the character), so a character is known by more
   than the chapter they first speak in.
2. Ranking (LLM): the best bank voices for that profile (up to six, best first), by the voice cards (casting/cards.py), with a reason.
3. Assignment (no LLM): characters with more lines choose first; a voice whose own character appears in this text, or that another
   new character already took, is skipped when a lower-ranked choice is free, so people in the same scene sound different.
The narration voice is never given to a character.

With fit rules (a book whose casting is "fit" or "design", books.py), a voice must fit before it is ranked, and "nothing
fits" has a meaning: no voice of the bank passes. A voice fits a character when (1) its card's gender is the character's
(不明 on either side fits anything), (2) its age band is the same or the next adult one (青年 / 中年 / 老年; 儿童 only
fits 儿童, both ways; 不明 fits anything), and, for a main character (MAIN_LINES or more lines in the book), (3) it is free:
not the narration voice, not another main character's voice in the book, and not speaking in this text. The LLM only orders
the voices that fit. When none does, a main character is designed a voice of their own (casting/design.py) and a minor
one gets the shared extra of their gender and age (both only when Breeze TTS 2 is installed; else the ranking of every
voice is used, as without the rules, and the note says what did not fit). A job that designs only for the bigger parts
(design_lines: the iPhone's) designs nothing for a character with fewer lines in the book: they get the closest voice,
one that fits and is free if there is one, else one that fits, else the best of every voice.

Results are kept in the voice bank's cast_map.json (studio/custom/ for the
default bank), so a character keeps its voice in later chapters; anything already there (including a manual choice) is left alone unless --recast.
Usage: kakapo cast deliverables/chapter_lines.json [--recast] [--keep_llm]
"""
import argparse
import collections
import json
import os
import time

from kakapo import config, llm
from kakapo.casting.profile import PROFILE, PROFILE_ASK, brief

RANKED = 6  # voices ranked per character: enough that a free one is left when the best choices already speak in the text
MAIN_LINES = 3  # lines in the book that make a main character (fewer: a minor one, who may share a voice)
ADULT = ["青年", "中年", "老年"]
GENDER_EN = {"男": "male", "女": "female"}
AGE_EN = {"儿童": "child", "青年": "young", "中年": "middle-aged", "老年": "old"}


def sound(s):
    """How a voice card's voice sounds, in words for the casting prompt (an uploaded voice may lack the ratios)."""
    out = [f"音调为旁白的{s['pitch_vs_narration']}倍" if s.get("pitch_vs_narration") else "",
           f"语速为{s['rate_vs_narration']}倍" if s.get("rate_vs_narration") else "", f"参考片段{s.get('clips', 0)}条"]
    return "，".join(x for x in out if x)


def gender_fits(a, b):
    return a in (None, "", "不明") or b in (None, "", "不明") or a == b


def age_fits(a, b):
    """Same band, or the next adult band; a child only fits a child (不明 fits anything)."""
    if a in (None, "", "不明") or b in (None, "", "不明") or a == b:
        return True
    if "儿童" in (a, b) or a not in ADULT or b not in ADULT:
        return False
    return abs(ADULT.index(a) - ADULT.index(b)) <= 1


def fits(card, prof):
    p = (card or {}).get("profile") or {}
    return gender_fits(p.get("gender"), prof.get("gender")) and age_fits(p.get("age"), prof.get("age"))


def wanting(prof, free=True):
    """What no voice of the bank was, in words for the note: "no free female child voice"."""
    words = [GENDER_EN.get(prof.get("gender"), ""), AGE_EN.get(prof.get("age"), "")]
    return "no " + " ".join(w for w in ["free" if free else ""] + words if w) + " voice"


GENDER_ZH = {v: k for k, v in GENDER_EN.items()}
AGE_ZH = {v: k for k, v in AGE_EN.items()}


def by_profile(profiles, cards, taken=(), counts=None):
    """Cast characters whose gender and age are already known (a template says who its speakers are), with no LLM.
    profiles: {character: {gender: "male" | "female", age: "child" | "young" | "middle-aged" | "old"}}; cards: the voices
    that may be chosen (as for cast); taken: voices that already speak for someone else here. A character with more lines
    chooses first (counts: {character: lines}); each gets a free voice that fits (module text): one of the same age band
    before the next band, one whose card gives the gender before one that does not, then by name. A character no free
    voice fits gets none: a woman is not given a man's voice to fill a gap. Returns ({character: {voice, reason, note}},
    [characters left without a voice])."""
    taken, out, left = set(taken), {}, []
    order = sorted(profiles, key=lambda c: (-(counts or {}).get(c, 0), c))
    for c in order:
        prof = {"gender": GENDER_ZH.get(profiles[c].get("gender"), "不明"), "age": AGE_ZH.get(profiles[c].get("age"), "不明")}
        free = [v for v, card in cards.items() if v not in taken and not card.get("reserved") and fits(card, prof)]
        if not free:
            left.append(c)
            continue
        card = lambda v: (cards[v] or {}).get("profile") or {}  # noqa: E731
        voice = min(free, key=lambda v: (card(v).get("age") != prof["age"], card(v).get("gender") != prof["gender"], v))
        taken.add(voice)
        words = " ".join(w for w in (profiles[c].get("age"), profiles[c].get("gender")) if w)
        out[c] = {"voice": voice, "reason": f"a {words} voice, as the template describes {c}", "note": ""}
    return out, left


def profile_of(c, own, about):
    """The LLM's profile of character c (profile.PROFILE) from their lines and sentences that mention them."""
    return llm.ask(f"下面是一部小说的片段。请据此描述人物“{c}”。\n{PROFILE_ASK}\n\n【{c}说的话】\n" + "\n".join("- " + s for s in own[:20])
                   + f"\n\n【旁白提到{c}的句子】\n" + "\n".join("- " + s for s in about[:40]) + "\n\n只输出JSON。", PROFILE, max_tokens=300)


def cast(lines, cards, known=None, recast=False, log=print, only=None, rules=False, design=False, evidence=None, counts=None, reserved=(),
         design_lines=None):
    """lines: [{label, voice, text}] of the new text. Returns {character: {voice, profile, ranking, reason}} for characters without a bank voice.
    cards: the voices that may be chosen. only: the characters to cast (default: every character without a card of its own).
    rules: only voices that fit are ranked (module text). design: a voice can be designed when none fits (Breeze TTS 2 is
    installed; "always": for every main character, fitting or not); then such a character's answer has voice None and
    "design": "main" (a voice of their own) or "extra" (the shared extra of their gender and age). evidence: {character: (own lines, sentences naming them)} from the whole book,
    in place of this text's. counts: {character: lines in the whole book} (default: in this text). reserved: the voices of
    the book's other main characters (a main character is not given one, while another is left). design_lines: a character
    with fewer lines in the book is never designed a voice (nor the shared extra): they get the closest voice there is."""
    known = dict(known or {})
    count = collections.Counter(l.get("label") or l["voice"] for l in lines)
    wanted = (lambda c: c in only) if only is not None else (lambda c: c not in cards and c != "NARRATOR")
    new = [c for c, _ in count.most_common() if wanted(c) and (recast or c not in known)]
    present = {c for c in count if c in cards and c != "NARRATOR"}  # bank characters that speak in this text keep their own voice
    taken = {m["voice"] for c, m in known.items() if c in count and c not in new}
    names = [v for v, c in cards.items() if not c.get("reserved")]

    reserved = set(reserved)
    main = lambda c: (counts or {}).get(c, count[c]) >= MAIN_LINES  # noqa: E731
    few = lambda c: bool(design_lines) and (counts or {}).get(c, count[c]) < design_lines  # noqa: E731  (not designed: the closest voice)

    def ask(c):  # the character's profile, then the voices that fit it: neither depends on another character's answer
        if evidence and c in evidence:
            own, about = evidence[c]
        else:
            own = [l["text"] for l in lines if (l.get("label") or l["voice"]) == c]
            about = [l["text"] for l in lines if (l.get("label") or l["voice"]) == "NARRATOR" and c in l["text"]]
        prof = profile_of(c, own, about)
        if rules and design == "always" and main(c) and not few(c):  # the book designs a voice for every main character
            return prof, None
        pool = names
        if rules:
            pool = [v for v in names if fits(cards[v], prof) and not (main(c) and v in reserved)]
            if not pool and few(c):  # not designed: another main character's voice that fits, rather than none
                pool = [v for v in names if fits(cards[v], prof)]
            if not pool and (not design or few(c)):  # nothing fits and nothing is designed: every voice is ranked, as without the rules
                pool = names
        if not pool:
            return prof, None
        n = min(RANKED, len(pool))
        menu = "\n".join(f"- {v}：{brief(cards[v]['profile'])}；声音：{sound(cards[v]['sound'])}" for v in pool)
        res = llm.ask(f"为有声书的新人物“{c}”从声音库选配音。每个声音列出它原本演播的角色的特点和声音特点。\n"
                      f"【新人物】{brief(prof)}\n【声音库】\n{menu}\n\n按合适程度排出{n}个声音：先看性别和年龄段，再看性格和说话方式。"
                      "只输出JSON：ranking 为声音名称，why 一句话说明第一选择（不超过20字）。",
                      llm.obj({"ranking": {"type": "array", "items": {"type": "string", "enum": pool}, "minItems": n, "maxItems": n}, "why": {"type": "string"}}), max_tokens=200)
        return prof, res

    out = {}
    for (prof, res), c in zip(llm.together(ask, new), new):  # asked several at once; a voice is given in the characters' order
        ranking = list(dict.fromkeys(res["ranking"])) if res else []
        free = [v for v in ranking if v not in present and v not in taken]
        if rules and design and not few(c) and (not ranking or (main(c) and not free)):  # nothing fits: designed (main) or the extra (minor)
            kind = "main" if main(c) else "extra"
            why = "the book designs a voice for every main character" if design == "always" and kind == "main" else \
                wanting(prof, free=kind == "main") + (" (the ones that fit already speak in this text)" if ranking else "")
            out[c] = {"voice": None, "design": kind, "profile": prof, "ranking": ranking, "reason": "", "lines": count[c], "note": why}
            log(f"{c} ({count[c]} lines): {brief(prof)}\n   -> {'a designed voice' if kind == 'main' else 'the shared extra'}: {why}")
            continue
        voice = (free or ranking)[0]
        taken.add(voice)
        note = "" if voice == ranking[0] else f"first choice {ranking[0]} is already speaking in this text"
        if rules and not design and not any(fits(cards[v], prof) for v in ranking):
            note = wanting(prof, free=False) + " fits; Breeze TTS 2 (Models) would design one"
        elif rules and design and few(c) and (not free or (main(c) and voice in reserved) or not fits(cards[voice], prof)):
            note = f"the closest voice: fewer than {design_lines} lines in the book, so none is designed"
        out[c] = {"voice": voice, "profile": prof, "ranking": ranking, "reason": res["why"], "lines": count[c], "note": note}
        log(f"{c} ({count[c]} lines): {brief(prof)}\n   -> {voice}  (ranking {ranking}; {res['why']}){' · ' + note if note else ''}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo cast", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lines", help="line list of the new text: [{label, voice, text}]")
    ap.add_argument("--recast", action="store_true", help="cast again even when the character already has a saved voice")
    ap.add_argument("--keep_llm", action="store_true", help="leave the LLM loaded (another LLM step follows)")
    args = ap.parse_args(argv)
    config.enter_workspace()
    config.require({args.lines: "the studio's split, or your own line list"})
    from kakapo.tts.base import VoiceBank

    bank = VoiceBank()
    cards = {}
    for path in bank.card_files():  # only voices of the bank in use, and never its narration voice
        if os.path.exists(path):
            cards.update({v: c for v, c in json.load(open(path)).items() if v in bank.bank and v != bank.narrator()})
    if not cards:
        raise SystemExit(f"the voice bank {bank.bank_name!r} has no voice cards: run `kakapo cards`, or add voices with a gender in the studio")
    MAP = bank.cast_map
    lines = json.load(open(args.lines))
    known = json.load(open(MAP)) if os.path.exists(MAP) else {}
    t0 = time.time()
    llm.ensure()
    res = cast(lines, cards, known, args.recast, lambda m: print(m, flush=True))
    known.update(res)
    os.makedirs(os.path.dirname(MAP), exist_ok=True)
    json.dump(known, open(MAP, "w"), ensure_ascii=False, indent=1)
    print(f"cast {len(res)} new characters in {time.time() - t0:.0f}s · {llm.STATS['calls']} LLM calls -> {os.path.relpath(MAP)}", flush=True)
    if not args.keep_llm:
        llm.unload()


if __name__ == "__main__":
    main()
