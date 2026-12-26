"""The studio's own listening, cleaning and chat steps, made by plugin workers (as an audiobook's lines are:
services/speak.py). A step is always made by a plugin's worker: no model of a step is loaded in the studio's process.

    from kakapo.services import steps

    try:
        results = steps.run("emotion", [{"key": "a", "audio": "/clips/a.wav"}])   # the items' results, in order
    except steps.Unavailable as ex:
        ...                    # str(ex) is the sentence for the user: the job, the model, and what to do

A step is one of STEPS: the operation it asks for, and the row of the Models sheet (a bundled plugin's [catalogue] id)
whose plugin answers it by default. Any plugin may answer a step, bundled or added (`kakapo plugins add`), when
- it speaks protocol 1, has a variant for this computer and serves the step's operation (and, for "design", speak/1 to
  clone the voice it designed: ALSO);
- its [[op]] promises what the step needs: the facts in NEEDS, true, and the facts in VALUES, with those values. VALUES
  holds the facts the host's own numbers depend on: the voiceprint thresholds are calibrated in one embedding space and
  the quality limits on one measure, so a plugin of another space or measure is refused, and the reason said once in
  the log when the setting names it for the step (never for one nothing names);
- it is set up here (its environment and weights), and its worker has not failed to start (Unavailable, below).
Which one, when several may: the plugin the workspace's setting names for the step (choose(); kept in
studio/custom/settings.json under "steps", beside the models chosen under Models), else the default row's plugin, else
an added plugin, the first by id. A bundled plugin of another row answers a step only when the setting names it. The
chat step is the chat model in use: its default is the bundled plugin whose weights folder is that model
(config.llm_path()); a chat model in a folder of the user's own has no plugin (llm.py asks it itself). An added chat/1
plugin answers it only when the setting names it.

plugin(step) is None when no plugin can make the step here:
- none qualifies, or the one that would is not set up here;
- its worker could not start or load here before (said once in the log), until refresh().
run() then raises Unavailable, whose message is a sentence the user can act on (sentence(): the job, the model, and
what to do: set it up under Models, or choose another plugin with `python -m kakapo.services.steps --set`).
A caller whose job is optional (a check skipped when its model is missing) catches it, skips the job and says so in
the log; any other caller lets it reach the user. plugin(step, needs=...) asks more of the plugin for one call (an
untimed request of "asr" needs "untimed" and "own_text").

run() sends the items to the plugin's worker in one run and returns their results in the items' order; run(op=...)
asks another operation of the same worker (design: speak/1). An item that failed comes back as the contract says
({"ok": false, "error": {...}}): what to do with it is the caller's. The worker stays loaded between runs and is a
memory resident like every plugin worker (runtime/pool.py); it is stopped when the process ends. cancel(step) stops
that step's runs only, and unload(step) leaves a worker another step is using now (two steps of one plugin share its
worker).

By default steps have their own pool and GPU lane, so chat can run independently of narration.
A Studio step can use its host's pool for an operation shared with Review. The host owns its lifetime.

    kakapo steps                                    # which plugin answers each step here, and why not
    kakapo steps --set voiceprint=acme.voiceprint   # (--set voiceprint= : the default again); exit 1 and "saved,
                                                         # but not used: <why>" when that plugin cannot answer it here
    kakapo steps --try quality a.wav b.wav          # the step's plugin on files, as the studio asks it (TRY):
                                                         # which plugin answered and what each file gave. Starts its worker
(`kakapo steps` is `python -m kakapo.services.steps`.)
"""
from __future__ import annotations

import atexit
import itertools
import os
import threading
import weakref
from pathlib import Path

from kakapo import config
from kakapo.runtime import protocol
from kakapo.settings import WorkspaceSettings

# step -> (operation, the [catalogue] id of the model that answers it by default; None: the chat model in use)
STEPS = {"emotion": ("emotion/1", "emotion"), "diarize": ("diarize/1", "diarize"), "asr": ("transcribe/1", "asr"),
         "separate": ("separate/1", "music-removal"), "chat": ("chat/1", None),
         # whether speech says its words, as the recogniser that judges it hears them (Paraformer); a voiceprint (CAM++,
         # in the same plugin); a quality score (UTMOS); a take of a designed voice (Breeze TTS 2, a Mac only)
         "judge": ("transcribe/1", "recognition"), "voiceprint": ("embed_speaker/1", "recognition"),
         "quality": ("score_quality/1", "quality"), "design": ("design_voice/1", "breeze-tts-2")}
# step -> the [[op]] facts (manifest.Op fields) that must be true for a plugin to answer it
NEEDS = {"judge": ("untimed", "own_text")}
# step -> {[[op]] fact: the value it must have}; a list: the fact must hold every one of these. These are the facts the
# host's own numbers depend on, so they are the model's measure, not its name:
VALUES = {
    # casting/design.py DISTINCT, CLONE_SIM and MOOD_SIM, pipeline/voices.py's centroid trims, pipeline/diarize.py's
    # --link_threshold and pipeline/transcribe.py's recluster thresholds are cosines between CAM++ vectors of this space
    "voiceprint": {"space": "funasr.campplus:mean-1.5s"},
    # casting/design.py QUALITY_FLOOR (a broken take) and pipeline/voices.py's raw_quality ranking are UTMOS22 scores
    "quality": {"measure": "utmos22-strong"},
    # emotion.PluginScorer reads a score for each of emotion.LABELS (casting/design.py MOODS are these labels)
    "emotion": {"labels": ("neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised")},
    # pipeline/addvoice.py asks the separator for the "speech" stem of a recording (the voice without its music)
    "separate": {"stems": ("speech",)},
}
# step -> {another operation its caller asks of the same worker: {fact: value}} ("voice.modes": the op's voice's modes)
ALSO = {"design": {"speak/1": {"voice.modes": ("clone",)}}}
# step -> the job the user knows it as, at the start of the sentence Unavailable says (index.html has each in Chinese)
JOBS = {"emotion": "Scoring the moods of clips", "diarize": "Finding who speaks when", "asr": "Recognising speech",
        "separate": "Removing background music", "chat": "Reading the text with the chat model", "judge": "Checking what speech says",
        "voiceprint": "Making voiceprints", "quality": "Scoring recording quality", "design": "Designing a voice"}

_lock = threading.RLock()
_state = {"registry": None, "pool": None, "own_pool": False, "unavailable": {}}
_said = set()      # (step, plugin id, why) said in the log already
_runs = {}         # run id -> (step, plugin, pool)
_last = {}         # step -> (plugin, optional weak reference to host pool)
_ids = itertools.count(1)


class Unavailable(RuntimeError):
    """No plugin can make the step here: none is set up, or its worker did not start or its model did not load (the
    next runs are refused at once until refresh(); said once in the log). The message is the sentence for the user
    (sentence()); nothing was made."""


def use(registry=None, pool=None):
    """Give the registry and the pool to use (tests; a host with a pool of its own). None leaves each as it is."""
    with _lock:
        if registry is not None:
            _state["registry"] = registry
            _last.clear()
        if pool is not None:
            _state["pool"], _state["own_pool"] = pool, False
            _last.clear()


def refresh():
    """Read the plugins and the setting again on the next use, and try again the workers that could not start."""
    with _lock:
        _state["registry"] = None
        _state["unavailable"] = {}
        _said.clear()
        _last.clear()


def registry():
    with _lock:
        if _state["registry"] is None:
            from kakapo.runtime import registry as rg

            _state["registry"] = rg.load(workspace=config.workspace())
        return _state["registry"]


def pool():
    with _lock:
        if _state["pool"] is None:
            from kakapo.runtime.pool import Pool

            _state["pool"], _state["own_pool"] = Pool(workspace=config.workspace()), True
            atexit.register(stop)
        return _state["pool"]


def stop():
    """Stop the workers this module started (the process is ending, or the tests are done)."""
    with _lock:
        p, own = _state["pool"], _state["own_pool"]
        _state["pool"], _state["own_pool"] = None, False
        _last.clear()
    if p is not None and own:
        p.stop_all()


# ---------------- the setting: which plugin answers a step

def _saved(workspace=None) -> dict:
    try:
        got = WorkspaceSettings(workspace if workspace is not None else config.workspace()).read().get("steps")
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in got.items() if isinstance(v, str) and v} if isinstance(got, dict) else {}


def chosen(step):
    """The plugin id the workspace's setting names for a step, or None (the default)."""
    return _saved().get(step)


def choose(step, plugin_id):
    """Name the plugin that answers a step from now on (None or "": the default again)."""
    if step not in STEPS:
        raise ValueError(f"there is no step {step!r}; the steps are {', '.join(STEPS)}")
    with _lock:
        WorkspaceSettings(config.workspace()).choose_step(step, plugin_id)
        _said.clear()
        _last.pop(step, None)


# ---------------- which plugins may answer

def _same(a, b) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _chat_default(reg):
    """The bundled chat plugin whose weights folder is the chat model in use, or None."""
    from kakapo.runtime import setup as su

    now = config.llm_path()
    if now is None:
        return None
    for p in reg.plugins():
        if p.source != "bundled" or p.variant is None or not p.manifest.serves(STEPS["chat"][0]):
            continue
        try:
            if any(str(x) and _same(x, now) for x in su.kept_paths(p)):
                return p
        except (OSError, ValueError, su.SetupError):
            continue
    return None


def default(step, reg=None):
    """The plugin of the step's default row (for chat: of the chat model in use), whatever its state, or None.
    reg: the registry to look in (default: the steps' own)."""
    op, short = STEPS[step]
    reg = reg or registry()
    if short is None:
        return _chat_default(reg)
    return next((x for x in reg.plugins() if x.source == "bundled" and x.manifest.catalogue.get("id") == short), None)


def for_step(op, step, reg, workspace) -> tuple:
    """Rank a known workflow's choice and default among eligible local workers.

    Word alignment and a quick text check share transcribe/1 but need different
    defaults. The executor enforces the project's policy, memory and availability.
    """
    if step not in STEPS or STEPS[step][0] != op:
        raise ValueError("This step does not use that operation.")
    row = default(step, reg)
    return _saved(workspace).get(step), row.id if row else None


def for_op(op, reg, ready=()) -> tuple:
    """(chosen, default) plugin ids for a project's step of `op` (a contract, or its name), so a timeline uses what the studio's own steps of that
    operation use (select.choose's `preferred` and `default`): chosen, the plugin the workspace's setting names for those
    steps; else default, their default row's plugin when it can run here, as a step needs it (in `ready`, the caller's
    plugins set up, and its environment and weights here: installed()). Each is None unless every step
    of the operation agrees (transcribe/1 is two steps, "asr" and "judge", answered by different models: the timeline
    keeps its own ranking for it), and for an operation no step asks for."""
    steps = [s for s, (o, _) in STEPS.items() if op in (o, o.split("/")[0])]  # "separate/1" or its name, "separate"
    if not steps:
        return None, None
    saved = _saved()
    named = {saved.get(s) for s in steps}
    if len(named) == 1 and None not in named:
        return named.pop(), None
    if any(saved.get(s) for s in steps):  # named for one step of it, not the others: no single answer
        return None, None
    rows = [default(s, reg) for s in steps]
    row = rows[0] if len({getattr(r, "id", None) for r in rows}) == 1 else None
    return None, (row.id if row is not None and row.id in set(ready) and installed(row) else None)


def _fact(op, name):
    v = op
    for part in name.split("."):
        v = getattr(v, part, None)
    return v


def _holds(have, want) -> bool:
    if want is True:
        return bool(have)
    if isinstance(want, (tuple, list)):
        return isinstance(have, (tuple, list)) and set(want) <= set(have)
    return have == want


def refusal(p, step, needs=()) -> str:
    """Why plugin `p` cannot answer `step` here, in a few words; "" when it can (whatever its state). needs: more facts
    asked for one call: names that must be true, or a {fact: value} dict."""
    op = STEPS[step][0]
    if p.variant is None:
        return f"{p.name} has no build for this computer"
    if p.manifest.protocol != 1:
        return f"{p.name} is not a protocol 1 plugin"
    o = p.manifest.op(op)
    if o is None:
        return f"{p.name} does not serve {op}"
    want = {f: True for f in NEEDS.get(step, ())}
    want.update(VALUES.get(step, {}))
    want.update(needs if isinstance(needs, dict) else {f: True for f in needs})
    for fact, value in want.items():
        have = _fact(o, fact)
        if _holds(have, value):
            continue
        if value is True:
            return f"{p.name}'s {op} does not promise {fact}"
        if isinstance(value, (tuple, list)):
            return f"{p.name}'s {op} does not give every {fact} the studio reads ({', '.join(map(str, value))})"
        return f"{p.name}'s {op} gives {fact} {have!r}, and the studio's limits for this step are set for {fact} {value!r}"
    for other, facts in ALSO.get(step, {}).items():
        o2 = p.manifest.op(other)
        if o2 is None:
            return f"{p.name} does not also serve {other}"
        for fact, value in facts.items():
            if not _holds(_fact(o2, fact), value):
                return f"{p.name}'s {other} does not give {fact} {value!r}"
    return ""


def _order(step, named):
    """The plugins that might answer a step, in the order they are tried: the one `named` for it, the default, then
    added ones (not for chat). Each once."""
    op = STEPS[step][0]
    reg = registry()
    out = []
    if named:
        p = reg.get(named)
        if p is None:
            _say(step, named, f"the plugin {named} named for the step {step!r} is not installed here")
        else:
            out.append(p)
    d = default(step)
    if d is not None:
        out.append(d)
    if STEPS[step][1] is not None:
        # one used in place (runtime/external.py) answers only when it is the one named
        out += sorted((x for x in reg.plugins() if x.source not in ("bundled", "external") and x.manifest.serves(op)), key=lambda x: x.id)
    seen, kept = set(), []
    for p in out:
        if p.id not in seen:
            seen.add(p.id)
            kept.append(p)
    return kept


def _say(step, pid, why):
    with _lock:
        if (step, pid, why) in _said:
            return
        _said.add((step, pid, why))
    print(f"step {step}: {why}; it is not used for this step", flush=True)


def _fitting(step, needs=()):
    """The plugins that may answer a step, in order, each with its refusal ("" when it fits). The refusal of the plugin
    named for the step, or of the step's default, is said once in the log; that of a plugin nothing names for it (an
    added one tried after them) is not."""
    named = chosen(step)
    d = default(step)
    out = []
    for p in _order(step, named):
        why = refusal(p, step, needs)
        if why and (p.id == named or (d is not None and p.id == d.id)):
            _say(step, p.id, why)
        out.append((p, why))
    return out


def candidate(step, needs=()):
    """The plugin that would answer a step here, whatever its state (set up or not): the first that qualifies (see the
    module's text). None when there is none."""
    return next((p for p, why in _fitting(step, needs) if not why), None)


def installed(p) -> bool:
    """Whether the plugin's environment and weights are on this computer (runtime/setup.state)."""
    from kakapo.runtime import setup as su

    try:
        return bool(su.state(p, config.workspace()).get("installed"))
    except Exception:
        return False


def _pick(step, needs=()):
    """(the plugin that answers the step, "", it) or (None, why not, the plugin that would answer it or None)."""
    fits = [p for p, why in _fitting(step, needs) if not why]
    if not fits:
        return None, "no plugin answers it here", None
    for p in fits:
        if p.id not in _state["unavailable"] and installed(p):
            return p, "", p
    p = fits[0]
    return None, _state["unavailable"].get(p.id) or f"{p.name} is not installed", p


def plugin(step, needs=()):
    """The plugin whose worker makes a step, or None: no plugin can make it here, and run() raises Unavailable (see the
    module's text). needs: what this call asks of the plugin's [[op]] beyond NEEDS and VALUES (fact names, or
    {fact: value})."""
    return _pick(step, needs)[0]


def why_not(step, needs=()) -> str:
    """Why no plugin makes a step here, in a few words (for a report or the log); "" when one does."""
    return _pick(step, needs)[1]


def _how(step) -> str:
    return f"`python -m kakapo.services.steps --set {step}=<plugin id>`"


def _short(why) -> str:
    """The first line of a reason, at most 200 characters, without a full stop (it stands in brackets in a sentence)."""
    line = next((x.strip() for x in str(why).splitlines() if x.strip()), "") or "no reason given"
    return (line[:197] + "...") if len(line) > 200 else line.rstrip(".")


def _could_not_start(step, p, why) -> str:
    return (f"{JOBS[step]} needs {p.name}, whose worker could not start here ({_short(why)}): set it up again under Models, "
            f"or choose another plugin for it with {_how(step)}.")


def sentence(step, needs=()) -> str:
    """What to tell the user when no plugin can make a step here: one sentence naming the job, the model, and what to do
    (Unavailable's message); "" when a plugin makes it."""
    p, why, would = _pick(step, needs)
    if p is not None:
        return ""
    if would is None:
        return (f"{JOBS[step]} needs a model that is set up here, and none is: set one up under Models, or choose a "
                f"plugin for it with {_how(step)}.")
    if would.id in _state["unavailable"]:
        return _could_not_start(step, would, _state["unavailable"][would.id])
    return (f"{JOBS[step]} needs {would.name}, which is not set up here: set it up under Models, or choose another "
            f"plugin for it with {_how(step)}.")


def _unavailable(step, p, why):
    with _lock:
        first = p.id not in _state["unavailable"]
        _state["unavailable"][p.id] = why
    if first:
        print(f"{p.name}: its plugin's worker cannot start here ({why}); the {step} step is not made here until it can", flush=True)
    raise Unavailable(_could_not_start(step, p, why))


# ---------------- runs

def run(step, items, options=None, should_stop=None, expected=None, job=None, plugin_=None, op=None, *, worker_pool=None,
        listener=None, stop=None) -> list:
    """One run of the step's operation (or `op`, another operation of the same plugin: design asks speak/1) over
    `items` on its plugin's worker; the items' results in the items' order. Raises Unavailable, with the sentence for the
    user, when no plugin can make the step here or its worker never started or loaded (nothing was made), and
    protocol.Cancelled when should_stop() turned true or the run was cancelled. Any other failure of the run is raised
    as it is (protocol.WorkerError or RuntimeError). plugin_: the plugin plugin(step) gave, to save asking again.
    listener: told what the worker reports as it makes the run (WorkerClient.run). stop: the requester's stop signal (an
    object with is_set(), such as cancellation.current()); once it is set, this run is cancelled, also while the worker
    is making it. should_stop() is only asked while the run waits for its turn."""
    op = op or STEPS[step][0]
    p = plugin_ or plugin(step)
    if p is None:
        raise Unavailable(sentence(step) or f"{JOBS[step]} cannot be made here now.")
    if not p.manifest.serves(op):
        raise Unavailable(f"{JOBS[step]} needs {op}, which {p.name} does not serve: choose another plugin for it with {_how(step)}.")
    items = list(items)
    if not items:
        return []
    po = pool() if worker_pool is None else worker_pool
    if options is not None and getattr(po, "workspace", None):
        from kakapo.runtime import model_options

        options = {**model_options.resolve(po.workspace, p, op), **options}
    try:
        c = po.client(p)
    except RuntimeError as ex:  # its environment is not set up
        _unavailable(step, p, str(ex))
    was_loaded, loads = c.loaded, c.stats.get("loads", 0)
    rid = f"{step}-{next(_ids)}"
    with _lock:
        _last[step] = (p, weakref.ref(po) if worker_pool is not None else None)
        _runs[rid] = (step, p, po)
    watch = _StopWatch(stop, lambda: po.cancel(p, run_id=rid)) if stop is not None else None
    try:
        r = po.run(p, op, items, options=options, job=job, should_stop=should_stop, expected=expected, run_id=rid,
                   **({"listener": listener} if listener is not None else {}))
    except protocol.Cancelled:
        raise
    except (RuntimeError, protocol.WorkerError) as ex:
        c = po.clients.get(_slot(p))
        if not was_loaded and not isinstance(ex, protocol.OutOfMemory) and (c is None or c.stats.get("loads", 0) == loads):
            _unavailable(step, p, str(ex) or type(ex).__name__)  # it never started or loaded: nothing was made
        raise
    finally:
        if watch is not None:
            watch.close()
        with _lock:
            _runs.pop(rid, None)
    got = list(r.get("items") or [])
    if len(got) != len(items):
        raise RuntimeError(f"{p.name} answered {len(got)} of {len(items)} items")
    by_key = {x.get("key"): x for x in got}
    if len(by_key) == len(items) and all(i["key"] in by_key for i in items):
        return [by_key[i["key"]] for i in items]
    # a failed item may come back without its key (the contract allows null): the answers are in the items' order
    return [x if x.get("key") is not None else {**x, "key": i["key"]} for i, x in zip(items, got)]


class _StopWatch:
    """Cancel one run, once, as soon as its requester's stop signal is set: before the worker takes it or while the
    worker is making it. A worker that stops mid-item answers `cancelled`; one that cannot finishes the item first."""

    POLL_S = 0.05

    def __init__(self, stop, cancel):
        self._stop, self._cancel, self._done = stop, cancel, threading.Event()
        threading.Thread(target=self._watch, name="steps-stop", daemon=True).start()

    def _watch(self):
        while not self._done.wait(self.POLL_S):
            if self._stop.is_set():
                self._cancel()
                return

    def close(self):
        self._done.set()


def _slot(p):
    from kakapo.runtime.pool import slot_of

    return slot_of(p)


def _current(step):
    """Find the last worker without keeping an embedded Studio alive or creating a new pool."""
    with _lock:
        current = _last.get(step)
        default = _state["pool"]
    if current is None:
        return candidate(step), default
    plugin_, host = current
    return plugin_, default if host is None else host()


def cancel(step) -> bool:
    """Stop the runs being made (or waiting) for a step; another step's run on the same worker goes on. False when
    nothing is being made for it."""
    with _lock:
        mine = [(rid, p, po) for rid, (s, p, po) in _runs.items() if s == step]
    return any([po.cancel(p, run_id=rid) for rid, p, po in mine])


def unload(step, *, keep_for=None) -> bool:
    """Stop a step's worker and free its memory (it starts again on the next run). False when it was not running, or
    when another step (or another caller of the pool) has a run on it now. Pass the next plugin as keep_for to reuse
    the worker if the next step runs on the same variant."""
    p, po = _current(step)
    if p is None or po is None or _slot(p) not in po.clients:
        return False
    if keep_for is not None and _slot(p) == _slot(keep_for):
        return False
    with _lock:
        ours = {rid for rid, (s, _, host) in _runs.items() if s == step and po is host}
    if any(rid not in ours for rid in po.runs(p)):
        return False
    po.stop(p)
    return True


def loaded(step) -> bool:
    """Whether a step's worker is running with its model loaded."""
    p, po = _current(step)
    c = po.clients.get(_slot(p)) if p is not None and po is not None else None
    return bool(c is not None and c.loaded)


def report() -> list:
    """[{step, op, plugin (id or None), default, chosen, why}] for every step here: what answers it and why not."""
    out = []
    for step, (op, _) in STEPS.items():
        p, why, _ = _pick(step)
        d = default(step)
        out.append({"step": step, "op": op, "plugin": p.id if p else None, "default": d.id if d else None,
                    "chosen": chosen(step), "why": why})
    return out


def not_used(step, plugin_id) -> str:
    """Why the plugin named for a step does not answer it here, in a few words; "" when it does (or would, once it is
    set up and its worker starts: then the reason says so)."""
    p = registry().get(plugin_id)
    if p is None:
        return f"no plugin {plugin_id!r} is installed here (`kakapo plugins list` shows them)"
    why = refusal(p, step)
    if why:
        return why
    if not installed(p):
        return f"{p.name} is not set up here (`kakapo plugins setup {p.id}`)"
    if p.id in _state["unavailable"]:
        return f"{p.name}'s worker could not start here ({_short(_state['unavailable'][p.id])})"
    return ""


# ---------------- trying a step on files, as the studio asks it (`--try`)

# step -> what the studio's own caller of the step is, which --try goes through (the same audio and item fields)
TRY = {"quality": "speech_models.Scorer.mos: the clip at 16 kHz mono, sent as a 32-bit float WAV",
       "emotion": "emotion.PluginScorer: the file as it is",
       "voiceprint": "speech_models.Scorer.emb: the file as it is",
       "judge": "speech_models.Scorer.transcribe: the file as it is, lang zh, untimed",
       "asr": "asr.transcribe(timed=True), as ingest asks it: the file as it is, with word times",
       "diarize": "diarizer.PluginDiarizer: the file made 16 kHz mono with ffmpeg, as `kakapo speakers` does",
       "separate": "pipeline/separate.separate_files: the file made 44.1 kHz stereo with ffmpeg, the voice kept"}


def _try_one(step, f, out_dir):
    """The step's result for one file, as its studio caller gets it, in one short line."""
    from kakapo import speech_models

    if step == "quality":
        return f"score {speech_models.Scorer(asr=False).mos(f):.3f}"
    if step == "emotion":
        from kakapo.emotion import PluginScorer

        got = PluginScorer(plugin("emotion")).score(f)
        return "moods " + ", ".join(f"{k} {v:.3f}" for k, v in sorted(got.items(), key=lambda kv: -kv[1]))
    if step == "voiceprint":
        v = speech_models.Scorer(asr=False).emb(f)
        return f"a vector of {len(v)} numbers, starting {', '.join(f'{x:.3f}' for x in v[:4])}"
    if step == "judge":
        return f"heard {speech_models.Scorer().transcribe(f)!r}"
    if step == "asr":
        from kakapo import asr

        r = asr.transcribe([f], timed=True)[os.path.abspath(f)]
        if "error" in r:
            raise RuntimeError(r["error"])
        return f"heard {r['text']!r} ({r.get('lang')}), {len(r['sentences'])} sentences"
    if step == "diarize":
        import subprocess

        from kakapo import diarizer

        wav = os.path.join(out_dir, os.path.splitext(os.path.basename(f))[0] + "_16k.wav")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", f, "-ac", "1", "-ar", "16000", wav], check=True)
        turns = diarizer.PluginDiarizer(plugin("diarize"))(wav)
        return f"{len(turns)} turns, {len({t[2] for t in turns})} speakers: " + "; ".join(f"{a:.2f}-{b:.2f} {s}" for a, b, s in turns[:6]) \
            + (" ..." if len(turns) > 6 else "")
    if step == "separate":
        from kakapo.pipeline import separate

        return f"the voice without the music: {separate.separate_files([f], out_dir)[0]}"
    raise ValueError(step)


def try_step(step, files, out_dir=None, out=None) -> int:
    """Run a step's plugin on files through the studio's own caller of that step (TRY); print which plugin answered and
    what each file gave. Starts the plugin's worker (a real model loads). Returns the exit code: 0 when every file was
    answered."""
    import sys
    import tempfile

    out = out or sys.stdout
    if step not in TRY:
        print(f"--try takes one of {', '.join(TRY)}, not {step!r}.", file=sys.stderr)
        return 2
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        print(f"There is no file {missing[0]}.", file=sys.stderr)
        return 2
    p = plugin(step)
    if p is None:
        print(sentence(step) or f"{JOBS[step]} cannot be made here now.", file=sys.stderr)
        return 1
    out_dir = out_dir or tempfile.mkdtemp(prefix=f"vs-try-{step}-")
    os.makedirs(out_dir, exist_ok=True)
    print(f"step {step}: {p.name} ({p.id}, {p.source}{', linked' if getattr(p, 'linked', None) else ''}, folder {p.folder}); "
          f"asked as the studio asks it: {TRY[step]}. Its worker starts now.", file=out, flush=True)
    from kakapo.speech_models import Unready

    code = 0
    for f in files:
        try:
            said = _try_one(step, f, out_dir)
        except (Unavailable, Unready) as ex:
            print(str(ex), file=sys.stderr)
            return 1
        except (RuntimeError, protocol.WorkerError, OSError, ValueError) as ex:
            said, code = f"failed: {ex}", 1
        except Exception as ex:  # e.g. ffmpeg missing or refusing the file
            said, code = f"failed: {type(ex).__name__}: {ex}", 1
        answered = _current(step)[0] or p
        print(f"{f}: {answered.id} answered: {said}", file=out, flush=True)
    return code


def main(argv=None):
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="kakapo steps", description="Which plugin answers each of the studio's own steps "
                                 "here (also: python -m kakapo.services.steps).")
    ap.add_argument("--set", action="append", default=[], metavar="STEP=PLUGIN", help="name the plugin for a step (STEP= : "
                    "the default again); exits with 1 when the plugin named cannot answer it here")
    ap.add_argument("--try", dest="try_", nargs="+", metavar=("STEP", "FILE"),
                    help=f"run the step's plugin on audio files as the studio asks it, and print which plugin answered and "
                         f"what it gave. This STARTS ITS WORKER on this computer: a real model loads. Steps: {', '.join(TRY)}")
    ap.add_argument("--out", default=None, help="with --try: where files it makes go (separate; default: a new temporary folder)")
    args = ap.parse_args(argv)
    config.enter_workspace()
    code = 0
    for s in args.set:
        step, _, pid = s.partition("=")
        step, pid = step.strip(), pid.strip()
        if step not in STEPS:
            print(f"There is no step {step!r}; the steps are {', '.join(STEPS)}.", file=sys.stderr)
            return 2
        choose(step, pid or None)
        why = not_used(step, pid) if pid else ""
        if why:
            print(f"step {step}: saved, but not used: {why}.", file=sys.stderr)
            code = 1
    if args.try_:
        if len(args.try_) < 2:
            ap.error("--try takes a step and one or more files")
        return try_step(args.try_[0], args.try_[1:], args.out) or code
    for r in report():
        named = f" (named: {r['chosen']})" if r["chosen"] else ""
        print(f"{r['step']:<11} {r['op']:<16} {r['plugin'] or 'not made here'}{named}{'  - ' + r['why'] if r['why'] else ''}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
