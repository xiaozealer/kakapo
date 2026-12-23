"""Measure how every voice-bank clip was delivered, and where it came from in the story (CPU; run after `quality`).

Per clip: rate (characters per second), pitch (median F0 of its sentences, from the episode transcript), loudness (RMS dB of the
music-free clip), each also as low / normal / high relative to the other clips of the same voice (terciles, so nothing is preset),
and the transcript around it (the sentences before and after, with who speaks). The director shows these real
performances to the LLM, and picks one of them as the delivery clip of a new line.
Updates clone/bank/bank.json in place.  Usage: kakapo delivery
"""
import argparse
import json

import numpy as np
import soundfile as sf

from kakapo import config
from kakapo.speech_models import syllables


def add_levels(refs):
    """rate / f0 / loud -> low | normal | high within one voice's clips (terciles; "normal" for all when there are under 6)."""
    for key in ("rate", "f0", "loud"):
        vals = np.array([r[key] for r in refs if r.get(key) is not None])
        if len(vals) >= 6:
            lo, hi = np.percentile(vals, [33.3, 66.7])
            for r in refs:
                r[key + "_level"] = None if r.get(key) is None else "low" if r[key] < lo else "high" if r[key] > hi else "normal"
        else:  # too few clips to say what is usual for this voice
            for r in refs:
                r[key + "_level"] = "normal" if r.get(key) is not None else None


def main(argv=None):
    config.enter_workspace()
    argparse.ArgumentParser(prog="kakapo delivery", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    config.require({"clone/bank/bank.json": "kakapo bank", "work/episodes_all.json": "kakapo ingest",
                    "outputs/asr_tags.json": "kakapo tag", "work/sel/selection.json": "kakapo voices"})
    bank = json.load(open("clone/bank/bank.json"))
    MAN = json.load(open("work/episodes_all.json"))
    TAGS = json.load(open("outputs/asr_tags.json"))["labels"]
    SEL = {t["id"]: t for t in json.load(open("work/sel/selection.json"))}
    sent_cache = {}


    def sentences(ep):
        if ep not in sent_cache:
            sent_cache[ep] = json.load(open(MAN[ep]["sentences"]))
        return sent_cache[ep]


    def who(ep, i):
        lab = TAGS.get(ep, [])
        return lab[i] if i < len(lab) else "NARRATOR"


    def context(ep, a, b, before=4, after=2):
        S = sentences(ep)
        fmt = lambda i: ("旁白" if who(ep, i) == "NARRATOR" else who(ep, i)) + "：" + S[i]["text"]
        return [fmt(i) for i in range(max(0, a - before), a)], [fmt(i) for i in range(b + 1, min(len(S), b + 1 + after))]


    missing = 0
    for v, refs in bank.items():
        for r in refs:
            y, sr = sf.read(r["audio"])
            y = y if y.ndim == 1 else y.mean(1)
            r["rate"] = round(syllables(r["text"]) / r["dur"], 2)
            r["loud"] = round(float(20 * np.log10(np.sqrt(np.mean(y ** 2)) + 1e-9)), 1)
            t = SEL.get(r["id"])
            if t and t["ep"] in MAN:
                S = sentences(t["ep"])
                idx = [i for i, s in enumerate(S) if s["start"] >= t["start"] - 0.05 and s["end"] <= t["end"] + 0.05]
                f0 = [S[i]["f0_median"] for i in idx if S[i].get("f0_median")]
                r["f0"] = round(float(np.median(f0)), 1) if f0 else None
                if idx:
                    r["ctx_before"], r["ctx_after"] = context(t["ep"], idx[0], idx[-1])
            else:
                missing += 1
        add_levels(refs)
        q = lambda k: np.round(np.percentile([r[k] for r in refs if r.get(k) is not None] or [0], [10, 50, 90]), 1).tolist()
        print(f"{v}: {len(refs)} clips · rate p10/50/90 {q('rate')} char/s · pitch {q('f0')} Hz · loudness {q('loud')} dB", flush=True)
    json.dump(bank, open("clone/bank/bank.json", "w"), ensure_ascii=False, indent=1)
    print(f"updated clone/bank/bank.json ({missing} clips without a transcript position)", flush=True)


if __name__ == "__main__":
    main()
