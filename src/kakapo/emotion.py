"""The mood of a clip of speech, as the studio reads it: MERaLiON-SER-v1's scores (A*STAR's speech emotion model; Chinese,
English, Malay, Tamil and more; MERaLiON Public Licence, MIT terms with attribution), made by the worker of a plugin that
answers the "emotion" step (services/steps.py; by default plugins/astar.meralion-ser, which holds the model's code).
Nothing of the model is loaded in this process.

It scores seven moods (LABELS) for each clip. Its own top label is not a clip's mood: like emotion2vec+ before it, it
hears a voice's usual delivery as a mood (84% of the audiobook narrator's clips non-neutral, mostly "angry"), so the bank
and added voices label moods relative to the voice (pipeline/moods.py relative_moods). On 300 clips of Chinese voice
actors (CSEMOTIONS, in neither model's training) it was right more often than emotion2vec+ large (docs/VERIFIED.md).
"""
import os

NAME = "meralion-ser-v1"  # saved with each clip's scores (emotion_model), so scores of another model are made again
LABELS = ["neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]  # the model's own order (config id2label)


def scorer(device=None):
    """What scores clips for the studio: a PluginScorer, with scores(paths, batch=8) and score(path). `device` is not
    used: the plugin's worker picks its own (the studio's PyTorch device). Nothing is started until the first clip."""
    from kakapo.services import steps

    return PluginScorer(steps.plugin("emotion"))


class PluginScorer:
    """scores(paths) -> [{mood: probability}] over LABELS, rounded to 3 places, and score(path), made by the worker of
    the plugin that answers the "emotion" step (emotion/1, one run per call; `batch` is not used).

    A clip longer than 30 s is scored on its first 30 s (Whisper's window): the worker says so with the flag
    "truncated", which is not passed on. A clip the worker could not score raises RuntimeError naming the file. When no
    plugin can score moods here (none set up, or its worker cannot start) steps.Unavailable is raised with the sentence
    for the user; nothing is scored."""

    def __init__(self, plugin=None):
        self.plugin = plugin

    def scores(self, paths, batch=8):
        from kakapo.services import steps

        paths = list(paths)
        if not paths:
            return []
        got = steps.run("emotion", [{"key": str(i), "audio": os.path.abspath(p)} for i, p in enumerate(paths)], plugin_=self.plugin)
        out = []
        for p, r in zip(paths, got):
            if not r.get("ok"):
                e = r.get("error") or {}
                raise RuntimeError(f"{p}: {e.get('message') or 'the emotion model could not score it'} ({e.get('code') or 'failed'})")
            out.append({m: round(float(r["scores"][m]), 3) for m in LABELS})
        return out

    def score(self, path):
        return self.scores([path])[0]
