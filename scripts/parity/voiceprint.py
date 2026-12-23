"""The voiceprints on the real model, plugin only: what the recognition plugin's worker makes (the "voiceprint" step,
embed_speaker/1), in the two cases the studio has. CAM++ in the studio's process, which it was compared with, is gone;
compare this run's vectors with the earlier parity runs (their plugin vectors) or with a later run of this script.

  clips      one item per clip (Scorer.emb: Add Voice, a designed voice's checks)
  sentences  one item per sentence of one recording with its start and end (pipeline/transcribe.py), sentences too
             short for a voiceprint (under transcribe.SHORTEST frames) left out as the studio leaves them out

    KAKAPO_WORKSPACE=/a/throwaway/workspace python scripts/parity/voiceprint.py clip1.wav clip2.wav ...
    KAKAPO_WORKSPACE=/a/throwaway/workspace python scripts/parity/voiceprint.py --episode ep_16k.wav --sentences outputs/ep_sentences.json
    [--out DIR]    write every vector to DIR/voiceprint.json
    [--tol 1e-4]   accepted for the earlier command lines (nothing is compared here)

The models are read from the studio's models folder (KAKAPO_MODELS). Nothing is written but the plugin pool's own
cache and log under the workspace's work/ (and --out). Prints, per vector, its length and first values; exits 1 when the
worker refused one, 2 when no plugin makes the step here.
"""
import argparse
import json
import os
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wavs", nargs="*")
    ap.add_argument("--episode", help="a 16 kHz mono recording, with --sentences")
    ap.add_argument("--sentences", help="its sentences: [{start, end, ...}] (an ingest _sentences.json)")
    ap.add_argument("--out", help="a folder for voiceprint.json (made if missing)")
    ap.add_argument("--tol", type=float, default=1e-4, help="ignored: nothing is compared")
    args = ap.parse_args(argv)
    if not args.wavs and not (args.episode and args.sentences):
        ap.error("give clips, or --episode and --sentences")

    import numpy as np

    from kakapo import config

    config.use_models_dir()
    from kakapo.services import steps
    from kakapo.speech_models import Unready, plugin_for, run_step

    rows = []  # (name, the worker's answer)
    try:
        p = plugin_for("voiceprint")
        if args.wavs:
            wavs = [os.path.abspath(w) for w in args.wavs]
            got = run_step("voiceprint", [{"key": str(i), "audio": w} for i, w in enumerate(wavs)], plugin_=p)
            rows += list(zip(wavs, got))
        if args.episode:
            import soundfile as sf

            from kakapo.pipeline import transcribe as tr

            wav = os.path.abspath(args.episode)
            n = tr.frames(sf.info(wav).frames)
            sents = [s for s in json.load(open(args.sentences, encoding="utf-8"))
                     if min(int(s["end"] * 100), n) - max(0, int(s["start"] * 100)) >= tr.SHORTEST]
            got = run_step("voiceprint", [{"key": str(i), "audio": wav, "start": max(0.0, float(s["start"])), "end": float(s["end"])}
                                          for i, s in enumerate(sents)], plugin_=p)
            print(f"{len(sents)} sentences of {wav}")
            rows += [(f"{s['start']:.2f}-{s['end']:.2f}", r) for s, r in zip(sents, got)]
    except Unready as ex:
        print(f"{ex} ({steps.why_not('voiceprint')})")
        return 2
    bad, out = 0, []
    for name, r in rows:
        if not r.get("ok"):
            print(f"REFUSED {name}: {r.get('error')}")
            out.append({"name": name, "error": r.get("error")})
            bad += 1
            continue
        v = np.asarray(r["vector"], np.float32)
        v = v if r.get("normalised") else v / (np.linalg.norm(v) + 1e-9)
        print(f"made    {name}: dim {len(v)}, first {np.round(v[:4], 6).tolist()}")
        out.append({"name": name, "vector": [float(x) for x in v]})
    settings = steps.pool().settings(p)
    print(f"{len(rows) - bad} of {len(rows)} made (worker settings {settings})")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "voiceprint.json"), "w", encoding="utf-8") as f:
            json.dump({"plugin": p.id, "settings": settings, "results": out}, f, ensure_ascii=False, default=str)
    steps.stop()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
