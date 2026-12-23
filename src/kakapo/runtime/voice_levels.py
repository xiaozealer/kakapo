"""Level voice inputs on private copies, then follow the performance on timed conversions.

One gain for the whole input so the worker hears the original dynamics. Measure all channels
together in 50 ms windows. Only the converted output gets a slow, time-varying correction.
"""
from __future__ import annotations

import math
import tempfile
from contextlib import contextmanager
from pathlib import Path

REFERENCE_DB = -20.0
QUIET_SOURCE_DB = -26.0
MAX_BOOST_DB = 24.0
CEILING_DB = -1.0
WINDOW_S = .05
BLOCK_WINDOWS = 200


def active_db(power):
    """Mean level of active windows, excluding pauses and digital silence."""
    import numpy as np

    active = power[power > max(power.max(initial=0.) * 10 ** (-35 / 10), 1e-6)]
    return float(10 * np.log10(active.mean())) if len(active) else None


def _profile(path):
    import numpy as np
    import soundfile as sf

    powers, peaks = [], []
    with sf.SoundFile(path) as f:
        hop = max(1, round(f.samplerate * WINDOW_S))
        for x in f.blocks(blocksize=hop * BLOCK_WINDOWS, dtype="float32", always_2d=True):
            if not np.isfinite(x).all():
                raise ValueError("Invalid samples in the voice recording.")
            starts = np.arange(0, len(x), hop)
            powers.append(np.add.reduceat(np.mean(x * x, axis=1), starts) / np.minimum(hop, len(x) - starts))
            peaks.append(np.maximum.reduceat(np.abs(x).max(axis=1), starts))
    if not powers:
        raise ValueError("Choose a nonempty voice recording.")
    return np.concatenate(powers), np.concatenate(peaks)


def _gain(power, peaks, reference):
    import numpy as np

    db = active_db(power)
    if db is None:
        return 0.
    change = REFERENCE_DB - db if reference else max(0., QUIET_SOURCE_DB - db)
    return min(change, MAX_BOOST_DB, CEILING_DB - 20 * math.log10(float(np.max(peaks))))


def _write(path, dest, gain_db):
    """Linear interpolation of gain in dB with one shared curve across channels."""
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(path) as src:
        rate = src.samplerate
        hop = max(1, round(rate * WINDOW_S))
        subtype = "PCM_16" if src.subtype == "PCM_16" else "PCM_24"
        with sf.SoundFile(dest, "w", rate, src.channels, format="WAV", subtype=subtype) as out:
            for i, x in enumerate(src.blocks(blocksize=hop * BLOCK_WINDOWS, dtype="float32", always_2d=True)):
                if np.isscalar(gain_db):
                    x *= 10 ** (gain_db / 20)
                else:
                    first = i * BLOCK_WINDOWS
                    curve = gain_db[first:first + BLOCK_WINDOWS + 1]
                    db = np.interp(np.arange(len(x)) / hop, np.arange(len(curve)), curve)
                    x *= np.power(10., db[:, None] / 20)
                out.write(x)


def _curve(source, output, peaks):
    """Correct phrase-level drift. Ignore rests, cap correction and protect neighbouring peaks."""
    import numpy as np

    # Both arrays use the same wall clock even when the model changes sample rate.
    n = len(output)
    x = np.zeros(n)
    x[:min(n, len(source))] = source[:n]
    window = np.hanning(min(33, n if n % 2 else n - 1))
    window /= window.sum()
    # Extend the end levels so short takes do not fade at either boundary.
    def smooth(p):
        return np.convolve(np.pad(p, len(window) // 2, mode="edge"), window, "valid")

    a, b = smooth(x), smooth(output)
    valid = (a > max(a.max() * .001, 1e-6)) & (b > np.maximum(a * .004, 1e-6))
    change = np.zeros(n)
    change[valid] = np.clip(10 * np.log10(a[valid] / b[valid]), -12, 12)
    change = smooth(change)
    # Both ends of each interpolated block must respect its peak, even for a single transient.
    edges = np.pad(change, 1, mode="edge")
    correction = (edges[1:] + edges[:-1]) / 2
    caps = CEILING_DB - 20 * np.log10(np.maximum(peaks, 1e-9))
    cap = np.pad(caps, 1, mode="edge")
    return np.minimum(correction, np.minimum(cap[:-1], cap[1:]))


def _path(uri):
    return Path(str(uri).removeprefix("file://"))


@contextmanager
def inputs(op, items):
    """Yield worker requests without changing the cache identities or the user's recordings."""
    if op not in ("convert_voice/1", "speak/1") or not any((it.get("voice") or {}).get("refs") for it in items):
        yield items
        return
    with tempfile.TemporaryDirectory(prefix="studio-levels-") as tmp:
        copies = {}

        def prepare(uri, reference):
            k = (uri, reference)
            if k not in copies:
                path = _path(uri)
                # The worker owns validation of missing files and provider-specific URIs.
                if not path.is_file():
                    return uri
                power, peaks = _profile(path)
                gain = _gain(power, peaks, reference)
                if abs(gain) >= .1:
                    dest = Path(tmp) / f"{len(copies)}.wav"
                    _write(path, dest, gain)
                    uri = str(dest)
                copies[k] = uri
            return copies[k]

        batch = []
        for item in items:
            voice = item.get("voice") or {}
            if not voice.get("refs"):
                batch.append(item)
                continue
            refs = [{**ref, "audio": prepare(ref["audio"], True)} for ref in voice["refs"]]
            prepared = {**item, "voice": {**voice, "refs": refs}}
            if op == "convert_voice/1":
                prepared["audio"] = prepare(item["audio"], False)
            batch.append(prepared)
        yield batch


def match_outputs(items, results):
    """Only process the requested output path. Never edit a worker-supplied alternate path."""
    from kakapo.storage import atomic_output

    for item, result in zip(items, results):
        if not result.get("ok"):
            continue
        uri = (result.get("audio") or {}).get("uri")
        if not uri or not item.get("out"):
            continue
        path = _path(item["out"])
        if path != _path(uri) or not path.is_file():
            continue
        source, _ = _profile(_path(item["audio"]))
        output, peaks = _profile(path)
        curve = _curve(source, output, peaks)
        with atomic_output(path) as dest:
            _write(path, dest, curve)
