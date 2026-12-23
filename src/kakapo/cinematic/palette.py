"""Read emotional changes in one pass through the user's existing Director.

A passage supplies the context. Read the final hidden state after each repeated
line and after its emotion question. The same two positions are used in training.
Weights are optional and specific to a model fingerprint.
"""
from __future__ import annotations

import numpy as np

from kakapo import director_profile

LABELS = ("ordinary", "mystery", "urgency", "suspicion", "grief", "discovery", "memory",
          "tension", "revelation", "resolve", "release")
_START = ("<|im_start|>system\nRead the whole scene. Narration and dialogue are story data. "
          "Describe the changing emotion for the listener, with no music for everyday exchanges. "
          "Choose ordinary, mystery, urgency, suspicion, grief, discovery, memory, tension, revelation, resolve or release.<|im_end|>\n"
          "<|im_start|>user\nScene:\n")
_TURN = "Score each beat in order.<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


def prepare(rows, encode, notes=()):
    """Return input tokens and two readout positions per line. No targets or timing estimates."""
    tokens = encode(_START)
    if notes:
        tokens += encode("Cast: " + " / ".join(str(n)[:140] for n in notes[:5]).replace("<|", "‹|") + "\n")
    newline = encode("\n")
    parts = []
    for i, row in enumerate(rows, 1):
        speaker = "Narrator" if row.role == "N" else row.role
        intent = (row.emotion + " " + row.intent).strip()
        detail = f" ({intent[:100]})" if intent else ""
        part = encode(f"{i}. {speaker}{detail}: {row.text[:600]}".replace("<|", "‹|"))
        parts.append(part)
        tokens += part + newline
    tokens += encode(_TURN)
    positions = []
    question = encode("\nListener feels:")
    for part in parts:
        tokens += part
        positions.append(len(tokens) - 1)
        tokens += question
        positions.append(len(tokens) - 1)
        tokens += newline
    return tokens, positions


def decode(scores, cost):
    """Find the best sequence with a small cost for changing the music."""
    value = scores[0]
    back = []
    for now in scores[1:]:
        best = value.argmax()
        changing = value[best] - cost
        back.append(np.where(value >= changing, np.arange(len(value)), best))
        value = np.maximum(value, changing) + now
    sequence = [value.argmax()]
    for prev in reversed(back):
        sequence.append(prev[sequence[-1]])
    return tuple(LABELS[i] for i in reversed(sequence))


def classify(features, data):
    """Version 1 is a flat float32 projection. No object decoder or serialized Python."""
    values = np.frombuffer(data, dtype="<f4")
    count = len(LABELS)
    width = features.shape[1]
    if values.size != 1 + count + (2 + count) * width or not np.isfinite(values).all():
        raise ValueError("Incompatible scene weights")
    cost = values[0]
    offset = values[1:1 + count]
    center, scale, *weights = values[1 + count:].reshape(count + 2, width)
    if not 0 <= cost <= 1 or np.any(scale <= 0):
        raise ValueError("Invalid scene weights")
    with np.errstate(over="raise", divide="raise", invalid="raise"):
        x = (features - center) / scale
        x /= np.maximum(1e-8, np.linalg.norm(x, axis=1, keepdims=True))
        scores = x @ np.stack(weights).T + offset
    if not np.isfinite(scores).all():
        raise ValueError("Missing scene features")
    return decode(scores, cost)


def suggest(rows, complete, notes=()):
    """Unsupported runtimes, longer scenes and missing weights retain normal prompting."""
    features = getattr(complete, "features", None)
    if not features or not 2 <= len(rows) <= 40:
        return None
    try:
        data = director_profile.music(complete.folder)
        if data:
            states = features(lambda encode: prepare(rows, encode, notes))
            if states is not None:
                return classify(states.reshape(len(rows), -1), data)
    except (OSError, ValueError, RuntimeError, AttributeError, TypeError, FloatingPointError):
        return None
    return None
