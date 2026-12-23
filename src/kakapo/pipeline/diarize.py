"""Speaker labels for conversations by voice (Nemotron 3 Diarization), instead of `kakapo tag`, which reads the story (run one or the other).

An audiobook has one narrator voicing everyone, so the text tells who speaks and the voices do not (`tag`). A
conversation (podcast, interview, meeting, radio drama) is the opposite: every speaker has their own voice and the
text rarely names them. Here:

1. Per recording, Nemotron 3 Diarization (its plugin's worker, `kakapo.diarizer`) finds who speaks when: anonymous local speakers
   (at most 8), overlapped speech included. Saved per episode (outputs/<ep>_diar.json), so a rerun only links again.
2. Each recognised sentence (from `ingest`) gets the local speaker who covers most of it. A sentence where a second
   speaker talks for more than --overlap of its length is labelled OVERLAP (`voices` never uses it); a sentence no
   speaker covers for half its length is labelled OTHER.
3. Across recordings, local speakers are linked into global speakers S01, S02, ... (most speech first): average-linkage
   clustering of their CAM++ voice prints (the mean embedding of their sentences, from `ingest`) at cosine distance
   --link_threshold, or into exactly --total_speakers. A local speaker with less than --min_link_s of clean speech is
   not linked (OTHER).
4. Writes outputs/asr_tags.json in the format `tag` writes (source "diarize", no narrator, first person empty), so
   `voices`, `separate`, `bank`, `moods`, `quality` and `delivery` run unchanged. --names S01=老王,S02=小李 renames.

The model runs in its plugin's worker, so this runs in any of the studio's environments:
  kakapo diarize [--names ...]
NVIDIA reports AliMeeting Test DER 6.40% near-field / 10.47% far-field (collar 0); not measured here on real meetings.
"""
import argparse
import json
import os
import time
from bisect import bisect_left, bisect_right
from itertools import accumulate

import numpy as np

from kakapo import config

TAGS = "outputs/asr_tags.json"


def assign_sentences(sents, turns, overlap=0.2, cover=0.5):
    """Label each sentence ({start, end}) with the local speaker of `turns` [(start, end, spk)] that covers most of it:
    OVERLAP when a second speaker covers more than `overlap` of it, OTHER when no speaker covers `cover` of it."""
    # Skip whole prefixes that ended before the sentence and suffixes starting after it.
    # These bounds stay ordered even for nested or out-of-order turns in cached recordings.
    turns = list(turns)
    latest_end = list(accumulate((t[1] for t in turns), max))
    earliest_start = list(accumulate((t[0] for t in reversed(turns)), min))
    earliest_start.reverse()
    out = []
    for s in sents:
        a, b = s["start"], s["end"]
        dur = max(b - a, 1e-6)
        by = {}
        first = bisect_right(latest_end, a)
        stop = bisect_left(earliest_start, b)
        for i in range(first, stop):
            t0, t1, k = turns[i]
            if t1 <= a or t0 >= b:
                continue
            by[k] = by.get(k, 0.0) + min(b, t1) - max(a, t0)
        ranked = sorted(by.items(), key=lambda kv: -kv[1])
        if not ranked or ranked[0][1] / dur < cover:
            out.append("OTHER")
        elif len(ranked) > 1 and ranked[1][1] / dur > overlap:
            out.append("OVERLAP")
        else:
            out.append(ranked[0][0])
    return out


def link_speakers(cents, weights, threshold=0.5, total=None):
    """Cluster local speakers across recordings. cents [n, d] (any scale), weights [n] (seconds of speech) ->
    global ids [n], numbered by total speech (0 = most). Average linkage on cosine distance, cut at `threshold`,
    or into exactly `total` clusters."""
    n = len(cents)
    if n == 0:
        return np.zeros(0, dtype=int)
    if n == 1:
        return np.zeros(1, dtype=int)
    from scipy.cluster.hierarchy import fcluster, linkage

    X = np.asarray(cents, dtype=np.float64)
    X = X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-12)
    Z = linkage(X, method="average", metric="cosine")
    raw = fcluster(Z, t=total, criterion="maxclust") if total else fcluster(Z, t=threshold, criterion="distance")
    speech = {c: float(np.sum(np.asarray(weights)[raw == c])) for c in np.unique(raw)}
    order = {c: i for i, c in enumerate(sorted(speech, key=lambda c: -speech[c]))}
    return np.array([order[c] for c in raw], dtype=int)


def parse_names(s):
    out = {}
    for part in filter(None, (p.strip() for p in (s or "").split(","))):
        k, _, v = part.partition("=")
        if not v:
            raise SystemExit(f"--names: expected S01=name, got {part!r}")
        out[k.strip()] = v.strip()
    return out


def main(argv=None):
    config.enter_workspace()
    ap = argparse.ArgumentParser(prog="kakapo diarize", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--speakers", type=int, default=0, help="at most this many speakers in each recording (0 = as found); the ones with least speech become OTHER")
    ap.add_argument("--total_speakers", type=int, default=0, help="number of different people across all recordings, when known (0 = by --link_threshold)")
    ap.add_argument("--link_threshold", type=float, default=0.5, help="cosine distance at which local speakers of different recordings count as one person")
    ap.add_argument("--min_link_s", type=float, default=10.0, help="least clean speech (s) for a local speaker to be linked; less is labelled OTHER")
    ap.add_argument("--overlap", type=float, default=0.2, help="share of a sentence another speaker may cover before it is labelled OVERLAP")
    ap.add_argument("--names", default="", help="rename global speakers, e.g. S01=老王,S02=小李")
    ap.add_argument("--eps", default="", help="only these episodes (comma list)")
    ap.add_argument("--force", action="store_true", help="overwrite an outputs/asr_tags.json written by `kakapo tag`")
    args = ap.parse_args(argv)
    config.require({"work/episodes_all.json": "kakapo ingest"})
    if os.path.exists(TAGS) and json.load(open(TAGS)).get("source") != "diarize" and not args.force:
        raise SystemExit(f"{TAGS} was written by `kakapo tag`; pass --force to replace it (it is kept as outputs/asr_tags.tag.json)")
    MAN = json.load(open("work/episodes_all.json"))
    if args.eps:
        MAN = {e: m for e, m in MAN.items() if e in args.eps.split(",")}
    from kakapo.progress import Progress

    todo = [e for e in MAN if not os.path.exists(f"outputs/{e}_diar.json")]
    total_min = sum(MAN[e].get("dur", 0) for e in todo) / 60
    pr = Progress("diarize", "Who speaks when (Nemotron)", f"{len(MAN)} recordings", [("diarize", total_min * 60 / 100 + 5), ("link", 1)])
    pr.start("diarize")
    if todo:
        from kakapo import diarizer
        from kakapo.services import steps

        dz, t0, audio = diarizer.load(), time.time(), 0.0  # the plugin's worker (loaded on the first recording)
        for k, ep in enumerate(todo):
            t = time.time()
            try:
                turns = dz(MAN[ep]["wav16k"], args.speakers or None)
            except steps.Unavailable as ex:  # no plugin finds the speakers here: the sentence says what to do
                raise SystemExit(f"error: {ex}") from None
            secs = time.time() - t
            audio += MAN[ep].get("dur", 0)
            json.dump({"ep": ep, "model": dz.model_id, "speakers_given": args.speakers or None, "secs": round(secs, 1),
                       "speakers": len({k for _, _, k in turns}), "turns": turns}, open(f"outputs/{ep}_diar.json", "w"), indent=0)
            el = time.time() - t0
            print(f"{ep}: {len({k for _, _, k in turns})} speakers, {len(turns)} turns, {MAN[ep].get('dur', 0) / 60:.1f} min in {secs:.0f}s", flush=True)
            pr.update("diarize", (k + 1) / len(todo), el / (k + 1) * (len(todo) - k - 1), f"{k + 1}/{len(todo)} · {audio / max(el, 1e-9):.0f}x realtime")
    pr.done("diarize", f"{len(todo)} new, {len(MAN) - len(todo)} cached")

    # sentences -> local speakers; local speakers -> voice prints
    pr.start("link")
    local, keys, cents, weights = {}, [], [], []
    from kakapo.pipeline.voices import one_space

    one_space(m["emb"] for m in MAN.values())  # local speakers of different recordings are linked by their voiceprints
    for ep, m in MAN.items():
        sents, emb = json.load(open(m["sentences"])), np.load(m["emb"])
        turns = [tuple(t) for t in json.load(open(f"outputs/{ep}_diar.json"))["turns"]]
        labs = assign_sentences(sents, turns, overlap=args.overlap)
        local[ep] = labs
        for spk in sorted({x for x in labs if x not in ("OTHER", "OVERLAP")}):
            idx = [i for i, (s, l) in enumerate(zip(sents, labs)) if l == spk and s.get("emb_idx") is not None]
            secs = sum(sents[i]["end"] - sents[i]["start"] for i in idx)
            if secs < args.min_link_s:
                continue
            E = emb[[sents[i]["emb_idx"] for i in idx]]
            E = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9)
            keys.append((ep, spk))
            cents.append(E.mean(0))
            weights.append(secs)
    gid = link_speakers(np.array(cents), np.array(weights), args.link_threshold, args.total_speakers or None)
    names = parse_names(args.names)
    glob = {key: names.get(f"S{g + 1:02d}", f"S{g + 1:02d}") for key, g in zip(keys, gid)}
    labels = {ep: [glob.get((ep, l), "OTHER") if l not in ("OVERLAP",) else "OVERLAP" for l in labs] for ep, labs in local.items()}

    cast = {}
    for (ep, spk), name in glob.items():
        c = cast.setdefault(name, {"name": name, "members": [name], "episodes": [], "minutes": 0.0})
        c["episodes"] = sorted(set(c["episodes"]) | {ep})
        c["minutes"] += weights[keys.index((ep, spk))] / 60
    cast_out = sorted(({**c, "minutes": round(c["minutes"], 1)} for c in cast.values()), key=lambda c: -c["minutes"])
    counts = {k: sum(l == k for ls in labels.values() for l in ls) for k in ("OTHER", "OVERLAP")}
    if os.path.exists(TAGS) and json.load(open(TAGS)).get("source") != "diarize":
        os.replace(TAGS, "outputs/asr_tags.tag.json")
    json.dump({"source": "diarize", "first_person": "", "cast": cast_out, "labels": labels,
               "diarize": {"speakers_given": args.speakers or None, "total_speakers": args.total_speakers or None,
                           "link_threshold": args.link_threshold, "min_link_s": args.min_link_s, "overlap": args.overlap,
                           "local_to_global": {f"{ep}:{spk}": name for (ep, spk), name in glob.items()}},
               "stats": {"sentences": sum(len(v) for v in labels.values()), **counts}},
              open(TAGS, "w"), ensure_ascii=False, indent=1)
    pr.done("link", f"{len(cast_out)} speakers from {len(keys)} local speakers")
    pr.finish()
    print(f"{len(cast_out)} speakers across {len(MAN)} recordings: " + ", ".join(f"{c['name']} {c['minutes']} min ({len(c['episodes'])} rec)" for c in cast_out), flush=True)
    print(f"sentences: {counts['OVERLAP']} overlapped, {counts['OTHER']} unassigned; wrote {TAGS}", flush=True)


if __name__ == "__main__":
    main()
