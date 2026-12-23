"""Advisory signal checks for speech takes, with optional local calibration.

A flag points to a place to listen. No result can authorize a retry.
"""

from __future__ import annotations

import numpy as np
import soundfile as sf

from .reviewer import calibration

_ACTIONS = {
    "click": "Listen for a click or an abrupt splice. Check the edit before adding a short crossfade.",
    "hidden_clipping": "Listen for distortion from flattened peaks. Lowering playback volume cannot restore lost detail.",
}

_MODELS = {key: calibration.model(key) for key in _ACTIONS}
_CLICK_FALLBACK = calibration.model("click_fallback")
MODEL_ID = "kakapo.artifacts-v2" if _CLICK_FALLBACK is not None else "kakapo.artifacts-dsp-v1"


def _windows(x, width):
    """Fixed-length views including one final overlapping window for the tail."""
    cells = x[: len(x) - len(x) % width].reshape(-1, width)
    starts = np.arange(len(cells)) * width
    if len(x) % width:
        return np.append(starts, len(x) - width), np.vstack([cells, x[-width:]])
    return starts, cells


def _contrast(y, radius, gap, target):
    """Compare the central discontinuity with the strongest nearby variation."""
    left, right = y[:, : radius - gap], y[:, -radius + gap :]
    peak = np.maximum(np.abs(left).max(axis=1), np.abs(right).max(axis=1))
    return target / (peak + 1e-4)


def _clicks(x, width):
    """Look at one candidate discontinuity per 8 ms cell with 4 ms of context on either side."""
    slope = np.diff(x)
    radius = width // 2
    starts, cells = _windows(slope[radius:-radius], width)
    strongest = np.argmax(np.abs(cells), axis=1) + radius + starts
    ix = strongest[np.abs(slope[strongest]) > 0.025]
    patch = np.lib.stride_tricks.sliding_window_view(slope, 2 * radius + 1)[ix - radius]
    # An isolated digital edge has little surrounding high-frequency energy.
    # Speech and sharp, resonant attacks often have a much larger absolute jump.
    d2 = np.diff(patch, axis=1)
    d3 = np.diff(d2, axis=1)
    jump = np.abs(patch[:, radius])
    crest2 = np.abs(d2[:, radius - 1 : radius + 1]).max(axis=1)
    crest3 = np.abs(d3[:, radius - 2 : radius + 1]).max(axis=1)

    # Edges of plucked notes can be steep, but usually keep rising over
    # several samples. A single bad sample can return just as quickly.
    slope_ratio = patch[:, [radius - 1, radius + 1]] / patch[:, radius, None]
    following = np.maximum(slope_ratio.max(axis=1), 0)
    # Surrounding waveform can rise naturally from quiet into an instrument
    # attack. A click is more conspicuous when both flanks stay quiet.
    around = np.lib.stride_tricks.sliding_window_view(x, 2 * radius + 1)[ix - radius]
    left = np.abs(around[:, : radius // 2]).max(axis=1)
    right = np.abs(around[:, -radius // 2 :]).max(axis=1)
    imbalance = np.abs(right - left) / (np.minimum(left, right) + jump * 0.1)
    features = np.column_stack(
        [
            imbalance,
            following,
            _contrast(patch, radius, 3, jump),
            _contrast(d2, radius, 4, crest2),
            _contrast(d3, radius, 5, crest3),
            crest2 / jump,
            crest3 / jump,
        ]
    )
    return ix + 1, np.log1p(np.minimum(features, 100))


# Center-normalized seventh differences of a step and of either edge of a single bad sample.
_CLICK_SHAPES = np.array(
    [
        [0, 1, -6, 15, -20, 15, -6, 1, 0],
        [0, 1, -7, 21, -35, 35, -21, 7, -1],
        [1, -7, 21, -35, 35, -21, 7, -1, 0],
    ],
    dtype="float32",
)
_CLICK_SHAPES /= _CLICK_SHAPES[:, 4, None].copy()


# Seventh differences of a continuous ramp starting at sample zero,
# centered on each of its two equally strong lobes. A pitch change can
# change slope without an amplitude jump.
_RAMP_SHAPES = np.array([[0, 0, 1, -5, 10, -10, 5, -1, 0], [0, -1, 5, -10, 10, -5, 1, 0, 0]], dtype="float32") / 10


def _sharp_clicks(x, width, *, reject_ramps=True):
    """One strongest seventh difference per 8 ms, with 4 ms context on either side.

    Training includes every proposal. At runtime a click must also fit a
    step or impulse more closely than either continuous ramp template.
    """
    r = width // 2
    d = np.diff(x)
    g = np.diff(d, n=6) / 20
    starts, cells = _windows(g[r:-r], width)
    ix = np.abs(cells).argmax(axis=1) + starts + r
    ix = ix[np.abs(g[ix]) > 0.022]
    if not ix.size:
        return ix, np.empty((0, 11))

    def patch(y, offset):
        return np.lib.stride_tricks.sliding_window_view(y, 2 * r + 1)[ix - r + offset]

    high = patch(g, 0)
    slope = patch(d, 3)
    levels = np.abs(patch(x, 3))
    edge = np.abs(high[:, r])
    jump = np.abs(slope[:, r]) + 1e-5
    d2 = np.diff(slope, axis=1)
    curvature = np.abs(d2[:, r - 1 : r + 1]).max(axis=1)

    # Compare energy on the flanks. A naturally sharp entrance can have a quiet left side.
    sides = [levels[:, : r // 2], levels[:, -r // 2 :]]
    left, right = [a.max(axis=1) for a in sides]
    imbalance = np.abs(right - left) / (np.minimum(left, right) + edge * 0.1)
    lr = [np.sqrt(np.mean(y**2, axis=1)) for y in sides]
    ratio = (np.maximum(*lr) + 1e-6) / (np.minimum(*lr) + edge * 0.02)

    # Reject high-frequency vowels and noisy consonants without the step or impulse shape.
    pattern = high[:, r - 4 : r + 5] / high[:, r, None]
    error = np.abs(pattern[:, None] - _CLICK_SHAPES).max(axis=2).min(axis=1)
    adjacent = np.maximum(np.mean(high[:, : r - 6] ** 2, axis=1), np.mean(high[:, r + 7 :] ** 2, axis=1))
    fit = edge / (error * edge + np.sqrt(adjacent + 1e-8))

    # A flat-topped crest can contain sharp corners. Distinguish these from isolated bad samples.
    pos = levels[:, r : r + 2].max(axis=1)
    peak = levels.max(axis=1)
    repeated = np.sum(levels > peak[:, None] * 0.995, axis=1) * (pos >= peak * 0.993)
    pre = np.abs(slope[:, r - 6 : r - 1]).max(axis=1)
    post = np.abs(slope[:, r + 2 : r + 7]).max(axis=1)

    first = _contrast(slope, r, 3, jump).astype(np.float64)
    second = _contrast(d2, r, 4, curvature).astype(np.float64)
    seventh = _contrast(high, r, 6, edge).astype(np.float64)
    props = np.column_stack([imbalance, ratio, first, second, seventh, fit, repeated])
    logs = np.log1p(np.minimum(props, 100))
    cap = (pos / (peak + 1e-4)).astype(np.float64) >= 0.993
    flank = (np.minimum(pre, post) / edge).astype(np.float64)
    conditioned = np.column_stack(
        [
            cap / (1 + first),
            cap / (1 + second),
            cap * np.log1p(np.minimum(flank, 100)),
            cap * np.maximum(0, logs[:, 4] - logs[:, 3] - 0.5),
        ]
    )
    # g[i] is centered between x[i+3] and x[i+4].
    features = np.column_stack([logs, conditioned])
    if reject_ramps:
        ramp_error = np.abs(pattern[:, None] - _RAMP_SHAPES).max(axis=2).min(axis=1)
        keep = error < ramp_error
        return ix[keep] + 4, features[keep]
    return ix + 4, features


def _repeated_tops(joined, narrow, shoulder):
    """Require two separate flattened peaks in the same 80 ms channel window.

    Each top has at least three consecutive samples within 0.1% of the
    local peak level. A dip below its 94% shoulder must separate them, so
    a single broad peak with small fluctuations counts only once.
    """
    pairs = joined & narrow[:, 1:] & narrow[:, :-1]
    tops = pairs[:, 1:] & pairs[:, :-1]
    left = np.logical_or.accumulate(tops, axis=1)
    right = np.logical_or.accumulate(tops[:, ::-1], axis=1)[:, ::-1]
    return (left & ~shoulder[:, 1:-1] & right).any(axis=1)


def _plateaus(x, width, *, recording=False):
    """Measure peak occupancy and shoulder shape over 80 ms. Absolute peak alone loses clipping after attenuation."""
    width *= 10
    starts, chunks = _windows(x, width)
    size = np.abs(chunks)
    peak = size.max(axis=1)
    indexes = np.flatnonzero((peak > 0.02) & (peak < 32767 / 32768))
    y = chunks[indexes] / peak[indexes, None]
    magnitude = np.abs(y)
    top = magnitude > 0.995
    narrow = magnitude > 0.999
    shoulder = magnitude > 0.94
    d = np.abs(np.diff(y, axis=1))
    near = top[:, 1:] & top[:, :-1]
    flat = near & (d < 0.004)
    sustained = flat[:, :-1] & flat[:, 1:]
    # Flat regions must also have abrupt shoulders. This excludes constant
    # offsets, many pure tones and isolated resampling peaks.
    transitions = (d[:, 2:] * sustained[:, :-1]) + (d[:, :-2] * sustained[:, 1:])
    abrupt = (transitions > 0.007).sum(axis=1)
    joined = near & (d < 0.001)
    selected = (abrupt >= 2) & (magnitude.mean(axis=1) < 0.9)
    if recording and selected.any():
        candidates = np.flatnonzero(selected)
        selected[candidates] = _repeated_tops(joined[candidates], narrow[candidates], shoulder[candidates])
    count = top.sum(axis=1)
    mass = shoulder.sum(axis=1)
    typical = d.mean(axis=1)
    steep = transitions.max(axis=1)
    features = np.column_stack(
        [
            np.log1p(abrupt),
            np.log1p(count),
            count / mass,
            joined.sum(axis=1) / count,
            narrow.sum(axis=1) / count,
            np.log1p(1000 * steep),
            np.log1p(1000 * typical),
            magnitude.mean(axis=1),
        ]
    )
    return (starts[indexes] + np.argmax(magnitude, axis=1))[selected], features[selected]


_FEATURES = {"click": _clicks, "hidden_clipping": _plateaus}


def _signal_strength(code, channel, index, features):
    """Gate raw measurements. Strength ranks passing events only within one check."""
    if code == "click":
        imbalance, continuing, slope, curvature = np.expm1(features[:, :4]).T
        jump = np.abs(channel[index] - channel[index - 1])
        # A discontinuity must stand out from nearby slopes by 6 dB and
        # nearby curvature by 12 dB. Ignore sustained attacks and decays.
        isolated = (slope >= 2) & (curvature >= 4) & (continuing <= .5) & (imbalance <= 1)
        return np.where(isolated, jump, 0)
    if code == "click_fallback":
        # On a steep carrier, test the analytic impulse/step shape instead.
        # Require 18 dB of contrast and residual below 1/8 of the edge.
        # Exclude a flat crest or a >12 dB change of surrounding RMS.
        rms_ratio, contrast, fit, repeated = np.expm1(features[:, [1, 4, 5, 6]]).T
        isolated = (contrast >= 8) & (fit >= 8) & (repeated < 3) & (rms_ratio <= 4)
        return np.where(isolated, contrast, 0)

    # _plateaus already requires abrupt shoulders. Dither can move the
    # absolute peak by several PCM steps. Look for a concentration of
    # samples close to that ceiling, with at least two adjacent pairs
    # matching within 0.1% of the peak. A rounded crest spreads its
    # energy across the shoulder instead of piling up at the top.
    near_top = np.rint(np.expm1(features[:, 1]))
    joined = np.rint(near_top * features[:, 3])
    flat = (features[:, 2] >= .5) & (joined >= 2)
    return np.where(flat, near_top, 0)


def _strongest(candidates, model, offset, rate, code, channel):
    index, features = candidates
    if not len(index):
        return None
    if model is None:
        score = _signal_strength(code, channel, index, features)
        if not score.any():
            return None
        threshold = 0
    else:
        bias, weights, threshold = model
        score = features @ weights + bias
    i = np.argmax(score)
    if score[i] >= threshold:
        return float(score[i]), (offset + int(index[i])) / rate
    return None


def _scan(blocks, rate, *, recording=False, click_fallback=True):
    best = {}
    secondary = None
    width = round(rate * 0.008)
    for offset, block in blocks:
        if not np.isfinite(block).all() or np.max(np.abs(block), initial=0.0) > 2:
            return None
        if len(block) < width * 10:
            continue
        for channel in block.T:
            for code, model in _MODELS.items():
                if recording and code == "hidden_clipping":
                    candidates = _plateaus(channel, width, recording=True)
                else:
                    candidates = _FEATURES[code](channel, width)
                event = _strongest(candidates, model, offset, rate, code, channel)
                if event and (code not in best or event[0] > best[code][0]):
                    best[code] = event

            # Primary and secondary strengths use different scales.
            # Prefer a primary event anywhere in the file.
            if click_fallback and "click" not in best:
                event = _strongest(_sharp_clicks(channel, width), _CLICK_FALLBACK, offset, rate, "click_fallback", channel)
                if event and (secondary is None or event[0] > secondary[0]):
                    secondary = event
    if secondary:
        best.setdefault("click", secondary)
    return [
        dict(code=code, action=_ACTIONS[code], at_s=at, retry=False)
        for code, (_, at) in sorted(best.items(), key=lambda pair: pair[1][1])
    ]


def inspect(path, *, recording=False):
    """Return the strongest flag per kind or None for unsupported input.

    In recordings, an isolated near-flat transient becomes more likely as
    duration grows. Require two matching tops for a clipping warning. The
    two click checks share the same decision in both modes. Memory use
    stays bounded by the block size.
    """
    return _inspect(path, recording=recording, click_fallback=True)


def _inspect(path, *, recording, click_fallback):
    """Offline comparisons can disable only the v2 fallback without changing file decoding."""
    with sf.SoundFile(path) as audio:
        rate = audio.samplerate
        if not 16_000 <= rate <= 96_000 or audio.channels > 2 or len(audio) < rate / 10:
            return None
        width = round(rate * 0.008)
        step, overlap = width * 250, width * 10
        blocks = audio.blocks(blocksize=step + overlap, overlap=overlap, dtype="float32", always_2d=True)
        return _scan(
            ((i * step, block) for i, block in enumerate(blocks)), rate, recording=recording, click_fallback=click_fallback
        )
