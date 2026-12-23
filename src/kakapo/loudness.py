"""Pitch and loudness of generated speech, for the speech engine's pitch and volume targets (tts/engine.py synth_target).
Runs in the studio's environment (librosa); the speech worker never imports it."""
import librosa
import numpy as np
import soundfile as sf


def measure(path):
    """Median pitch (Hz, pYIN over voiced frames; None when there are too few) and RMS level (dB) of a wav."""
    y, sr = sf.read(path, dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    level = float(20 * np.log10(np.sqrt(np.mean(y ** 2)) + 1e-9)) if len(y) else -120.0
    if sr != 22050:
        y, sr = librosa.resample(y, orig_sr=sr, target_sr=22050), 22050
    f = np.array([])
    for frame in (1024, 512):  # long frames suit low voices; a short shouted word ("跑！") only shows voicing in short ones
        f0, voiced, _ = librosa.pyin(y, fmin=60, fmax=600, sr=sr, frame_length=frame)
        f = f0[voiced & ~np.isnan(f0)]
        if len(f) >= 5:
            break
    return {"f0": float(np.median(f)) if len(f) >= 3 else None, "level": level}  # a one-syllable shout has few voiced frames
