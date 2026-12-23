"""Voice design on the real model, plugin only: Breeze TTS 2's plugin worker (plugins/breezeblue.breeze-tts2, through
casting/design.py's Breeze) makes a voice's first take (design_voice/1) and one clip cloned from that take and its words
(speak/1); each take is heard by the studio's recogniser (asr.transcribe, untimed). The legacy worker it was compared
with is gone; compare this run's samples (their sha256) and words with an earlier run of this script, or with the
earlier parity runs' logs (the plugin's takes were identical to the legacy worker's).

For each take it prints the answer, the length, the sha256 of its samples and the words heard, and writes them to
OUT/design.json. Exits 1 when a take was not made, 2 when the plugin cannot make the takes here.

The workspace, the environments and the weights are the studio's (KAKAPO_WORKSPACE, KAKAPO_MODELS, ...), read
as the rest of the code reads them. Everything this writes goes under OUT (the takes, the pool's log and cache):
nothing is added to the workspace or the voice bank.

    python scripts/parity/design.py OUT [--lang en] [--description "..."] [--text "..."] [--seed 7]
                                        [--clone-text "..."] [--instruct "how the clip is said"] [--no-hear]
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def facts(path):
    """(sample rate, samples, sha256 of the sample bytes) of a WAV."""
    with wave.open(str(path)) as w:
        sr, n = w.getframerate(), w.getnframes()
        data = w.readframes(n)
    return sr, n, hashlib.sha256(data).hexdigest()


def main(argv=None):
    from kakapo.casting import design

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="a folder for everything this writes (made if missing)")
    ap.add_argument("--lang", choices=["en", "zh"], default="en")
    ap.add_argument("--description", help="who speaks (default: one man's voice in the language)")
    ap.add_argument("--text", help="the first take's words (default: the designer's anchor sentence)")
    ap.add_argument("--seed", type=int, default=design.SEED)
    ap.add_argument("--clone-text", help="the cloned clip's words (default: the designer's first calm sentence)")
    ap.add_argument("--instruct", default=None, help="how the cloned clip is said (default: none, a calm clip)")
    ap.add_argument("--no-hear", action="store_true", help="the audio only: no take's words are heard")
    a = ap.parse_args(argv)
    out = Path(a.out).resolve()
    for sub in ("plugin", "tmp", "work"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    was = os.environ.get("TMPDIR"), tempfile.tempdir
    os.environ["TMPDIR"] = tempfile.tempdir = str(out / "tmp")
    try:
        return run(a, out)
    finally:  # as it was, for a caller in the same process
        if was[0] is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = was[0]
        tempfile.tempdir = was[1]


def run(a, out):
    from kakapo.casting import design

    desc =a.description or {"en": "A middle-aged man's voice: low-pitched, warm, unhurried pace.", "zh": "一位中年男性的声音，音调偏低，嗓音温和，语速中等。"}[a.lang]
    text = a.text or design.ANCHOR_TEXT[a.lang]
    clone_text = a.clone_text or design.FALLBACK[a.lang][0]
    style = design.NEUTRAL[a.lang]

    from kakapo.runtime.pool import Pool
    from kakapo.services import steps
    from kakapo.speech_models import Unready

    pool = Pool(workspace=out / "work")  # its log, settings and cache under OUT; the weights and environment are the studio's
    steps.use(pool=pool)
    hear = not a.no_hear
    answers = {}
    breeze = design.Breeze()
    try:
        anchor = out / "plugin" / "anchor.wav"
        answers["anchor"] = {**breeze.take(text, str(anchor), description=desc, instruct=style, seed=a.seed, lang=a.lang, hear=hear), "path": str(anchor)}
        if anchor.exists():
            clip = out / "plugin" / "clone.wav"
            answers["clone"] = {**breeze.take(clone_text, str(clip), instruct=a.instruct, ref=str(anchor), ref_text=text, seed=a.seed, lang=a.lang, hear=hear),
                                "path": str(clip)}
    except Unready as ex:
        print(f"{ex} ({steps.why_not('design')})", file=sys.stderr)
        return 2
    finally:
        breeze.close()
        pool.stop_all()

    print(f"description: {desc}\nwords: {text}\nseed: {a.seed}\nclone: {clone_text}" + (f" ({a.instruct})" if a.instruct else ""))
    made = True
    for name in ("anchor", "clone"):
        r = answers.get(name)
        if r is None or not r.get("ok"):
            made = False
            print(f"{name} take: none ({(r or {}).get('error') or ('ran on past its words' if (r or {}).get('runaway') else 'not asked: no anchor')})")
            continue
        sr, n, sha = facts(r["path"])
        r.update(sample_rate=sr, samples=n, sha256=sha)
        print(f"{name} take: {n} samples at {sr} Hz ({n / sr:.3f} s), sha256 {sha}\n  heard: {r.get('heard')!r}")
    with open(out / "design.json", "w", encoding="utf-8") as f:
        json.dump({"description": desc, "text": text, "seed": a.seed, "clone_text": clone_text, "instruct": a.instruct, "takes": answers},
                  f, ensure_ascii=False, indent=1)
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
