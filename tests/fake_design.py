"""A stand-in for `kakapo design --spec` (casting/design.py) that follows the same protocol without any model:
progress lines `@@ {json}` on stdout, each voice saved through VoiceBank.add_custom_clips with a designed card, and the
last line {done, voices}. A description containing "fail" gives that voice an error instead.
"""
import argparse
import json
import os

import numpy as np
import soundfile as sf

from kakapo.tts.base import VoiceBank


def emit(**msg):
    print("@@ " + json.dumps(msg, ensure_ascii=False), flush=True)


ap = argparse.ArgumentParser()
ap.add_argument("--spec", required=True)
args = ap.parse_args()
specs = json.load(open(args.spec))
bank, out = VoiceBank(), []
for k, spec in enumerate(specs):
    if spec.get("moods_for"):  # mood clips for a voice of the bank: one happy clip
        v = spec["moods_for"]
        emit(stage=f"mood clips of {v}", frac=round(k / len(specs), 3), msg="happy clip 1 of 3")
        if v not in bank.bank:
            out.append({"moods_for": v, "error": f"no voice {v!r} in the bank"})
            continue
        os.makedirs(bank.voice_dir(v), exist_ok=True)
        path = os.path.join(bank.voice_dir(v), "made_happy.wav")
        sf.write(path, 0.1 * np.sin(np.arange(6 * 16000) * 0.05), 16000)
        bank.add_custom_clips(v, [{"id": "made_happy", "audio": path, "text": "今天真好。", "dur": 6.0, "emotion": "happy", "made": "breeze-tts-2", "own_sim": 0.8}])
        out.append({"moods_for": v, "clips": 1, "moods": {"happy": 1}, "kept_own": {}})
        continue
    name = spec.get("name") or spec["character"]
    emit(stage=f"designing {name}", frac=round(k / len(specs), 3), msg=spec["description"])
    emit(stage=f"designing {name}", frac=0.0, msg="take 1", voice=name, now={"kind": "anchor", "i": 1, "n": 3, "text": "早上很安静。"})
    emit(stage=f"designing {name}", frac=0.2, msg="take 1", voice=name, take={"kind": "anchor", "i": 1, "kept": True, "why": "", "f0": 130.0})
    emit(stage=f"designing {name}", frac=0.3, msg="calm clips", voice=name, plan={"calm": 6})
    if "fail" in spec["description"]:
        out.append({"character": spec["character"], "error": "Breeze TTS 2 made no usable take"})
        continue
    if name in bank.custom_voices:
        bank.remove_custom_voice(name)
    os.makedirs(bank.voice_dir(name), exist_ok=True)
    path = os.path.join(bank.voice_dir(name), "designed_anchor.wav")
    sf.write(path, 0.1 * np.sin(np.arange(6 * 16000) * 0.05), 16000)
    ref = {"id": "designed_anchor", "audio": path, "text": "早上很安静。", "dur": 6.0, "emotion": "neutral", "own_sim": 1.0, "quality": 2.0}
    prof = spec.get("profile") or {}
    card = {"profile": {"gender": prof.get("gender", "不明"), "age": prof.get("age", "不明"), "identity": "", "personality": [], "speech": ""}, "sound": {},
            "designed": {"model": "breeze-tts-2", "description": spec["description"], "seed": 7, "anchor": "designed_anchor", "book": spec.get("book"),
                         "title": spec.get("title"), "character": spec["character"], "extra": spec.get("extra"), "flag": [], "lang": spec["lang"]}}
    bank.add_custom_clips(name, [ref], card)
    bank.set_standing(name, "designed_anchor")
    out.append({"character": spec["character"], "voice": name, "clips": 1, "moods": {}, "flag": [], "description": spec["description"]})
emit(done=True, voices=out)
