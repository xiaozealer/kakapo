"""A stand-in for `kakapo buildbank` (pipeline/buildbank.py) that follows the same protocol without any model:
it prepares the same scratch folder, then makes a bank with one voice per recording. A name starting with "slow" takes
about 3 s (so it can be stopped); one starting with "bad" fails after the first step, leaving the build unfinished.
"""
import argparse
import json
import os
import shutil
import sys
import time

from kakapo import config
from kakapo.pipeline import buildbank
from kakapo.tts import banks

ap = argparse.ArgumentParser()
ap.add_argument("files", nargs="*")
ap.add_argument("--name", required=True)
args = ap.parse_args()
root = str(config.workspace())
files = []
for f in args.files:
    files += [os.path.join(f, x) for x in sorted(os.listdir(f))] if os.path.isdir(f) else [f]
try:
    ws, audio = buildbank.prepare(root, args.name, files)
except ValueError as ex:
    print(f"error: {ex}", file=sys.stderr, flush=True)
    sys.exit(2)
print("@@ " + json.dumps({"stage": "speech recognition", "frac": 0.02, "msg": f"{len(audio)} recording(s)"}), flush=True)
if args.name.startswith("slow"):
    for _ in range(30):
        time.sleep(0.1)
if args.name.startswith("bad"):
    print("error: finding the characters (LLM): tag stopped with exit code 1", file=sys.stderr, flush=True)
    sys.exit(2)
voices = {}
for k, src in enumerate(audio, 1):
    path = os.path.join(ws, "work", f"clip{k}.wav")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    shutil.copyfile(src, path)
    voices["NARRATOR" if k == 1 else f"角色{k}"] = [{"id": f"c{k}", "audio": path, "text": "一句话。", "dur": 6.0, "emotion": "neutral", "own_sim": 0.9, "quality": 3.0}]
os.makedirs(os.path.join(ws, "clone/bank"), exist_ok=True)
with open(os.path.join(ws, "clone/bank/bank.json"), "w") as f:
    json.dump(voices, f, ensure_ascii=False)
made = banks.from_workspace(root, ws, args.name)
shutil.rmtree(ws, ignore_errors=True)
print("@@ " + json.dumps({"done": True, "bank": args.name, **made, "secs": 0.1, "warnings": []}), flush=True)
