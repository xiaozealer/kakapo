"""Open-set speaker tagging from the speech-recognition transcript only (no book text, no predefined cast).

Pass 1 (per episode): the LLM reads the whole transcript and lists who has direct speech, with every name/alias
          used (ASR often writes names with homophones), and who the first-person narrator "我" is.
Merge   : one LLM call groups all names across episodes into canonical characters (aliases + homophones).
Pass 2  : every ASR sentence gets a code: N = narration, a character code, or O = some other speaker,
          in windows of numbered sentences with unlabelled context (ASR text has no quotes and splits at commas).
Output  : outputs/asr_tags.json {first_person, cast:[{name, members, episodes}], labels:{ep:[label per sentence]}}
Checkpointed (JSONL) so a stop or crash loses at most the calls in flight. Live progress: work/progress/tag.json.
When work/labels_clean.json exists (reference labels per episode, e.g. derived from the book), the result is scored
against it; the reference is only used to measure accuracy, never as input.

Needs the chat model (see kakapo.llm / config); it is loaded on demand.
Usage: kakapo tag
"""
import argparse
import json
import os
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from kakapo import config
from kakapo import llm as llm_server
from kakapo.progress import Progress


def nospace(name):
    return "".join(name.split())  # "Mary 王" == "Mary王"


def merged_names(names, merged):
    """Keep omitted names distinct. Repeated membership keeps the first explicit assignment."""
    alias = {}
    for g in merged["groups"]:
        for m in g["members"]:
            alias.setdefault(m, nospace(g["canonical"]))
    for n in names:  # anything the merge missed stays its own character
        alias.setdefault(n, n)
    return alias


def main(argv=None):
    config.enter_workspace()
    argparse.ArgumentParser(prog="kakapo tag", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    config.require({"work/episodes_all.json": "kakapo ingest"})
    PAR, WIN, BEFORE, AFTER = 8, 100, 10, 5
    MAN = json.load(open("work/episodes_all.json"))
    EPS = sorted(MAN)
    SENTS = {e: json.load(open(MAN[e]["sentences"])) for e in EPS}
    stats = Counter()

    def llm(prompt, schema, max_tokens):
        return llm_server.ask(prompt, schema, max_tokens=max_tokens)  # loads the chat model on the first real call only


    def ckpt_load(path):
        return [json.loads(x) for x in open(path)] if os.path.exists(path) else []


    def run_jobs(name, jobs, fn, ckpt, pr):
        """Run fn over jobs in parallel; results appended to a JSONL checkpoint keyed by job id."""
        done = {r["id"]: r["out"] for r in ckpt_load(ckpt)}
        todo = [j for j in jobs if j["id"] not in done]
        pr.start(name)
        t0 = time.time()
        with ThreadPoolExecutor(PAR) as ex, open(ckpt, "a") as f:
            for n, (j, out) in enumerate(zip(todo, ex.map(fn, todo)), 1):
                done[j["id"]] = out
                f.write(json.dumps({"id": j["id"], "out": out}, ensure_ascii=False) + "\n")
                f.flush()
                el = time.time() - t0
                pr.update(name, (len(jobs) - len(todo) + n) / len(jobs), el / n * (len(todo) - n), f"{n}/{len(todo)} calls · {n / el * 60:.0f} calls/min")
        pr.done(name, f"{len(jobs)} calls")
        return done


    INTRO = ("下面是有声书某一集的语音识别文本。一个朗读者读全部内容：旁白，以及模仿各个角色说话。"
             "文本没有引号、没有分段，句子常在逗号处被切开，人名可能被识别成同音字或近音字。\n")

    # ---------------- pass 1: cast per episode
    CAST_SCHEMA = {"type": "object", "properties": {
        "first_person": {"type": "string"},
        "speakers": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "aliases": {"type": "array", "items": {"type": "string"}}},
            "required": ["name", "aliases"], "additionalProperties": False}}},
        "required": ["first_person", "speakers"], "additionalProperties": False}


    def cast_job(j):
        text = "".join(s["text"] for s in SENTS[j["ep"]])
        return llm(INTRO + "请找出这一集里所有【说出口的对白】的角色（只要有直接引语的人，不要只被提到的人），"
                   "给出每个角色最常用的名字，以及文中对他的所有称呼和可能的同音误写（aliases）。"
                   "再说明叙述中的第一人称“我”是谁（若不是第一人称，填“无”）。只输出JSON。\n\n【文本】" + text, CAST_SCHEMA, 1500)


    pr = Progress("tag", "LLM speaker tagging · transcript only", f"{len(EPS)} episodes · open-set cast",
                  [("cast", 20 * len(EPS) / PAR), ("merge", 60), ("label", 10 * sum(-(-len(s) // WIN) for s in SENTS.values()))])
    casts = run_jobs("cast", [{"id": e, "ep": e} for e in EPS], cast_job, "outputs/asr_tags_cast.partial.jsonl", pr)

    # ---------------- merge names across episodes
    # Pass 1 gives, per episode, each speaker's main name + the aliases used for them. The merge works on the ~50 distinct
    # main names (each shown with its episode count and its most frequent aliases), so the LLM sees which spellings were
    # used for the same person, instead of a flat bag of hundreds of strings.
    prim, als = Counter(), defaultdict(Counter)
    for e, c in casts.items():
        for sp in c["speakers"]:
            n = nospace(sp["name"])
            if n:
                prim[n] += 1
                for x in sp["aliases"]:
                    if nospace(x) and nospace(x) != n:
                        als[n][nospace(x)] += 1
    fp = Counter(nospace(c["first_person"]) for c in casts.values()).most_common(1)[0][0]
    pr.start("merge")
    names = [n for n, _ in prim.most_common()]
    MERGE_SCHEMA = {"type": "object", "properties": {"groups": {"type": "array", "items": {"type": "object", "properties": {
        "canonical": {"type": "string"}, "members": {"type": "array", "items": {"type": "string", "enum": names}}},
        "required": ["canonical", "members"], "additionalProperties": False}}}, "required": ["groups"], "additionalProperties": False}
    MERGE_CACHE = "outputs/asr_tags_merge_llm.json"  # the LLM merge answer is cached so reruns stay identical
    merged = json.load(open(MERGE_CACHE)) if os.path.exists(MERGE_CACHE) else llm("下面是从一部有声书各集语音识别文本中找到的说话角色：主名（出现集数；该名字下给出过的别称）。"
                 f"叙述中的第一人称“我”是{fp}，所以“我”就是{fp}。\n"
                 "请把指同一个人的主名合并成一组，给出规范名canonical（用最常见、最正确的写法）。要合并：同音或近音误写（语音识别错误）、"
                 "外文拼写、昵称和本名。不要合并：只是职务、称呼或姓相同、但可能是不同人的名字；拿不准就各自单独成组。"
                 "每个主名都必须出现在且只出现在一个组里。只输出JSON。\n\n"
                 + "\n".join(f"{n}（{prim[n]}集；别称：{'、'.join(a for a, _ in als[n].most_common(8)) or '无'}）" for n in names), MERGE_SCHEMA, 4000)
    json.dump(merged, open(MERGE_CACHE, "w"), ensure_ascii=False, indent=1)
    alias = merged_names(names, merged)
    # Data check on the LLM merge, strong evidence only: a minor name (<= 2 episodes) moves to another group when one of
    # its pass-1 aliases is exactly a main name of that group (e.g. 张晓明 listed with alias 张小明). Generic aliases shared
    # by several characters (老王, 老爷子) are not used, and frequent names never move.
    moves = []
    for n in names:
        if prim[n] > 2 or n in (fp, "我"):
            continue
        votes = Counter(alias[x] for x in als[n] if x in prim and x != n and prim[x] >= prim[n])
        if votes:
            best, k = votes.most_common(1)[0]
            if best != alias[n] and k > votes.get(alias[n], 0):
                moves.append((n, alias[n], best))
                alias[n] = best
    for n, a_, b_ in moves:
        print(f"  moved {n}: {a_} -> {b_} (alias evidence)", flush=True)
    fp_canon = alias.get(fp, fp)
    for n in ("我",):
        alias[n] = fp_canon
    for n in names:  # aliases map through their main name when unambiguous
        for x in als[n]:
            alias.setdefault(x, alias[n])
    char_eps = Counter()
    for e, c in casts.items():
        for ch in {alias[nospace(sp["name"])] for sp in c["speakers"] if nospace(sp["name"])}:
            char_eps[ch] += 1
    # every episode's code list: its own speakers + the first-person character + recurring characters (>= 8 episodes),
    # because pass 1 often omits the narrator-protagonist and main characters from an episode's list
    recurring = {ch for ch, k in char_eps.items() if k >= 8} | ({fp_canon} if fp_canon not in ("无", "") else set())
    ep_cast = {e: sorted({alias[nospace(sp["name"])] for sp in c["speakers"] if nospace(sp["name"])} | recurring) for e, c in casts.items()}
    json.dump({"first_person_votes": Counter(nospace(c["first_person"]) for c in casts.values()).most_common(),
               "main_names": [{"name": n, "episodes": prim[n], "aliases": als[n].most_common(8)} for n in names],
               "llm_groups": merged["groups"], "moved_by_alias_evidence": moves, "alias_to_canonical": alias, "character_episode_counts": sorted(char_eps.items(), key=lambda kv: (-kv[1], kv[0])),
               "recurring": sorted(recurring), "per_episode_pass1": casts},
              open("outputs/asr_tags_merge.json", "w"), ensure_ascii=False, indent=1)  # for inspection: how names were merged
    pr.done("merge", f"{len(names)} main names -> {len(set(alias[n] for n in names))} characters; 我 = {fp_canon}")
    print(f"first person: {fp_canon}; {len(names)} main names -> {len(set(alias[n] for n in names))} characters", flush=True)
    final = defaultdict(list)
    for n in names:
        final[alias[n]].append(n)
    for g, ms in sorted(final.items(), key=lambda x: -sum(prim[m] for m in x[1])):
        print(f"  {g} <- {'、'.join(ms)}", flush=True)


    # ---------------- pass 2: label every sentence
    # Output only the dialogue as sentence ranges (from/to/speaker); everything not listed is narration. Most sentences
    # are narration, so this needs ~4x fewer output tokens than one code per sentence.
    def label_job(j):
        e, a, b = j["ep"], j["a"], j["b"]
        sents, cast = SENTS[e], ep_cast[e]
        codes = {**{f"C{i + 1}": c for i, c in enumerate(cast)}, "O": "OTHER"}
        before = "".join(s["text"] for s in sents[max(0, a - BEFORE): a])
        after = "".join(s["text"] for s in sents[b: b + AFTER])
        core = "\n".join(f"[{i}] {sents[i]['text']}" for i in range(a, b))
        schema = {"type": "object", "properties": {"dialogue": {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "integer"}, "to": {"type": "integer"}, "speaker": {"type": "string", "enum": list(codes)}},
            "required": ["from", "to", "speaker"], "additionalProperties": False}}}, "required": ["dialogue"], "additionalProperties": False}
        prompt = (INTRO + (f"叙述用第一人称，“我”是{fp_canon}。" if fp_canon not in ("无", "") else "")
                  + "找出【正文】中所有说出口的对白，按连续句子范围列出：from/to是句子编号（含两端），speaker是说话人代码："
                  + "，".join(f"{k}={v}" for k, v in codes.items() if k != "O") + "，O=其他角色。"
                  + "没列出的句子都当作旁白（叙述、心理活动、以及“某某说道”这类引出对白的提示语本身）。只输出JSON。\n\n"
                  + f"【前文】{before}\n【正文】\n{core}\n【后文】{after}")
        out = {}
        for r in llm(prompt, schema, 900)["dialogue"]:
            for i in range(max(a, r["from"]), min(b - 1, r["to"]) + 1):
                out[str(i)] = codes[r["speaker"]]
        return out


    jobs = [{"id": f"{e}:{a}", "ep": e, "a": a, "b": min(a + WIN, len(SENTS[e]))} for e in EPS for a in range(0, len(SENTS[e]), WIN)]
    res = run_jobs("label", jobs, label_job, "outputs/asr_tags_label2.partial.jsonl", pr)
    labels = {e: ["NARRATOR"] * len(SENTS[e]) for e in EPS}
    for j in jobs:
        for k, v in res[j["id"]].items():
            labels[j["ep"]][int(k)] = v
    tot = defaultdict(float)
    for e in EPS:
        for s, l in zip(SENTS[e], labels[e]):
            tot[l] += s["end"] - s["start"]
    cast_out = [{"name": c, "members": sorted(n for n, v in alias.items() if v == c),
                 "episodes": sorted(e for e in EPS if c in ep_cast[e]), "minutes": round(tot.get(c, 0) / 60, 1)}
                for c in sorted(set(alias.values()), key=lambda c: -tot.get(c, 0))]

    # ---------------- accuracy against reference labels, when there are any (measurement only)
    report = {}
    if os.path.exists("work/labels_clean.json"):
        CLEAN = json.load(open("work/labels_clean.json"))
        key = lambda s: (round(s["start"], 3), round(s["end"], 3))
        for e_old in sorted(CLEAN):
            e_new = e_old
            if e_new not in labels:
                continue
            gold = {key(s): s["final"] for s in CLEAN[e_old]}
            rows = [(gold[key(s)], l) for s, l in zip(SENTS[e_new], labels[e_new]) if key(s) in gold]
            g2c = lambda g: g if g in ("NARRATOR", "OTHER_CHAR") else alias.get(g, g)
            ok = sum(1 for g, l in rows if (g2c(g) == l) or (g == "OTHER_CHAR" and l not in ("NARRATOR",) and l not in [g2c(x) for x, _ in rows if x not in ("NARRATOR", "OTHER_CHAR")]))
            nd = sum(1 for g, l in rows if (g == "NARRATOR") == (l == "NARRATOR"))
            report[e_new] = {"sentences": len(rows), "speaker_acc": round(ok / len(rows), 3), "narr_vs_dialogue_acc": round(nd / len(rows), 3)}
        print("accuracy vs reference labels:", report, flush=True)
    json.dump({"first_person": fp_canon, "cast": cast_out, "labels": labels, "accuracy_vs_old_labels": report, "stats": stats},
              open("outputs/asr_tags.json", "w"), ensure_ascii=False, indent=1)
    pr.finish()
    print("cast (minutes of dialogue):", [(c["name"], c["minutes"]) for c in cast_out[:15]], flush=True)
    print("llm stats:", {**dict(stats), **{k: llm_server.STATS[k] for k in ("calls", "prompt_tokens", "completion_tokens")}}, flush=True)


if __name__ == "__main__":
    main()
