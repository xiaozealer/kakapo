"""Render chosen lines of a saved line list with the speech model in use (its plugin).

Optionally with a director file (`kakapo direct`): per line a delivery clip that the line's mood and pace are copied from.
Writes deliverables/<name><tag>.mp3 (lines joined with the studio's pauses, 1.5 s between separate passages) and
deliverables/<name><tag>_lines.json (per line: file, speaker clip, delivery clip, the director's sheet) for `kakapo compare`.
Usage: kakapo render deliverables/chapter_lines.json --pick 22-28,55-59 --name chapter --tag _baseline
       kakapo render deliverables/chapter_lines.json --pick 22-28,55-59 --name chapter --director deliverables/chapter_director.json --tag _directed
"""
import argparse
import json
import os
import subprocess
import time

import numpy as np
import soundfile as sf

from kakapo import config, marking
from kakapo.progress import Progress

PASSAGE_GAP = 1.5  # seconds of silence between two passages that are not consecutive in the text


def parse_pick(pick, n_lines):
    """'22-28,55' -> [[22..28], [55]] (1-based, one list per passage); '' -> every line as one passage."""
    groups = [list(range(int(a), int(b or a) + 1)) for a, _, b in (g.partition("-") for g in pick.split(",") if g)]
    return groups or [list(range(1, n_lines + 1))]


def make_engine():
    """The speech engine a render uses (one place to change or replace it)."""
    from kakapo.tts.engine import SpeechEngine

    return SpeechEngine(start=False)  # the model loads on the first line that is not already in the cache


def render(L, nums, sheets, name, tag="", alpha=None, on_line=None, eng=None):
    """Generate the lines `nums` (1-based) of the line list L and join them. sheets: director output ({} = undirected):
    a clip to copy each line's delivery from (mode "clips"), words and a sound (mode "words"), or a mood by name.
    Returns {mp3, lines_json, lines, audio_s, secs}. on_line(k, n, message) is called after every line. eng: the speech
    engine to use (default: make_engine()); it is closed at the end."""
    eng = eng or make_engine()
    t0, audio, out = time.time(), 0.0, []
    try:
        # lines per request: four times the slots of the token loop, so that a line that ends has another to hand its slot to
        # (15 lines in one request: 3.9x real time against 2.6x one by one, the same samples)
        group = 4 * config.gpt_batch() if hasattr(eng, "synth_many") and config.gpt_batch() > 1 else 1
        results = {}
        for k, n in enumerate(nums):
            line = L[n - 1]
            sh = sheets.get(str(n), {})
            if k not in results:  # the next lines together: in the speech model their token loops share steps (same audio, less time)
                items = []
                for m in nums[k:k + group]:
                    mood = None if L[m - 1].get("mood") in (None, "", "auto") else L[m - 1]["mood"]
                    s_ = sheets.get(str(m), {})
                    # directed: timbre always from the voice's standing clip, delivery from the director's clip; otherwise the mood pick
                    # in mode "words" the director's words and sound; a line it left plain keeps its mood
                    worded = {"instruct": s_.get("words") or None, "sound": s_.get("sound") or "none"} if "words" in s_ else {}
                    if "mood" in s_:
                        worded = {"emotion2": s_.get("mood2"), "mood_mix": s_.get("mood_mix") or 0.0, "mood_strength": s_.get("mood_strength"), "sound": s_.get("sound") or "none"}
                        mood = None if s_["mood"] == "auto" else s_["mood"]
                    items.append(dict(text=L[m - 1]["text"], voice=L[m - 1]["voice"], emotion=None if s_ and "mood" not in s_ and not (worded and not worded["instruct"]) else mood,
                                      delivery_id=s_.get("delivery_id"), delivery_alpha=alpha, **worded))
                got = eng.synth_many(items) if group > 1 else [eng.synth(**items[0])]
                results.update(zip(range(k, k + len(got)), got))
            r = results[k]
            audio += r["dur"]
            el = time.time() - t0
            out.append(dict(line, n=n, file=r["path"], ref=r["ref"]["id"], delivery=(r["delivery"] or {}).get("id"), sheet=sh.get("sheet"), dur=round(r["dur"], 2)))
            msg = f"line {k + 1}/{len(nums)} (#{n} {line['voice']}) · {r['dur']:.1f} s audio in {r['secs']:.0f} s · RTFx {audio / max(el, 1e-6):.2f}"
            print(msg, flush=True)
            if on_line:
                on_line(k + 1, len(nums), msg)
    finally:
        eng.close()  # the model's process never outlives the render
    secs = time.time() - t0

    sr = sf.info(out[0]["file"]).samplerate
    lst = os.path.join(eng.cache, f"render_lines_{name}{tag}.txt")
    with open(lst, "w") as f:
        for i, o in enumerate(out):
            f.write(f"file '{o['file']}'\n")
            if i + 1 < len(out):
                nxt = out[i + 1]
                gap = PASSAGE_GAP if nxt["n"] != o["n"] + 1 else eng.pace["gap_same"] if nxt["voice"] == o["voice"] else eng.pace["gap_change"]
                g = os.path.join(eng.cache, f"gap_{int(gap * 1000)}_{sr // 1000}k.wav")
                if not os.path.exists(g):
                    sf.write(g, np.zeros(int(sr * gap), dtype=np.int16), sr)
                f.write(f"file '{g}'\n")
    os.makedirs("deliverables", exist_ok=True)
    mp3, lines_json = f"deliverables/{name}{tag}.mp3", f"deliverables/{name}{tag}_lines.json"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-ac", "1", "-b:a", "128k",
                    *marking.ffmpeg_args(marking.of_files([o["file"] for o in out])), mp3], check=True)  # with the AI mark (marking.py)
    with open(lines_json, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return {"mp3": mp3, "lines_json": lines_json, "lines": len(out), "audio_s": audio, "secs": secs}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo render", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lines", help="line list: [{label, voice, text, mood}]")
    ap.add_argument("--pick", default="", help="1-based line ranges, e.g. 22-28,55-59 (default: all)")
    ap.add_argument("--director", default="", help="`kakapo direct` output: {line number: {delivery_id, ...}}")
    ap.add_argument("--alpha", type=float, default=None, help="how much of the delivery clip's delivery to use (1 = all; default: the engine's)")
    ap.add_argument("--name", default="lines")
    ap.add_argument("--tag", default="")
    args = ap.parse_args(argv)
    config.enter_workspace()
    config.require({args.lines: "the studio's split, `kakapo speak`, or your own line list", "clone/bank/bank.json": "kakapo bank"})
    with open(args.lines) as f:
        L = json.load(f)
    nums = [n for g in parse_pick(args.pick, len(L)) for n in g]
    sheets = {}
    if args.director:
        with open(args.director) as f:
            sheets = json.load(f)
    chars = sum(len(L[n - 1]["text"]) for n in nums)
    pr = Progress("render-lines", f"IndexTTS-2.5 render {args.name}{args.tag}", f"{len(nums)} lines · {chars} chars" + (" · directed" if sheets else ""),
                  [("render", 70 + chars / 4.0 / 0.6)])
    pr.start("render")
    t0 = time.time()
    res = render(L, nums, sheets, args.name, args.tag, args.alpha,
                 on_line=lambda k, n, msg: pr.update("render", k / n, (time.time() - t0) / k * (n - k), msg))
    pr.done("render", f"{res['audio_s'] / 60:.1f} min audio, RTFx {res['audio_s'] / max(res['secs'], 1e-6):.2f}")
    pr.finish()
    print(f"{res['lines']} lines, {res['audio_s'] / 60:.1f} min audio in {res['secs'] / 60:.1f} min (RTFx {res['audio_s'] / max(res['secs'], 1e-6):.2f}) -> {res['mp3']}\nRENDER DONE", flush=True)


if __name__ == "__main__":
    main()
