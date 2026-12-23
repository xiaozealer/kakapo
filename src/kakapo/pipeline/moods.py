"""Mood labels for the voice bank, relative to each voice's own usual delivery.

The mood model (MERaLiON-SER through its plugin's worker, kakapo/emotion.py; emotion2vec+ large before 2026-12-02) can rate a storyteller's
dramatic delivery as "angry" for most of the narration, so the absolute top label says little about how one clip differs
from another of the same voice. Here every clip keeps its full score vector; per voice each mood score is standardised
(z = (score - voice mean) / voice std) and a clip is labelled with the mood whose z is highest when it exceeds --z
(default 1.0: clearly above how this voice usually sounds); otherwise "neutral" (= the voice's usual delivery). Scores
are near 0/1, so a fixed margin over the mean mislabels most clips of a voice whose average is already high; the
per-voice spread handles that.
Updates clone/bank/bank.json in place (emotion = relative mood, emotion_abs = the model's own top label, emotion_scores,
emotion_model). Usage: kakapo moods [--z 1.0] [--from_scores]   (--from_scores: reuse saved scores, no model)
"""
import argparse
import json
from collections import Counter

import numpy as np

from kakapo import config

EMOS = ["neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]  # the moods scored (kakapo/emotion.py LABELS)
USE = ["angry", "happy", "sad", "surprised", "fearful", "disgusted"]  # the moods a clip can be labelled with
Z = 1.0


def relative_moods(refs, z=Z):
    """Label one voice's clips by how they differ from its usual delivery: per emotion the clip's score is standardised
    against the voice's clips, and the clip takes the emotion whose z is highest when it is above `z`, else "neutral".
    Every clip needs "emotion_scores" ({emotion: score}). Sets emotion and emotion_score (that z) in place."""
    if not refs:
        return refs
    S = np.round(np.array([[r["emotion_scores"].get(e, 0.0) for e in EMOS] for r in refs]), 3)  # the saved precision
    mean, std = S.mean(0), S.std(0) + 1e-3
    for r, s in zip(refs, S):
        zs = {e: (s[EMOS.index(e)] - mean[EMOS.index(e)]) / std[EMOS.index(e)] for e in USE}
        best = max(zs, key=zs.get)
        r["emotion"] = best if zs[best] > z else "neutral"
        r["emotion_score"] = round(float(zs[best]), 2)
    return refs


def main(argv=None):
    config.enter_workspace()
    ap = argparse.ArgumentParser(prog="kakapo moods", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--z", type=float, default=Z, help="how many standard deviations above the voice's mean a mood must be")
    ap.add_argument("--from_scores", action="store_true", help="reuse the saved scores (no model run)")
    args = ap.parse_args(argv)
    config.require({"clone/bank/bank.json": "kakapo bank"})
    bank = json.load(open("clone/bank/bank.json"))
    model = None
    if not args.from_scores:
        from kakapo.emotion import NAME, scorer

        model = scorer()  # the "emotion" step's plugin worker
    for v, refs in bank.items():
        if model is not None:
            from kakapo.services import steps

            try:
                got = model.scores([r["audio"] for r in refs])
            except steps.Unavailable as ex:  # no plugin scores moods here: the sentence says what to do
                raise SystemExit(f"error: {ex}") from None
            for r, s in zip(refs, got):
                r["emotion_scores"], r["emotion_abs"], r["emotion_model"] = s, max(s, key=s.get), NAME
        relative_moods(refs, args.z)
        print(f"{v:8} {len(refs):3} clips  relative moods {dict(Counter(r['emotion'] for r in refs).most_common())}", flush=True)
    json.dump(bank, open("clone/bank/bank.json", "w"), ensure_ascii=False, indent=1)
    print("updated clone/bank/bank.json", flush=True)


if __name__ == "__main__":
    main()
