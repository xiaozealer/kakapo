"""Pick each voice's speaker clip by trying it: synthesise a few of the voice's own real sentences with every candidate clip and
keep the clip whose *outputs* are best (text accuracy, voice match, audio quality). A clip that sounds clean is not always
the clip the engine clones best; this measures the result directly.

Candidates: the cleanest clips (`kakapo quality`) among the 5-9 s clips at least as typical of the voice as its median clip.
Probe sentences: real lines of the same voice that are not candidates. Scores are ranked within the voice (no thresholds)
and the mean rank decides. Writes `probe` into clone/bank/bank.json; VoiceBank.pick_ref() then prefers the probe winner.
Needs the speech-recognition environment (scoring models); the speech engine runs in its own worker.
Usage: kakapo probe [--candidates 6] [--probes 4] [--voices A,B]
"""
import argparse
import json
import time

import numpy as np

from kakapo import config
from kakapo.progress import Progress
from kakapo.speech_models import char_error_rate, han


def plan_probes(bank, turns, n_candidates, n_probes, only=()):
    """Per voice: the candidate clips and the probe sentences. Voices with fewer than two candidates are skipped."""
    plan = {}
    usable = lambda t: 14 <= len(han(t["text"])) <= 32  # noqa: E731  (a sentence of ordinary length)
    for voice, refs in bank.items():
        if only and voice not in only:
            continue
        med = sorted(r.get("own_sim", 0) for r in refs)[len(refs) // 2]
        cands = sorted([r for r in refs if 5.0 <= r["dur"] <= 9.0 and r.get("own_sim", 0) >= med], key=lambda r: -r.get("quality", 0))[:n_candidates]
        if len(cands) < 2:
            continue  # nothing to choose between
        ids = {r["id"] for r in cands}
        pool = sorted({t["text"] for t in turns if t["voice"] == voice and t["id"] not in ids and usable(t)})
        if len(pool) < n_probes:  # a small voice: borrow narration sentences
            pool += sorted({t["text"] for t in turns if t["voice"] == "NARRATOR" and usable(t)})[:n_probes * 5]
        plan[voice] = {"cands": cands, "probes": pool[::max(1, len(pool) // n_probes)][:n_probes]}
    return plan


def mean_rank(rows):
    """Mean of the three ranks (1 = best): lowest error rate, highest voice match, highest predicted MOS."""
    rank = lambda xs, high: np.argsort(np.argsort([-x if high else x for x in xs])) + 1.0  # noqa: E731
    return (rank([r["cer"] for r in rows], False) + rank([r["sim"] for r in rows], True) + rank([r["mos"] for r in rows], True)) / 3


def main(argv=None):
    from kakapo.speech_models import Unready

    try:
        return probe(argv)
    except Unready as ex:  # a score no plugin can make here (line check, voiceprint, quality): its sentence, not a traceback
        raise SystemExit(f"error: {ex}") from None


def probe(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo probe", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", type=int, default=6, help="clips tried per voice")
    ap.add_argument("--probes", type=int, default=4, help="sentences synthesised per clip")
    ap.add_argument("--voices", default="", help="comma list: only these voices")
    args = ap.parse_args(argv)
    config.enter_workspace()
    config.require({"clone/bank/bank.json": "kakapo bank", "work/sel/selection.json": "kakapo voices"})
    from kakapo.tts import lexicon
    from kakapo.tts.engine import SpeechEngine

    with open("clone/bank/bank.json") as f:
        bank = json.load(f)
    with open("work/sel/selection.json") as f:
        turns = json.load(f)
    plan = plan_probes(bank, turns, args.candidates, args.probes, [v for v in args.voices.split(",") if v])
    n_syn = sum(len(p["cands"]) * len(p["probes"]) for p in plan.values())
    pr = Progress("probe-refs", "Speaker clip by probe synthesis", f"{len(plan)} voices · {n_syn} syntheses", [("load", 70), ("synth", n_syn * 9), ("score", n_syn * 0.5 + 30)])
    pr.start("load")
    eng = SpeechEngine()
    pr.done("load", "model ready")
    pr.start("synth")
    t0, k, audio = time.time(), 0, 0.0
    for voice, p in plan.items():
        p["out"] = {}
        for c in p["cands"]:
            for i, text in enumerate(p["probes"]):
                r = eng.synth(text, voice, ref_id=c["id"])
                p["out"][(c["id"], i)] = r["path"]
                k += 1
                audio += r["dur"]
                el = time.time() - t0
                pr.update("synth", k / n_syn, el / k * (n_syn - k), f"{voice} · clip {c['id']} · {k}/{n_syn} · RTFx {audio / max(el, 1e-6):.2f}")
        print(f"{voice}: {len(p['cands'])} candidates x {len(p['probes'])} probes synthesised ({time.time() - t0:.0f}s so far)", flush=True)
    eng.stop()  # free the GPU before the scoring models load
    pr.done("synth", f"{n_syn} syntheses, RTFx {audio / max(time.time() - t0, 1e-6):.2f}")
    print(f"synthesis: {n_syn} lines, {audio / 60:.1f} min audio in {(time.time() - t0) / 60:.1f} min (RTFx {audio / max(time.time() - t0, 1e-6):.2f})", flush=True)

    pr.start("score")
    from kakapo.speech_models import Scorer

    sc, report, t1 = Scorer(), {}, time.time()
    for vi, (voice, p) in enumerate(plan.items()):
        cent = sc.centroid([r["audio"] for r in sorted(bank[voice], key=lambda r: -r.get("own_sim", 0))[:30]])
        rows = []
        for c in p["cands"]:
            files = [p["out"][(c["id"], i)] for i in range(len(p["probes"]))]
            hyps = [sc.transcribe(f) for f in files]
            # a name may be written or spoken differently: accept either spelling
            cer = [min(char_error_rate(t, h), char_error_rate(lexicon.spoken(t), h)) for t, h in zip(p["probes"], hyps)]
            rows.append({"id": c["id"], "cer": float(np.mean(cer)), "sim": float(np.mean([sc.emb(f) @ cent for f in files])),
                         "mos": float(np.mean([sc.mos(f) for f in files])), "clip_quality": c.get("quality")})
        for r, rk in zip(rows, mean_rank(rows)):
            r["rank"] = round(float(rk), 2)
        rows.sort(key=lambda r: (r["rank"], r["cer"]))
        report[voice] = rows
        byid = {r["id"]: r for r in bank[voice]}
        for r in bank[voice]:
            r.pop("probe", None)
        for i, r in enumerate(rows):
            byid[r["id"]]["probe"] = {"place": i + 1, "of": len(rows), "rank": r["rank"], "cer": round(r["cer"], 3), "sim": round(r["sim"], 3), "mos": round(r["mos"], 2)}
        print(f"{voice}: " + " | ".join(f"{r['id']} rank {r['rank']} (CER {r['cer']:.3f}, sim {r['sim']:.2f}, MOS {r['mos']:.2f})" for r in rows), flush=True)
        pr.update("score", (vi + 1) / len(plan), (time.time() - t1) / (vi + 1) * (len(plan) - vi - 1), voice)
    pr.done("score", f"{len(plan)} voices")
    pr.finish()
    with open("clone/bank/bank.json", "w") as f:
        json.dump(bank, f, ensure_ascii=False, indent=1)
    with open("work/probe_refs_report.json", "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"updated clone/bank/bank.json; report work/probe_refs_report.json · scoring {time.time() - t1:.0f}s\nPROBE DONE", flush=True)


if __name__ == "__main__":
    main()
