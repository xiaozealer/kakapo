"""What a model can do, as one task-typed answer for the page, the agent and model choice (docs/design/DISCOVERY.md).

    rep = inspect(plugin, workspace)            # a registry plugin: from its manifest, its runtime family and the cache
    rep = from_hub(facts)                       # a Hugging Face repo before anything is downloaded: metadata only
    supports(rep, "separate/1", {"stem:drums"}) # -> {"state": "verified|expected|unknown|unsupported", "why": ...}
    capabilities(rep, "separate/1")             # -> {"stems": {"value": [...], "state": ..., "source": ...}, ...}
    validate(plugin, workspace)                 # explicit: does its worker start in its own environment (describe)
    record_settings(plugin, workspace, op, s)   # what the loaded model reported about itself (e.g. its own stems)
    record_run(plugin, workspace, op, facts)    # a real run's checked result: what it actually made

There is no second registry: every report is computed from what the registry already read (manifests, the runtimes'
families files) and the hub's metadata. Only what a check observed is kept, in <workspace>/work/capabilities.json,
under an identity made of the schema, the model's revision (plugin version, variant, weights repo@revision), the actual
runtime build (the managed runtime version a model runs on, else its own lock's digest) and the platform. Anything that
changes one of those gives a new identity: the old observations no longer apply and are dropped at the next write.

States, per operation and per capability:
    verified     a run here, for this identity, made outputs the host checked (record_run); for an operation, also a
                 passing `plugins verify`, and for a chat folder a nonempty reply or a tool call. A loader probe verifies only architecture.
                 A list (separate/1 stems) is verified item by item: `verified` names the stems a run made, and the
                 fact as a whole is verified only when every declared stem was
    expected     declared by the plugin, its configuration, its runtime family or reported by the loaded model, never
                 checked here. checks.worker says whether its worker started ("checked" or "failed", with why): that
                 proves it runs, not what it can do, so it never verifies
    unknown      nothing says either way (a repo whose family no runtime recognises; a capability a contract leaves open)
    unsupported  a declaration or the runtime excludes it (no variant runs here, the hub's runtime refuses the repo, a
                 stem or language not declared). A failed check never makes anything unsupported: it may not last

Metadata never makes anything verified. Facts come from four sources, the first present winning for each field:
runtime (what the runtime itself reported), config (the plugin's [[op]] or the repo's config.json), family (the
runtime's families file), default (the contract's own default, e.g. separate/1's legacy stems).

Listing reads the registry and one small JSON file: nothing is started, loaded or downloaded."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

from kakapo.runtime.manifest_rules import MOST_STEMS, STEM
from kakapo.runtime.select import LEGACY_STEMS

SCHEMA = "kakapo.capabilities/1"
STATES = ("verified", "expected", "unknown", "unsupported")
SOURCES = ("runtime", "config", "family", "default")  # first wins
FILE = ("work", "capabilities.json")
# what the cache keeps per operation: "worker" (the worker started in its own environment and answered describe: it
# says the plugin runs, never what it can do, since a worker may echo its manifest), "reported" (what the loaded model
# itself reported in its settings, e.g. separate/1 stems from the model's own sources), "run" (a run's outputs were
# checked by the host: the one observation that verifies)
KINDS = ("worker", "reported", "run")
_LOCK = threading.Lock()


# ---------------------------------------------------------------------------------------------------- facts
def fact(value, source, state="expected"):
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}")
    if state not in STATES:
        raise ValueError(f"unknown state {state!r}")
    return {"value": value, "source": source, "state": state}


def merge(*candidates):
    """The fact of the highest-precedence source among candidates (None entries skipped), or None."""
    got = [c for c in candidates if c is not None]
    return min(got, key=lambda c: SOURCES.index(c["source"])) if got else None


def _op_facts(o, source) -> dict:
    """The task-typed capabilities of one [[op]], all from `source`. Only facts the contract defines: no free text."""
    name = o.contract
    out = {}

    def put(key, value):
        if value not in (None, (), [], {}, "", False):
            out[key] = fact(list(value) if isinstance(value, tuple) else value, source)

    put("languages", o.languages)
    put("sample_rate", o.sample_rate)
    put("max_s", o.max_s)
    put("batch", o.batch if o.batch > 1 else None)
    if o.voice is not None:
        put("voice_modes", o.voice.modes)
    controls = sorted(k for k, v in (o.direction or {}).items() if v in ("native", "emulated"))
    put("direction", controls)
    put("controls", sorted(k for k, v in (o.controls or {}).items() if v != "none"))
    put("options", sorted(o.options or {}))
    if name == "separate/1":
        out["stems"] = fact(list(o.stems), source) if o.stems else fact(list(LEGACY_STEMS), "default")
    put("max_chars", o.max_chars)
    put("labels", o.labels)
    put("max_speakers", o.max_speakers)
    put("overlap", o.overlap)
    put("json_schema", o.json_schema)
    put("untimed", o.untimed)
    put("own_text", o.own_text)
    put("dim", o.dim)
    put("space", o.space)
    put("measure", o.measure)
    return out


def _seen(declared, value):
    """A declared fact with what a run observed. A list keeps every declared item (in order) and says which were seen:
    verified only when all were; anything else observed replaces the declaration."""
    if isinstance(value, list) and declared is not None and isinstance(declared["value"], list):
        items = list(declared["value"]) + [x for x in value if x not in declared["value"]]
        seen = [x for x in items if x in value]
        return {**fact(items, declared["source"], "verified" if len(seen) == len(items) else "expected"), "verified": seen}
    return {**fact(value, "runtime", "verified"), **({"verified": list(value)} if isinstance(value, list) else {})}


# ---------------------------------------------------------------------------------------------------- identity
def runtime_build(plugin) -> dict:
    """What actually runs the plugin's worker: a managed runtime's chosen version for this model, else the digest of the
    environment it gets from its own lock. Reads state files only."""
    from kakapo.runtime import runtime_plugins, setup

    v = plugin.variant
    if v is None:
        return {"id": None, "version": None}
    try:
        managed = runtime_plugins.runtime_id(plugin)
    except Exception:
        managed = None
    if managed:
        from kakapo.runtime import runtime_manager as manager

        try:
            chosen = manager.binding(managed, plugin.folder)
        except Exception:
            chosen = None
        if chosen:
            build = hashlib.sha256(str(chosen.get("python")).encode()).hexdigest()[:16]
            return {"id": managed, "version": str(chosen["version"]), "build": build}
    try:
        stamp = setup.lock_stamp(plugin) if (v.lock or v.no_deps) else ""
    except Exception:
        stamp = ""
    runtime = v.runtime or getattr(plugin.manifest.model, "runtime", None) or None
    return {"id": runtime, "version": f"lock:{stamp}" if stamp else (v.env or None)}


def identity(plugin, platform=None, build=None) -> str:
    """The cache key of what is known about a plugin here (module docstring)."""
    from kakapo.runtime.manifest_rules import current_platform
    from kakapo.runtime.pool import weights_identity

    v = plugin.variant
    raw = json.dumps({"schema": SCHEMA, "plugin": plugin.id, "version": plugin.manifest.version,
                      "variant": v.name if v else None, "backend": v.backend if v else None,
                      "weights": weights_identity(v), "runtime": build or runtime_build(plugin),
                      "platform": platform or current_platform()}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


# ---------------------------------------------------------------------------------------------------- the cache
def _file(workspace) -> Path:
    return Path(workspace).joinpath(*FILE)


def _read(workspace) -> dict:
    try:
        d = json.loads(_file(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(d, dict) or d.get("schema") != SCHEMA or not isinstance(d.get("entries"), dict):
        return {}  # another schema: nothing it says is used
    return {key: entry for key, entry in d["entries"].items() if _valid_entry(entry)}


def _valid_stems(stems):
    return (isinstance(stems, (list, tuple)) and 0 < len(stems) <= MOST_STEMS
            and all(isinstance(v, str) and STEM.fullmatch(v) for v in stems) and len(stems) == len(set(stems)))


def _valid_entry(entry):
    """Treat damaged observations as a cache miss, including partial writes from earlier versions."""
    if not isinstance(entry, dict) or not isinstance(entry.get("plugin"), str) or not isinstance(entry.get("ops"), dict):
        return False
    for obs in entry["ops"].values():
        if not isinstance(obs, dict):
            return False
        for kind, record in obs.items():
            if kind not in KINDS or not isinstance(record, dict) or type(record.get("at")) not in (int, float):
                return False
            names = record.get("options", [])
            if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
                return False
            caps = record.get("capabilities", {})
            if not isinstance(caps, dict):
                return False
            if "stems" in caps:
                stems = caps["stems"]
                if not _valid_stems(stems):
                    return False
    return True


def option_observations(workspace):
    """One read for the entire settings panel. Keep evidence separate from task success."""
    return {k: row["ops"] for k, row in _read(workspace).items()
            if any(op.get("reported", {}).get("options") for op in row["ops"].values())}


def observations_for_key(workspace, key):
    return _read(workspace).get(key, {}).get("ops", {})


def _grow(old, new):
    """An observed list grown by another observation, first-seen order kept."""
    return list(dict.fromkeys(list(old or []) + list(new or [])))


def _note(workspace, plugin, op, kind, payload, platform=None):
    """Keep one observation of `kind` (KINDS) for an operation. Observations of the same plugin under another identity
    are dropped: they no longer hold."""
    return record_observation(workspace, plugin.id, identity(plugin, platform), op, kind, payload)


def record_observation(workspace, subject_id, key, op, kind, payload):
    """A common store for versioned plugin and local checkpoint evidence."""
    from kakapo.storage import write_json

    if kind not in KINDS:
        raise ValueError(f"unknown observation {kind!r}")
    with _LOCK:
        entries = _read(workspace)
        entries = {k: v for k, v in entries.items() if k == key or v.get("plugin") != subject_id}
        entry = entries.setdefault(key, {"plugin": subject_id, "ops": {}})
        ops = entry["ops"].setdefault(op, {})
        old = ops.get(kind) or {}
        now = {"at": round(time.time(), 3), **payload}
        if kind == "reported":
            used = old.get("options", [])
            names = _grow(used if isinstance(used, list) else [], payload.get("options", []))
            if names:
                now["options"] = names
            if "capabilities" not in now and "capabilities" in old:
                now["capabilities"] = old["capabilities"]
            if "options" in payload and old.get("options") == names and "capabilities" not in payload:
                return dict(ops)
        if kind == "run":  # stems seen in any checked run
            caps = dict(old.get("capabilities") or {})
            for name, value in (payload.get("capabilities") or {}).items():
                caps[name] = _grow(caps.get(name), value) if isinstance(value, list) else value
            now["capabilities"] = caps
        ops[kind] = now
        write_json(_file(workspace), {"schema": SCHEMA, "entries": entries}, sync=False)
    return dict(ops)


def observed(workspace, plugin, platform=None) -> dict:
    """{op: observation} kept for this plugin's current identity."""
    return observations_for_key(workspace, identity(plugin, platform))


def forget(workspace, plugin_id=None):
    """Drop every observation (of one plugin, or all)."""
    from kakapo.storage import write_json

    with _LOCK:
        entries = {k: v for k, v in _read(workspace).items() if plugin_id is not None and v.get("plugin") != plugin_id}
        write_json(_file(workspace), {"schema": SCHEMA, "entries": entries}, sync=False)


# ---------------------------------------------------------------------------------------------------- reports
def _verify_record(workspace, plugin, platform=None):
    """A `plugins verify` verdict that still applies: it was made under this plugin's current identity (the record's
    discovery_identity, written by verify). A record without one, or of another runtime build, weights or version,
    is not trusted."""
    if plugin.variant is None:
        return None
    try:
        from kakapo.runtime import verify

        r = verify.records(workspace).get(plugin.id)
    except Exception:
        return None
    if not isinstance(r, dict) or not r.get("discovery_identity") or r.get("discovery_identity") != identity(plugin, platform):
        return None
    return r


def inspect(plugin, workspace=None, platform=None, seen=None) -> dict:
    """The report of a registry plugin: its operations with their task-typed capabilities and states. seen: observations
    already read (observed()), to list many plugins with one read of the cache."""
    from kakapo import config
    from kakapo.runtime import registry

    ws = Path(workspace or config.workspace())
    m = plugin.manifest
    model = getattr(m, "model", None)
    family = (getattr(plugin.variant, "family", "") if plugin.variant is not None else "") or (model.family if model else "")
    # a data-only model's [[op]] were written from its runtime family's row, not by someone who ran it
    source = "family" if model is not None else "config"
    build = runtime_build(plugin) if plugin.variant is not None else {"id": None, "version": None}
    seen = observed(ws, plugin, platform) if seen is None else seen
    checked = _verify_record(ws, plugin, platform)
    tasks = []
    for o in m.ops:
        caps = _op_facts(o, source)
        obs = seen.get(o.contract) or {}
        for name, value in ((obs.get("reported") or {}).get("capabilities") or {}).items():
            caps[name] = merge(caps.get(name), fact(value, "runtime"))  # the model's own report outranks its declaration
        worker, run = obs.get("worker") or {}, obs.get("run")
        verdict = checked.get("verdict") if checked and checked.get("contract") == o.contract else None
        state, by, why = "expected", None, None
        if plugin.variant is None:
            state, why = "unsupported", {"en": "No variant of it runs on this computer.", "zh": "它没有能在这台电脑上运行的版本。"}
        elif run:
            state, by = "verified", "run"
            for name, value in (run.get("capabilities") or {}).items():
                caps[name] = _seen(caps.get(name), value)
        elif verdict == "passed":
            state, by = "verified", "verify"
        tasks.append({"op": o.contract, "task": registry.task_of(o.contract), "state": state, "by": by,
                      "source": source, "why": why, "auto": o.auto, "capabilities": caps,
                      "checks": {"worker": worker.get("state"), "worker_why": worker.get("why"),
                                 "run": run.get("at") if run else None, "verify": verdict}})
    return {"schema": SCHEMA, "subject": {"kind": "model" if model is not None else "plugin", "id": plugin.id, "name": plugin.name,
                                          "version": m.version, "source": plugin.source, "family": family or None,
                                          "variant": plugin.variant.name if plugin.variant else None,
                                          "backend": plugin.variant.backend if plugin.variant else None, "runtime": build},
            "identity": identity(plugin, platform, build) if plugin.variant is not None else None, "tasks": tasks}


def reports(reg, workspace=None, op=None, platform=None) -> list:
    """Every plugin that serves an operation (all with op None), runtimes themselves left out. One read of the cache."""
    from kakapo import config

    ws = Path(workspace or config.workspace())
    entries = _read(ws)
    out = []
    for p in reg.plugins():
        if p.manifest.runtime is not None or (op and not p.manifest.serves(op)):
            continue
        seen = (entries.get(identity(p, platform)) or {}).get("ops") or {} if p.variant is not None else {}
        out.append(inspect(p, ws, platform, seen=dict(seen)))
    return out


def from_hub(facts) -> dict:
    """The report of a Hugging Face repository from its metadata alone: hub.inspect's facts (it runs here) or a search
    row (hub.search: runs, why, family). Nothing here is ever verified: nothing was run."""
    from kakapo.runtime import registry

    contract = facts.get("contract", "speak/1")
    runs = facts.get("runs", True)
    family = facts.get("family")
    source = "runtime" if facts.get("native") else "family" if family else "config"
    caps = {}
    if runs:
        state, why = "expected", None
        langs = facts.get("languages")
        if langs:
            caps["languages"] = fact(list(langs), "config" if facts.get("languages_known") else "family")
        if facts.get("sample_rate"):
            caps["sample_rate"] = fact(int(facts["sample_rate"]), "config")
        takes = facts.get("takes") or {}
        modes = [m for m, k in (("clone", "clone"), ("preset", "voice"), ("design", "instruct")) if takes.get(k)]
        if facts.get("clone") and "clone" not in modes:
            modes.insert(0, "clone")
        if modes and contract == "speak/1":
            caps["voice_modes"] = fact(modes, source)
        if facts.get("presets"):
            caps["presets"] = fact(len(facts["presets"]), "family")
        stems = facts.get("stems")
        if contract == "separate/1":  # unknown until the family or its configuration names the tracks
            ok = _valid_stems(stems)
            caps["stems"] = fact(list(stems), "family") if ok else fact([], "default", "unknown")
    else:
        # the runtime recognised the family and refuses it, or nothing here recognises it at all
        state = "unsupported" if family or facts.get("compatibility") == "unsupported" else "unknown"
        why = facts.get("why")
    return {"schema": SCHEMA, "subject": {"kind": "hub", "id": facts.get("repo") or facts.get("id"), "name": facts.get("name"),
                                          "version": facts.get("revision") or None, "source": "huggingface", "family": family,
                                          "variant": None, "backend": None,
                                          "runtime": {"id": facts.get("runtime_id") or facts.get("runtime"),
                                                      "version": facts.get("runtime_version")}},
            "identity": None,
            "tasks": [{"op": contract, "task": facts.get("task") or registry.task_of(contract), "state": state, "by": None, "source": source,
                       "why": why, "auto": True, "capabilities": caps}]}


def chat_folder(folder, state=None) -> dict:
    """Cached evidence for the specific chat checkpoint and its current runtime binding."""
    from kakapo.runtime import chat_discovery

    return chat_discovery.inspect(folder, state)


# ---------------------------------------------------------------------------------------------------- questions
def task(rep, op):
    return next((t for t in rep.get("tasks") or () if t["op"] == op), None)


def capabilities(rep, op) -> dict:
    t = task(rep, op)
    return dict(t["capabilities"]) if t else {}


def _need_state(t, need):
    """(state, why) of one need against a task's facts. Needs: stem:<id>, lang:<code>, voice:<mode>, a control name."""
    caps = t["capabilities"]
    kind, _, value = need.partition(":")
    key = {"stem": "stems", "lang": "languages", "language": "languages", "voice": "voice_modes"}.get(kind)
    if key is None:
        flag = caps.get(need)
        if flag and isinstance(flag.get("value"), bool):
            return (flag["state"], None) if flag["value"] else ("unsupported", (f"It does not offer {need}.", f"它不提供 {need}。"))
        f = caps.get("direction") or caps.get("controls")
        if f is None:
            return "unknown", None
        return (f["state"], None) if need in f["value"] else ("unsupported", (f"It does not offer {need}.", f"它不提供 {need}。"))
    f = caps.get(key)
    if f is None:
        if key == "languages" and t["op"] != "speak/1":
            return t["state"], None  # an operation that lists no languages is not held to one
        return "unknown", None
    if f["state"] == "unknown":
        return "unknown", None
    if value in f.get("verified", ()):
        return "verified", None
    if value in f["value"]:
        return ("expected" if f["state"] == "verified" else f["state"]), None
    return "unsupported", {"stems": (f"It does not make a {value} track.", f"它不能分离出 {value} 音轨。"),
                           "languages": (f"It does not support {value}.", f"它不支持 {value}。"),
                           "voice_modes": (f"It has no {value} voice.", f"它没有 {value} 声音模式。")}[key]


def supports(rep, op, needs=()) -> dict:
    """Whether a report's model can do `op` with `needs`: the weakest state among the operation and each need, with
    the sentence why when it is not. Verified needs every part verified."""
    t = task(rep, op)
    if t is None:
        return {"state": "unsupported", "why": {"en": f"It does not do {op}.", "zh": f"它不支持 {op}。"}}
    order = ("unsupported", "unknown", "expected", "verified")
    state, why = t["state"], t.get("why")
    for need in needs:
        s, w = _need_state(t, need)
        if order.index(s) < order.index(state):
            state, why = s, ({"en": w[0], "zh": w[1]} if w else why)
    return {"state": state, "why": why if state != "verified" and state != "expected" else None}


# ---------------------------------------------------------------------------------------------------- checks
def validate(plugin, workspace=None, describe=None) -> dict:
    """Explicitly check that a set-up plugin's worker starts here: it is started in its own environment, asked describe
    (no model is loaded, nothing is downloaded) and stopped. This never verifies a capability (a worker may answer with
    its manifest's operations): each operation's checks.worker becomes "checked", or "failed" with the reason, which a
    later check replaces (a failure may be passing: nothing is marked unsupported). A plugin not set up is refused
    (ValueError): nothing is installed to check it. Returns the new report."""
    from kakapo import config
    from kakapo.runtime import setup

    ws = Path(workspace or config.workspace())
    if plugin.variant is None:
        raise ValueError(f"{plugin.name} has no variant that runs on this computer.")
    if plugin.manifest.protocol != 1 or plugin.remote:
        raise ValueError(f"{plugin.name} cannot be checked here.")
    if describe is None:
        if not setup.state(plugin, ws, discover=False)["ready"]:
            raise ValueError(f"Set up {plugin.name} first: checking it never downloads or installs anything.")
        describe = setup.describe
    try:
        answer = describe(plugin, ws)
    except Exception as ex:
        record_worker(plugin, ws, {}, (str(ex).strip() or "The worker did not start.")[:300])
    else:
        record_worker(plugin, ws, answer)
    return inspect(plugin, ws)


def record_worker(plugin, ws, answer, why=None):
    """Reuse the setup handshake so automatic discovery never needs a second worker."""
    served = set(answer.get("ops") or ())
    for op in plugin.ops:
        if op in served:
            _note(ws, plugin, op, "worker", {"state": "checked"})
        else:
            _note(ws, plugin, op, "worker", {"state": "failed", "why": why or "Its worker does not serve this operation."})


def for_selection(plugin, workspace, op):
    """Apply a loaded model's output list to this choice only. Keep the registered declaration immutable."""
    if op not in ("separate", "separate/1") or plugin.variant is None:
        return plugin
    from dataclasses import replace

    evidence = observed(workspace, plugin).get("separate/1", {})
    stems = evidence.get("reported", {}).get("capabilities", {}).get("stems")
    if not stems or tuple(stems) == plugin.op(op).stems:
        return plugin
    ops = tuple(replace(o, stems=tuple(stems)) if o.contract == "separate/1" else o for o in plugin.manifest.ops)
    return replace(plugin, manifest=replace(plugin.manifest, ops=ops))


def record_settings(plugin, workspace, op, settings):
    """What a loaded model reported about itself in its settings (pool.settings): separate/1's `stems` (the model's own
    sources) when it gives them as a list of stem ids. Kept as the runtime's facts, still expected. Never raises."""
    try:
        if plugin is None or getattr(plugin, "variant", None) is None or not isinstance(settings, dict):
            return None
        caps = {}
        stems = settings.get("stems")
        if op == "separate/1" and _valid_stems(stems):
            caps["stems"] = list(stems)
        if not caps:
            return None
        return _note(Path(workspace), plugin, op, "reported", {"capabilities": caps})
    except Exception:
        return None


def record_run(plugin, workspace, op, capabilities=None):
    """A real run of `op` whose outputs the host checked: the operation, and the capabilities it exercised (separate/1:
    the stems it made), are verified for this identity. Never raises: the run's result does not depend on it."""
    try:
        if plugin is None or getattr(plugin, "variant", None) is None or getattr(plugin, "manifest", None) is None:
            return None
        return _note(Path(workspace), plugin, op, "run", {"capabilities": dict(capabilities or {})})
    except Exception:
        return None
