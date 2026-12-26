"""Speak a whole text file in the voices of the bank, with no manual step: split into lines (speakers, moods), cast the
characters that have no voice, direct every line, generate, and join into one MP3.

The LLM steps run first and the LLM is unloaded before the speech model loads, so the two never hold memory together.
Writes deliverables/<name>_lines.json (the line list, editable), deliverables/<name>_director.json (the direction per
line), deliverables/<name>.mp3 and deliverables/<name>_spoken_lines.json (per line: audio file, clips used).
A second run reuses the saved line list and direction (pass --fresh to redo them) and the cached audio.
Usage: kakapo speak chapter.txt --name chapter
"""
import argparse
import json
import os
import time

from kakapo import config, director, llm, script
from kakapo.progress import Progress
from kakapo.tools import render_lines
from kakapo.tts.base import VoiceBank


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo speak", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("text", help="plain text file (UTF-8); dialogue in “ ” quotes is given to characters")
    ap.add_argument("--name", default=None, help="output name (default: the text file's name)")
    ap.add_argument("--passage", type=int, default=8, help="lines directed per LLM call")
    ap.add_argument("--no_direct", action="store_true", help="skip the director: every line uses its voice's standing clip (or its mood clip)")
    ap.add_argument("--fresh", action="store_true", help="ignore a saved line list and direction for this name")
    args = ap.parse_args(argv)
    text_path = os.path.abspath(args.text)
    config.enter_workspace()
    config.require({text_path: "you"})
    name = args.name or os.path.splitext(os.path.basename(text_path))[0]
    os.makedirs("deliverables", exist_ok=True)
    lines_path, sheets_path = f"deliverables/{name}_lines.json", f"deliverables/{name}_director.json"
    with open(text_path, encoding="utf-8") as f:
        text = f.read()
    bank = VoiceBank()
    if not bank.bank:
        raise SystemExit(f"the voice bank {bank.bank_name!r} has no voices: build one from an audiobook (kakapo bank), add voices in the "
                         "studio, or choose another bank (KAKAPO_BANK)")
    say = lambda m: print(m, flush=True)
    n_guess = max(1, len(text) // 35)
    stages = [("split and cast", 60 + n_guess * 1.5), ("direct", 0 if args.no_direct else n_guess * 14), ("render", 70 + len(text) / 4.0 / 0.6)]
    pr = Progress("speak", f"Speak {name}", f"{len(text)} characters", stages)
    t_all = time.time()

    # ---- 1. lines, speakers, casting (LLM)
    pr.start("split and cast")
    lines = None if args.fresh else script.read_json(lines_path, None)
    if lines is None:
        llm.ensure()
        alias = bank.aliases()
        lines, method = script.split_text(text, bank.bank, use_llm=True, alias=alias, log=say, narrator=bank.narrator())
        cast_info, unknown = script.cast_unknown(lines, bank.bank, bank.card_files(), bank.cast_map, use_llm=method == "llm", log=say, narrator=bank.narrator())
        with open(lines_path, "w") as f:
            json.dump(lines, f, ensure_ascii=False, indent=1)
        for c, m in cast_info.items():
            say(f"cast: {c} -> {m['voice']}" + (f" ({m['note']})" if m.get("note") else ""))
        if unknown:
            say(f"no voice found for {'、'.join(unknown)}: the narration voice is used")
        if method != "llm":
            say("the LLM was not available: lines were split by rules and every quote is spoken by the narration voice")
    voices = sorted({l["voice"] for l in lines})
    pr.done("split and cast", f"{len(lines)} lines · voices {', '.join(voices)}")
    say(f"{len(lines)} lines -> {lines_path}")

    # ---- 2. direction (LLM): in words, by a clip to copy or by a mood, as the speech model takes it; none for a model with no such control
    pr.start("direct")
    eng = render_lines.make_engine()
    facts = eng.speech.facts()  # what the speech model's manifest says it takes (services/speak.facts)
    mode = facts["direct"]
    sheets = {}
    if mode and not args.no_direct:
        sheets = {} if args.fresh else script.read_json(sheets_path, {})
        todo = [n for n in range(1, len(lines) + 1) if str(n) not in sheets]
        if todo:
            llm.ensure()
            groups = [todo[i:i + args.passage] for i in range(0, len(todo), args.passage)]
            t0 = time.time()
            story = director.summarize(lines, log=say)  # the whole text, read once, as context for every passage
            for gi, g in enumerate(groups):  # saved after every passage, so an interrupted run resumes where it stopped
                sheets.update(director.direct(lines, [g], bank.bank, log=say, story=story, mode=mode,
                                              sounds=None if mode == "clips" else director.sounds_for(facts["sounds"]), facts=facts))
                with open(sheets_path, "w") as f:
                    json.dump(sheets, f, ensure_ascii=False, indent=1)
                done = sum(len(x) for x in groups[:gi + 1])
                pr.update("direct", done / len(todo), (time.time() - t0) / done * (len(todo) - done), f"{done}/{len(todo)} lines")
    pr.done("direct", f"{len(sheets)} lines directed" if sheets else "skipped")
    if llm.ready():
        llm.unload()  # free the LLM's memory before the speech model loads
        say("LLM unloaded")

    # ---- 3. speech
    pr.start("render")
    t0 = time.time()
    res = render_lines.render(lines, list(range(1, len(lines) + 1)), sheets, name, "_spoken", eng=eng,
                 on_line=lambda k, n, msg: pr.update("render", k / n, (time.time() - t0) / k * (n - k), msg))
    os.replace(res["mp3"], f"deliverables/{name}.mp3")
    pr.done("render", f"{res['audio_s'] / 60:.1f} min audio, RTFx {res['audio_s'] / max(res['secs'], 1e-6):.2f}")
    pr.finish()
    say(f"{res['lines']} lines · {res['audio_s'] / 60:.1f} min audio · speech in {res['secs'] / 60:.1f} min (RTFx {res['audio_s'] / max(res['secs'], 1e-6):.2f}) · "
        f"everything in {(time.time() - t_all) / 60:.1f} min -> deliverables/{name}.mp3\nSPEAK DONE")


if __name__ == "__main__":
    main()
