"""The host's side of speech (docs/ARCHITECTURE.md): every audiobook line is made by a speak/1 plugin.

    service = SpeakService(engine)          # the engine (tts/engine.py) keeps its voice bank, settings and lock
    plugin = service.plugin()               # the plugin of the speech model in use (PluginUnavailable when it cannot make lines)
    service.synth(plugin, text, voice, ...) # SpeechEngine.synth's arguments and result

The engine asks plugin() for every line: the plugin whose manifest's [catalogue] `speech` (or plugin id) is the model in
use, protocol 1, serving speak/1, with a variant here (decided from the registry, never by the model's name). Its lines
are made by that plugin's worker in the pool; there is no other way to make them. A model no such plugin names, or whose
worker cannot start here (no environment, it did not start, its model did not load: said once in the log, until
refresh()), fails each line with one sentence naming the model and what to do (PluginUnavailable, a ValueError).

What a plugin has beyond speak/1 is read from its manifest, never from its name: an audiobook argument (speed,
delivery_alpha, energy, features, hold, offset, offset_relative) goes in direction.x[<plugin id>] when [op.x] declares
a control of that name and the line asks for other than its default; the voice bank's measured clips go as x.bank when
[op.voice] bank = "measured" and a control its `for` names is sent; a pitch or volume target goes as x.target (with
x.voice) when [op.x] has `target`, and the plugin reaches it itself (synth_target: the host applies the gain it
returns); another take is another seed only when [op.direction] takes is not "none".

What stays in the host: which clips are the voice for a line (the bank's standing clip, a clip of the line's mood when
the manifest's [op.voice] ref_policy says mood_matched, more clips of the voice up to its refs max and the studio's
Voice clips), the book's lexicon, the take number (as the seed), the louder or quieter copy (tts/audio.py),
the audio cache and its clips.jsonl records, and turning the page's arguments into one neutral speak/1 item. What the
model is given (words in brackets, a style prefix, a continued clip, retries of a take that went on talking) is the
plugin's lowering.py and worker.py.

The audio cache: sp_<key>.wav in the engine's cache folder (sp_<key>_g+3.0L.wav for a louder copy), with sp_<key>.json
beside it, the take's record (plugin, version, variant, settings, options, the item, the lowering report). The key hashes
the neutral item as the manifest normalises it (controls the model does not have are left out; the strength only where
there is a direction to apply it to), with the plugin's id, version, variant, weights and the settings its worker reports
(runtime/executor.request_key, plan 3.7). Audio the retired legacy workers made (ix_, vx_, dr_ files) is not looked up:
a line is made again the first time it is asked for.

Several lines (synth_many) go to the worker in one run: one turn of the GPU lane for all of them, `secs` shared by
audio length, and when the run fails or is stopped none of its lines is kept. A worker may make a run's lines together
(IndexTTS's shared token loop; a model with a batch option makes Batch of them at once, sent as the run option `batch`,
which is not part of a line's key: RUN_SETTINGS).
"""
from __future__ import annotations

import json
import os
import re

import soundfile as sf

from kakapo.runtime import protocol
from kakapo.services import speech_cache as cache
from kakapo.tts import lexicon

OP = "speak/1"
PREFIX = "sp_"  # this path's files in the audio cache
TAKE_SEED = 7919  # take k of a line is made with seed + 7919 k (as the engine's takes)
# the host's mood names that speak/1 spells otherwise (ops/speak_1.json); the others are the same in both
MOOD_NAMES = {"fearful": "fear", "surprised": "surprise", "disgusted": "disgust"}
# a manifest's [op.options] the studio sets under Models -> the engine's setting that holds it. RUN_SETTINGS change how
# the lines of a run are made together, not what a line is: they are not part of its key. A setting the option's choices
# ([op.options] enum) do not have, or None, is not sent: the plugin's own default holds
OPTION_SETTINGS = {"refs": "ref_clips"}
RUN_SETTINGS = {"batch": "batch"}
DIRECTED = ("style_text", "mood", "exemplar")  # what a strength applies to
HOST_X = ("bank", "target", "voice", "usual")  # [op.x] controls the host fills itself, never from a line's arguments


def model_id(plugin) -> str:
    """The id the studio knows a speech model by (its choice under Models, the engine's version, the saved choice): the
    manifest's [catalogue] `speech` (the bundled models' ids from before plugins, which saved settings hold: "2.0",
    "voxcpm2", "drama3"), else the plugin's id."""
    return plugin.manifest.catalogue.get("speech") or plugin.id


def find(registry, version):
    """The plugin of the speech model `version` (model_id), or None."""
    return next((p for p in registry.plugins() if p.manifest.catalogue.get("speech") == version), None) or registry.get(version)


def narrates(plugin) -> bool:
    """Whether a plugin can be a chapter's speech model: protocol 1 with a variant here, and a speak/1 that is for
    automatic choice (`auto`; a model kept for one job says false) and either clones a voice from its clips or speaks in
    voices of its own that it lists ([op.voice] presets: each voice of the chapter is given one, presets()). A model
    used in place is never chosen automatically (auto = false), and can narrate once the user chooses it."""
    o = plugin.manifest.op(OP)
    return (plugin.manifest.protocol == 1 and plugin.variant is not None and o is not None and (o.auto or plugin.source == "external") and o.voice is not None
            and ("clone" in o.voice.modes or own_voices(o)))


def own_voices(op) -> bool:
    """Whether a speak/1 speaks in voices of its own rather than the clips it is sent: "preset" without "clone" in its
    [op.voice] modes, and the voices listed (presets)."""
    return op.voice is not None and "clone" not in op.voice.modes and "preset" in op.voice.modes and bool(op.voice.presets)


def accepts_pair(op) -> bool:
    spec = op.voice
    return spec is not None and "clone" in spec.modes and spec.refs_min <= 2 <= spec.refs_max


def narrators(registry) -> list:
    """Every plugin that can be a chapter's speech model, in their [catalogue] order, then by name."""
    return sorted((p for p in registry.plugins() if narrates(p)), key=lambda p: (p.manifest.catalogue.get("order", 1e9), p.name.lower(), p.id))


def _range(control):
    """The [minimum, maximum] a plugin declares for a numeric control, or None when it declares no range."""
    if isinstance(control, dict) and isinstance(control.get("minimum"), (int, float)) and isinstance(control.get("maximum"), (int, float)):
        return [float(control["minimum"]), float(control["maximum"])]
    return None


def _option(plugin, name):
    spec = plugin.manifest.op(OP).options.get(name)
    if isinstance(spec, dict) and "variants" in spec and (not plugin.variant or plugin.variant.name not in spec["variants"]):
        return None
    return spec


def facts(plugin) -> dict:
    """What the studio's page and server decide a speech model's controls by, all read from its manifest's speak/1 (never
    from its name): directed in `words` (style_text) or by clips; `takes` (Regenerate makes another take); its `sounds`
    (events vocab) and how they are shown (events labels); a second mood mixed in (`mix`: mood is native); a delivery
    clip copied (`delivery`: exemplar, for a model directed by clips); `speed`, `hold` and `pitch` ([op.x] speed, hold,
    target: what this service sends) and the speed range it declares (`speed_range`: [op.x] speed minimum and maximum); `volume` (always: the host sets it by a gain); how many reference clips it hears
    (`refs`: [op.voice] refs max); the words it understands for a degree or a pitch (`vocabulary`:
    [op.direction.vocabulary]); its Batch setting ([op.options] batch: default and choices) or None; its memory
    figure (the variant here); its name; the sentences it asks the page to show at a control ([op.notes]); and, for a
    model that speaks in its own voices, those voices (`presets`: [{id, label, gender, lang}], each voice of the bank is
    given one; empty for a model that clones). `mood` and `strength`: it takes a mood by name, and how strongly a direction
    is applied. `direct`: how the director reaches it (director.MODES), by the first it has of words, a clip to copy and a
    mood by name; "" for a model with none of them, whose lines are made as they are."""
    m, o = plugin.manifest, plugin.manifest.op(OP)
    own = own_voices(o)
    d = o.direction
    words = d.get("style_text", "none") != "none"
    exemplar, mood = d.get("exemplar", "none") != "none", d.get("mood", "none") != "none"
    batch = _option(plugin, "batch")
    return {"plugin": m.id, "name": m.name, "words": words, "takes": d.get("takes", "none") != "none",
            "sounds": list(o.events) if d.get("events", "none") != "none" else [], "sound_labels": dict(o.event_labels),
            "mix": d.get("mood", "none") == "native", "delivery": exemplar and not words,
            "mood": mood, "strength": d.get("strength", "none") != "none", "direct": "words" if words else "clips" if exemplar else "mood" if mood else "",
            "speed": "speed" in o.x, "speed_range": _range(o.x.get("speed")), "pitch": "target" in o.x, "volume": True, "hold": "hold" in o.x,
            "refs": o.voice.refs_max if o.voice is not None else 1, "reference_pair": accepts_pair(o),
            "vocabulary": dict(o.vocabulary),
            "batch": {"default": batch.get("default"), "choices": batch.get("enum")} if isinstance(batch, dict) else None,
            "memory_gb": plugin.variant.memory_gb if plugin.variant is not None else None, "notes": dict(o.notes),
            "presets": [{"id": x.id, "label": x.label or x.id, "gender": x.gender, "lang": x.lang} for x in o.voice.presets] if own else []}


def no_facts(version) -> dict:
    """facts() of a model no manifest describes: nothing beyond the plain line."""
    return {"plugin": None, "name": str(version), "words": False, "takes": False, "sounds": [], "sound_labels": {}, "mix": False, "delivery": False,
            "mood": False, "strength": False, "direct": "",
            "speed": False, "speed_range": None, "pitch": False, "volume": True, "hold": False, "refs": 1, "reference_pair": False, "vocabulary": {},
            "batch": None, "memory_gb": None, "notes": {},
            "presets": []}


def facts_of(version, registry=None) -> dict:
    """facts() of the speech model `version` (default registry: the workspace's plugins)."""
    if registry is None:
        from kakapo.runtime import registry as rg

        registry = rg.load()
    p = find(registry, version)
    return facts(p) if p is not None and p.manifest.serves(OP) else no_facts(version)


def choices(registry, workspace=None) -> list:
    """The chapter's speech models that can be chosen here, [{id, plugin, name, available, server}]: every plugin that narrates(),
    available when it is set up (runtime/setup.state: the "ready" the Models sheet shows). server: it runs from the
    user's own local server, and is never picked for them."""
    from kakapo.runtime import remote_config, setup

    out = []
    for p in narrators(registry):
        try:
            ok = bool(setup.state(p, workspace)["ready"])
        except Exception:  # a plugin whose state cannot be read is not offered as ready
            ok = False
        out.append({"id": model_id(p), "plugin": p.id, "name": p.name, "available": ok, "server": remote_config.is_local_server(p)})
    return out


def cannot(name, why="") -> str:
    """The user's sentence for the lines a speech model cannot make here (the page translates it: index.html). why: what
    its worker said; a Linux library its program lacks is named, since another model of that runtime lacks it too."""
    lib = re.search(r"error while loading shared libraries: (lib[\w+-]+)\.so\.(\d+)", why or "")
    if lib:
        return f"{name} needs {lib[1]}{lib[2]}, a system library: install it (on Ubuntu or Debian: sudo apt install {lib[1]}{lib[2]}), then restart Kakapo"
    return f"{name} could not start here: choose another speech model under Models"


class PluginUnavailable(ValueError):
    """The speech model's plugin cannot make lines here (no plugin names the model, it does not run on this computer,
    its environment or package is missing, or its worker did not start or load). The message is the user's sentence
    (cannot()); why is in the log, said once."""


class SpeakService:
    def __init__(self, engine, registry=None, pool=None):
        """engine: the SpeechEngine whose bank, settings and lock are used. registry, pool: the plugin registry and the
        worker pool (default: the workspace's registry, and a pool whose GPU lane is the engine's lock, as the studio's
        plan jobs use; the studio hands this pool to them, so one worker serves both)."""
        self.engine = engine
        self._given = self._registry = registry  # a registry given here is kept (refresh reads only the workspace's again)
        self._pool = pool
        self.generations = 0
        self._secs_per_char = None
        self.unavailable = {}  # plugin id -> why its worker cannot start here

    # ---------------- which plugin
    @property
    def registry(self):
        if self._registry is None:
            from kakapo.runtime import registry

            self._registry = registry.load(workspace=self.engine.root)
        return self._registry

    def refresh(self):
        """Read the plugins again on the next use (a plugin added or replaced), and try again a plugin whose worker
        could not start."""
        self._registry = self._given
        self.unavailable = {}

    @property
    def pool(self):
        if self._pool is None:
            from kakapo.runtime.pool import Pool

            self._pool = Pool(workspace=self.engine.root, gpu_lock=self.engine.lock)
        return self._pool

    def plugin(self, version=None):
        """The plugin that makes the lines of the speech model in use (or `version`): one whose manifest's [catalogue]
        names that model (`speech`, or its id), is protocol 1, serves speak/1 and has a variant here. PluginUnavailable
        when there is none, or its worker could not start here (until refresh())."""
        p = self.find(version)
        if p is None or p.manifest.protocol != 1 or p.variant is None or not p.manifest.serves(OP) or p.id in self.unavailable:
            raise PluginUnavailable(cannot(p.name, self.unavailable.get(p.id)) if p is not None else cannot(self.engine.version if version is None else version))
        return p

    def find(self, version=None):
        """The plugin of the speech model in use (or `version`), whether or not its worker can start here; None when no
        plugin names it."""
        return find(self.registry, self.engine.version if version is None else version)

    def facts(self, version=None) -> dict:
        """facts() of the speech model in use (or `version`): what the page and the server decide its controls by."""
        p = self.find(version)
        return facts(p) if p is not None and p.manifest.serves(OP) else no_facts(self.engine.version if version is None else version)

    def why_unavailable(self, version=None):
        """Why the plugin of the model in use (or `version`) cannot start here (said once in the log), or None."""
        p = self.find(version)
        return self.unavailable.get(p.id) if p is not None else None

    def steers(self, plugin):
        """Whether the plugin reaches a pitch or volume target itself (its manifest's [op.x] has `target`)."""
        return "target" in plugin.manifest.op(OP).x

    def _unavailable(self, plugin, why):
        self.unavailable[plugin.id] = why
        print(f"{plugin.name}: its plugin's worker cannot start here ({why}); its lines fail until it is set up again "
              "or another speech model is chosen", flush=True)
        raise PluginUnavailable(cannot(plugin.name, why))

    # ---------------- a line as a neutral request
    def _speaker(self, voice):
        if voice == "NARRATOR" and voice not in self.engine.bank:
            return self.engine.narrator() or voice
        return voice

    def reference_pair(self, plugin, voice, ref_id, support_ref_id):
        """Resolve exactly two clips in order. Never substitute a mood match or another actor."""
        op = plugin.manifest.op(OP)
        if not accepts_pair(op):
            raise ValueError("this speech model cannot use a second clip for a line")
        if int(getattr(self.engine, "ref_clips", 1) or 1) < 2:
            raise ValueError("set Voice clips to at least two or clear the second clip")
        voice = self._speaker(voice)
        clips = self.engine.bank.get(voice, [])
        pair = []
        for key in (ref_id, support_ref_id):
            matches = [r for r in clips if key and r.get("id") == key]
            if len(matches) != 1 or not matches[0].get("audio"):
                raise ValueError("choose two available clips from this voice")
            pair.append(matches[0])
        if len({os.path.realpath(os.path.join(self.engine.root, r["audio"])) for r in pair}) != 2:
            raise ValueError("choose two different clips from this voice")
        if op.voice.needs_text and not all(str(r.get("text") or "").strip() for r in pair):
            raise ValueError("both clips need transcripts for this speech model")
        return voice, pair[0], [pair[1]]

    def choose_ref(self, op, voice, ref_id=None, emotion=None, instruct=None):
        """The voice's clip for a line: the clip asked for, else the voice's standing clip, which a model whose manifest
        says mood_matched trades for a clip of the line's mood when the voice has one."""
        e = self.engine
        voice = self._speaker(voice)
        ref = e.find_ref(ref_id) if ref_id else e.pick_ref(voice)
        if op.voice is not None and op.voice.mood_matched and (ref is None or ref["id"] == (e.pick_ref(voice) or {}).get("id")):
            from kakapo.director import feeling_of

            mood = emotion if emotion not in (None, "", "auto", "neutral") else feeling_of(instruct)
            ref = e.mood_ref(voice, "sad" if mood == "melancholic" else mood) or ref
        if ref is None:
            raise ValueError(f"no reference clip for voice {voice!r}" if e.bank else "this voice bank has no voices yet: add one first")
        return voice, ref

    def presets(self, plugin, lang=None) -> dict:
        """{voice: preset id} of the bank's voices for a model that speaks in its own voices (VoiceBank.presets); {} for
        one that clones."""
        o = plugin.manifest.op(OP)
        if o is None or not own_voices(o):
            return {}
        return self.engine.presets(plugin.id, o.voice.presets, o.voice.default_preset, lang)

    def preset(self, plugin, voice, text=None):
        """The model's own voice that `voice` speaks in (of the line's language, when the model lists languages)."""
        from kakapo.tts.engine import language

        return self.presets(plugin, language(text).lower() if text else None).get(voice) or plugin.manifest.op(OP).voice.default_preset or \
            plugin.manifest.op(OP).voice.presets[0].id

    def measured_bank(self, voice):
        """The voice bank's measured clips for a plugin that asks for them ([op.voice] bank = "measured"): the voice's own
        and those of the bank's largest voices (up to 6, largest first), each {audio, f0, loud, dur}, as the bank names
        them."""
        e = self.engine
        clip = lambda r: {k: r.get(k) for k in ("audio", "f0", "loud", "dur")}
        ranked = sorted(e.bank, key=lambda v: -len(e.bank[v]))[:6]
        return {"own": [clip(r) for r in e.bank.get(voice, [])], "voices": [[clip(r) for r in e.bank[v]] for v in ranked]}

    def _clip(self, r, absolute):
        return {"audio": os.path.abspath(os.path.join(self.engine.root, r["audio"])) if absolute else r["audio"], "text": r.get("text")}

    def plan(self, plugin, text, voice, ref_id=None, emotion=None, speed=1.0, delivery_id=None, delivery_alpha=None, mood_strength=None, gain_db=0.0,
             emotion2=None, mood_mix=0.0, energy=0.0, features=None, hold=1.0, offset=None, offset_relative=False, instruct=None, take=0, sound="none",
             x=None, preset=None, support_ref_id=None):
        """What a line needs: its clips, the neutral speak/1 item (and the run's options), its key and its place in the
        audio cache. speed, delivery_alpha, energy, features, hold, offset and offset_relative have no field in speak/1:
        each goes in direction.x[<plugin id>] when the plugin's manifest declares a control of that name in [op.x] and
        the line asks for other than its default, else it is not sent. x: more of the plugin's own controls the host
        fills (a target)."""
        from kakapo.runtime import model_options
        from kakapo.runtime.executor import request_key
        from kakapo.tts.engine import language

        e = self.engine
        op = plugin.manifest.op(OP)
        defaults = model_options.resolve(e.root, plugin, OP)
        if preset is not None:
            if support_ref_id is not None:
                raise ValueError("a preset voice cannot use a second clip")
            if not own_voices(op) or preset not in {p.id for p in op.voice.presets}:
                raise ValueError(f"{plugin.name} has no preset voice {preset!r}")
            said, ref, more = preset, None, []
        elif support_ref_id is not None:
            said, ref, more = self.reference_pair(plugin, voice, ref_id, support_ref_id)
        else:
            said, ref = self.choose_ref(op, voice, ref_id, emotion, instruct)
            preset = self.preset(plugin, said, text) if own_voices(op) else None
            if preset is None and op.voice is not None and op.voice.needs_text and not str(ref.get("text") or "").strip():
                raise ValueError(f"{plugin.name} needs the words of the voice's clip: this clip has none (choose another under the voice's clips)")
            most = min(op.voice.refs_max, int(defaults.get("refs", getattr(e, "ref_clips", 1)) or 1)) if op.voice is not None and preset is None else 1
            more = e.more_refs(ref, most=most) if most > 1 else []
        text = lexicon.spoken(text, e.lexicon_path)  # names the narrator says differently from their spelling

        d = {}
        if instruct and str(instruct).strip():
            d["style_text"] = str(instruct)
        if emotion is not None or emotion2 is not None:
            mood = {"primary": MOOD_NAMES.get(emotion, emotion), "secondary": MOOD_NAMES.get(emotion2, emotion2), "mix": float(mood_mix or 0.0)}
            if mood_strength is not None:
                mood["intensity"] = float(mood_strength)
            d["mood"] = mood
        exemplar = e.find_ref(delivery_id) if delivery_id else None
        if exemplar is not None:
            d["exemplar"] = exemplar  # made a clip below
        if sound and sound != "none":
            d["events"] = [{"kind": sound, "at": "start"}]
        # as the manifest normalises it: a control the model does not have is left out. (Not a sound outside its events
        # vocab: that list is what the page offers, and a sound offered as another one is still made, e.g. Drama 3's
        # Surprise-yo, spoken as Surprise-wa's tag.)
        d = {k: v for k, v in d.items() if op.direction.get(k, "none") != "none"}
        if "exemplar" not in d:
            exemplar = None
        strength = float(getattr(e, "direction", 1.0))  # the studio's direction strength (Strength under Models)
        if not strength:  # none: the plain line (a sound is not a strength, so it stays)
            d = {k: v for k, v in d.items() if k not in DIRECTED}
            exemplar = None
        if any(k in d for k in DIRECTED):
            d["strength"] = strength
        own = {}  # the plugin's own controls ([op.x])
        asked = {"speed": speed, "delivery_alpha": delivery_alpha, "energy": energy, "features": features, "hold": hold, "offset": offset,
                 "offset_relative": offset_relative}
        for name, spec in op.x.items():
            if name not in HOST_X and asked.get(name) is not None and asked[name] != spec.get("default"):
                own[name] = asked[name]
        own.update({k: v for k, v in (x or {}).items() if k in op.x})
        if op.voice is not None and op.voice.bank == "measured" and "bank" in op.x:
            users = op.x["bank"].get("for")
            if users is None or any(k in own for k in users):
                own["bank"] = self.measured_bank(said)

        take = max(0, int(take or 0))
        # another take is another seed, for a model that has takes; one without (takes = "none") makes the same audio
        seed = int(getattr(e, "seed", 0)) +(TAKE_SEED * take if op.direction.get("takes", "none") != "none" else 0)

        def bank(b, absolute):
            path = lambda r: dict(r, audio=os.path.abspath(os.path.join(e.root, r["audio"]))) if absolute else r
            return {"own": [path(r) for r in b["own"]], "voices": [[path(r) for r in v] for v in b["voices"]]}

        def item(absolute):
            dd = dict(d, exemplar=self._clip(exemplar, absolute)) if exemplar is not None else dict(d)
            if own:
                dd["x"] = {plugin.id: dict(own, bank=bank(own["bank"], absolute)) if "bank" in own else dict(own)}
            # a model of its own voices is sent the one this voice is given, and no clip (its key does not change with the clips)
            said_as = {"preset": preset} if preset is not None else {"refs": [self._clip(r, absolute) for r in (ref, *more)]}
            return {"text": text, "lang": language(text).lower(), "seed": seed, "voice": said_as, "direction": dd}

        options = {**self._options(plugin, OPTION_SETTINGS), **defaults}
        keyed = item(False)  # clips as the bank names them (relative to the workspace), so the key survives a moved workspace
        settings = self._settings(plugin)  # what its worker reports (remembered; the worker is started the first time only)
        key = request_key(OP, plugin, {"worker": settings, "options": options}, keyed)[:16]
        base = os.path.join(e.cache, f"{PREFIX}{key}.wav")
        if ref:
            e.remember(f"{PREFIX}{key}", ref["audio"], *[r["audio"] for r in more], exemplar["audio"] if exemplar else None)
        run = self._options(plugin, RUN_SETTINGS)
        return cache.with_gain({"base": base, "voice": said, "ref": ref, "exemplar": exemplar, "more": more,
                                "item": item(True), "keyed": keyed, "options": options, "run_options": {**run, **options},
                                "settings": settings, "key": key}, gain_db)

    def _options(self, plugin, settings):
        """{option: the engine's setting} for the manifest's [op.options] the studio sets (settings: option -> the
        engine's attribute), without a setting that is None or not among the option's choices (its enum)."""
        out = {}
        for name, attr in settings.items():
            spec, v = _option(plugin, name), getattr(self.engine, attr, None)
            if spec is not None and v is not None and not (isinstance(spec, dict) and spec.get("enum") and v not in spec["enum"]):
                out[name] = v
        return out

    def _settings(self, plugin):
        try:
            return self.pool.settings(plugin)
        except (protocol.Cancelled, protocol.OutOfMemory):
            raise
        except (RuntimeError, protocol.WorkerError) as ex:  # no environment, it did not start, or its model did not load
            self._unavailable(plugin, str(ex) or type(ex).__name__)

    def _result(self, p, cached, secs=0.0, dur=None):
        """synth()'s result for a line. What the model was given comes from the take's record."""
        try:
            with open(cache.record_path(p), encoding="utf-8") as f:
                low = json.load(f).get("lowering") or {}
        except (OSError, ValueError):
            low = {}
        native = low.get("native") or {}
        return {"path": p["out"], "ref": p["ref"], "delivery": p["exemplar"] if "exemplar" in (low.get("applied") or []) else None, "cached": cached,
                "secs": secs, "energy": native.get("energy") or 0.0, "dur": sf.info(p["out"]).duration if dur is None else dur, "pace": None,
                "mood_by_model": native.get("style") or native.get("emotion"), "continued": bool(native.get("continue_from")), "more_refs": list(p["more"])}

    def _client(self, plugin):
        from kakapo.runtime.pool import slot_of

        return self.pool.clients.get(slot_of(plugin))

    def sync(self, plugin=None):
        """The engine's idle unload and memory-growth guard, on the speech plugins' workers."""
        for slot, c in list(self.pool.clients.items()):
            p = self.pool.plugins.get(slot)
            if p is not None and p.manifest.serves(OP) and (plugin is None or p.id == plugin.id):
                c.idle_unload_s, c.max_growth = self.engine.idle_unload_s, self.engine.max_growth

    def _worker_run(self, plugin, op, items, job, **options):
        """Use the same model lifecycle and error reporting for design and narration."""
        from kakapo.tts.engine import Cancelled

        try:
            client = self.pool.client(plugin)
        except RuntimeError as ex:
            self._unavailable(plugin, str(ex))
        self.sync(plugin)
        was_loaded, loads = client.loaded, client.stats.get("loads", 0)
        try:
            return self.pool.run(plugin, op, items, job=job, **options)
        except protocol.Cancelled:
            raise Cancelled("generation stopped") from None
        except (RuntimeError, protocol.WorkerError) as ex:
            client = self._client(plugin)
            if not was_loaded and not isinstance(ex, protocol.OutOfMemory) and (client is None or client.stats.get("loads", 0) == loads):
                self._unavailable(plugin, str(ex) or type(ex).__name__)
            raise ValueError(str(ex) or f"{plugin.name} failed") from None

    def _run(self, plugin, plans, job):
        chars = sum(len(p["item"]["text"]) for p in plans)

        def expected():
            client = self._client(plugin)
            if self._secs_per_char and client is not None and client.stats.get("baseline_live_mb"):
                return chars * self._secs_per_char
            return None

        with cache.Batch(self.engine.cache, plans) as batch:
            reply = self._worker_run(plugin, OP, batch.items, job, options=plans[0]["run_options"], expected=expected)
            made = batch.publish(plugin, reply, self.engine.root)
        self.generations += len(plans)
        per_char = float(reply.get("secs") or 0.0) / max(chars, 1)
        self._secs_per_char = per_char if self._secs_per_char is None else 0.7 * self._secs_per_char + 0.3 * per_char
        return made

    def design(self, plugin, items, job=None) -> list:
        """design_voice/1 items (a voice from a description, with no clip: casting/starter.py) on the plugin's worker; the
        items' results in their order, each ok or not. It runs in the pool and the GPU lane the lines use, so a speech
        model that also designs is loaded once. PluginUnavailable when the worker cannot start here, ValueError when the
        run failed as a whole, the engine's Cancelled when it was stopped. A model that designs none but speaks in voices
        of its own is sent speak/1 items instead (each names its voice)."""
        items = list(items)
        if plugin.manifest.serves("design_voice/1"):
            r = self._worker_run(plugin, "design_voice/1", items, job)
        else:
            r = self._worker_run(plugin, OP, items, job, options=self._options(plugin, RUN_SETTINGS))
        got = list(r.get("items") or [])
        if len(got) != len(items):
            raise ValueError(f"{plugin.name} answered {len(got)} of {len(items)} voices")
        return got

    def synth(self, plugin, text, voice, use_cache=True, job=None, **kw):
        """One line of this plugin (SpeechEngine.synth's arguments and result): from the audio cache, else made by its worker."""
        return self.synth_many(plugin, [dict(kw, text=text, voice=voice)], use_cache=use_cache, job=job)[0]

    def synth_many(self, plugin, items, use_cache=True, job=None):
        """Run each missing performance once. Multiple gain settings share the same generated audio."""
        plans = [self.plan(plugin, **it) for it in items]
        return self.render_plans(plugin, plans, use_cache=use_cache, job=job)

    def render_plans(self, plugin, plans, *, use_cache=True, job=None):
        """Render already resolved inputs without looking up the active voice bank again."""
        pending = {p["base"]: p for p in plans if not use_cache or not cache.available(p)}
        made = self._run(plugin, list(pending.values()), job) if pending else {}
        for p in {p["out"]: p for p in plans}.values():
            cache.ensure_gain(p, refresh=p["base"] in made)
        return [self._result(p, p["base"] not in made, *made.get(p["base"], (0.0, None))) for p in plans]

    def synth_target(self, plugin, text, voice, ref_id=None, pitch=None, volume=None, job=None, use_cache=True, **kw):
        """A line at a pitch or volume, for a plugin that reaches a target itself (steers()): the target goes to the
        plugin (x.target, with the voice's name), which makes and measures its takes and returns `reached` with the gain
        that sets the volume; the host applies that gain, measures the line again (once more for what the limiter took)
        and returns synth()'s result with `reached` {pitch, volume, energy, via, tries, pitch_target, volume_target,
        mood_strength}. Asking again costs nothing: the line and its record are in the audio cache."""
        from kakapo.tts.engine import GAIN_RANGE, measure

        kw.pop("gain_db", None)
        if pitch is None and volume is None:
            return self.synth(plugin, text, voice, ref_id=ref_id, job=job, use_cache=use_cache, **kw)
        p = self.plan(plugin, text, voice, ref_id=ref_id, x={"target": {"pitch": pitch, "volume": volume}, "voice": voice}, **kw)
        secs, cached = 0.0, True
        if not (use_cache and os.path.exists(p["base"]) and os.path.exists(cache.record_path(p))):
            secs, _ = self._run(plugin, [p], job)[p["base"]]
            cached = False
        with open(cache.record_path(p), encoding="utf-8") as f:
            got = json.load(f).get("reached") or {}
        usual = (got.get("usual") or {}).get("level")
        gain = round(float(got.get("gain_db") or 0.0), 1)
        if usual is None:
            raise ValueError(f"{plugin.name} did not say what it reached")
        q = cache.with_gain(p, gain)
        cache.ensure_gain(q, refresh=not cached)
        vol = round(float(got.get("level")) + gain - usual, 1) if got.get("level") is not None else None
        if volume is not None and gain:  # what the line measures, not what was asked
            now = measure(q["out"])["level"] - usual
            if gain > 0 and volume - now > 0.5 and gain < GAIN_RANGE[1]:  # the limiter took some: ask once more for the rest
                q = cache.with_gain(p, round(min(GAIN_RANGE[1], gain + volume - now), 1))
                cache.ensure_gain(q, refresh=not cached)
                now = measure(q["out"])["level"] - usual
            vol = round(now, 1)
        reached = {"pitch": got.get("pitch"), "volume": vol, "energy": got.get("energy"), "via": got.get("via"), "tries": got.get("tries"),
                   "pitch_target": got.get("pitch_target"), "volume_target": got.get("volume_target"), "mood_strength": got.get("mood_strength")}
        r = self._result(q, cached=cached, secs=secs)
        # the energy the line was made with: the knob's, along an axis the bank has
        e = self.engine
        has_axis = any(e.energy_pair(v) for v in [p["voice"], *sorted(e.bank, key=lambda v: -len(e.bank[v]))[:6]])
        r["energy"] = (got.get("energy") or 0.0) if got.get("via") == "axis" and has_axis else 0.0
        if not cached:
            r["secs"], r["cached"] = round(float(got.get("secs") or secs), 2), bool(got.get("cached"))
        return {**r, "reached": reached}

    # ---------------- the worker, as the studio shows and controls it
    def status(self, plugin):
        """The plugin's worker as the studio shows it: loaded, busy (the GPU lane is taken: a line or a plan job),
        memory and counters (plugin None, or one that does not run here: nothing loaded)."""
        from kakapo.runtime.worker import default_stats

        c = self._client(plugin) if plugin is not None and plugin.variant is not None else None
        st = c.status() if c is not None else {**default_stats(), "loaded": False, "busy": False, "idle_s": 0}
        st["busy"] = bool(st.get("busy")) or self.engine.lock.locked()
        st["gpu_mb"] = st.get("gpu_mb") or st.get("live_mb")  # a protocol-1 worker reports its live memory (the header shows it)
        st["generations"] = self.generations
        return st

    def progress(self, plugin):
        c = self._client(plugin) if plugin.variant is not None else None
        return c.progress if c is not None else None

    def cancel(self, plugin):
        """Stop the run being made on the plugin's worker. False when nothing is being made."""
        return self.pool.cancel(plugin)

    def start(self, plugin):
        """Start the plugin's worker and load its model now (in the GPU lane). PluginUnavailable when it cannot start here."""
        try:
            c = self.pool.client(plugin)
            self.sync(plugin)
            with self.pool.gpu, c.lock:
                if not c.loaded:
                    c.start()
        except (protocol.Cancelled, protocol.OutOfMemory):
            raise
        except (RuntimeError, protocol.WorkerError) as ex:
            self._unavailable(plugin, str(ex) or type(ex).__name__)

    def unload(self):
        """Free the memory of every speech plugin's worker now (each waits for the line it is making)."""
        if self._pool is None:
            return
        for slot, c in list(self.pool.clients.items()):
            p = self.pool.plugins.get(slot)
            if p is not None and p.manifest.serves(OP):
                c.unload()

    def close(self):
        """Stop the speech plugins' workers (the studio's other plugin workers are its plan jobs' to stop)."""
        if self._pool is None:
            return
        for slot, c in list(self.pool.clients.items()):
            p = self.pool.plugins.get(slot)
            if p is not None and p.manifest.serves(OP):
                self.pool.stop(p)
