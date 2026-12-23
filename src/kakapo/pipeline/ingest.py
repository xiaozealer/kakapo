"""Speech recognition for new audiobook episodes (audio only, no book text).

Decodes every file to 16 kHz mono (parallel, CPU), then runs `kakapo.pipeline.transcribe` over the episodes in one
process (Qwen3-ASR and its forced aligner: timed sentences with Qwen's own punctuation; per-sentence CAM++ voice
embeddings; each through its plugin's worker when that makes the step, services/steps.py; the models are loaded once,
which saves about 8 s of imports and loading per episode, and the memory of one episode is freed before the next). Writes
outputs/<id>_sentences.json and outputs/<id>_emb.npy per episode and adds the episodes to work/episodes_all.json.
Resumable: finished episodes are skipped. Live progress: work/progress/ingest.json; the recogniser's output: work/run_asr.log.

Usage: kakapo ingest --prefix y downloads/*.mp3      (ids y001, y002, ... from the number in each file name)
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from kakapo import config
from kakapo.mlx_models import funasr_device
from kakapo.progress import Progress


def main(argv=None):
    config.enter_workspace()
    device = funasr_device()  # the CPU for FunASR's PyTorch parts when its networks run in MLX
    os.makedirs("work", exist_ok=True)
    os.makedirs("outputs", exist_ok=True)
    ap = argparse.ArgumentParser(prog="kakapo ingest", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", help="audio files; each needs a number in its name")
    ap.add_argument("--prefix", default="y", help="letter(s) put before the episode number to form its id")
    args = ap.parse_args(argv)
    eps = []
    for f in sorted(args.files):
        number = re.search(r"\d+", os.path.basename(f))
        if not number:
            ap.error(f"no number in the file name (needed for the episode id): {f}")
        eps.append((args.prefix + number.group().zfill(3), f))
    if len({e for e, _ in eps}) != len(eps):
        ap.error("two files give the same episode id; rename them or ingest them with different --prefix values")
    durs = {}


    def decode(item):
        eid, src = item
        wav = f"work/{eid}_16k.wav"
        if not os.path.exists(wav):
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000", wav], check=True)
        durs[eid] = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav],
                                         capture_output=True, text=True).stdout)


    pr = Progress("ingest", "Speech recognition · new episodes", f"{len(eps)} episodes", [("decode", 60), ("asr", 100 * len(eps))])
    pr.start("decode")
    t0 = time.time()
    with ThreadPoolExecutor(os.cpu_count()) as ex:
        list(ex.map(decode, eps))
    total = sum(durs.values())
    pr.d["subtitle"] = f"{len(eps)} episodes · {total / 3600:.1f} h audio"
    pr.done("decode", f"{len(eps)} files in {time.time() - t0:.0f}s on {os.cpu_count()} CPU cores")
    print(f"decoded {len(eps)} episodes ({total / 3600:.1f} h) in {time.time() - t0:.0f}s", flush=True)

    pr.start("asr")
    t0, done_audio = time.time(), 0.0
    todo = [(e, s) for e, s in eps if not os.path.exists(f"outputs/{e}_emb.npy")]
    seen = set()
    if todo:
        json.dump([[f"work/{eid}_16k.wav", f"outputs/{eid}"] for eid, _ in todo], open("work/asr_jobs.json", "w"))
        with open("work/run_asr.log", "w") as f:
            p = subprocess.Popen([sys.executable, "-m", "kakapo.pipeline.transcribe", "--jobs", "work/asr_jobs.json", "--device", device],
                                 stdout=f, stderr=subprocess.STDOUT, env=config.child_env())
            t1 = time.time()  # start of the episode in work
            while True:
                running = p.poll() is None
                for eid, _ in todo:  # an episode is done when its embeddings are on disk (written last)
                    if eid in seen or not os.path.exists(f"outputs/{eid}_emb.npy"):
                        continue
                    seen.add(eid)
                    done_audio += durs[eid]
                    el = time.time() - t0
                    left = sum(durs[e] for e, _ in todo if e not in seen)
                    print(f"[{time.strftime('%H:%M:%S')}] {eid} {durs[eid] / 60:.0f} min audio in {time.time() - t1:.0f}s | "
                          f"{len(seen)}/{len(todo)} | {done_audio / el:.0f}x realtime | ETA {el / done_audio * left / 60:.0f} min", flush=True)
                    t1 = time.time()
                if not running:
                    break
                el = time.time() - t0
                rate = done_audio / el if done_audio else 40.0
                left = sum(durs[e] for e, _ in todo if e not in seen)
                cur = next((e for e, _ in todo if e not in seen), "")
                pr.update("asr", min((done_audio + min((time.time() - t1) * rate, 0.95 * durs.get(cur, 0))) / max(sum(durs[e] for e, _ in todo), 1e-6), 1.0),
                          max(left / max(rate, 1e-6) - (time.time() - t1), 0), f"episode {len(seen) + 1}/{len(todo)} ({cur}) · {rate:.0f}x realtime", p.pid)
                time.sleep(1)
    failed = [eid for eid, _ in todo if eid not in seen]
    for eid in failed:
        print(f"{eid} FAILED (see work/run_asr.log)", flush=True)
    pr.done("asr", f"{len(seen)} of {len(todo)} episodes, {done_audio / 3600:.1f} h at {done_audio / max(time.time() - t0, 1):.0f}x realtime")
    pr.finish()
    man = json.load(open("work/episodes_all.json")) if os.path.exists("work/episodes_all.json") else {}
    for eid, src in eps:
        man[eid] = {"src": src, "wav16k": f"work/{eid}_16k.wav", "sentences": f"outputs/{eid}_sentences.json",
                    "emb": f"outputs/{eid}_emb.npy", "dur": durs[eid]}
    json.dump(man, open("work/episodes_all.json", "w"), ensure_ascii=False, indent=1)
    if failed:  # the next steps read every episode's sentences: stop here (run again to retry only these)
        print(f"{len(failed)} of {len(todo)} episodes failed", flush=True)
        with open("work/run_asr.log", errors="replace") as f:  # the recogniser's own sentence (a step no plugin makes here)
            said = [x for x in f.read().splitlines() if x.startswith("error: ")]
        if said:
            print(said[-1], flush=True)
        return 1
    print("done", flush=True)


if __name__ == "__main__":
    main()
