"""Find the speakers of a recording so that each can become a voice (`kakapo speakers`; the studio's upload and
recorder with "several speakers").

1. The recordings are joined into one, a second of silence between them, so a person keeps one label across files:
   <out>/conversation.wav (44.1 kHz mono: what the voices' clips are cut from) and a 16 kHz copy for the model.
2. Nemotron 3 Diarization (its plugin's worker, kakapo.diarizer) finds who speaks when (at most 8 speakers).
3. Per speaker: the stretches where only that person speaks (own_spans), how many seconds that is, and a sample (the
   longest such stretch, at most 8 s) as <out>/speaker_<n>.wav. Speakers with less than --min_s of such speech are left out.
Writes <out>/speakers.json: {audio, seconds, speakers: [{id, seconds, spans, sample}]}, most speech first.
`kakapo addvoice <out>/conversation.wav --spans ...` then builds one voice from one speaker's stretches.

The studio runs it with config.diarize_python; the model runs in its plugin's worker, so any of the studio's
environments will do. Progress goes to stdout as `@@ {json}` lines.
Usage: kakapo speakers meeting.m4a --out work/speakers/meeting [--speakers 3]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

RATE = 44100
GAP_S = 1.0  # silence between joined recordings
MARGIN_S = 0.15  # kept clear around another speaker's speech
BRIDGE_S = 1.0  # a pause of the same speaker up to this long does not end a stretch
MIN_SPAN_S = 0.5
SAMPLE_S = 8.0


def emit(**msg):
    print("@@ " + json.dumps(msg, ensure_ascii=False), flush=True)


def _merge(spans, bridge=0.0):
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= bridge:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _subtract(spans, holes):
    """spans minus holes (both sorted lists of [start, end])."""
    out = []
    for a, b in spans:
        for h0, h1 in holes:
            if h1 <= a or h0 >= b:
                continue
            if h0 > a:
                out.append([a, h0])
            a = max(a, h1)
            if a >= b:
                break
        if a < b:
            out.append([a, b])
    return out


def own_spans(turns, margin=MARGIN_S, bridge=BRIDGE_S, min_len=MIN_SPAN_S):
    """turns [(start, end, speaker)] -> {speaker: [[start, end], ...]}: where only that speaker talks. A speaker's turns
    are joined across their own short pauses, then everything within `margin` of anyone else's speech is cut out."""
    speakers = sorted({k for _, _, k in turns})
    out = {}
    for k in speakers:
        mine = _merge([[a, b] for a, b, s in turns if s == k], bridge)
        others = _merge([[a - margin, b + margin] for a, b, s in turns if s != k])
        out[k] = [[round(a, 3), round(b, 3)] for a, b in _subtract(mine, others) if b - a >= min_len]
    return out


def sample_span(spans, max_s=SAMPLE_S):
    """The stretch a speaker's sample is cut from: their longest one, at most max_s from its start."""
    a, b = max(spans, key=lambda s: s[1] - s[0])
    return [a, min(b, a + max_s)]


def join(files, out_wav):
    """Decode the recordings to mono 44.1 kHz and write them one after another, a second of silence between. Returns seconds."""
    import numpy as np
    import soundfile as sf

    total = 0
    with tempfile.TemporaryDirectory(dir=os.path.dirname(out_wav)) as tmp, sf.SoundFile(out_wav, "w", RATE, 1, "PCM_16") as out:
        for k, f in enumerate(files):
            part = os.path.join(tmp, f"{k}.wav")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", f, "-ac", "1", "-ar", str(RATE), part], check=True)
            if k:
                out.write(np.zeros(int(GAP_S * RATE), dtype=np.float32))
                total += int(GAP_S * RATE)
            with sf.SoundFile(part) as src:
                for block in src.blocks(blocksize=RATE * 30, dtype="float32"):
                    out.write(block)
                    total += len(block)
    return total / RATE


def find(files, out_dir, speakers=0, min_s=10.0, diarizer=None):
    """Returns the content of <out_dir>/speakers.json (see the module text). diarizer: a callable (16 kHz wav, speakers)
    -> turns; default Nemotron (kakapo.diarizer.load: its plugin's worker; steps.Unavailable when there is none)."""
    for f in files:
        if not os.path.isfile(f):
            raise ValueError(f"no such file: {f}")
    os.makedirs(out_dir, exist_ok=True)
    audio = os.path.join(out_dir, "conversation.wav")
    emit(stage="decode", frac=0.05, msg=f"{len(files)} file(s)")
    seconds = join(files, audio)
    if seconds < 3.0:
        raise ValueError("the recording is shorter than 3 s")
    wav16 = os.path.join(out_dir, "conversation_16k.wav")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", audio, "-ac", "1", "-ar", "16000", wav16], check=True)
    emit(stage="find the speakers", frac=0.2, msg=f"{seconds / 60:.1f} min of audio")
    if diarizer is None:
        from kakapo import diarizer as dz

        diarizer = dz.load()
    turns = diarizer(wav16, speakers or None)
    os.remove(wav16)
    spans = own_spans(turns)
    found = []
    for k, sp in spans.items():
        if k == "OTHER":  # beyond a given count (kakapo.diarizer.EXTRA): kept clear of, never listed
            continue
        own = sum(b - a for a, b in sp)
        if own >= min_s:
            found.append({"key": k, "seconds": round(own, 1), "spans": sp})
    found.sort(key=lambda s: -s["seconds"])
    emit(stage="samples", frac=0.9, msg=f"{len(found)} speaker(s)")
    for n, s in enumerate(found, 1):
        a, b = sample_span(s["spans"])
        s["id"], s["sample"] = f"S{n:02d}", os.path.join(out_dir, f"speaker_{n:02d}.wav")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", audio, s["sample"]], check=True)
        del s["key"]
    result = {"audio": audio, "seconds": round(seconds, 1), "heard": len(spans), "speakers": found}
    with open(os.path.join(out_dir, "speakers.json"), "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo speakers", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", help="recordings of one conversation, in any format ffmpeg reads")
    ap.add_argument("--out", required=True, help="folder for conversation.wav, the samples and speakers.json")
    ap.add_argument("--speakers", type=int, default=0, help="at most this many speakers (0 = as found); the ones with least speech are not listed")
    ap.add_argument("--min_s", type=float, default=10.0, help="least seconds of own speech for a speaker to be listed")
    args = ap.parse_args(argv)
    from kakapo.services import steps

    t0 = time.time()
    try:
        r = find([os.path.abspath(f) for f in args.files], os.path.abspath(args.out), args.speakers, args.min_s)
    except (ValueError, steps.Unavailable) as ex:  # Unavailable: no plugin finds the speakers here; its sentence says what to do
        print(f"error: {ex}", file=sys.stderr, flush=True)
        return 2
    if not r["speakers"]:
        print(f"error: no speaker has {args.min_s:.0f} s of speech of their own ({r['heard']} voice(s) heard)", file=sys.stderr, flush=True)
        return 2
    emit(done=True, secs=round(time.time() - t0, 1), **r)
    for s in r["speakers"]:
        print(f"{s['id']}: {s['seconds']:.0f} s in {len(s['spans'])} stretches, sample {s['sample']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
