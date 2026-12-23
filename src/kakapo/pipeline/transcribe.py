"""Transcribe audio files and describe every sentence's voice (called by `kakapo ingest`).

1. Qwen3-ASR + Qwen3-ForcedAligner (kakapo.asr: the "asr" step's plugin worker, which stays loaded while the files
   go through it one by one, so each file is finished here while the next is being recognised): the text with Qwen's
   own punctuation, cut into clauses after each mark, with their times. Before 2026-12-02 this was Paraformer-zh +
   FSMN-VAD + CT-Punc in FunASR; on 14 episodes Qwen's clause breaks match the printed book better (break F1 93.7
   against 82.1 for CT-Punc), its text has fewer errors (CER 8.1% against 10.1%), and its breaks sit on real pauses; it
   takes about 46 s per 21-minute episode against about 6 s (docs/VERIFIED.md).
2. Per sentence: a CAM++ voice embedding (mean over 1.5 s windows of the sentence's frames of the whole file's
   filterbanks) and the median pitch; the embeddings are also clustered at several thresholds, as a quick view of
   whether one narrator's character voices separate. The embeddings come from the "voiceprint" step's plugin worker
   (embed_speaker/1 with each sentence's start and end: services/steps.py); a sentence it refuses (silent) gets none,
   as a sentence too short for one. No model is loaded here: when no plugin can make a step, every file fails with the
   user's sentence (speech_models.Unready).
Writes <out_prefix>_sentences.json, <out_prefix>_report.json (with the embeddings' "space") and, last,
<out_prefix>_emb.npy (its presence marks the file as done).
Usage: python -m kakapo.pipeline.transcribe audio_16k.wav outputs/ep001 [mps|cuda|cpu]
       python -m kakapo.pipeline.transcribe --jobs jobs.json [--device cpu]     jobs.json: [[wav, out_prefix], ...];
       the workers stay loaded between files
The device is where the pitch is measured (the CPU by default with the MLX backend, as before).
"""
import os

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # run ops the Apple GPU lacks on the CPU instead of failing

import argparse  # noqa: E402
import gc  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402
import torchaudio  # noqa: E402
from sklearn.cluster import AgglomerativeClustering  # noqa: E402

from kakapo import asr  # noqa: E402
from kakapo.mlx_models import funasr_device  # noqa: E402
from kakapo.speech_models import Unready, plugin_for, run_step  # noqa: E402

WIN, HOP = 150, 75  # fbank frames (10 ms each): 1.5 s windows, 0.75 s hop
SHORTEST = 60  # frames: a sentence under 0.6 s is too short for a stable embedding
SPACE = "funasr.campplus:mean-1.5s"  # CAM++'s space (steps.VALUES "voiceprint"): a plugin that does not name one


def frames(n):
    """How many 10 ms filterbank frames Kaldi's fbank gives for n samples at 16 kHz (25 ms frames, snip_edges)."""
    return 0 if n < 400 else 1 + (n - 400) // 160


def windows_of(n):
    """How many windows a sentence of n frames is embedded over (one when it is shorter than a window: it is repeated)."""
    return 1 + max(n - WIN, 0) // HOP


class Voiceprints:
    """The sentences' CAM++ embeddings, made by the "voiceprint" step's plugin worker."""

    def __init__(self):
        self.plugin = None
        self.made_in = set()  # the spaces of the vectors made (each plugin's embed_speaker/1 space)

    def of(self, wav_path, sents):
        """Unit vectors for sentences [(start, end)] of a file, in one run: a row per sentence, None for one the worker
        refused (silent, too short). Returns (rows, who made them: "plugin <id>"). Unready when no plugin makes the step
        here; a failed run is raised as it is."""
        self.plugin = self.plugin or plugin_for("voiceprint")
        items = [{"key": str(j), "audio": os.path.abspath(wav_path), "start": max(0.0, float(s)), "end": float(e)} for j, (s, e) in enumerate(sents)]
        got = run_step("voiceprint", items, plugin_=self.plugin)
        self.made_in.add(getattr(self.plugin.manifest.op("embed_speaker/1"), "space", "") or SPACE)
        rows = []
        for r in got:
            if not r.get("ok"):
                rows.append(None)
                continue
            v = np.asarray(r["vector"], dtype=np.float32)
            rows.append(v if r.get("normalised") else v / max(float(np.linalg.norm(v)), 1e-12))
        return rows, f"plugin {self.plugin.id}"

    def space(self) -> str:
        """The space of the vectors made so far (written beside them). RuntimeError when they are in two: the voiceprint
        step only takes a plugin of CAM++'s space (steps.VALUES), so that is a mistake, never written."""
        if len(self.made_in) > 1:
            raise RuntimeError(f"voiceprints of two spaces were made for one file ({', '.join(sorted(self.made_in))})")
        return next(iter(self.made_in), SPACE)


def transcribe(models, wav_path, out_prefix, device, recognised):
    """One file and its recognition (asr.transcribe(..., timed=True)'s result) -> its sentences, embeddings and report
    on disk. Returns the report. models: Voiceprints."""
    audio, sr = sf.read(wav_path, dtype="float32")
    dur = len(audio) / sr

    # --- Step 1: the timed sentences (from the recogniser's worker) ---
    t_asr = recognised.get("secs", 0.0)
    sents = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in recognised["sentences"]]
    if not sents:
        raise RuntimeError("no speech was recognised")

    # --- Step 2: per-sentence embedding + pitch ---
    t0 = time.time()
    n_frames = frames(len(audio))
    with torch.inference_mode():
        wav = torch.from_numpy(audio).to(device)
        f0 = torchaudio.functional.detect_pitch_frequency(wav[None], sr, freq_low=60, freq_high=500)[0]
        f0_hop = len(audio) / sr / len(f0)  # seconds per pitch frame
        spans, keep, bad_ts = [], [], 0
        for i, s in enumerate(sents):
            if s["start"] < 0 or s["end"] <= s["start"]:  # the recogniser may give an odd time
                bad_ts += 1
            a, b = max(0, int(s["start"] * 100)), min(int(s["end"] * 100), n_frames)
            if b - a < SHORTEST:
                continue
            spans.append((a, b))
            s["f0_median"] = round(float(f0[max(0, int(s["start"] / f0_hop)): int(s["end"] / f0_hop)].median()), 1)
            keep.append(i)
    if not keep:
        raise RuntimeError("no sentence is long enough for a voice embedding")
    models.made_in = set()
    rows, made = models.of(wav_path, [(sents[i]["start"], sents[i]["end"]) for i in keep])
    refused = [i for i, r in zip(keep, rows) if r is None]
    if refused:
        print(f"{os.path.basename(wav_path)}: no voice print for {len(refused)} sentence(s) the worker refused (silent)", flush=True)
    spans = [sp for sp, r in zip(spans, rows) if r is not None]
    keep = [i for i, r in zip(keep, rows) if r is not None]
    if not keep:
        raise RuntimeError("no sentence got a voice embedding")
    X = np.stack([r for r in rows if r is not None]).astype(np.float32)
    space = models.space()
    n_windows = sum(windows_of(b - a) for a, b in spans)
    t_emb = time.time() - t0
    for j, i in enumerate(keep):
        sents[i]["emb_idx"] = j
    # Clustering a few hundred 192-d vectors takes milliseconds; sklearn's agglomerative clustering is CPU-only.

    recluster = {}
    for thr in (0.5, 0.4, 0.3, 0.25, 0.2):  # cosine distance; lower = split more
        labels = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage="average",
                                         distance_threshold=thr).fit_predict(X)
        sizes = np.bincount(labels)
        recluster[thr] = {"n_clusters": int(len(sizes)), "sizes_desc": sorted(sizes.tolist(), reverse=True)[:10]}
        for j, i in enumerate(keep):
            sents[i][f"c{thr}"] = int(labels[j])

    # --- Report ---
    report = {"device": device, "asr": recognised.get("by") or "", "language": recognised.get("lang"),
        "campplus_backend": made, "audio_sec": round(dur, 1), "asr_sec": round(t_asr, 1),
        "embed_pitch_sec": round(t_emb, 1), "n_windows": n_windows, "odd_timestamps": bad_ts, "realtime_factor": round((t_asr + t_emb) / dur, 3),
        "n_sentences": len(sents), "recluster": recluster,
        "space": space,  # the embedding space of <out_prefix>_emb.npy: files of two spaces are never compared (pipeline/voices.py)
    }
    json.dump(sents, open(out_prefix + "_sentences.json", "w"), ensure_ascii=False, indent=1)
    json.dump(report, open(out_prefix + "_report.json", "w"), ensure_ascii=False, indent=1)
    np.save(out_prefix + "_emb.npy", X)  # last: `kakapo ingest` takes this file as "the episode is done"
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m kakapo.pipeline.transcribe", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("wav", nargs="?", help="16 kHz mono audio file")
    ap.add_argument("out_prefix", nargs="?", help="output path prefix, e.g. outputs/ep001")
    ap.add_argument("device", nargs="?", help="mps | cuda | cpu: where the pitch is measured (default: the CPU with the MLX backend, else the best one available)")
    ap.add_argument("--jobs", help="a JSON file [[wav, out_prefix], ...]: several files in this one process")
    ap.add_argument("--device", dest="device_opt", help="the device, with --jobs")
    args = ap.parse_args(argv)
    if not args.jobs and not (args.wav and args.out_prefix):
        ap.error("give a wav and an output prefix, or --jobs")
    jobs = json.load(open(args.jobs)) if args.jobs else [[args.wav, args.out_prefix]]
    device = args.device_opt or args.device or funasr_device()
    models = Voiceprints()
    prefix = {os.path.abspath(w): o for w, o in jobs}
    done, failed = set(), 0
    try:
        by = plugin_for("asr").id  # which plugin recognised the files (the report's "asr")
    except Unready:
        by = ""

    def finish(n, r):
        """One file's recognition has arrived (the recogniser goes on with the next): its embeddings and report now, so
        `ingest` sees episodes finish one by one."""
        nonlocal failed
        wav_path = r.get("path", "")
        out_prefix = prefix.get(wav_path)
        if out_prefix is None:
            return
        done.add(wav_path)
        try:
            if "error" in r:
                raise RuntimeError(r["error"])
            report = transcribe(models, wav_path, out_prefix, device, {**r, "by": by})
        except Unready as ex:  # no plugin makes the voiceprints here: the sentence, not a traceback per file
            print(f"FAILED {out_prefix}\nerror: {ex}", flush=True)
            failed += 1
            return
        except Exception:  # one bad file must not cost the others
            traceback.print_exc()
            print(f"FAILED {out_prefix}", flush=True)
            failed += 1
            return
        print(json.dumps(report, ensure_ascii=False, indent=1), flush=True)
        gc.collect()  # nothing of one file is needed for the next
        if device == "mps":
            torch.mps.empty_cache()

    try:
        asr.transcribe([w for w, _ in jobs], timed=True, on_result=finish)
    except (OSError, RuntimeError) as ex:  # the recogniser could not start (Unready: the user's sentence), or answered nothing
        print(f"error: {ex}" if isinstance(ex, Unready) else f"speech recognition failed: {ex}", flush=True)
    for w, o in prefix.items():
        if w not in done:
            print(f"FAILED {o} (no answer from speech recognition)", flush=True)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
