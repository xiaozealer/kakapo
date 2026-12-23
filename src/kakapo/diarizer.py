"""Who speaks when, for `kakapo diarize` and `kakapo speakers`: the turns of a plugin that answers the "diarize"
step (services/steps.py; by default plugins/nvidia.nemotron3-diarization, NVIDIA Nemotron 3 Diarization, which holds the
model's code). Nothing of the model is loaded in this process.

The model labels up to 8 speakers per recording, overlapped speech included, and finds the count itself. A label
means something within one recording only; given a count, the speakers with the most speech keep their labels and the
others' turns are labelled EXTRA.
"""
import os

EXTRA = "OTHER"  # label of speakers beyond a given count (diarize/1's max_speakers)


class PluginDiarizer:
    """Called with a 16 kHz mono wav path and num_speakers -> [(start, end, local speaker id)], sorted by start, made by
    the worker of the plugin that answers the "diarize" step (the model is loaded there on the first call).

    A count of at least 1 is sent as max_speakers: the worker keeps that many speakers and labels the others' turns
    EXTRA; any other count (0, None) keeps every speaker. Times are rounded to the millisecond. A recording the worker
    failed on raises RuntimeError naming the file. When no plugin can find the speakers here (none set up, or its worker
    cannot start) steps.Unavailable is raised with the sentence for the user; nothing is made."""

    def __init__(self, plugin=None):
        self.plugin = plugin

    @property
    def model_id(self):
        """The weights the worker loaded, as it reported them (e.g. mlx-community/Nemotron-3-Diarization), else the
        plugin's id; None when no plugin answers the step here."""
        from kakapo.services import steps

        p = self.plugin or steps.plugin("diarize")
        if p is None:
            return None
        known = getattr(steps.pool(), "known_settings", lambda p: None)(p) or {}
        return known.get("model") or p.id

    def __call__(self, wav, num_speakers=None):
        from kakapo.services import steps

        most = num_speakers if isinstance(num_speakers, int) and not isinstance(num_speakers, bool) and num_speakers >= 1 else None
        item = {"key": "diarize", "audio": os.path.abspath(wav), "max_speakers": most}
        r = steps.run("diarize", [item], plugin_=self.plugin)[0]
        if not r.get("ok"):
            e = r.get("error") or {}
            raise RuntimeError(f"{wav}: {e.get('message') or 'the diarizer failed'} ({e.get('code') or 'failed'})")
        return [(round(float(t["start"]), 3), round(float(t["end"]), 3), str(t["speaker"])) for t in r.get("turns") or []]


def load():
    """The diarizer `kakapo diarize` and `kakapo speakers` call (PluginDiarizer). Nothing is started until the
    first recording."""
    from kakapo.services import steps

    return PluginDiarizer(steps.plugin("diarize"))
