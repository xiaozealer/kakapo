"""Add a recording-quality score to every voice-bank clip (run after `bank` and `moods`).

quality = UTMOS22-strong predicted MOS (1-5) of the music-free clip. A zero-shot cloner copies the reference clip's recording
quality and delivery, so the studio prefers the cleanest clip among those typical of the voice (tts/base.py pick_ref).
Made by the "quality" step's plugin worker (speech_models.load_utmos: plugins/sarulab.utmos22-strong, PyTorch on the GPU;
726 clips: about 26 s, on the CPU about 80 s); when it cannot run here the step stops with the user's sentence.
Updates clone/bank/bank.json in place. Live progress: work/progress/bank-quality.json.
Usage: kakapo quality
"""
import argparse
import json
import time

import librosa
import numpy as np

from kakapo import config
from kakapo.progress import Progress
from kakapo.speech_models import Unready, load_utmos


def main(argv=None):
    config.enter_workspace()
    argparse.ArgumentParser(prog="kakapo quality", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    config.require({"clone/bank/bank.json": "kakapo bank"})
    bank = json.load(open("clone/bank/bank.json"))
    clips = [r for refs in bank.values() for r in refs]
    pr = Progress("bank-quality", "Voice bank: recording quality", f"{len(clips)} clips", [("score", len(clips) * 0.05)])
    pr.start("score")
    try:
        utmos, where = load_utmos()
    except Unready as ex:
        raise SystemExit(f"error: {ex}") from None
    print(f"UTMOS runs on {where}", flush=True)
    t0, audio = time.time(), 0.0
    for k, r in enumerate(clips):
        y, _ = librosa.load(r["audio"], sr=16000, mono=True)
        r["quality"] = round(utmos(y), 3)
        audio += r["dur"]
        if k % 50 == 0 or k + 1 == len(clips):
            el = time.time() - t0
            pr.update("score", (k + 1) / len(clips), el / (k + 1) * (len(clips) - k - 1), f"{k + 1}/{len(clips)} clips · RTFx {audio / el:.0f}")
    pr.done("score", f"{len(clips)} clips, RTFx {audio / (time.time() - t0):.0f}")
    pr.finish()
    json.dump(bank, open("clone/bank/bank.json", "w"), ensure_ascii=False, indent=1)
    for v, refs in bank.items():
        q = np.array([r["quality"] for r in refs])
        if not q.size:  # a voice none of whose clips passed the clip check: nothing to sum up (np.percentile fails on none)
            print(f"{v}: no clips", flush=True)
            continue
        print(f"{v}: {len(refs)} clips · quality median {np.median(q):.2f} · p10 {np.percentile(q, 10):.2f} · p90 {np.percentile(q, 90):.2f}", flush=True)
    print(f"updated clone/bank/bank.json · {len(clips)} clips ({audio / 60:.0f} min audio) in {time.time() - t0:.0f}s · RTFx {audio / (time.time() - t0):.0f}", flush=True)


if __name__ == "__main__":
    main()
