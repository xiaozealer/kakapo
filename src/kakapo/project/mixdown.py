"""Mixing a project down to one piece of audio, exporting it, and the peaks a waveform is drawn from.

Each clip plays its chosen take between its trim points, resampled to the project's rate (here, at mixdown; a take is
never stored resampled), brought to the project's channel count, scaled by its own gain and its track's, and placed at
its start. Muted tracks and muted clips are left out; when any track is soloed, only soloed tracks play."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import portable
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import MAX_S, Project, ProjectError, duration, resolve
from kakapo.storage import atomic_write

try:
    import soxr
except ImportError:  # the plain linear resampler below is used instead
    soxr = None

RESAMPLER = "soxr" if soxr is not None else "linear"
CEILING = 10 ** (-1.0 / 20)  # the limiter's ceiling: -1 dBFS, room for an MP3 encoder's overshoot
LIMIT_WINDOW_S = 0.005  # how far ahead and behind the limiter looks, and how smoothly it moves


@dataclass
class Mix:
    audio: np.ndarray  # float32, shape (frames, channels)
    sample_rate: int
    resampler: str  # "soxr" or "linear": which one resampled the takes whose rate differed
    peak_before_limit: float

    @property
    def duration_s(self) -> float:
        return len(self.audio) / float(self.sample_rate)


# ---------------- small pieces, each usable alone
def resample(x: np.ndarray, sr_in: int, sr_out: int, method: str | None = None) -> np.ndarray:
    """x (frames, channels) from sr_in to sr_out. method: "soxr" or "linear" (default: soxr when importable)."""
    if sr_in == sr_out or len(x) == 0:
        return x.astype(np.float32, copy=False)
    method = method or RESAMPLER
    if method == "soxr" and soxr is not None:
        return np.asarray(soxr.resample(x, sr_in, sr_out, quality="HQ"), dtype=np.float32).reshape(-1, x.shape[1])
    n_out = int(round(len(x) * sr_out / sr_in))
    t_out = np.arange(n_out, dtype=np.float64) * (sr_in / sr_out)
    t_in = np.arange(len(x), dtype=np.float64)
    return np.stack([np.interp(t_out, t_in, x[:, ch]) for ch in range(x.shape[1])], axis=1).astype(np.float32)


def to_channels(x: np.ndarray, channels: int) -> np.ndarray:
    """Mono to stereo by copying; stereo (or more) to mono by averaging; more than two to stereo through mono."""
    have = x.shape[1]
    if have == channels:
        return x
    mono = x.mean(axis=1, keepdims=True) if have > 1 else x
    return mono if channels == 1 else np.repeat(mono, channels, axis=1)


def _running_min(g: np.ndarray, half: int) -> np.ndarray:
    """min of g over [i - half, i + half] for every i (van Herk / Gil-Werman, O(n))."""
    w = 2 * half + 1
    n = len(g)
    pad = np.concatenate([np.ones(half, g.dtype), g, np.ones(half + (-(n + 2 * half)) % w, g.dtype)])
    blocks = pad.reshape(-1, w)
    pre = np.minimum.accumulate(blocks, axis=1).ravel()
    suf = np.minimum.accumulate(blocks[:, ::-1], axis=1)[:, ::-1].ravel()
    return np.minimum(suf[:n], pre[w - 1:w - 1 + n])


def limit(x: np.ndarray, sample_rate: int, ceiling: float = CEILING) -> np.ndarray:
    """A look-ahead peak limiter: audio below the ceiling is left exactly as it is; around a louder peak the gain dips
    smoothly so no sample exceeds the ceiling."""
    if len(x) == 0:
        return x
    peak = np.abs(x).max(axis=1)
    if peak.max() <= ceiling:
        return x
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-12))
    half = max(1, int(LIMIT_WINDOW_S * sample_rate))
    g = _running_min(need, half)  # every value within half of i is at most need there
    k = np.ones(half + 1) / (half + 1)
    smooth = np.convolve(np.pad(g, (half // 2, half - half // 2), mode="edge"), k, mode="valid")  # a mean of values each <= need[i]
    out = x * smooth[:, None].astype(np.float32)
    return np.clip(out, -ceiling, ceiling).astype(np.float32)


def fade_out(x: np.ndarray, sr: int, seconds) -> np.ndarray:
    """x with its last `seconds` faded to silence along a raised-cosine curve (gentle at both ends of the fade); a fade
    longer than x fades all of it."""
    n = min(len(x), int(round(float(seconds or 0) * sr)))
    if n <= 0:
        return x
    x = x.copy()
    x[-n:] *= (0.5 * (1 + np.cos(np.linspace(0, np.pi, n, dtype=np.float32))))[:, None]
    return x


def read_take(path, trim) -> tuple[np.ndarray, int]:
    """Read exactly the selected range and its terminal fade, before timeline gain and pan."""
    info = sf.info(str(path))
    sr = int(info.samplerate)
    start = max(0, int(round(float(trim.get("start_s") or 0.0) * sr)))
    end = trim.get("end_s")
    stop = info.frames if end is None else min(info.frames, int(round(float(end) * sr)))
    if stop <= start:
        return np.zeros((0, info.channels), np.float32), sr
    x, _ = sf.read(str(path), start=start, stop=stop, dtype="float32", always_2d=True)
    return fade_out(x, sr, trim.get("fade_out_s")), sr


def playing_tracks(project: Project):
    soloed = [t for t in project.tracks if t.solo]
    return [t for t in (soloed or project.tracks) if not t.mute]


def unmuted_clips(project, track):
    """Filter after resolving timing. Muting a clip never changes subsequent placements."""
    for cid in track.clips:
        clip = project.clips.get(cid)
        if clip is not None and not clip.mute:
            yield clip


# ---------------- the mix
def mix(project: Project, artifacts: ArtifactStore, channels: int | None = None, sample_rate: int | None = None,
        apply_limit: bool = True, resampler: str | None = None) -> Mix:
    """The project mixed to float32 (frames, channels) at its rate and channel count (or those given)."""
    sr = int(sample_rate or project.sample_rate)
    ch = int(channels or project.channels)
    take_dur = lambda k: _dur(artifacts, k)  # noqa: E731
    times = resolve(project, take_dur)
    length = duration(times)
    if not np.isfinite(length) or length > MAX_S:  # refused before anything is allocated
        raise ProjectError(f"This project is longer than 24 hours ({MAX_S:g} seconds), more than can be mixed.")
    # Resolve timestamps can add one ULP to an exact frame boundary after a split or merge.
    total = int(np.ceil(np.nextafter(length * sr, 0.0)))
    out = np.zeros((total, ch), np.float32)
    for t in playing_tracks(project):
        for c in unmuted_clips(project, t):
            cid = c.id
            if c.take is None or cid not in times:
                continue
            try:
                path = artifacts.path(c.take)
            except KeyError:
                continue
            try:
                x, take_sr = read_take(path, c.trim)
            except RuntimeError as ex:
                raise ProjectError(f"The take of clip {cid} cannot be read as audio.") from ex
            x = to_channels(resample(x, take_sr, sr, resampler), ch)
            x = x * np.float32(10 ** ((c.gain_db + t.gain_db) / 20.0))
            if ch == 2 and c.pan:
                # Equal power on a duplicated mono voice, independent balance on stereo.
                # Centre and mono exports keep the original levels. See pjOutput.
                x *= np.sqrt([1 - c.pan, 1 + c.pan], dtype=np.float32)
            at = int(round(times[cid][0] * sr))
            n = min(len(x), max(0, total - at))
            if at + len(x) > len(out):  # rounding can make a resampled take a sample longer than its slot
                out = np.concatenate([out, np.zeros((at + len(x) - len(out), ch), np.float32)])
                n = len(x)
            out[at:at + n] += x[:n]
    peak = float(np.abs(out).max()) if out.size else 0.0
    if apply_limit:
        out = limit(out, sr)
    return Mix(out, sr, resampler or RESAMPLER, peak)


def _dur(artifacts, key):
    try:
        return artifacts.record(key).get("dur")
    except KeyError:
        return None


def export(project: Project, artifacts: ArtifactStore, out_path, fmt: str = "wav", channels: int | None = None,
           bitrate: str = "192k", mark: dict | bool | None = None) -> dict:
    """Write the limited mix to out_path as WAV (24-bit, soundfile) or MP3 (ffmpeg), with the AI mark in its tags
    (marking.py; mark: marking.fields() of what made it, default AI-made by models not named; False: no mark, for a
    mix of recordings no model touched). Returns
    {"path", "duration_s", "sample_rate", "channels", "resampler", "peak_before_limit"}."""
    from kakapo import marking

    mark = marking.fields() if mark is None or mark is True else mark or {}
    if fmt not in ("wav", "mp3"):
        raise ProjectError("A project exports as wav or mp3.")
    m = mix(project, artifacts, channels=channels)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "wav":
        fd, tmp = tempfile.mkstemp(dir=out_path.parent, suffix=".wav.tmp")
        os.close(fd)
        try:
            marking.write_wav(tmp, m.audio, m.sample_rate, "PCM_24", mark)
            portable.replace(tmp, out_path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    else:
        from kakapo import config

        config.ensure_ffmpeg()
        # beside the export: a rename cannot cross disks (the system's temporary folder may be on another)
        with tempfile.TemporaryDirectory(dir=out_path.parent, prefix=".mix-") as d:
            wav = os.path.join(d, "mix.wav")
            sf.write(wav, m.audio, m.sample_rate, subtype="FLOAT", format="WAV")
            tmp = os.path.join(d, "mix.mp3")
            try:
                r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", wav, "-c:a", "libmp3lame",
                                    "-b:a", bitrate, *marking.ffmpeg_args(mark), "-id3v2_version", "3", tmp], capture_output=True, text=True)
            except FileNotFoundError:
                raise ProjectError("MP3 export needs ffmpeg, which is not installed.") from None
            if r.returncode:
                raise ProjectError("ffmpeg could not write the MP3.")
            portable.replace(tmp, out_path)
    return {"path": str(out_path), "duration_s": m.duration_s, "sample_rate": m.sample_rate, "channels": m.audio.shape[1],
            "resampler": m.resampler, "peak_before_limit": m.peak_before_limit}


# ---------------- waveform peaks
def peaks(path, n: int = 800, cache: bool = True) -> dict:
    """{"peaks": [[min, max], ...] (n buckets over the whole file, all channels), "dur": seconds}, cached beside the
    file as <name>.peaks-<n>.json."""
    n = int(n)
    if not 1 <= n <= 100000:
        raise ProjectError("Ask for between 1 and 100000 peaks.")
    path = Path(path)
    cached = path.with_name(f"{path.stem}.peaks-{n}.json")
    if cache and cached.is_file():
        try:
            with open(cached, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    try:
        info = sf.info(str(path))
    except RuntimeError:
        raise ProjectError("This artifact is not audio that can be drawn.") from None
    frames = info.frames
    edges = np.linspace(0, frames, n + 1).astype(np.int64)
    lo = np.zeros(n, np.float32)
    hi = np.zeros(n, np.float32)
    seen = np.zeros(n, bool)
    pos = 0
    block = 1 << 18
    for x in sf.blocks(str(path), blocksize=block, dtype="float32", always_2d=True):
        m_lo, m_hi = x.min(axis=1), x.max(axis=1)
        idx = np.searchsorted(edges, np.arange(pos, pos + len(x)), side="right") - 1
        idx = np.clip(idx, 0, n - 1)
        bl = np.full(n, np.inf, np.float32)
        bh = np.full(n, -np.inf, np.float32)
        np.minimum.at(bl, idx, m_lo)
        np.maximum.at(bh, idx, m_hi)
        hit = np.isfinite(bl)
        lo[hit] = np.where(seen[hit], np.minimum(lo[hit], bl[hit]), bl[hit])
        hi[hit] = np.where(seen[hit], np.maximum(hi[hit], bh[hit]), bh[hit])
        seen |= hit
        pos += len(x)
    out = {"peaks": [[round(float(a), 4), round(float(b), 4)] for a, b in zip(lo, hi)],
           "dur": frames / float(info.samplerate)}
    if cache:
        try:
            atomic_write(cached, json.dumps(out).encode())
        except OSError:
            pass
    return out
