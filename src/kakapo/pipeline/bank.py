"""Check the cleaned turns and build the training set + voice bank (one process; the models run in their plugins' workers).

1. Paraformer-zh on each music-free clip -> what it hears (the "judge" step's plugin worker, services/steps.py: heard).
   Keep the clip when it agrees with the original-audio transcript (CER <= 0.2) and has no extra speech (>= 2 chars) at
   either edge. Paraformer decides because it writes what it hears: the more accurate Qwen3-ASR shortens a stray
   syllable at an edge to one character (docs/VERIFIED.md, where 3 of its 4 such clips in 150 were caught by Paraformer
   and not by Qwen). A clip the worker could not hear is dropped; without the worker the step stops with the user's
   sentence (speech_models.Unready).
2. Qwen3-ASR (kakapo.asr: the "asr" step's plugin worker) writes the text of each kept clip, with punctuation: this
   becomes the training text and the bank clip's text (on 150 bank clips 8.1% character errors against the printed
   book, Paraformer 10.1%). A clip whose Qwen text fails the same CER check against the original transcript is dropped
   (1 in 40 at most, 0 of 653 when a bank's clips were redone); without the worker the step stops.
3. Each voice's bank clips brought to one loudness (addvoice.voice_gain: one gain per voice, -20 dB speech), so voices
   played one after another sound alike; a voice's soft and loud clips keep their difference.
4. MERaLiON-SER mood scores for the voice-bank candidates (consistent 4-10 s turns of a discovered voice).
Writes clone/ft/overnight/{gsv.list, meta.json} and clone/bank/bank.json. Live progress: work/progress/bank.json.
Run moods, quality and delivery afterwards to complete the bank.  Usage: kakapo bank
"""
import argparse
import difflib
import json
import os
import time

from kakapo import asr as qwen_asr
from kakapo import config
from kakapo.progress import Progress
from kakapo.speech_models import Unready, han, plugin_for, run_step


def agreement(orig, hyp):
    """How a new transcript agrees with the original-audio one (Chinese characters only) -> (CER against the original,
    extra characters before the first match, extra characters after the last)."""
    a, b = han(orig), han(hyp)
    blocks = [x for x in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if x.size]
    cer = 1 - sum(x.size for x in blocks) / max(len(a), 1)
    pre = blocks[0].b if blocks else len(b)
    post = len(b) - (blocks[-1].b + blocks[-1].size) if blocks else len(b)
    return cer, pre, post


def heard(wavs, on_done=None, batch=25):
    """What the "judge" step's worker (the recognition plugin) hears in each clip: {path: the model's own text}, `batch`
    clips a run. No punctuation model: only the characters are compared, and the text is Qwen's. A clip it did not
    answer (a failed item) is left out and said in the log. Unready when no plugin makes the step here; a failed run is
    raised as it is. on_done(n): clips heard so far."""
    p = plugin_for("judge")
    out = {}
    for k in range(0, len(wavs), batch):
        part = wavs[k:k + batch]
        got = run_step("judge", [{"key": str(k + i), "audio": w, "lang": "zh", "times": False} for i, w in enumerate(part)], plugin_=p)
        for w, r in zip(part, got):
            if r.get("ok") and isinstance(r.get("text"), str):
                out[w] = r["text"]
            else:
                e = r.get("error") or {}
                print(f"clip check: {os.path.basename(w)} could not be heard ({e.get('code')}: {e.get('message')})", flush=True)
        if on_done:
            on_done(k + len(part))
    return out


def main(argv=None):
    config.enter_workspace()
    DEVICE = config.device()
    argparse.ArgumentParser(prog="kakapo bank", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    config.require({"work/sel/selection.json": "kakapo voices", "work/sel/voices.json": "kakapo voices"})
    sel = [t for t in json.load(open("work/sel/selection.json")) if os.path.exists(f"work/sel/clean/{t['id']}.wav")]
    bank_c = [t for t in sel if t["bank"]]
    pr = Progress("bank", "Check cleaned clips + mood labels", f"{len(sel)} clips · {len(bank_c)} bank candidates",
                  [("asr", len(sel) * 0.15), ("text", len(sel) * 0.45), ("emotion", len(bank_c) * 0.1)])
    pr.start("asr")
    t0 = time.time()
    wavs = [os.path.abspath(f"work/sel/clean/{t['id']}.wav") for t in sel]
    try:
        said = heard(wavs, lambda n: pr.update("asr", n / len(sel), (time.time() - t0) / n * (len(sel) - n), f"{n}/{len(sel)} clips"))
    except Unready as ex:
        raise SystemExit(f"error: {ex}") from None
    kept, why = [], {"cer": 0, "edge": 0, "empty": 0, "qwen": 0}
    for k, t in enumerate(sel):
        wav = wavs[k]
        if wav not in said:
            why["unheard"] = why.get("unheard", 0) + 1
            continue
        hyp = said[wav]
        if not han(hyp):
            why["empty"] += 1
            continue
        cer, pre, post = agreement(t["text"], hyp)
        if cer > 0.2:
            why["cer"] += 1
        elif pre >= 2 or post >= 2:
            why["edge"] += 1
        else:
            kept.append({**t, "audio": wav, "cer_vs_orig": round(cer, 3)})
        if k % 25 == 0 or k + 1 == len(sel):
            el = time.time() - t0
            pr.update("asr", (k + 1) / len(sel), el / (k + 1) * (len(sel) - k - 1), f"{k + 1}/{len(sel)} clips · kept {len(kept)}")
    pr.done("asr", f"kept {len(kept)}/{len(sel)} ({why})")
    print(f"kept {len(kept)}/{len(sel)} clips, dropped {why}, {time.time() - t0:.0f}s", flush=True)
    from kakapo.services import steps

    # The Mandarin check and the final transcript may share a user-selected recogniser.
    # They still need separate requests because the second pass detects its own language.
    next_plugin = steps.plugin("asr", needs=qwen_asr.needs(False)) if kept else None
    steps.unload("judge", keep_for=next_plugin)

    pr.start("text")
    t0 = time.time()

    def step(n, _x):
        if n % 25 == 0 or n == len(kept):
            el = time.time() - t0
            pr.update("text", n / len(kept), el / n * (len(kept) - n), f"{n}/{len(kept)} clips")

    try:
        texts = qwen_asr.transcribe([t["audio"] for t in kept], on_result=step) if kept else {}
    except Unready as ex:
        raise SystemExit(f"error: {ex}") from None
    except (OSError, RuntimeError) as ex:
        raise SystemExit(f"speech recognition (Qwen3-ASR) did not run: {ex}. Install it under Models, then run this step again.") from ex
    with_text = []
    for t in kept:
        q = (texts.get(t["audio"]) or {}).get("text", "")
        if han(q) and agreement(t["text"], q)[0] <= 0.2:
            with_text.append({**t, "text_clean": q})
        else:
            why["qwen"] += 1
    kept = with_text
    pr.done("text", f"Qwen3-ASR text for {len(kept)} clips ({why['qwen']} dropped)")
    print(f"Qwen3-ASR text for {len(kept)} clips, {why['qwen']} dropped (its words differ from the original transcript), "
          f"{time.time() - t0:.0f}s", flush=True)

    from kakapo.pipeline.addvoice import apply_gain, voice_gain

    by_voice = {}
    for t in kept:
        if t["bank"]:
            by_voice.setdefault(t["voice"], []).append(t["audio"])
    for v, files in by_voice.items():  # one gain per voice, so voices played one after another sound equally loud
        if g := voice_gain(files):
            for f in files:
                apply_gain(f, g)
            print(f"{v}: clips {g:+.1f} dB", flush=True)

    pr.start("emotion")
    from kakapo.emotion import NAME, scorer
    from kakapo.services import steps

    emo = scorer(DEVICE)  # the "emotion" step's plugin worker (steps.Unavailable when none can score moods here)
    t0 = time.time()
    bank = [t for t in kept if t["bank"]]
    for k in range(0, len(bank), 25):
        try:
            got = emo.scores([t["audio"] for t in bank[k:k + 25]])
        except steps.Unavailable as ex:  # the sentence says what to do, as `kakapo moods` says it
            raise SystemExit(f"error: {ex}") from None
        for t, sc in zip(bank[k:k + 25], got):
            t["emotion"] = max(sc, key=sc.get)  # the model's own label; kakapo moods makes it relative to the voice
            t["emotion_score"], t["emotion_scores"], t["emotion_model"] = sc[t["emotion"]], sc, NAME
        done = min(k + 25, len(bank))
        el = time.time() - t0
        pr.update("emotion", done / len(bank), el / done * (len(bank) - done), f"{done}/{len(bank)} clips")
    del emo
    pr.done("emotion", f"{len(bank)} bank clips")

    os.makedirs("clone/ft/overnight", exist_ok=True)
    os.makedirs("clone/bank", exist_ok=True)
    meta = [{"audio": t["audio"], "text": t["text_clean"], "char": t["voice"], "dur": t["dur"], "ep": t["ep"], "id": t["id"],
             "emotion": t.get("emotion"), "bank": t["bank"]} for t in kept]
    json.dump(meta, open("clone/ft/overnight/meta.json", "w"), ensure_ascii=False, indent=1)
    with open("clone/ft/overnight/gsv.list", "w") as f:
        for m in meta:
            f.write(f"{m['audio']}|{m['char']}|ZH|{m['text']}\n")
    voices = json.load(open("work/sel/voices.json"))["voices"]
    bank_out = {v: sorted([{"id": t["id"], "audio": t["audio"], "text": t["text_clean"], "dur": round(t["dur"], 2), "ep": t["ep"],
                            "emotion": t["emotion"], "emotion_score": t["emotion_score"], "emotion_scores": t["emotion_scores"],
                            "emotion_model": t["emotion_model"], "own_sim": t["own_sim"]}
                           for t in bank if t["voice"] == v], key=lambda x: -x["own_sim"]) for v in voices}
    json.dump(bank_out, open("clone/bank/bank.json", "w"), ensure_ascii=False, indent=1)
    pr.finish()
    per = {}
    for m in meta:
        per[m["char"]] = per.get(m["char"], 0) + m["dur"] / 60
    print(f"training set: {len(meta)} clips, {sum(m['dur'] for m in meta) / 3600:.2f} h, per voice (min): "
          f"{ {k: round(v, 1) for k, v in per.items()} }", flush=True)
    print("bank:", {v: len(x) for v, x in bank_out.items()}, flush=True)


if __name__ == "__main__":
    main()
