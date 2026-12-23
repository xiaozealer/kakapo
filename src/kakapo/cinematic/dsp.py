"""Bounded, deterministic stereo synthesis for local scene previews."""

from __future__ import annotations

import numpy as np

RATE = 44100


def frames(seconds):
    return round(seconds * RATE)


def gain(db):
    return np.float32(10 ** (db / 20))


def ramp(size):
    return np.sin(np.linspace(0, np.pi / 2, size, dtype=np.float32)) ** 2


def fade(audio, attack=0.005, release=0.06):
    """Apply a gentle attack and release in place."""
    for wave, seconds in ((audio, attack), (audio[::-1], release)):
        n = min(len(audio) // 2, frames(seconds))
        if n:
            wave[:n] *= ramp(n)[:, None] if wave.ndim == 2 else ramp(n)
    return audio


def stereo(mono, position=0.0):
    """Position may be a fixed seat or a continuous movement across the room."""
    return np.column_stack((mono * np.sqrt(1 - position), mono * np.sqrt(1 + position))).astype(np.float32)


def add(dest, at, src):
    start = frames(at)
    n = min(len(dest) - start, len(src))
    if n > 0:
        dest[start:start + n] += src[:n]


def level(audio, target, ceiling):
    """RMS leaves dynamics intact. Cap the transient to protect dialogue."""
    peak = float(np.max(np.abs(audio), initial=0))
    rms = np.sqrt(np.mean(np.square(audio), dtype=np.float64))
    return audio * np.float32(min(gain(target) / max(rms, 1e-8), gain(ceiling) / max(peak, 1e-8)))


def noise(size, low, high, rng):
    """Independent band-limited air in overlapping blocks. No stored loops."""
    block = min(131072, max(2048, 1 << (size - 1).bit_length()))
    window = np.sin(np.linspace(0, np.pi, block, endpoint=False))
    f = np.fft.rfftfreq(block, 1 / RATE)
    response = np.minimum(1, f / low) ** 2 / (1 + (f / high) ** 4)
    out = np.zeros(size, dtype=np.float32)
    for start in range(-block // 2, size, block // 2):
        phase = rng.standard_normal(len(f)) + 1j * rng.standard_normal(len(f))
        data = np.fft.irfft(phase * response) * window
        lo, hi = max(0, -start), min(block, size - start)
        out[start + lo:start + hi] += data[lo:hi]
    return out / max(1e-12, np.std(out))


def room(audio, amount=0.26):
    """Short, asymmetric early reflections and a low, dark diffuse return."""
    mono = np.mean(audio, axis=1)
    result = audio.copy()
    for channel in (0, 1):
        # The first reflection is never a sample-synchronous copy.
        for i, (delay, strength) in enumerate(((0.017, .56), (.029, .41), (.049, -.28), (.074, .27), (.115, .19), (.173, -.13), (.232, .08))):
            shift = frames(delay * (1.12 if (i + channel) % 2 else 0.94))
            if shift < len(audio):
                result[shift:, channel] += mono[:-shift] * np.float32(amount * strength)
    return result


def pressure(dialogue):
    """One slowly moving sidechain. Open the bed only for genuine pauses."""
    hop = RATE // 50
    blocks = np.pad(dialogue, ((0, -len(dialogue) % hop), (0, 0))).reshape(-1, hop, 2)
    db = 10 * np.log10(np.square(blocks).mean(axis=(1, 2)) + 1e-12)
    active = np.clip((db + 51) / 16, 0, 1)
    held = np.lib.stride_tricks.sliding_window_view(np.pad(active, (14, 7)), 22).max(axis=1)
    # Reduce beds farther behind very quiet lines. Never boost room noise.
    strong = np.lib.stride_tricks.sliding_window_view(np.pad(db, (20, 20), constant_values=-120), 41).max(axis=1)
    depth = held * (5 + np.clip((-25 - strong) * .8, 0, 9))
    smooth = np.hanning(17)
    curve = np.convolve(np.pad(depth, 8, mode="edge"), smooth / smooth.sum(), mode="valid")
    return np.interp(np.arange(len(dialogue)), np.arange(len(curve)) * hop, curve).astype(np.float32)
