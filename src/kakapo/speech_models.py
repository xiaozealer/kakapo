"""The scores the studio takes of speech (predicted MOS, what a recording says, speaker embedding), each made by its
step's plugin worker (services/steps.py), and the text measures they are compared with (character and sound error rates).
No model is loaded in this process: when a step's plugin cannot run here (not set up, or its worker could not start or
load) the job raises Unready, whose message is the one sentence the user sees."""
import difflib
import os
import re

han = lambda s: re.sub(r"[^一-鿿]", "", s)  # noqa: E731  (the Chinese characters of a text)


def syllables(text):
    """The spoken syllables of a text: one per Chinese character, and per word in Latin letters its vowel groups (a
    final silent e not counted). A speaking rate in syllables per second means the same for Chinese and English lines.
    On 32 English clips the count from the Mandarin recogniser's words was within 1-2% (median) of the count from the
    true text (Spearman 0.93-0.98 per speaker), so the pace of an English voice is measured from what was recognised."""
    n = len(han(text))
    for w in re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower()):
        g = len(re.findall(r"[aeiouy]+", w))
        if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and g > 1:
            g -= 1
        n += max(g, 1)
    return n


class Unready(RuntimeError):
    """A job's model cannot run here: no plugin makes its step (none set up), or the plugin's worker could not start or
    load. The message is the sentence the user sees (services/steps.py sentence(): the job, the plugin chosen for it and
    what to do); why is in the log."""


_said = set()


def unready(step, why="", needs=(), text=""):
    """Unready for a step, whose message is `text` (a steps.Unavailable's sentence) or else steps.sentence's; its reason
    is said once in the log."""
    from kakapo.services import steps

    text = text or steps.sentence(step, needs) or f"{steps.JOBS[step]} cannot be made here now."
    if (step, why) not in _said:
        _said.add((step, why))
        print(f"{step}: {text}" + (f" ({why})" if why else ""), flush=True)
    return Unready(text)


def plugin_for(step, needs=()):
    """The plugin whose worker makes `step` here (steps.plugin); Unready when there is none. needs: what this call asks
    of its [[op]] beyond the step's own needs."""
    from kakapo.services import steps

    p = steps.plugin(step, needs=needs) if needs else steps.plugin(step)
    if p is None:
        raise unready(step, steps.why_not(step, needs) if needs else steps.why_not(step), needs)
    return p


def run_step(step, items, plugin_=None, needs=(), **kw):
    """steps.run on the step's plugin; steps.Unavailable (its worker never started or loaded) becomes Unready. Any
    other failure is raised as steps.run raises it; a failed item comes back as the contract says."""
    from kakapo.services import steps

    p = plugin_ or plugin_for(step, needs)
    try:
        return steps.run(step, items, plugin_=p, **kw)
    except steps.Unavailable as ex:  # its worker never started or loaded: the sentence says so
        raise unready(step, text=str(ex)) from None


def failure(r):
    """A failed item's error as one line: "message (code)"."""
    e = r.get("error") or {}
    return f"{e.get('message') or 'no answer'} ({e.get('code') or 'failed'})"


def load_utmos():
    """UTMOS22-strong as a function: 16 kHz mono numpy -> predicted MOS (1-5), made by the "quality" step's plugin
    worker (by default plugins/sarulab.utmos22-strong; any plugin whose score_quality/1 measure is steps.VALUES's
    "utmos22-strong"). Returns (score_fn, where it runs). Unready when no plugin makes the step here."""
    p = plugin_for("quality")
    return PluginUTMOS(p), f"{p.name}'s plugin worker"


class PluginUTMOS:
    """UTMOS22's score function, made by its plugin worker (score_quality/1, one run per clip).

    The clip is handed over as a 32-bit float WAV at 16 kHz, so the worker reads back the very samples it was given:
    the number the model gives those samples. A clip the worker could not score raises RuntimeError (the model cannot
    hear one shorter than 25 ms); a worker that cannot start or load raises Unready."""

    def __init__(self, plugin):
        self.plugin = plugin

    def __call__(self, y):
        import tempfile

        fd, wav = tempfile.mkstemp(suffix=".wav", prefix="utmos-")
        os.close(fd)
        try:
            write_float_wav(wav, y, 16000)
            got = run_step("quality", [{"key": "0", "audio": wav}], plugin_=self.plugin)[0]
        finally:
            os.remove(wav)
        if not got.get("ok"):
            e = got.get("error") or {}
            raise RuntimeError(f"{e.get('message') or 'the quality model could not score it'} ({e.get('code') or 'failed'})")
        return float(got["score"])


def write_float_wav(path, y, sr):
    """Samples written as the studio hands a recording it made to a plugin worker: a 32-bit float WAV (soundfile's
    subtype "FLOAT"; frames by channels for more than one). Used by the quality step and `kakapo plugins try`."""
    import numpy as np
    import soundfile as sf

    sf.write(path, np.asarray(y, dtype=np.float32), int(sr), subtype="FLOAT")


def edit_rate(r, h):
    """Levenshtein distance per reference unit, for normalized characters, syllables or words."""
    if r == h:
        return 0.0
    prev = list(range(len(h) + 1))
    for i, a in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, b in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b))
        prev = cur
    return prev[-1] / max(len(r), 1)


def char_error_rate(ref, hyp):
    """Character error rate between two texts (Chinese characters only)."""
    return edit_rate(han(ref), han(hyp))


DIGITS = "零一二三四五六七八九"


def number_words(n):
    """An integer as it is read in Mandarin: 12 -> 十二, 105 -> 一百零五, 10086 -> 一万零八十六."""
    if n < 10:
        return DIGITS[n]
    out, zero = "", False
    for value, unit in ((100000000, "亿"), (10000, "万")):
        if n >= value:
            out += number_words(n // value) + unit
            n %= value
            zero = 0 < n < value // 10
    for value, unit in ((1000, "千"), (100, "百"), (10, "十")):
        if n >= value:
            if zero:
                out += "零"
            out += ("" if value == 10 and not out and n // value == 1 else DIGITS[n // value]) + unit
            n %= value
            zero = 0 < n < value // 10
        elif out and n:
            zero = True
    if n:
        out += ("零" if zero else "") + DIGITS[n]
    return out


def spoken_numbers(text):
    """Arabic numbers as they are read: a year digit by digit (1919年 -> 一九一九年), others as numbers (12月 -> 十二月)."""
    text = text.replace("〇", "零")  # the circle zero of written years (一九二〇) is not a CJK ideograph: han() would drop it
    return re.sub(r"\d+", lambda m: "".join(DIGITS[int(d)] for d in m.group()) if text[m.end():m.end() + 1] == "年" and len(m.group()) == 4
                  else number_words(int(m.group())) if len(m.group()) <= 12 else "".join(DIGITS[int(d)] for d in m.group()), text)


def sound_error_rate(ref, hyp):
    """Like char_error_rate, but on what is heard: numbers written out, then toneless pinyin, so a homophone the
    recogniser chose (无 / 吴) or a number written in digits does not count as an error. Character error rate without pypinyin."""
    return edit_rate(_sounds(ref), _sounds(hyp))


def _sounds(text):
    """A text as it is compared by sound: its Chinese characters, numbers written out, as toneless pinyin syllables
    (the characters themselves without pypinyin)."""
    s = han(spoken_numbers(text))
    try:
        from pypinyin import lazy_pinyin
    except ImportError:
        return list(s)
    return lazy_pinyin(s)


def extra_heard(ref, hyp):
    """The longest run of syllables heard (hyp) that the text (ref) does not have: speech before, after or inside the
    line that is not the line, such as a reference clip's words spoken first or a passage said twice. Compared by sound,
    as sound_error_rate; a few stray syllables are the recogniser's own noise, a long run is speech. A run of one or
    two syllables said over and over (哈哈哈哈, a laugh the line asked for) is a sound, not words, and does not count."""
    a, b = _sounds(ref), _sounds(hyp)
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return max([(j2 - j1) - (i2 - i1) for tag, i1, i2, j1, j2 in ops if tag in ("insert", "replace") and len(set(b[j1:j2])) > 2] + [0])


class Scorer:
    """UTMOS22-strong predicted MOS (1-5), what Paraformer-zh hears (and the character error rate against a text),
    CAM++ speaker embedding, MERaLiON-SER's moods: each made by its step's plugin worker ("quality", "judge",
    "voiceprint", "emotion": services/steps.py). Creating a Scorer starts nothing; each worker starts the first time
    its score is asked for, and a step no plugin can make here raises Unready (the user's sentence)."""

    def __init__(self, asr=True, *, judge_pool=None):
        """asr=False: what speech says is not asked (transcribe and cer raise)."""
        self._asr_allowed = asr
        self._judge_pool = judge_pool
        self._utmos = self._emotion = None

    @property
    def utmos(self):
        if self._utmos is None:
            self._utmos, _ = load_utmos()
        return self._utmos

    @property
    def emotion(self):
        """The mood model's scorer (emotion.scorer: its plugin's worker)."""
        if self._emotion is None:
            from kakapo.emotion import scorer

            self._emotion = scorer()
        return self._emotion

    def emotions(self, path):
        """MERaLiON-SER's scores for one clip: {mood: probability} (kakapo/emotion.py LABELS)."""
        return self.emotion.score(path)

    @staticmethod
    def _load(path):
        import librosa

        return librosa.load(path, sr=16000, mono=True)[0]

    def mos(self, path):
        return self.utmos(self._load(path))

    def emb(self, path):
        """Unit-length CAM++ embedding of a clip, from the "voiceprint" step's worker: the mean over 1.5 s windows (0.75 s
        hop), per-window mean normalisation as FunASR does. RuntimeError for a clip it refuses (silent, too short)."""
        import numpy as np

        r = run_step("voiceprint", [{"key": "1", "audio": os.path.abspath(path)}])[0]
        if not r.get("ok"):
            raise RuntimeError(f"no voice print of {os.path.basename(path)}: {failure(r)}")
        v = np.asarray(r["vector"], dtype=np.float32)
        return v if r.get("normalised") else v / (np.linalg.norm(v) + 1e-9)

    def transcribe(self, path):
        """What Paraformer hears in a recording (the "judge" step's worker), without spaces: the line check compares
        characters and sounds, and the worker's text is the model's own (a space kept between English words)."""
        if not self._asr_allowed:
            raise RuntimeError("this Scorer was created without speech recognition (asr=False)")
        item = {"key": "1", "audio": os.path.abspath(path), "lang": "zh", "times": False}
        r = run_step("judge", [item], worker_pool=self._judge_pool)[0]
        if not r.get("ok") or not isinstance(r.get("text"), str):
            raise RuntimeError(f"{os.path.basename(path)} could not be heard: {failure(r)}")
        return r["text"].replace(" ", "")

    def cer(self, path, text):
        return char_error_rate(text, self.transcribe(path))

    def centroid(self, clips):
        import numpy as np

        v = np.mean([self.emb(c) for c in clips], 0)
        return v / (np.linalg.norm(v) + 1e-9)
