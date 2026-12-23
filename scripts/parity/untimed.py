"""Untimed text by Qwen3-ASR on the real model, plugin only: what the Qwen3-ASR plugin's worker answers (the "asr" step:
transcribe/1, times = false), as the studio takes it for the voice bank's clips and designed takes (asr.transcribe). The
child process it was compared with is gone; compare this run's output with the earlier parity runs' logs (the "plugin"
column).

    KAKAPO_WORKSPACE=/a/throwaway/workspace python scripts/parity/untimed.py clip1.wav clip2.wav ... [--out DIR]

The models are read from the studio's models folder (KAKAPO_MODELS). Nothing is written but the plugin pool's own
cache and log under the workspace's work/ (and DIR/untimed.json with --out). Prints one line per file; exits 1 when the
worker failed on a file, 2 when no plugin makes untimed text here.
"""
import argparse
import json
import os
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wavs", nargs="+")
    ap.add_argument("--out", help="a folder for untimed.json (made if missing)")
    args = ap.parse_args(argv)

    from kakapo import asr, config

    config.use_models_dir()
    from kakapo.services import steps
    from kakapo.speech_models import Unready

    wavs = [os.path.abspath(w) for w in args.wavs]
    try:
        got = asr.transcribe(wavs, timed=False)
    except Unready as ex:
        print(f"{ex} ({steps.why_not('asr', asr.needs(False))})")
        return 2
    failed = 0
    for w in wavs:
        r = got.get(w) or {"error": "no answer"}
        if "error" in r:
            failed += 1
        print(f"{'FAILED ' if 'error' in r else 'heard  '} {w}: plugin {r.get('lang')} {r.get('text', r.get('error'))!r}")
    print(f"{len(wavs) - failed} of {len(wavs)} heard")
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "untimed.json"), "w", encoding="utf-8") as f:
            json.dump({"results": [got.get(w) or {"path": w, "error": "no answer"} for w in wavs]}, f, ensure_ascii=False, indent=1)
    steps.stop()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
