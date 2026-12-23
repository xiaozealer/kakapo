"""Join generated lines into one recording: the pauses between lines, the lines' levels, the ffmpeg concat list and the
pass that joins it (join)."""
import hashlib
import os
import re
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import numpy as np
import soundfile as sf

from kakapo.storage import atomic_output
from kakapo.tts.audio import write_gain


def line_gaps(voices, pace):
    """Seconds of silence after each line but the last: longer when the next line is another voice."""
    return [pace["gap_same"] if a == b else pace["gap_change"] for a, b in zip(voices, voices[1:])]


def _derived(path, cache_dir, operation):
    # Basenames and the fractional part of a timestamp can coincide across
    # chapters. Keep the source stem first so forgetting a voice removes copies.
    st = os.stat(path)
    key = (os.path.realpath(path), st.st_mtime_ns, st.st_size, operation)
    digest = hashlib.sha256(repr(key).encode()).hexdigest()[:20]
    stem = os.path.splitext(os.path.basename(path))[0][:48]
    return os.path.join(cache_dir, f"{stem}_{digest}.wav")


def at_rate(path, sr, cache_dir):
    """The line's audio at sample rate `sr`: the file itself, or a resampled copy kept in the cache (lines of a chapter
    can come from speech models with different rates: IndexTTS 22.05 kHz, VoxCPM2 48 kHz; ffmpeg's concat needs one)."""
    if sf.info(path).samplerate == sr:
        return path
    out = _derived(path, cache_dir, ("rate", sr))
    if not os.path.exists(out):
        with atomic_output(out) as tmp:
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", path, "-ar", str(sr),
                            "-ac", "1", "-c:a", "pcm_s16le", tmp], check=True)
    return out


KEEP_DB = 2.0  # how far a line's own loudness may stay from the chapter's (chosen by ear against 0 and against no levelling)
TARGET_LUFS = -20.0  # an exported chapter's loudness (the studio's loudnorm; ACX-style)


def lufs(path):
    """Integrated loudness in LUFS, or None for a line too short or quiet to measure."""
    stat = os.stat(path)
    return _measure(os.path.realpath(path), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=4096)
def _measure(path, mtime_ns, size):
    # A fresh take at the same path invalidates the measurement. Bound memory over long editing sessions.
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
    values = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    return float(values[-1]) if values and float(values[-1]) > -70 else None


def levels(files, asked=None, keep=KEEP_DB):
    """(the gain in dB for each line, the chapter's own loudness in LUFS or None), so a chapter's lines sound alike in
    loudness. A line's loudness, less what was asked for it (asked: dB per line from the Loudness slider and the volume
    target, kept as asked), is brought to within `keep` dB of the chapter's median: a shout stays a little louder and a
    whisper a little quieter, while a voice recorded quieter or a short line that came out low no longer jumps out
    (measured on The Selfish Giant: neighbouring lines more than 3 dB apart, 25 of 88 after the chapter-wide levelling
    alone, 13 with this). The lines are measured several at once (192 lines: 9 s one at a time, 1.1 s eight at once)."""
    asked = asked or [0.0] * len(files)
    with ThreadPoolExecutor(8) as pool:
        loud = list(pool.map(lufs, files))
    own = [None if x is None else x - (a or 0.0) for x, a in zip(loud, asked)]
    known = [x for x in own if x is not None]
    if len(known) < 2:
        return [0.0] * len(files), None
    med = statistics.median(known)
    return [0.0 if x is None else round(max(-keep, min(keep, x - med)) - (x - med), 1) for x in own], med


def level_gains(files, asked=None, keep=KEEP_DB):
    """The gain (dB) for each line of a chapter that is joined: levels() without the chapter's loudness."""
    return levels(files, asked, keep)[0]


def gained(path, gain_db, cache_dir):
    """The line with a gain applied (a copy kept in the cache; the file itself at 0 dB). Raised peaks go through the
    speech engine's look-ahead limiter, so a quiet line brought up does not clip."""
    if abs(gain_db) < 0.1:
        return path
    out = _derived(path, cache_dir, ("gain", gain_db))
    if not os.path.exists(out):
        write_gain(path, out, gain_db, subtype="PCM_16")
    return out


def write_concat_list(files, gaps, list_path, cache_dir, gains=None):
    """Write an ffmpeg concat list of the line files with silence files between them (at the first line's sample rate;
    a line at another rate is resampled to it; gains: dB per line, from level_gains)."""
    sr = sf.info(files[0]).samplerate
    with open(list_path, "w") as f:
        for i, x in enumerate(files):
            f.write(f"file '{at_rate(gained(x, gains[i], cache_dir) if gains else x, sr, cache_dir)}'\n")
            if i < len(gaps) and gaps[i] > 0:
                frames = int(sr * gaps[i])
                g = os.path.join(cache_dir, f"silence_{frames}_{sr}.wav")
                if not os.path.exists(g):
                    with atomic_output(g) as tmp:
                        sf.write(tmp, np.zeros(frames, dtype=np.int16), sr)
                f.write(f"file '{g}'\n")
    return list_path


def join(list_path, out_args, levels=None, rate=44100, plain_rate=None, log=None) -> bool:
    """One ffmpeg pass over a concat list (write_concat_list) to out_args (the output's own arguments, its file last):
    through the loudness filter `levels` and then at `rate`. With no levels, or when that pass fails (loudnorm on (near)
    silence can), the lines keep the level they have, at plain_rate (else rate). Returns whether the levels were applied."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", list_path]
    if levels:
        r = subprocess.run(cmd + ["-af", f"{levels},aresample={rate}", *out_args], capture_output=True)
        if not r.returncode:
            return True
        if log:
            log(f"levelling failed ({r.stderr.decode('utf-8', 'replace').strip()[-200:]}); joined without it")
    subprocess.run(cmd + ["-af", f"aresample={plain_rate or rate}", *out_args], check=True, capture_output=True)
    return False


def joined_lufs(files, gains=None):
    """The integrated loudness (LUFS) of these lines joined, each at its gain (dB, from level_gains), or None when none
    can be measured: their mean power over their lengths, from each one's own loudness (the pauses between them are
    silence, which the meter's gate leaves out). Measures nothing new: lufs() has each line already."""
    gains = gains or [0.0] * len(files)
    power = secs = 0.0
    for f, g in zip(files, gains):
        x = lufs(f)
        if x is not None:
            d = sf.info(f).duration
            power += d * 10 ** ((x + g) / 10)
            secs += d
    return 10 * np.log10(power / secs) if secs else None
