"""Voice cards: describe every voice of the bank so new characters can be cast automatically (casting/cast.py).

A gender/age classifier would only hear the narrator himself, so a card describes the *character the voice was performed for*:
- profile: written by the local LLM from our own transcripts (the character's lines + narration that mentions them):
  gender, age band, identity, personality, way of speaking.
- sound: measured on the bank clips relative to the narrator's narration voice (pitch, pace, loudness) and the mood spread.
Writes clone/bank/voice_cards.json.  Usage: kakapo cards [--keep_llm]
"""
import argparse
import collections
import json
import os
import random
import time

import numpy as np

from kakapo import config, llm
from kakapo.casting.profile import PROFILE, PROFILE_ASK
from kakapo.progress import Progress


def main(argv=None):
    config.enter_workspace()
    ap = argparse.ArgumentParser(prog="kakapo cards", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lines_per_voice", type=int, default=30, help="how many of the character's lines, and of the narration lines about them, the LLM sees")
    ap.add_argument("--keep_llm", action="store_true", help="leave the LLM loaded (another LLM step follows)")
    args = ap.parse_args(argv)
    config.require({"clone/bank/bank.json": "kakapo bank", "work/episodes_all.json": "kakapo ingest", "outputs/asr_tags.json": "kakapo tag"})
    bank = json.load(open("clone/bank/bank.json"))
    MAN = json.load(open("work/episodes_all.json"))
    T = json.load(open("outputs/asr_tags.json"))
    first_person = T.get("first_person")
    rng = random.Random(0)
    voices = [v for v in bank if v != "NARRATOR"]
    ALIAS = json.load(open("outputs/asr_tags_merge.json")).get("alias_to_canonical", {}) if os.path.exists("outputs/asr_tags_merge.json") else {}
    NARR = [s["text"] for ep, labels in T["labels"].items() if ep in MAN for s, lab in zip(json.load(open(MAN[ep]["sentences"])), labels) if lab == "NARRATOR"]
    NAMES = {}
    for v in voices:  # the names the narration really uses for the character: its learned aliases, the five most frequent ones
        al = [a for a, c in ALIAS.items() if c == v and len(a) >= 2] or [v]
        NAMES[v] = [a for a, n in collections.Counter({a: sum(a in t for t in NARR) for a in al}).most_common(5) if n > 0] or [v]
    med = lambda v, k: float(np.median([r[k] for r in bank[v] if r.get(k) is not None]))
    base = {k: med("NARRATOR", k) for k in ("f0", "rate", "loud")}


    def rel(v):
        """How the voice sounds next to the narration voice (ratios / dB; words come from the size of the difference between voices)."""
        f0, rate, loud = med(v, "f0") / base["f0"], med(v, "rate") / base["rate"], med(v, "loud") - base["loud"]
        return {"pitch_vs_narration": round(f0, 2), "rate_vs_narration": round(rate, 2), "loudness_vs_narration_db": round(loud, 1),
                "moods": dict(collections.Counter(r["emotion"] for r in bank[v]).most_common(3)), "clips": len(bank[v])}


    def evidence(v):
        own, about = [], []
        names = NAMES[v]
        for ep, labels in T["labels"].items():
            if ep not in MAN:
                continue
            S = json.load(open(MAN[ep]["sentences"]))
            for i, lab in enumerate(labels[:len(S)]):
                if lab == v and len(S[i]["text"]) >= 8:
                    own.append(S[i]["text"])
                elif lab == "NARRATOR" and any(n in S[i]["text"] for n in names):
                    about.append(S[i]["text"])
        rng.shuffle(own)
        rng.shuffle(about)
        return own[:args.lines_per_voice], about[:args.lines_per_voice]


    pr = Progress("voice-cards", "Voice cards", f"{len(voices)} voices", [("load", 60), ("cards", 15 * len(voices))])
    pr.start("load")
    if voices:  # a bank with the narration voice only needs no card from the LLM: do not load it (4-5 s, and its memory)
        llm.ensure()
    pr.done("load", "LLM ready" if voices else "no voice needs a card")
    pr.start("cards")
    cards, t0 = {"NARRATOR": {"profile": {"summary": "旁白（叙述声音），不分配给角色"}, "sound": rel("NARRATOR"), "reserved": True}}, time.time()
    asks = []
    for v in voices:  # the evidence in the voices' order (it is drawn with one random generator), then the cards several at once
        own, about = evidence(v)
        asks.append((v, own, about,
                     f"下面是一部小说的有声书转写片段（语音识别，可能有错字）。请据此描述人物“{v}”。"
                     + (f"小说用第一人称叙述，“我”是{first_person}。" if first_person else "") + "\n" + PROFILE_ASK
                     + f"\n\n【{v}说的话】\n" + "\n".join("- " + s for s in own) + f"\n\n【旁白提到{v}的句子】\n" + "\n".join("- " + s for s in about) + "\n\n只输出JSON。"))
    profiles = llm.together(lambda a: llm.ask(a[3], PROFILE, max_tokens=300), asks)
    for k, (profile, (v, own, about, _)) in enumerate(zip(profiles, asks)):
        cards[v] = {"profile": profile, "sound": rel(v), "evidence": {"own_lines": len(own), "mentions": len(about)}}
        p = cards[v]["profile"]
        snd = cards[v]["sound"]
        msg = f"{v}: {p['gender']}/{p['age']} · {p['identity']} · {'、'.join(p['personality'])} · {p['speech']} | pitch x{snd['pitch_vs_narration']}, rate x{snd['rate_vs_narration']}"
        print(msg, flush=True)
        el = time.time() - t0
        pr.update("cards", (k + 1) / len(voices), el / (k + 1) * (len(voices) - k - 1), v)
    pr.done("cards", f"{len(voices)} cards")
    pr.finish()
    json.dump(cards, open("clone/bank/voice_cards.json", "w"), ensure_ascii=False, indent=1)
    print(f"wrote clone/bank/voice_cards.json · {llm.STATS['calls']} LLM calls in {time.time() - t0:.0f}s", flush=True)
    if voices and not args.keep_llm:
        llm.unload()


if __name__ == "__main__":
    main()
