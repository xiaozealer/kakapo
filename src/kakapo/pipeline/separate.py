"""Remove background music from the selected turns (work/sel/selection.json), or from whole files, with the worker of a
plugin that answers the "separate" step (services/steps.py; by default plugins/kimberleyjensen.mel-band-roformer,
Kimberley Jensen's vocal Mel-Band RoFormer, which holds the model's code: audio-separator with its network in MLX on a
Mac). Nothing of the model is loaded in this process.

The model is Kimberley Jensen's Mel-Band RoFormer (vocals_mel_band_roformer.ckpt, MIT; models.SEPARATOR_MODEL) since
2026-12-02, after BS-RoFormer ep_317: on audiobook speech laid over the books' own music it came closer to the clean
voice (SI-SDR 18.5 against 17.2 dB on 40 mixes), kept the words as well (character error rate of 40 real turns 7.5%
against 7.4%) and runs about twice as fast; chosen after listening (docs/VERIFIED.md).

Per turn: cut [start-0.5 s, end+0.5 s] from the source episode at 44.1 kHz stereo (ffmpeg on CPU threads, prefetched
ahead of the worker), the worker separates the whole of it at once (window_s 0), its voice is read at 32 kHz mono
(GPT-SoVITS trains at 32 kHz), the padding trimmed and saved to work/sel/clean/<id>.wav. BATCH turns go to the worker in
one run. Resumable: existing outputs are skipped. Live progress: work/progress/separate.json. A stop of the build
(buildbank._stop ends this process) ends the worker's run too: its input closes and it cancels what it was making.
Usage: kakapo separate [--bank_only] [--limit N]
--files a.wav b.mp3 --out_dir DIR: remove the music from whole files instead (any format ffmpeg reads) and write
DIR/<file stem>.wav at 32 kHz mono; the studio's Add Voice does the same (pipeline/addvoice.py remove_music).
With no plugin to make the step here the command ends with the sentence that says what to do (steps.Unavailable).
"""
import argparse
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import librosa
import soundfile as sf

from kakapo import config
from kakapo.progress import Progress

PAD = 0.5  # seconds of the episode on either side of a turn: context for the separator, trimmed again
BATCH = 8  # turns per run of the worker


def model_input(f, raw):
    """Any file ffmpeg reads -> `raw`, the 44.1 kHz stereo 16-bit WAV the model is given (separate_files; the turns are
    cut to the same)."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", f, "-ar", "44100", "-ac", "2", raw], check=True)


def save_32k_mono(voc, out):
    """The model's voice -> `out`, 32 kHz mono 16-bit WAV (librosa's soxr_hq resampling)."""
    y, sr = librosa.load(voc, sr=32000, mono=True)
    sf.write(out, y, sr)


def voices(items, plugin=None):
    """{key: path} of 44.1 kHz stereo files -> their voices, in one run of the "separate" step's worker: the whole of
    each file at once (window_s 0), the "speech" stem written beside it as vocals_<key>.wav. Returns {key: voice path}.
    Raises steps.Unavailable (nothing was made) when no plugin can make the step here, protocol.Cancelled, and
    RuntimeError("music removal failed: ...") when the run or an item failed."""
    from kakapo.runtime import protocol
    from kakapo.services import steps

    want = [{"key": k, "audio": raw, "stems": ["speech"], "out": {"speech": os.path.join(os.path.dirname(raw), f"vocals_{k}.wav")}}
            for k, raw in items.items()]
    try:
        got = steps.run("separate", want, options={"window_s": 0}, plugin_=plugin)
    except (steps.Unavailable, protocol.Cancelled):
        raise
    except (protocol.WorkerError, RuntimeError) as ex:
        raise RuntimeError(f"music removal failed: {ex}") from ex
    out = {}
    for w, r in zip(want, got):
        if not r.get("ok"):
            raise RuntimeError(f"music removal failed: {w['key']}: " + ((r.get("error") or {}).get("message") or "the model gave no voice"))
        out[w["key"]] = w["out"]["speech"]
    return out


def separate_files(files, out_dir, progress=None, plugin=None):
    """Whole files -> out_dir/<stem>.wav without the music, 32 kHz mono, one file per run of the worker (each decoded to
    44.1 kHz stereo by model_input first). progress(done, of) after each file. Returns the output paths; raises as
    voices() does, and RuntimeError("music removal failed: ...") for a file ffmpeg cannot read."""
    tmp = os.path.join(out_dir, "tmp")
    os.makedirs(tmp, exist_ok=True)
    done = []
    try:
        for k, f in enumerate(files):
            stem = os.path.splitext(os.path.basename(f))[0]
            raw, out, voc = os.path.join(tmp, f"in_{stem}.wav"), os.path.join(out_dir, stem + ".wav"), None
            try:
                try:
                    model_input(f, raw)
                except subprocess.CalledProcessError as ex:
                    raise RuntimeError(f"music removal failed: ffmpeg could not read {f} ({ex})") from ex
                voc = voices({stem: raw}, plugin)[stem]
                save_32k_mono(voc, out)
            finally:
                for x in (raw, voc or os.path.join(tmp, f"vocals_{stem}.wav")):
                    if os.path.exists(x):
                        os.remove(x)
            done.append(out)
            if progress:
                progress(k + 1, len(files))
            else:
                print(f"separated {k + 1}/{len(files)}: {f}", flush=True)
    finally:
        if os.path.isdir(tmp) and not os.listdir(tmp):
            os.rmdir(tmp)
    return done


def cut(t, tmp):
    """A turn of its episode, with PAD around it, as the model's input -> (the file, the seconds of padding before it)."""
    s = max(0.0, t["start"] - PAD)
    raw = os.path.join(tmp, f"in_{t['id']}.wav")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{s:.3f}", "-t", f"{t['dur'] + (t['start'] - s) + PAD:.3f}",
                    "-i", t["src"], "-ar", "44100", "-ac", "2", raw], check=True)
    return raw, t["start"] - s


def separate_turns(todo, out, tmp, on_turn=None, batch=BATCH):
    """Every turn of `todo` -> out/<id>.wav, its voice at 32 kHz mono with the padding trimmed. The cuts are made ahead
    of the worker, BATCH turns per run. on_turn(k, turn) after each one is saved."""
    from kakapo.services import steps

    p = steps.plugin("separate")
    if p is None and todo:  # said before any turn is cut
        raise steps.Unavailable(steps.sentence("separate"))
    groups = [todo[i:i + batch] for i in range(0, len(todo), batch)]
    k = 0
    with ThreadPoolExecutor(8) as ex:
        ahead = [[ex.submit(cut, t, tmp) for t in g] for g in groups[:2]]
        for n, g in enumerate(groups):
            if n + 2 < len(groups):
                ahead.append([ex.submit(cut, t, tmp) for t in groups[n + 2]])
            made = {str(t["id"]): f.result() for t, f in zip(g, ahead[n])}
            got = {}
            try:
                got = voices({i: raw for i, (raw, _) in made.items()}, p)
                for t in g:
                    y, sr = librosa.load(got[str(t["id"])], sr=32000, mono=True)
                    pad_l = made[str(t["id"])][1]
                    sf.write(os.path.join(out, f"{t['id']}.wav"), y[int(pad_l * sr): int((pad_l + t["dur"]) * sr)], sr)
                    if on_turn:
                        on_turn(k, t)
                    k += 1
            finally:
                for i, (raw, _) in made.items():
                    for x in (raw, got.get(i)):
                        if x and os.path.exists(x):
                            os.remove(x)


def main(argv=None):
    from kakapo.services import steps

    config.enter_workspace()
    ap = argparse.ArgumentParser(prog="kakapo separate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=0, help="only the first N turns (speed test)")
    ap.add_argument("--bank_only", action="store_true", help="only the turns that can become voice-bank clips (`bank` in the selection); "
                    "the others are training audio, which a voice bank does not need (`kakapo buildbank` passes this: 55%% less audio on a 25 h book)")
    ap.add_argument("--files", nargs="+", help="separate these whole files instead of the selected turns")
    ap.add_argument("--out_dir", help="with --files: where to write <stem>.wav")
    args = ap.parse_args(argv)
    try:
        if args.files:
            if not args.out_dir:
                ap.error("--files needs --out_dir")
            separate_files(args.files, args.out_dir)
            return
        _turns(args)
    except steps.Unavailable as ex:  # no plugin removes music here: the sentence says what to do
        raise SystemExit(f"error: {ex}") from None


def _turns(args):
    config.require({"work/sel/selection.json": "kakapo voices"})
    OUT = "work/sel/clean"
    TMP = "work/sel/tmp"
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(TMP, exist_ok=True)
    sel = json.load(open("work/sel/selection.json"))
    todo = [t for t in sel if not os.path.exists(f"{OUT}/{t['id']}.wav") and (t["bank"] or not args.bank_only)]
    if args.limit:
        todo = todo[:args.limit]
    total_audio = sum(t["dur"] for t in todo)
    pr = Progress("separate", "Remove background music", f"{len(todo)} turns · {total_audio / 3600:.2f} h audio",
                  [("separate", total_audio / 1.7)])
    pr.start("separate")
    t0, done = time.time(), {"audio": 0.0}

    def on_turn(k, t):
        done["audio"] += t["dur"]
        if k % 10 == 0 or k + 1 == len(todo):
            el = time.time() - t0
            rate = done["audio"] / max(el, 1e-6)
            pr.update("separate", done["audio"] / max(total_audio, 1e-6), (total_audio - done["audio"]) / max(rate, 1e-6),
                      f"turn {k + 1}/{len(todo)} · {rate:.1f}x realtime", os.getpid())
            print(f"[{time.strftime('%H:%M:%S')}] {k + 1}/{len(todo)} turns | {rate:.2f}x realtime | "
                  f"ETA {(total_audio - done['audio']) / max(rate, 1e-6) / 60:.0f} min", flush=True)

    separate_turns(todo, OUT, TMP, on_turn)
    pr.done("separate", f"{len(todo)} turns at {done['audio'] / max(time.time() - t0, 1):.1f}x realtime")
    pr.finish()
    print("done", flush=True)


if __name__ == "__main__":
    main()
