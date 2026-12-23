"""Reference clips for voice work: what a model accepts, the best stretch of a recording, and the bank's best clips.

constraints(plugin, op): what a model says about the reference clips one operation takes, read only from what it
declares: the manifest's [op.voice] refs (how many clips, seconds = [shortest, longest]) and, for a model of a runtime,
the runtime's own spec of its family (runtime_settings.spec_for): the capabilities of the row's task (the kinds of
reference it takes) and the generic reference_duration_sec option (the runtime trims a reference itself; its default is
the length it uses). Nothing is guessed: a model that says nothing gets {}.

analyze(path, op, limits): the best contiguous stretch of voice in a local recording for those limits, by cheap measures
read in blocks (loudness, the noise floor, clipped samples, pauses, and for singing references the pitch range). Long
files are never read whole into memory.

rank_clips(refs, op, limits): a voice bank's clips, best reference first, from what is already known of each clip.

Reasons and warnings are stable codes (best_section, whole_file, no_voice; clipping, noisy, quiet, pauses, too_short,
shorter_than_recommended, narrow_pitch, little_voiced) for the page to word.
"""
from __future__ import annotations

import math

TRIM_OPTIONS = ("reference_duration_sec", "reference_duration_seconds")  # the runtime spec's generic trim option
DEFAULT_S = 10.0          # the stretch analyze() looks for when the model names no length
PREVIEW_S = 10.0          # independent of the target voice's duration
HOP_S = 0.02              # one measure every 20 ms
STEP_S = 0.25             # candidate stretches start every quarter second
BLOCK_HOPS = 1500         # 30 s of audio read at a time
CLIP_LEVEL = 0.999        # a sample at full scale counts as clipped
PITCH_RATE = 8000         # pitch is measured on audio brought down to about this rate
NO_VOICE_DB = -60.0       # nothing louder than this: no voice
FLOOR_DB = -100.0         # digital silence counts as this


# ------------------------------------------------------------------------------------------------ constraints
def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def constraints(plugin, op) -> dict:
    """What `plugin` (a registry plugin) declares about the reference clips of `op` ("convert_voice/1"): any of min_s,
    max_s, recommended_s, max_refs, trim_supported, kinds, and source ("manifest", "runtime" or "manifest+runtime"),
    each only when declared. {} when it declares nothing."""
    if op not in (getattr(plugin, "ops", None) or ()):
        return {}
    out, sources = {}, []
    try:
        declared = plugin.op(op)
    except Exception:  # noqa: BLE001 - a plugin whose manifest cannot answer declares nothing
        declared = None
    voice = getattr(declared, "voice", None)
    if voice is not None:
        found = False
        if isinstance(voice.refs_max, int) and voice.refs_max > 0:
            out["max_refs"], found = voice.refs_max, True
        seconds = tuple(voice.seconds or ())
        if len(seconds) == 2 and all(_number(x) and x >= 0 for x in seconds) and seconds[0] <= seconds[1]:
            if seconds[0] > 0:
                out["min_s"] = float(seconds[0])
            if seconds[1] > 0:
                out["max_s"] = float(seconds[1])
            found = True
        if found:
            sources.append("manifest")
    runtime = _runtime_constraints(plugin, op)
    if runtime:
        sources.append("runtime")
        if "max_s" in runtime:
            out["max_s"] = min(out.get("max_s", math.inf), runtime.pop("max_s"))
        for k, v in runtime.items():
            out.setdefault(k, v)
    lo, hi = out.get("min_s"), out.get("max_s")
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("The model and runtime require incompatible reference lengths. Choose another model.")
    r = out.get("recommended_s")
    if r is not None and ((out.get("min_s") is not None and r < out["min_s"]) or (out.get("max_s") is not None and r > out["max_s"])):
        out.pop("recommended_s")
    if out:
        out["source"] = "+".join(sources)
    return out


def _runtime_constraints(plugin, op) -> dict:
    """What a runtime model's family spec says about its references: the kinds its task takes, and its trim option."""
    try:
        from kakapo.runtime import runtime_settings

        spec, row = runtime_settings.spec_for(plugin, op)
    except Exception:  # noqa: BLE001 - a spec that cannot be read says nothing
        return {}
    if not isinstance(spec, dict):
        return {}
    out = {}
    caps = spec.get("capabilities")
    task = (row or {}).get("task") if isinstance(row, dict) else None
    if isinstance(caps, dict) and isinstance(task, str):
        kinds = caps.get(task)
        if isinstance(kinds, list):
            kinds = sorted({k for k in kinds if isinstance(k, str) and k})
            if kinds:
                # SVC is a singing task even when only the speaker reference is declared.
                out["kinds"] = sorted(set(kinds) | {"singing"}) if task == "svc" else kinds
    request = (spec.get("options") or {}).get("request") if isinstance(spec.get("options"), dict) else None
    for o in request if isinstance(request, list) else ():
        if not isinstance(o, dict) or o.get("name") not in TRIM_OPTIONS or o.get("type") not in ("float", "int"):
            continue
        out["trim_supported"] = True
        if _number(o.get("max")) and o["max"] > 0:
            out["max_s"] = float(o["max"])
        if _number(o.get("default")) and o["default"] > 0:
            out["recommended_s"] = float(o["default"])
        break
    return out


def guidance(limits, op):
    """Keep Studio's starting point separate from a model's declared limits."""
    target = _target(limits)
    return {**limits, "target_s": target,
            "preview_above_s": target if op == "convert_voice/1" and not limits.get("max_s") else None}


def validate_ranges(plugin, op, lengths):
    """Recheck the actual provider before running a reviewed selection."""
    limits = constraints(plugin, op)
    voice = plugin.op(op).voice
    if voice and len(lengths) < voice.refs_min:
        raise ValueError(f"This model requires at least {voice.refs_min} reference recordings.")
    if len(lengths) > limits.get("max_refs", math.inf):
        raise ValueError(f"This model accepts at most {limits['max_refs']} reference recordings.")
    for seconds in lengths:
        if seconds + .00001 < limits.get("min_s", 0):
            raise ValueError(f"Select at least {limits['min_s']:g} seconds for this model.")
        if seconds > limits.get("max_s", math.inf) + .00001:
            raise ValueError(f"Select at most {limits['max_s']:g} seconds for this model.")
    return guidance(limits, op)


def preview_start(path, start, end, *, automatic):
    """Skip a silent intro without moving an explicit user selection. Scan in bounded blocks."""
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(path) as f:
        sr = f.samplerate
        first = round(start * sr)
        last = min(f.frames, round(end * sr))
        if not automatic:
            last = min(last, first + round(PREVIEW_S * sr))
        f.seek(first)
        # Look for two adjacent active blocks so an isolated click cannot validate a silent passage.
        hop = max(1, round(.1 * sr))
        previous = False
        while f.tell() < last:
            pos = f.tell()
            x = f.read(min(last - pos, 100 * hop), dtype="float32", always_2d=True)
            if len(x) < hop:
                break
            frames = x[:len(x) // hop * hop].reshape(len(x) // hop, -1)
            active = np.mean(frames ** 2, axis=1) > 1e-5
            sustained = np.flatnonzero(active & np.r_[previous, active[:-1]])
            previous = active[-1]
            if len(sustained):
                at = (pos + (int(sustained[0]) - 1) * hop) / sr
                if not automatic or at < start + PREVIEW_S / 2:
                    return start
                return max(start, min(at - .25, end - PREVIEW_S))
    raise ValueError("No clear audio in the source vocal. Choose another preview start or a different clip.")


def check_preview(source, result):
    """A completed job alone is not evidence that this reference produced an audible vocal."""
    import numpy as np
    import soundfile as sf

    def power(path):
        with sf.SoundFile(path) as f:
            x = f.read(round(PREVIEW_S * f.samplerate), dtype="float32")
        return float(np.mean(x ** 2)) if x.size else 0.0

    level = power(result)
    if not math.isfinite(level) or level < max(1e-6, min(1e-4, power(source) * .004)):
        raise ValueError("The preview is nearly silent. Choose Auto or a shorter voice reference.")


# ------------------------------------------------------------------------------------------------ measuring
def _measure(path, pitch=False):
    """Per 20 ms of `path`: loudness (dBFS), clipped samples, and when `pitch`, (MIDI pitch, confidence). Read in blocks."""
    import numpy as np
    import soundfile as sf

    try:
        info = sf.info(str(path))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"cannot read {path}: {e}") from e
    sr = int(info.samplerate)
    hop = max(1, round(sr * HOP_S))
    factor = max(1, sr // PITCH_RATE)
    rate = sr / factor
    d = hop // factor  # pitch samples per hop
    lag_lo, lag_hi = max(2, int(rate / 1000.0)), int(rate / 60.0)  # 60 Hz - 1 kHz
    usable = pitch and d >= 4 and 2 * d > lag_hi + 2
    nfft = 1 << int(math.ceil(math.log2(4 * d))) if usable else 0
    dbs, clips, midis, confs = [], [], [], []
    rest = np.zeros(0, np.float32)
    rest_peak = np.zeros(0, np.float32)
    prev = np.zeros(d, np.float32) if usable else None
    for b in sf.blocks(str(path), blocksize=hop * BLOCK_HOPS, dtype="float32", always_2d=True):
        mono = b.mean(axis=1) if b.shape[1] > 1 else b[:, 0]
        peak = np.abs(b).max(axis=1)
        buf, pk = np.concatenate([rest, mono]), np.concatenate([rest_peak, peak])
        n = len(buf) // hop
        rest, rest_peak = buf[n * hop:], pk[n * hop:]
        if not n:
            continue
        frames = buf[: n * hop].reshape(n, hop)
        rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))
        dbs.append(np.maximum(20 * np.log10(rms + 1e-12), FLOOR_DB))
        clips.append((pk[: n * hop].reshape(n, hop) >= CLIP_LEVEL).sum(axis=1))
        if usable:
            low = frames[:, : d * factor].reshape(n, d, factor).mean(axis=2)
            win = np.concatenate([np.vstack([prev[None, :], low[:-1]]), low], axis=1)  # 40 ms: last hop and this one
            prev = low[-1]
            win = win - win.mean(axis=1, keepdims=True)
            spec = np.fft.rfft(win, nfft, axis=1)
            acf = np.fft.irfft(spec.real ** 2 + spec.imag ** 2, nfft, axis=1)[:, : lag_hi + 2]
            energy = acf[:, :1] + 1e-12
            acf = acf / energy
            band = acf[:, lag_lo: lag_hi + 1]
            best = band.max(axis=1)
            # the shortest lag near the best peak, so a note is not taken an octave low
            lag = np.argmax(band >= 0.9 * best[:, None], axis=1) + lag_lo
            rows = np.arange(n)
            a, c, e = acf[rows, lag - 1], acf[rows, lag], acf[rows, lag + 1]
            den = a - 2 * c + e
            shift = np.where(np.abs(den) > 1e-9, 0.5 * (a - e) / np.where(np.abs(den) > 1e-9, den, 1), 0.0)
            f0 = rate / np.clip(lag + np.clip(shift, -0.5, 0.5), 1, None)
            midis.append(69 + 12 * np.log2(f0 / 440.0))
            confs.append(best)
    if not dbs:
        return sr, np.zeros(0), np.zeros(0, int), None, None
    db, clip = np.concatenate(dbs), np.concatenate(clips)
    return sr, db, clip, (np.concatenate(midis) if usable else None), (np.concatenate(confs) if usable else None)


def _notes(path):
    """Confident, voiced frames in semitones on a common wall clock."""
    import numpy as np

    _, db, _, midi, confidence = _measure(path, pitch=True)
    if midi is None:
        return np.empty(0), db
    loud = db > max(NO_VOICE_DB, float(db.max()) - 40)
    return np.where(loud & (confidence >= .6), midi, np.nan), db


def reference_shift(source, reference):
    """One integer transposition, independent of preview length or inference windows."""
    import numpy as np

    def center(path, label):
        notes, _ = _notes(path)
        voiced = notes[np.isfinite(notes)]
        if len(voiced) < round(.25 / HOP_S):
            raise ValueError(f"Not enough clear pitch in the {label}. Choose a voiced section or preserve the original key.")
        return float(np.median(voiced))

    return round(center(reference, "reference") - center(source, "source vocal"))


def conversion_warning(source, result, shift):
    """Flag sustained pitch or level departures, ignoring rests and isolated tracking errors."""
    import numpy as np

    a, source_db = _notes(source)
    b, result_db = _notes(result)
    n = min(len(a), len(b))
    window = round(5 / HOP_S)
    delta = b[:n] - a[:n] - shift
    for i in range(0, n, window):
        span = delta[i:i + window]
        paired = span[np.isfinite(span)]
        if len(paired) < round(1.5 / HOP_S):
            continue
        # Require agreement across most voiced frames, not a single high or low note.
        median = float(np.median(paired))
        if abs(median) > 1 and np.mean(np.abs(paired - median) < .75) >= .7:
            return {"start_s": i * HOP_S, "semitones": round(median, 1)}
    # A missing line has no pitch to compare. Require a clear voiced source
    # and a sustained level loss so a breath or a quiet passage is not flagged.
    width = round(2 / HOP_S)
    if n >= width:
        lost = np.isfinite(a[:n]) & (source_db[:n] > -35) & (result_db[:n] < source_db[:n] - 24)
        counts = np.convolve(lost, np.ones(width, dtype=int), mode="valid")
        if counts.max() >= .75 * width:
            return {"kind": "quiet", "start_s": int(counts.argmax()) * HOP_S}
    return None


def _runs(mask, shortest):
    """The frames of `mask` that lie in runs of at least `shortest` frames."""
    import numpy as np

    out = np.zeros(len(mask), bool)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(np.int8), [0]])))
    for s, e in zip(edges[::2], edges[1::2]):
        if e - s >= shortest:
            out[s:e] = True
    return out


def _target(limits):
    lo, hi, rec = limits.get("min_s"), limits.get("max_s"), limits.get("recommended_s")
    t = rec if _number(rec) and rec > 0 else DEFAULT_S
    if _number(hi) and hi > 0:
        t = min(t, hi)
    if _number(lo) and lo > 0:
        t = max(t, lo)
    return t


def analyze(path, op, limits=None) -> dict:
    """The best contiguous stretch of voice in the local recording `path` as a reference for `op` within `limits` (what
    constraints() gave, or {}): {start_s, end_s, reason, warnings}. Singing references (limits kinds has "singing") are
    also judged by their pitch range. Raises ValueError for a file that cannot be read."""
    import numpy as np

    limits = dict(limits or {})
    singing = "singing" in (limits.get("kinds") or ())
    sr, db, clip, midi, conf = _measure(path, pitch=singing)
    n = len(db)
    total = n * HOP_S
    target = _target(limits)
    lo = float(limits["min_s"]) if _number(limits.get("min_s")) and limits["min_s"] > 0 else 0.0
    hi = float(limits["max_s"]) if _number(limits.get("max_s")) and limits["max_s"] > 0 else None
    if n < 5:
        return {"start_s": 0.0, "end_s": 0.0, "reason": "no_voice", "warnings": ["no_voice"]}
    floor = float(np.percentile(db, 10))
    loud = float(np.percentile(db, 95))
    if loud < NO_VOICE_DB and float(np.max(db)) >= NO_VOICE_DB:
        # A long recording may contain only a short phrase.
        loud = float(np.percentile(db[db >= NO_VOICE_DB], 90))
    if loud < NO_VOICE_DB:
        return {"start_s": 0.0, "end_s": round(min(total, target), 2), "reason": "no_voice", "warnings": ["no_voice"]}
    # with pauses in the file its quiet tenth is the noise; without (steady singing, a clip cut tight) it is voice, and
    # frames well under the loudest are the gaps
    gate = max(floor + 6.0, loud - 30.0, NO_VOICE_DB) if loud - floor >= 12 else max(loud - 15.0, NO_VOICE_DB)
    raw = db > gate
    active = np.convolve(raw.astype(np.int8), np.ones(5, np.int8), "same") > 0  # bridge gaps under 100 ms
    long_quiet = _runs(~active, int(round(1.0 / HOP_S)))
    clipped = clip >= 2
    voiced = active & (conf >= 0.5) if conf is not None else None

    def frames(seconds):
        return max(1, int(round(seconds / HOP_S)))

    def quietest(starts, ends):
        """The noise around each stretch: the quietest 100 ms of each quarter second within it and a second either
        side, so every candidate is measured against the same local floor (the whole file's when too short)."""
        near = frames(1.0)
        starts, ends = np.maximum(starts - near, 0), np.minimum(ends + near, n)
        a, b = -(-starts // step), ends // step
        out = np.full(len(starts), floor)
        if chunks:
            span = int(max(b - a).clip(1, None)) if len(a) else 1
            pad = np.concatenate([chunk_low, np.full(span, np.inf)])
            view = np.lib.stride_tricks.sliding_window_view(pad, span)
            idx = np.clip(a, 0, len(view) - 1)
            width = b - a
            low = np.where(np.arange(span)[None, :] < width[:, None], view[idx], np.inf).min(axis=1)
            out = np.where(width > 0, low, floor)
        return out

    def cum(x):
        return np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])

    c_act, c_db, c_quiet, c_clip = cum(active), cum(np.where(active, db, 0.0)), cum(long_quiet), cum(clipped)
    # a stretch's noise: its quietest 100 ms, taken per quarter second
    smooth = np.convolve(db, np.ones(5) / 5, "same")
    step = frames(STEP_S)
    chunks = len(smooth) // step
    chunk_low = smooth[: chunks * step].reshape(chunks, step).min(axis=1) if chunks else np.zeros(0)
    if voiced is not None:
        m = np.where(voiced, midi, 0.0)
        c_v, c_m, c_m2 = cum(voiced), cum(m), cum(m * m)

    def score(starts, ends):
        L = ends - starts
        cnt = c_act[ends] - c_act[starts]
        level = np.where(cnt > 0, (c_db[ends] - c_db[starts]) / np.maximum(cnt, 1), NO_VOICE_DB)
        snr = level - quietest(starts, ends)
        out = (np.minimum(cnt / L / 0.85, 1.0) - 1.5 * (c_quiet[ends] - c_quiet[starts]) / L
               - 8.0 * (c_clip[ends] - c_clip[starts]) / L + 0.4 * np.clip((snr - 10) / 25, 0, 1)
               - 0.3 * np.clip((loud - level - 10) / 15, 0, 1) + 0.25 * np.sqrt(np.minimum(L * HOP_S / target, 1.0)))
        if voiced is not None:
            v = c_v[ends] - c_v[starts]
            mean = (c_m[ends] - c_m[starts]) / np.maximum(v, 1)
            spread = np.sqrt(np.maximum((c_m2[ends] - c_m2[starts]) / np.maximum(v, 1) - mean * mean, 0))
            out = out + 0.3 * np.clip(spread / 4.0, 0, 1) + 0.2 * np.minimum(v / L / 0.6, 1.0)
        return out

    # candidates: windows of the wanted length (and shorter ones down to the shortest allowed) every quarter second,
    # and each whole stretch of voice between pauses of a second or more that fits the longest allowed
    starts, ends = [], []
    for L in sorted({min(n, frames(x)) for x in (target, 0.75 * target, 0.5 * target) if x >= lo or x >= total}):
        a = np.arange(0, n - L + 1, step)
        if a[-1] != n - L:
            a = np.append(a, n - L)
        starts.append(a), ends.append(a + L)
    # A phrase boundary must not push Auto past the suggested length.
    cap = frames(hi or (target if op == "convert_voice/1" else 1.5 * target))
    shortest = frames(lo) if lo else 1
    edges = np.flatnonzero(np.diff(np.concatenate([[0], (~long_quiet & active).astype(np.int8), [0]])))
    seg = np.array([(a, b) for a, b in zip(edges[::2], edges[1::2]) if shortest <= b - a <= cap], dtype=int).reshape(-1, 2)
    starts.append(seg[:, 0]), ends.append(seg[:, 1])
    starts, ends = np.concatenate(starts).astype(int), np.concatenate(ends).astype(int)
    scores = score(starts, ends)
    i = int(np.argmax(scores))
    best = (float(scores[i]), int(starts[i]), int(ends[i]))
    _, s, e = best

    # trim quiet edges (keeping 100 ms), then move a cut that falls inside a word out to the nearest pause
    pad = frames(0.1)
    longest = cap if hi or op == "convert_voice/1" else max(frames(target + 1.0), e - s)
    first = s + int(np.argmax(raw[s:e])) if raw[s:e].any() else s
    last = e - int(np.argmax(raw[s:e][::-1])) if raw[s:e].any() else e
    ts, te = max(s, first - pad), min(e, last + pad)
    if te - ts >= min(shortest, e - s):
        s, e = ts, te
    look = frames(0.5)
    if s > 0 and raw[s - 1]:
        back = np.flatnonzero(~raw[max(0, s - look): s])
        if len(back) and e - (max(0, s - look) + back[-1]) <= longest:
            s = max(0, s - look) + int(back[-1])
    if e < n and raw[e]:
        fwd = np.flatnonzero(~raw[e: min(n, e + look)])
        if len(fwd) and e + int(fwd[0]) + 1 - s <= longest:
            e = e + int(fwd[0]) + 1

    L = e - s
    warnings = []
    if clipped[s:e].sum() >= 2:
        warnings.append("clipping")
    cnt = active[s:e].sum()
    level = float(db[s:e][active[s:e]].mean()) if cnt else NO_VOICE_DB
    noise = float(quietest(np.array([s]), np.array([e]))[0])
    if level - noise < 15 and noise > -50:
        warnings.append("noisy")
    if level < -35:
        warnings.append("quiet")
    if cnt / L < 0.6 or (raw[s:e].any() and long_quiet[s + int(np.argmax(raw[s:e])): e - int(np.argmax(raw[s:e][::-1]))].any()):
        warnings.append("pauses")
    if lo and L * HOP_S < lo:
        warnings.append("too_short")
    elif L * HOP_S < 0.75 * target and total < target:
        warnings.append("shorter_than_recommended")
    if voiced is not None:
        v = voiced[s:e]
        if v.sum() / L < 0.3:
            warnings.append("little_voiced")
        elif float(np.std(midi[s:e][v])) < 1.5:
            warnings.append("narrow_pitch")
    whole = s <= frames(0.25) and e >= n - frames(0.25)
    return {"start_s": round(s * HOP_S, 2), "end_s": round(min(e * HOP_S, total), 2),
            "reason": "whole_file" if whole else "best_section", "warnings": warnings}


# ------------------------------------------------------------------------------------------------ ranking
BAD = {"clipping": 0.4, "noisy": 0.4, "no_voice": 2.0, "too_short": 0.5}  # what a clip's earlier analysis found; others 0.15


def _clip_score(c, limits, target):
    if not isinstance(c, dict) or not c.get("audio"):
        return -math.inf
    score = 0.0
    lo, hi = limits.get("min_s"), limits.get("max_s")
    dur = c.get("dur")
    if not _number(dur) or dur <= 0:
        score += 0.25  # length not known: between a good fit and a poor one
    else:
        if _number(lo) and dur < lo:
            score -= 1.0 + (lo - dur) / lo
        elif _number(hi) and dur > hi:
            score -= 0.2 if limits.get("trim_supported") else 0.5
        score += 1.0 - min(abs(math.log(dur / target)) / math.log(3), 1.0)
    q = c.get("quality")
    score += 0.6 * min(max((q - 1) / 4, 0), 1) if _number(q) else 0.3  # MOS, 1-5
    sim = c.get("own_sim")
    if _number(sim):
        score += 0.4 * min(max(sim, 0), 1)
    for w in c.get("warnings") or ():
        score -= BAD.get(w, 0.15)
    kinds = set(limits.get("kinds") or ())
    has = set(c.get("kinds") or ()) | ({c["kind"]} if isinstance(c.get("kind"), str) else set())
    if kinds & has:
        score += 0.2
    if limits.get("needs_text") and not (c.get("text") or "").strip():
        score -= 0.5
    mood = limits.get("mood")
    if mood and c.get("emotion") == mood:
        score += 0.3
    return score


def rank_clips(refs, op, limits=None) -> list:
    """The bank clips `refs` (dicts with audio, and when known dur, quality, own_sim, text, emotion, kind/kinds and an
    earlier analysis's warnings), best reference for `op` within `limits` first. Clips with no audio come last; ties
    keep the bank's order. The clips themselves are returned, unchanged."""
    limits = dict(limits or {})
    target = _target(limits)
    if op == "speak/1" and "singing" not in limits.get("kinds", []):
        limits.setdefault("mood", "neutral")
    scored = [(_clip_score(c, limits, target), i, c) for i, c in enumerate(refs or ())]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [c for _, _, c in scored]
