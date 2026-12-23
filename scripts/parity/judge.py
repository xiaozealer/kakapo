"""The line check's recogniser on the real model, plugin only: what the recognition plugin's worker hears (the "judge"
step: transcribe/1, times = false), as the studio's line check takes it (speech_models.Scorer.transcribe: the model's
own text, spaces taken out). The direct call it was compared with is gone; compare this run's output with the earlier
parity runs' logs (the "plugin" column).

    KAKAPO_WORKSPACE=/a/throwaway/workspace python scripts/parity/judge.py line1.wav line2.wav ...
    [--said "the line's text" ...]   (one per wav: also the verdict, cer / extra, as the studio computes it)
    [--out DIR]                      (also write the results to DIR/judge.json)
    [--device cpu]                   (accepted for the earlier command lines; the worker chooses its own device)

The models are read from the studio's models folder (KAKAPO_MODELS, as everywhere). Nothing is written but the
plugin pool's own cache and log under the workspace's work/ (and --out). Prints one line per file; exits 1 when the
worker failed on a file, 2 when no plugin makes the step here.
"""
import argparse
import json
import os
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wavs", nargs="+")
    ap.add_argument("--said", action="append", default=[], help="the text each line should say, in the order of the wavs")
    ap.add_argument("--out", help="a folder for judge.json (made if missing)")
    ap.add_argument("--device", help="ignored: the plugin's worker runs on its own device")
    args = ap.parse_args(argv)
    if args.said and len(args.said) != len(args.wavs):
        ap.error("give one --said per wav, or none")

    from kakapo import config

    config.use_models_dir()
    from kakapo.services import steps
    from kakapo.speech_models import Unready, extra_heard, plugin_for, run_step, sound_error_rate

    try:
        p = plugin_for("judge")
        wavs = [os.path.abspath(w) for w in args.wavs]
        got = run_step("judge", [{"key": str(i), "audio": w, "lang": "zh", "times": False} for i, w in enumerate(wavs)], plugin_=p)
    except Unready as ex:
        print(f"{ex} ({steps.why_not('judge')})")
        return 2
    failed, rows = 0, []
    for i, (w, r) in enumerate(zip(wavs, got)):
        if not r.get("ok"):
            print(f"FAILED  {w}: {r.get('error')}")
            rows.append({"wav": w, "error": r.get("error")})
            failed += 1
            continue
        heard = r["text"].replace(" ", "")  # what Scorer.transcribe returns
        row = {"wav": w, "raw": r["text"], "heard": heard}
        line = f"{w}: plugin {heard!r}"
        if args.said:
            said = args.said[i]
            row.update(said=said, cer=round(sound_error_rate(said, heard), 3), extra=extra_heard(said, heard))
            line += f"  verdict (cer, extra) {(row['cer'], row['extra'])}"
        print("heard   " + line)
        rows.append(row)
    settings = steps.pool().settings(p)
    print(f"{len(wavs) - failed} of {len(wavs)} heard (worker settings {settings})")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "judge.json"), "w", encoding="utf-8") as f:
            json.dump({"plugin": p.id, "settings": settings, "results": rows}, f, ensure_ascii=False, indent=1, default=str)
    steps.stop()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
