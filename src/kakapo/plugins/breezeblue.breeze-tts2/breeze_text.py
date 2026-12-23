"""Length rules for Breeze TTS 2's takes, kept in the plugin folder so the adapter imports nothing of the studio's.

These are VoxCPM2's rules (runaway, trim_silence, from plugins/openbmb.voxcpm2/voxcpm_text.py), which Breeze's takes
have always been cut and refused by, copied unchanged (a test keeps the copies equal). They belong in the kit's shared
helpers (sdk/kakapo_plugin/helpers/README.md: "Runaway check", "Silence trim") once those move there with the
studio's own copy; until then a plugin copies them, as that README says.
"""
import re

PATCH_S = 0.16  # seconds of audio per step of the model the rule was made for (VoxCPM2: 6.25 steps a second)
RATIO_LIMIT = 6.0  # the official VoxCPM package's threshold (audio steps per text token)


def chinese(text):
    return bool(re.search(r"[⺀-鿿豈-﫿]", text))


def runaway(seconds, text):
    """True when the audio is far too long for its text: more than RATIO_LIMIT steps of audio per text unit (a Chinese
    character, or about four letters of other text, which is what a token of the model's tokenizer roughly covers)."""
    units = len(re.sub(r"\s", "", text)) if chinese(text) else max(1, len(text) / 4)
    return seconds / PATCH_S > RATIO_LIMIT * max(units, 1) + 10


def trim_silence(y, sr, floor_db=-45.0, pad_s=0.05):
    """The audio without its leading and trailing silence (below floor_db of the loudest 20 ms), keeping pad_s on each side."""
    import numpy as np

    n = max(1, int(sr * 0.02))
    frames = len(y) // n
    if frames < 3:
        return y
    rms = np.sqrt(np.mean(np.square(y[:frames * n].reshape(frames, n)), axis=1)) + 1e-9
    db = 20 * np.log10(rms / rms.max())
    on = np.flatnonzero(db > floor_db)
    if not len(on):
        return y
    a, b = max(0, on[0] * n - int(sr * pad_s)), min(len(y), (on[-1] + 1) * n + int(sr * pad_s))
    return y[a:b]
