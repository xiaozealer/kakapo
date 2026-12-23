"""Discover the voices in the data and choose the audio to clean (no book, no predefined cast).

1. Turns: consecutive ASR sentences with the same label (outputs/asr_tags.json from `tag`, or from `diarize` for
   conversations), gap < 0.6 s, at most 12 s. Sentences labelled OVERLAP (two people at once) are left out.
2. Voice check with the CAM++ embeddings from speech recognition: per label, a robust centroid (iteratively trimmed);
   a turn is "consistent" when it is closer to its own label's centroid than to any other label's and not in the
   bottom 20% of its own label's similarities.
3. A label is a VOICE when it has >= --min_minutes of consistent audio (OTHER is never a voice).
4. Selection (held-out episodes excluded): consistent turns of every voice, capped per voice (narration has its own cap),
   plus some dialogue of minor characters for variety. Speaker labels are not needed for GPT-SoVITS training; they are
   used here only to balance the voices and to build the voice bank (consistent 4-10 s turns).
5. With --bank_per_voice N: at most N bank candidates per voice. A voice with more keeps the N whose original audio scores
   best (UTMOS on the turn as recorded, before any music is removed), taken in turns from the nine pace x pitch cells of the
   voice so that its range of deliveries stays. On a 25 h book the raw
   score ranks clips like the music-free one does (the 20 best raw turns of a voice hold its cleanest clip), at 0.1 s per turn
   against about 2.3 s to clean one; with 80 the voice's default clip is unchanged, the median clip is cleaner, and the
   director finds a clip 4-8% less close to what it asked for (a simulation: no bank built this way has been listened to).
   Off by default; `kakapo buildbank --clips_per_voice 80` passes it on.
Writes work/sel/voices.json (report) and work/sel/selection.json (turns to clean).
Usage: kakapo voices [--budget_h 5] [--test_eps ep042,ep045] [--bank_per_voice 80]
"""
import argparse
import itertools
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from kakapo import config


def space_of(emb_path) -> str:
    """The embedding space of a saved voiceprint file (<prefix>_emb.npy): the "space" its <prefix>_report.json records
    (pipeline/transcribe.py). A file written before the space was recorded is CAM++'s, the only one there was then."""
    from kakapo.services.steps import VALUES

    p = str(emb_path)
    report = (p[:-len("_emb.npy")] if p.endswith("_emb.npy") else os.path.splitext(p)[0]) + "_report.json"
    try:
        with open(report, encoding="utf-8") as f:
            got = json.load(f).get("space")
    except (OSError, ValueError, AttributeError):
        got = None
    return got if isinstance(got, str) and got else VALUES["voiceprint"]["space"]


def one_space(emb_paths) -> str:
    """The one space the voiceprint files are in; RuntimeError, one plain sentence, when they are in more than one
    (their cosines would mean nothing against each other)."""
    spaces = {}
    for p in emb_paths:
        spaces.setdefault(space_of(p), []).append(os.path.basename(str(p)))
    if len(spaces) > 1:
        which = "; ".join(f"{s}: {', '.join(names[:3])}{' ...' if len(names) > 3 else ''}" for s, names in sorted(spaces.items()))
        raise RuntimeError(f"These recordings' voiceprints were made by different voiceprint models and cannot be compared ({which}); "
                           "transcribe them again with one model.")
    return next(iter(spaces), "")


def levels(values):
    """low | normal | high for each value by the terciles of the list (None stays None; under 6 values: all normal)."""
    known = [v for v in values if v is not None]
    if len(known) < 6:
        return ["normal" if v is not None else None for v in values]
    lo, hi = np.percentile(known, [33.3, 66.7])
    return [None if v is None else "low" if v < lo else "high" if v > hi else "normal" for v in values]


def spread_pick(items, k, cell, score):
    """k of the items: the best by score, taken in turns from every cell, so no cell is emptied while another still holds better ones."""
    cells = defaultdict(list)
    for it in sorted(items, key=score, reverse=True):
        cells[cell(it)].append(it)
    out = []
    for group in itertools.zip_longest(*cells.values()):
        out += [x for x in group if x is not None]
    return out[:k]


def raw_quality(turns):
    """UTMOS (1-5) of each turn as recorded, cut from its source at 16 kHz mono (0.05 s to cut, 0.05 s to score), made
    by the "quality" step's plugin worker (speech_models.load_utmos: Unready when it cannot run here)."""
    import librosa

    from kakapo.speech_models import load_utmos

    utmos, _ = load_utmos()
    with tempfile.TemporaryDirectory() as tmp:
        def cut(t):
            wav = os.path.join(tmp, t["id"] + ".wav")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t['start']:.3f}", "-t", f"{t['dur']:.3f}", "-i", t["src"],
                            "-ar", "16000", "-ac", "1", wav], check=True)
            return wav

        with ThreadPoolExecutor(8) as ex:
            return [round(float(utmos(librosa.load(wav, sr=16000, mono=True)[0])), 3) for wav in ex.map(cut, turns)]


def cap_bank(out, per_voice, score=raw_quality, log=print):
    """Keep at most per_voice bank candidates per voice (see the module text); the others stay selected but are no longer bank candidates."""
    by = defaultdict(list)
    for t in out:
        if t["bank"]:
            by[t["voice"]].append(t)
    for voice, cands in by.items():
        if len(cands) <= per_voice:
            continue
        for t, q in zip(cands, score(cands)):
            t["raw_quality"] = q
        pace = levels([len(re.findall(r"[一-鿿]", t["text"])) / t["dur"] for t in cands])
        pitch = levels([t.get("f0") for t in cands])
        cell = {t["id"]: c for t, c in zip(cands, zip(pace, pitch))}
        keep = {t["id"] for t in spread_pick(cands, per_voice, lambda t: cell[t["id"]], lambda t: t["raw_quality"])}
        for t in cands:
            t["bank"] = t["id"] in keep
        log(f"  {voice}: {len(cands)} bank candidates -> {per_voice} (raw quality of the kept: median {np.median([t['raw_quality'] for t in cands if t['bank']]):.2f}, "
            f"of all: {np.median([t['raw_quality'] for t in cands]):.2f})")


def main(argv=None):
    config.enter_workspace()
    ap = argparse.ArgumentParser(prog="kakapo voices", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--min_minutes", type=float, default=1.0)
    ap.add_argument("--budget_h", type=float, default=5.0)
    ap.add_argument("--cap_voice_min", type=float, default=75.0)
    ap.add_argument("--cap_narr_min", type=float, default=90.0)
    ap.add_argument("--cap_minor_min", type=float, default=20.0)
    ap.add_argument("--test_eps", default="", help="comma list of episodes held out for testing (never used for training or the bank)")
    ap.add_argument("--bank_per_voice", type=int, default=0, help="at most this many bank candidates per voice, the cleanest across the voice's range (0 = all)")
    ap.add_argument("--tags", default="outputs/asr_tags.json")
    ap.add_argument("--out_dir", default="work/sel")
    ap.add_argument("--eps", default="", help="only these episodes (testing)")
    args = ap.parse_args(argv)
    config.require({"work/episodes_all.json": "kakapo ingest", args.tags: "kakapo tag"})
    TEST = {e for e in args.test_eps.split(",") if e}
    MAN = json.load(open("work/episodes_all.json"))
    TAGS = json.load(open(args.tags))
    if args.eps:
        MAN = {e: m for e, m in MAN.items() if e in args.eps.split(",")}
    OD = args.out_dir
    os.makedirs(OD, exist_ok=True)
    norm = lambda v: v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)
    one_space(m["emb"] for m in MAN.values())  # every episode's voiceprints are compared with every other's

    # ---------------- 1. turns
    turns = []
    for ep, m in MAN.items():
        sents, emb = json.load(open(m["sentences"])), np.load(m["emb"])
        labs = [l if l else "OTHER" for l in TAGS["labels"][ep]]
        cur = None
        for i, (s, l) in enumerate(zip(sents, labs)):
            e = emb[s["emb_idx"]] if s.get("emb_idx") is not None else None
            if cur and cur["label"] == l and s["start"] - cur["end"] < 0.6 and s["end"] - cur["start"] <= 12.0:
                cur.update(end=s["end"], text=cur["text"] + s["text"], last=i)
                cur["f0s"].append(s.get("f0_median"))
                if e is not None:
                    cur["embs"].append(e)
            else:
                if cur:
                    turns.append(cur)
                cur = {"ep": ep, "label": l, "start": s["start"], "end": s["end"], "text": s["text"], "first": i, "last": i,
                       "embs": [e] if e is not None else [], "f0s": [s.get("f0_median")]}
        turns.append(cur)
    # OVERLAP (two people at once, from `diarize`) is never a voice and never training audio
    turns = [t for t in turns if t["end"] - t["start"] >= 1.0 and t["embs"] and t["label"] != "OVERLAP"]
    for t in turns:
        t["dur"] = t["end"] - t["start"]
        t["e"] = norm(np.mean(norm(np.array(t["embs"])), 0))
        f0s = [f for f in t.pop("f0s") if f]
        t["f0"] = float(np.median(f0s)) if f0s else None
        del t["embs"]
    print(f"{len(turns)} turns from {len(MAN)} episodes", flush=True)

    # ---------------- 2. robust centroids + consistency
    by = defaultdict(list)
    for t in turns:
        by[t["label"]].append(t)
    cent = {}
    for l, ts in by.items():
        E = np.array([t["e"] for t in ts])
        c = norm(E.mean(0))
        for _ in range(3):  # trim the 20% least similar, recompute
            sim = E @ c
            keep = sim >= np.quantile(sim, 0.2) if len(ts) >= 10 else np.ones(len(ts), bool)
            c = norm(E[keep].mean(0))
        cent[l] = c
    labels = [l for l in by if l != "OTHER" and sum(t["dur"] for t in by[l]) / 60 >= args.min_minutes]
    C = np.array([cent[l] for l in labels])
    for l, ts in by.items():
        E = np.array([t["e"] for t in ts])
        own = E @ cent[l]
        q20 = np.quantile(own, 0.2) if len(ts) >= 10 else -1
        for t, o, row in zip(ts, own, E @ C.T):
            others = [s for lab, s in zip(labels, row) if lab != l]
            t["own_sim"] = float(o)
            t["consistent"] = bool(l != "OTHER" and o >= q20 and (not others or o >= max(others)))

    # ---------------- 3. voices
    rep = []
    for l in sorted(by, key=lambda l: -sum(t["dur"] for t in by[l])):
        ts = by[l]
        cons = [t for t in ts if t["consistent"]]
        mins = sum(t["dur"] for t in cons) / 60
        near = max(((float(cent[l] @ cent[o]), o) for o in labels if o != l), default=(0, ""))
        rep.append({"label": l, "turns": len(ts), "minutes": round(sum(t["dur"] for t in ts) / 60, 1), "consistent_minutes": round(mins, 1),
                    "consistent_share": round(len(cons) / len(ts), 2), "episodes": len({t["ep"] for t in ts}),
                    "nearest_voice": near[1], "centroid_sim_to_nearest": round(near[0], 3),
                    "is_voice": l != "OTHER" and mins >= args.min_minutes})
    voices = [r["label"] for r in rep if r["is_voice"]]
    print("voices:", voices, flush=True)
    for r in rep[:20]:
        print(f"  {r['label']:12} {r['minutes']:7.1f} min  consistent {r['consistent_minutes']:6.1f} min ({r['consistent_share']:.0%})  "
              f"eps {r['episodes']:2}  nearest {r['nearest_voice']} {r['centroid_sim_to_nearest']}  {'VOICE' if r['is_voice'] else ''}", flush=True)

    # ---------------- 4. selection
    rng = np.random.default_rng(0)
    sel = []
    train_pool = [t for t in turns if t["ep"] not in TEST]
    for l in voices:
        cap = (args.cap_narr_min if l == "NARRATOR" else args.cap_voice_min) * 60
        ts = [t for t in train_pool if t["label"] == l and t["consistent"]]
        ts = [ts[i] for i in rng.permutation(len(ts))]
        ts.sort(key=lambda t: not (3.0 <= t["dur"] <= 12.0))  # prefer 3-12 s, keep random order within
        tot = 0.0
        for t in ts:
            if tot >= cap:
                break
            sel.append(t)
            tot += t["dur"]
    minor = [t for t in train_pool if t["label"] not in voices and t["label"] != "NARRATOR" and 2.0 <= t["dur"] <= 12.0]
    tot = 0.0
    for i in rng.permutation(len(minor)):
        if tot >= args.cap_minor_min * 60:
            break
        sel.append(minor[i])
        tot += minor[i]["dur"]
    total = sum(t["dur"] for t in sel)
    if total > args.budget_h * 3600:  # over budget: shrink every label proportionally
        scale = args.budget_h * 3600 / total
        lab_tot, per, keep = defaultdict(float), defaultdict(float), []
        for t in sel:
            lab_tot[t["label"]] += t["dur"]
        for t in sel:
            if per[t["label"]] < scale * lab_tot[t["label"]]:
                keep.append(t)
                per[t["label"]] += t["dur"]
        sel = keep
    src = {ep: m["src"] for ep, m in MAN.items()}
    out = []
    for k, t in enumerate(sel):
        out.append({"id": f"{t['ep']}_{t['first']:04d}", "ep": t["ep"], "src": src[t["ep"]], "start": round(t["start"], 3), "end": round(t["end"], 3),
                    "dur": round(t["dur"], 3), "label": t["label"], "voice": t["label"] if t["label"] in voices else "MINOR", "text": t["text"],
                    "own_sim": round(t["own_sim"], 3), "bank": t["label"] in voices and 4.0 <= t["dur"] <= 10.0, "f0": t["f0"]})
    if args.bank_per_voice > 0:
        from kakapo.speech_models import Unready

        try:
            cap_bank(out, args.bank_per_voice, log=lambda m: print(m, flush=True))
        except Unready as ex:  # the quality model's plugin cannot run here: the user's sentence, not a traceback
            raise SystemExit(f"error: {ex}") from None
    json.dump(out, open(f"{OD}/selection.json", "w"), ensure_ascii=False, indent=1)
    # test lines: turns of the held-out episodes (labels from the same pipeline; real recordings to compare)
    test = [{"id": f"{t['ep']}_{t['first']:04d}", "ep": t["ep"], "src": src[t["ep"]], "start": round(t["start"], 3), "end": round(t["end"], 3),
             "dur": round(t["dur"], 3), "voice": t["label"], "text": t["text"]} for t in turns if t["ep"] in TEST and t["label"] in voices and 2.0 <= t["dur"] <= 12.0]
    json.dump(test, open(f"{OD}/test_turns.json", "w"), ensure_ascii=False, indent=1)
    per_voice = defaultdict(float)
    for t in out:
        per_voice[t["voice"]] += t["dur"]
    summary = {"voices": voices, "report": rep, "selected_hours": round(sum(t["dur"] for t in out) / 3600, 2),
               "selected_minutes_per_voice": {k: round(v / 60, 1) for k, v in per_voice.items()},
               "bank_candidates": sum(t["bank"] for t in out), "test_turns": len(test), "test_eps": sorted(TEST), "args": vars(args)}
    json.dump(summary, open(f"{OD}/voices.json", "w"), ensure_ascii=False, indent=1)
    print(f"selected {summary['selected_hours']} h: {summary['selected_minutes_per_voice']}, bank candidates {summary['bank_candidates']}, "
          f"test turns {len(test)}", flush=True)


if __name__ == "__main__":
    main()
