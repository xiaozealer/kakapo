"""Build the name list studio/lexicon.json from our own data: how the narrator says each name that is written with
Latin letters (CPU, seconds).

Nothing is typed in by hand. For every character whose merged name (`kakapo tag`, outputs/asr_tags_merge_llm.json) has
Latin letters, the candidate spellings are the all-Chinese names the tagging step found for that character. Spellings
with the same syllables are pooled (the recogniser writes one sound many ways: 艾丽丝 / 爱丽丝 / 艾莉丝), each pool is
counted in the recognised text of all episodes, and the most frequent spelling of the most frequent pool wins. Chinese
characters of the written name are kept where they sound the same as the winner's (Alice王 -> 爱丽丝 + 王).
Usage: kakapo lexicon [--min 5]
"""
import argparse
import collections
import json
import os
import re

from pypinyin import lazy_pinyin

from kakapo import config


def main(argv=None):
    config.enter_workspace()
    os.makedirs("studio", exist_ok=True)
    ap = argparse.ArgumentParser(prog="kakapo lexicon", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--min", type=int, default=5, help="least number of times a spelling pool must be heard")
    args = ap.parse_args(argv)
    config.require({"work/episodes_all.json": "kakapo ingest", "outputs/asr_tags_merge_llm.json": "kakapo tag"})
    MAN = json.load(open("work/episodes_all.json"))
    TEXT = "\n".join(s["text"] for e in sorted(MAN) for s in json.load(open(MAN[e]["sentences"])))
    SYL = lazy_pinyin(TEXT, errors=lambda x: list(x))  # one toneless syllable per character
    assert len(SYL) == len(TEXT)
    han = lambda s: re.fullmatch(r"[一-鿿]+", s) is not None
    latin = lambda s: re.search(r"[A-Za-z]", s) is not None
    POS = collections.defaultdict(list)
    for i, y in enumerate(SYL):
        POS[y].append(i)


    def heard(syl):
        """Every spelling in the transcripts with this syllable sequence, with counts."""
        c = collections.Counter()
        for i in POS[syl[0]]:
            if SYL[i:i + len(syl)] == syl:
                c[TEXT[i:i + len(syl)]] += 1
        return c


    entries = []
    for g in json.load(open("outputs/asr_tags_merge_llm.json"))["groups"]:
        name = g["canonical"]
        if not latin(name):
            continue
        pools = {}
        for m in g["members"]:
            if han(m):
                pools.setdefault(tuple(lazy_pinyin(m)), heard(lazy_pinyin(m)))
        pools = {k: c for k, c in pools.items() if sum(c.values()) >= args.min}
        if not pools:
            print(f"{name}: no Chinese spelling heard at least {args.min} times, left as written")
            continue
        syl, c = max(pools.items(), key=lambda kv: sum(kv[1].values()))
        best = c.most_common(1)[0][0]
        # keep the written name's own Chinese characters where they sound like the winner's (at the start or the end)
        head, tail = re.match(r"^[一-鿿]*", name).group(), re.search(r"[一-鿿]*$", name).group()
        core, hd, tl = best, "", ""
        if tail and lazy_pinyin(core[-len(tail):]) == lazy_pinyin(tail):
            core, tl = core[:-len(tail)], tail
        if head and lazy_pinyin(core[:len(head)]) == lazy_pinyin(head):
            core, hd = core[len(head):], head
        ev = {"pool": dict(c.most_common(5)), "pool_total": sum(c.values()),
              "other_pools": {"".join(k): sum(v.values()) for k, v in sorted(pools.items(), key=lambda kv: -sum(kv[1].values()))[1:5]}}
        entries.append({"written": name, "spoken": hd + core + tl, "evidence": ev})
        bare = name[len(hd):len(name) - len(tl)] if (hd or tl) else ""
        if bare and core:
            entries.append({"written": bare, "spoken": core, "evidence": {"from": name}})
        print(f"{name} -> {hd + core + tl}   heard {sum(c.values())} times as {dict(c.most_common(4))}; next pools {ev['other_pools']}")
    json.dump({"source": "kakapo lexicon, from outputs/asr_tags_merge_llm.json and the recognised text of all episodes", "entries": entries},
              open("studio/lexicon.json", "w"), ensure_ascii=False, indent=1)
    print(f"wrote studio/lexicon.json ({len(entries)} entries)")


if __name__ == "__main__":
    main()
