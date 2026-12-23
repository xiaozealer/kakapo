"""A stand-in for `kakapo speakers` (pipeline/speakers.py) that follows the same protocol without any model: it
"finds" two speakers in the first uploaded file (each half of it) and writes conversation.wav, the samples and
speakers.json. A file named "alone..." has no speaker with enough speech (exit code 2), as a real run reports it.
"""
import argparse
import json
import os
import shutil
import sys

import soundfile as sf

ap = argparse.ArgumentParser()
ap.add_argument("files", nargs="+")
ap.add_argument("--out", required=True)
ap.add_argument("--speakers", type=int, default=0)
args = ap.parse_args()
print("@@ " + json.dumps({"stage": "find the speakers", "frac": 0.2, "msg": f"{len(args.files)} file(s)"}), flush=True)
if os.path.basename(args.files[0]).startswith("alone"):
    print("error: no speaker has 10 s of speech of their own (1 voice(s) heard)", file=sys.stderr, flush=True)
    sys.exit(2)
os.makedirs(args.out, exist_ok=True)
audio = os.path.join(args.out, "conversation.wav")
shutil.copyfile(args.files[0], audio)
dur = sf.info(audio).duration
found = []
for n, (a, b) in enumerate([(0.0, dur / 2), (dur / 2, dur)][:args.speakers or 2], 1):
    sample = os.path.join(args.out, f"speaker_{n:02d}.wav")
    shutil.copyfile(audio, sample)
    found.append({"id": f"S{n:02d}", "seconds": round(b - a, 1), "spans": [[round(a, 3), round(b, 3)]], "sample": sample})
result = {"audio": audio, "seconds": round(dur, 1), "heard": len(found), "speakers": found}
with open(os.path.join(args.out, "speakers.json"), "w") as f:
    json.dump(result, f)
print("@@ " + json.dumps({"done": True, "secs": 0.1, **result}), flush=True)
