"""A stand-in for `kakapo addvoice` (pipeline/addvoice.py) that follows the same protocol without any model: progress
lines `@@ {json}` on stdout, the clips saved through VoiceBank.add_custom_clips, `error: ...` and exit code 2 on bad input.

Every uploaded file becomes one clip as it is. A name starting with "slow" takes about 2 s; "bad" fails like an upload
without speech.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time

import soundfile as sf

from kakapo.pipeline.addvoice import voice_card
from kakapo.tts.base import VoiceBank


def emit(**msg):
    print("@@ " + json.dumps(msg, ensure_ascii=False), flush=True)


ap = argparse.ArgumentParser()
ap.add_argument("files", nargs="+")
ap.add_argument("--name", required=True)
ap.add_argument("--clean", action="store_true")
ap.add_argument("--gender")
ap.add_argument("--age")
ap.add_argument("--about", default="")
ap.add_argument("--spans")  # one speaker's stretches of a recording with several speakers
args = ap.parse_args()
emit(stage="remove music" if args.clean else "decode", frac=0.1, msg=f"{len(args.files)} file(s)")
print("some library chatter", flush=True)
if args.name.startswith("slow"):
    time.sleep(2)
if args.name.startswith("bad"):
    print("error: no usable clip: every stretch of speech was under 3 s", file=sys.stderr, flush=True)
    sys.exit(2)
bank = VoiceBank()
os.makedirs(bank.voice_dir(args.name), exist_ok=True)
refs = []
for f in args.files:
    cid = "custom_" + hashlib.sha1(f"{args.name}|{os.path.basename(f)}|{args.spans and open(args.spans).read()}".encode()).hexdigest()[:12]
    path = os.path.join(bank.voice_dir(args.name), cid + ".wav")
    shutil.copyfile(f, path)
    refs.append({"id": cid, "audio": path, "text": "上传的一句话。", "dur": round(sf.info(path).duration, 2), "emotion": "neutral",
                 "own_sim": 0.9, "quality": 3.0, "rate": 4.0, "f0": 150.0, "loud": -20.0, "src": os.path.basename(f)})
card = voice_card(refs, bank.bank, args.gender, args.age, args.about) if args.gender and args.name not in bank.built_voices else None
bank.add_custom_clips(args.name, refs, card)
emit(done=True, voice=args.name, clips=len(refs), total=len(bank.custom_voices[args.name]),
     dropped={"short": 0, "long": 0, "other_speaker": 0}, secs=0.1, card=card is not None, clean=args.clean, chosen=None)
