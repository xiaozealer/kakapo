"""The quality score on the real model, plugin only: UTMOS22 through its plugin's worker (the "quality" step,
score_quality/1), as the studio scores clips (speech_models.load_utmos). The direct call it was compared with is gone;
compare this run's scores with the earlier parity runs' logs (the "plugin" column).

    .venv/bin/python scripts/parity/quality.py --out /tmp/parity-quality clip1.wav clip2.wav ...

Each clip is read as speech_models.Scorer reads it (16 kHz mono) and scored by the worker. Prints each score and writes
them to OUT/quality.json. Exit status: 0 when every clip was scored, 1 when one was not, 2 when no plugin makes the step
here or its worker could not start (it says why). --tolerance is accepted for the earlier command lines (nothing is
compared here).

The workspace and the models folder are the studio's (KAKAPO_WORKSPACE, KAKAPO_MODELS; the model's code and
checkpoint are torch.hub's, under <models>/torch). Nothing is written but OUT/quality.json and the hand-over WAV of each
clip, in OUT, removed after the clip.
"""
import argparse
import json
import os
import sys
import tempfile


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wavs", nargs="+", help="recordings of speech, any rate and channels")
    ap.add_argument("--out", required=True, help="a folder for quality.json and the hand-over files (made if missing)")
    ap.add_argument("--tolerance", type=float, default=1e-4, help="ignored: nothing is compared")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    was, tempfile.tempdir = tempfile.tempdir, os.path.abspath(a.out)  # PluginUTMOS writes each clip here for the worker
    try:
        return run(a)
    finally:
        tempfile.tempdir = was


def run(a):
    from kakapo import config

    config.use_models_dir()  # TORCH_HOME: the hub cache the worker reads
    from kakapo import speech_models
    from kakapo.services import steps

    rows, failed = [], 0
    try:
        utmos, where = speech_models.load_utmos()
        print(f"plugin: {utmos.plugin.id} ({utmos.plugin.folder}), {where}", flush=True)
        for wav in a.wavs:
            try:
                s = utmos(speech_models.Scorer._load(wav))
            except speech_models.Unready:
                raise
            except RuntimeError as ex:
                print(f"{wav}\tFAILED {ex}", flush=True)
                rows.append({"wav": wav, "error": str(ex)})
                failed += 1
                continue
            print(f"{wav}\tplugin {s:.6f}", flush=True)
            rows.append({"wav": wav, "score": s})
    except speech_models.Unready as ex:
        print(f"{ex} ({steps.why_not('quality')}): nothing scored", flush=True)
        return 2
    finally:
        steps.stop()
    with open(os.path.join(a.out, "quality.json"), "w", encoding="utf-8") as f:
        json.dump({"results": rows}, f, ensure_ascii=False, indent=1)
    print(f"{len(a.wavs) - failed} of {len(a.wavs)} clips scored", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
