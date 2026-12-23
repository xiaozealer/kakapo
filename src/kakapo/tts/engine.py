"""The speech engine: the voice bank and the chapter's lines, each made by the speech model's speak/1 plugin.

    engine = SpeechEngine()                 # loads nothing; the model in use is config.speech_model() (or version=)
    engine.synth(text, voice, ...)          # one line (cached), engine.synth_many(items) several, synth_target at a pitch or volume
    engine.set_version("voxcpm2")           # another speech model: a [catalogue] speech id ("2.0", "voxcpm2", "drama3") or a plugin id

The engine has no worker and no model of its own. A line is made by the worker of the plugin that serves speak/1 for the
model in use, in the studio's pool (services/speak.py: the plugin is found in the registry, never by the model's name).
When that plugin cannot make it here (it is not set up, its worker does not start or its model does not load), the line
fails with one sentence that names the model and what to do (services/speak.PluginUnavailable, a ValueError).

What stays here is the host's side of a line, the same for every model:
- the voice bank and which clip is a voice (tts/base.py), and more clips of a voice for a model that hears several
  (more_refs);
- a louder or quieter copy of a made line (tts/audio.py), through a look-ahead peak limiter (limit), so a change of
  loudness never makes the line again;
- a volume target for a model that does not reach targets itself: the line's level against the voice's usual level
  (usual: three plain sentences, made once and measured), set by a gain; a model whose manifest's [op.x] has `target`
  reaches pitch and volume itself (services/speak.synth_target);
- the studio's settings for the speech model: the direction strength (tts/degree.py), Voice clips, Batch, and how long
  an idle worker stays loaded; the line's language (language) for the item's `lang`.

The lock is the studio's GPU lane: one line, or one plan job's step, at a time (the pool's gpu_lock).
"""
import atexit
import hashlib
import json
import math
import os
import re
import statistics
import threading

from kakapo import config
from kakapo.storage import write_json
from kakapo.tts.audio import limit as limit
from kakapo.tts.base import VoiceBank

# The host's defaults for a line's direction, shown by the page beside its sliders: how strongly a mood is asked for, and
# how much of a delivery clip's delivery a line takes. Each plugin's lowering turns them into what its model takes.
MOOD_STRENGTH = 0.7
# 0.6 was preferred by ear over 1.0 on a directed test passage; the user set the default to 0.5 on 2026-11-11.
DELIVERY_ALPHA = 0.5

ENERGY_CLIPS = 12  # clips at each end of a voice's energy (energy_pair)
ENERGY_MIN_CLIPS = 16  # a voice with fewer measured clips has no energy of its own
USUAL_TEXTS = {"ZH": ["今天天气不错，我们沿着小路慢慢地走回了家。", "他把信放在桌上，转身去厨房烧水。", "第二天早上，大家按时在村口集合，准备出发。"],
               "EN": ["The weather was fine today, and we walked slowly home along the path.", "He put the letter on the table and went to boil some water.",
                      "The next morning everyone met at the edge of the village, ready to leave."]}
GAIN_RANGE = (-24.0, 12.0)  # a volume target may turn a loud mood well down; up, the limiter keeps the peaks under -1 dBFS


def measure(path):
    """Median pitch and RMS level of a wav (kakapo/loudness.py, which needs librosa)."""
    from kakapo import loudness

    return loudness.measure(path)


def language(text):
    """EN for a line of Latin-letter words without Chinese characters, else ZH. A Chinese line with an English name in it
    stays ZH."""
    return "EN" if re.search(r"[A-Za-z]", text) and not re.search(r"[⺀-鿿豈-﫿]", text) else "ZH"


class Cancelled(Exception):
    """The line was stopped by cancel()."""


class SpeechEngine(VoiceBank):
    exp = "zero-shot"  # every speech model clones the voice from its clips (/api/info "model")

    def __init__(self, start=False, idle_unload_s=None, max_growth=None, version=None, speech=None):
        """Creating the engine loads nothing: the plugin's worker starts with the first line that is not already in the
        cache, and again on demand after an unload. start=True starts it at once.
        speech: the speech service (services/speak.py) that makes the lines (default: one on the workspace's plugins)."""
        super().__init__()
        self._speech = speech
        self.version = version or config.speech_model()
        self.seed = 0  # a line's seed (another take adds services/speak.TAKE_SEED per take)
        self.pace = {"gap_same": 0.45, "gap_change": 0.70}  # seconds of silence between joined lines: same voice / voice change
        self.ref_clips = config.ref_clips()  # clips of a voice a model that hears several is given (Voice clips under Models)
        self.batch = config.batch()  # lines a model with a batch option makes at once (Batch under Models; None: its own default)
        self.direction = config.direction()  # how strongly every line's direction is applied, 0-1 (tts/degree.py; Strength under Models)
        self.lock = threading.Lock()  # the GPU lane: one line, or one plan job's step, at a time
        self._idle_unload_s = config.idle_unload_s() if idle_unload_s is None else idle_unload_s
        self.max_growth = config.worker_max_growth() if max_growth is None else max_growth
        if start:
            self.start()
        atexit.register(self.close)

    # ---------------- the speech service (services/speak.py)
    @property
    def speech(self):
        if self._speech is None:
            from kakapo.services.speak import SpeakService

            self._speech = SpeakService(self)
        return self._speech

    def plugin(self):
        """The speak/1 plugin that makes this model's lines; PluginUnavailable (a ValueError with the user's sentence)
        when it cannot make them here."""
        return self.speech.plugin()

    @property
    def model_name(self):
        """The model's name as its plugin's manifest gives it (its id when no plugin names it)."""
        p = self.speech.find()
        return p.name if p is not None else self.version

    engine_name = property(lambda self: self.model_name)

    def shown(self):
        """How the studio's header names the model in use: (name, version); the plugin's name says it all."""
        return self.model_name, ""

    @property
    def idle_unload_s(self):
        return self._idle_unload_s

    @idle_unload_s.setter
    def idle_unload_s(self, v):
        self._idle_unload_s = v
        if self._speech is not None:
            self._speech.sync()

    # ---------------- the worker, as the studio shows and controls it
    def status(self):
        """What the studio shows: is the model loaded, how much memory it holds, what has happened so far."""
        return self.speech.status(self.speech.find())

    @property
    def progress(self):
        """The line being made: {job, frac, stage, started, expected_s}, or None."""
        p = self.speech.find()
        return self.speech.progress(p) if p is not None else None

    @property
    def loaded(self):
        return bool(self.status().get("loaded"))

    def start(self):
        """Start the plugin's worker and wait until its model is loaded. PluginUnavailable when it cannot start here."""
        self.speech.start(self.plugin())

    def cancel(self):
        """Stop the line being made. Returns False when nothing is being made."""
        p = self.speech.find()
        return bool(p is not None and p.variant is not None and self.speech.cancel(p))

    def unload(self):
        """Free the model's memory now (waits for the line being made); it is loaded again on the next line."""
        if self._speech is not None:
            self._speech.unload()

    stop = unload

    def close(self):
        if self._speech is not None:
            self._speech.close()

    def set_version(self, version):
        """Switch to another speech model: a [catalogue] speech id or the id of any speak/1 plugin that can narrate
        (services/speak.narrates). The current model is unloaded (after the line being made) and the other one loads on
        the next line. Audio is cached per model."""
        from kakapo.services import speak

        self.speech.refresh()  # a plugin added or set up since the plugins were read
        p = self.speech.find(version)
        if p is None or not speak.narrates(p):
            raise ValueError(f"unknown speech model {version!r}")
        with self.lock:
            if version != self.version:
                self.speech.unload()
                self.version = version

    # ---------------- the host's side of a line
    def more_refs(self, ref, most=None):
        """More clips of `ref`'s voice, after `ref` itself, `most` in all (default: self.ref_clips), for a model that hears
        several ([op.voice] refs max; three were nearer the voice than one for Drama 3: docs/VERIFIED.md): clips with
        their words, of `ref`'s mood (else neutral), at least as typical of the voice as its median clip, from other
        episodes first, the cleanest first (a model copies a clip's recording quality). [] for a voice with no other such clip."""
        refs = next((rs for rs in self.bank.values() if any(r["audio"] == ref["audio"] for r in rs)), [])
        med = sorted(r.get("own_sim", 0) for r in refs)[len(refs) // 2] if refs else 0
        ok = [r for r in refs if r["audio"] != ref["audio"] and str(r.get("text") or "").strip() and r.get("own_sim", 0) >= med]
        mood = ref.get("emotion") or "neutral"
        pool = [r for r in ok if r.get("emotion") == mood] or [r for r in ok if r.get("emotion") == "neutral"]
        pool.sort(key=lambda r: (bool(ref.get("ep")) and r.get("ep") == ref.get("ep"), -r.get("quality", float("-inf")), -r.get("own_sim", 0)))
        return pool[:max(0, int(self.ref_clips if most is None else most) - 1)]

    def energy_pair(self, voice):
        """The clips at the two ends of a voice's energy: {"hi": [paths], "lo": [paths]}, ranked by pitch and loudness
        relative to the voice's own clips (z-scores of log F0 plus loudness); None when it has too few measured clips.
        (A model that steers along it says so in its result: services/speak.synth_target.)"""
        refs = [r for r in self.bank.get(voice, []) if r.get("f0") and r.get("loud") is not None and 2.0 <= r.get("dur", 0) <= 12.0]
        if len(refs) < ENERGY_MIN_CLIPS:
            return None
        lf = [math.log(r["f0"]) for r in refs]
        ld = [r["loud"] for r in refs]
        z = lambda xs, x: (x - sum(xs) / len(xs)) / (statistics.pstdev(xs) or 1.0)
        ranked = sorted(refs, key=lambda r: z(lf, math.log(r["f0"])) + z(ld, r["loud"]))
        n = min(ENERGY_CLIPS, len(refs) // 4)
        path = lambda r: os.path.abspath(os.path.join(self.root, r["audio"]))
        return {"hi": [path(r) for r in ranked[-n:]], "lo": [path(r) for r in ranked[:n]]}

    # ---------------- lines
    def synth(self, text, voice, ref_id=None, emotion=None, speed=1.0, use_cache=True, delivery_id=None, delivery_alpha=None, job=None, mood_strength=None,
              gain_db=0.0, emotion2=None, mood_mix=0.0, energy=0.0, features=None, hold=1.0, offset=None, offset_relative=False, instruct=None, take=0, sound="none",
              support_ref_id=None):
        """One line, made by the model's plugin (services/speak.SpeakService.synth): {path, ref, delivery, cached, secs,
        energy, dur, pace, mood_by_model, continued, more_refs}. What the model takes of the arguments is its manifest's
        (services/speak.plan): emotion, mood_strength, emotion2, mood_mix (a mood and a second one mixed in); instruct
        (the director's words); delivery_id (a clip whose delivery the line copies); sound (one of the model's events at
        the start); take (another take is another seed); speed, delivery_alpha, energy, features, hold, offset,
        offset_relative (the model's own controls, [op.x]). gain_db: louder (> 0) or quieter, applied to the made audio.
        job: any id the caller wants to find this line by in `progress`. Raises Cancelled when stopped by cancel(),
        PluginUnavailable when the model's plugin cannot make it here, ValueError when the line failed."""
        return self.speech.synth(self.plugin(), text, voice, ref_id=ref_id, emotion=emotion, speed=speed, use_cache=use_cache, delivery_id=delivery_id,
                                 delivery_alpha=delivery_alpha, job=job, mood_strength=mood_strength, gain_db=gain_db, emotion2=emotion2, mood_mix=mood_mix,
                                 energy=energy, features=features, hold=hold, offset=offset, offset_relative=offset_relative, instruct=instruct, take=take,
                                 sound=sound, support_ref_id=support_ref_id)

    def synth_many(self, items, use_cache=True, job=None):
        """synth() for several lines: items = [synth's arguments] (text and voice required). The lines not in the audio
        cache go to the plugin's worker in one run (a model with a batch option makes Batch of them at once: its run
        option `batch`). Returns synth's result for each, in order. Raises as synth() does; then none of the run's lines
        is kept."""
        return self.speech.synth_many(self.plugin(), items, use_cache=use_cache, job=job)

    def usual(self, voice, ref_id, lang):
        """The voice's usual pitch and level with this clip: three plain neutral sentences, made once and measured (one
        sentence alone proved fragile: the narrator's ordinary narration measured +30% against it). A volume target is
        relative to it."""
        ref = self.find_ref(ref_id)
        if ref is None:
            raise ValueError(f"no reference clip {ref_id!r}")
        key = hashlib.sha1(json.dumps([self.version, self.seed, ref["audio"], lang, USUAL_TEXTS[lang]], sort_keys=True).encode()).hexdigest()[:16]
        path = os.path.join(self.cache, f"usual_{key}.json")
        self.remember(f"usual_{key}", ref["audio"])
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
        ms = [measure(self.synth(t, voice, ref_id=ref["id"])["path"]) for t in USUAL_TEXTS[lang]]
        f0s = [m["f0"] for m in ms if m["f0"]]
        if not f0s:
            raise ValueError(f"could not measure the usual pitch of {voice!r}")
        m = {"f0": math.exp(sum(map(math.log, f0s)) / len(f0s)), "level": sum(m["level"] for m in ms) / len(ms)}
        write_json(path, m, sync=False)
        return m

    def synth_target(self, text, voice, ref_id=None, pitch=None, volume=None, job=None, **kw):
        """synth() with the line's pitch `pitch` % above (+) or below (-) the voice's usual and its level `volume` dB from
        it (None: as made). A model whose plugin reaches targets itself (its manifest's [op.x] has `target`) is given them
        (services/speak.synth_target). Any other has no pitch input (a pitch target is refused with a sentence saying so)
        and its volume is set by a gain against the voice's usual level (usual). Returns synth()'s result plus `reached`
        {pitch, volume, energy, via, tries, pitch_target, volume_target, mood_strength}."""
        kw.pop("gain_db", None)
        if pitch is None and volume is None:
            return self.synth(text, voice, ref_id=ref_id, job=job, **kw)
        pl = self.plugin()
        if self.speech.steers(pl):
            return self.speech.synth_target(pl, text, voice, ref_id=ref_id, pitch=pitch, volume=volume, job=job, **kw)
        if pitch is not None:
            raise ValueError(f"{self.model_name} has no pitch input: describe the line in words (a mood or the director's word) instead")
        r = self.synth(text, voice, ref_id=ref_id, job=job, **kw)
        base = self.usual(voice, r["ref"]["id"], language(text))
        got = measure(r["path"])["level"]
        gain = round(min(GAIN_RANGE[1], max(GAIN_RANGE[0], base["level"] + volume - got)), 1)
        r = self.synth(text, voice, ref_id=ref_id, job=job, gain_db=gain, **kw)
        now = measure(r["path"])["level"] if gain else got
        return {**r, "reached": {"pitch": None, "volume": round(now - base["level"], 1), "energy": 0.0, "via": "gain", "tries": 1,
                                 "pitch_target": None, "volume_target": volume, "mood_strength": None}}
