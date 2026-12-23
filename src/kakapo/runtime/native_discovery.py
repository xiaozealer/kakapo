"""What an installed plugin runtime itself says it supports: one snapshot per installed version of MLX Audio and
Transformers, read in that version's own environment (runtime/native_probe.py, an isolated `python -I -B`, offline) when
it is installed, activated or refreshed, and kept until that version changes or is removed.

    summary("mlx-audio", vid)    -> {"status": "ready" | "unavailable" | "failed", "families": 81, "reason": ""}
    refresh("mlx-audio", vid)    -> the same, after reading the version again (Settings › Runtimes › Advanced)
    families("mlx-audio", "speak/1") -> {family: row} of the active version, or None (use the curated table)
    model_type("mlx-audio", cfg, native_check=True) -> the model_type the installed mlx-audio resolves a config to

A snapshot names the families of each operation as the studio's generic workers can run them: for MLX Audio every family
of mlx_audio/tts (speak/1) whose Model.generate the worker can call, and of mlx_audio/stt (transcribe/1), with what
generate takes and the packages its files import that the environment lacks; for Transformers every CTC model, the
sequence-to-sequence and text-to-waveform families its pipelines run as they are (TRANSFORMERS_WORKER), and the rest
marked unsupported with why. hub.Runtime lays the curated families.toml over it only for what a library cannot say (the
packages set-up adds, language codes, voices, conversions, verified flags): a family the installed version lacks is not
offered, and one it adds is.

Nothing here imports a model's or a repository's code, downloads anything or loads weights. A snapshot is kept under
its identity: the schema, the worker rules, the probe's own source, the runtime, this platform, the environment and its
package's installed metadata (dist-info name and time). A reinstall, an update or another platform is another identity,
so the old snapshot stops counting and is dropped at the next write; removing a version drops it. A failed read is
kept as `failed` with its reason; it never blocks an install or an activation."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
import time
from pathlib import Path

from kakapo import config
from kakapo.storage import atomic_write

SCHEMA = "kakapo.native/1"
PROBE = Path(__file__).with_name("native_probe.py")
NATIVE = ("mlx-audio", "transformers")  # the plugin runtimes whose versions say what they support
CONTRACTS = {"tts": "speak/1", "stt": "transcribe/1"}
# what the MLX Audio worker passes to a family's Model.generate, by the families file's names (scripts/hub_families.py)
MLX_TAKES = {"tts": (("ref_audio", "clone"), ("ref_text", "ref_text"), ("voice", "voice"), ("instruct", "instruct"),
                     ("lang_code", "lang"), ("speed", "speed")),
             "stt": (("language", "lang"), ("word_timestamps", "words"))}
# the Transformers worker (plugins/kakapo.transformers/worker.py): the families its pipelines run as they are, and
# the transcription families it prompts as their processor writes (its PROMPTED); every CTC family runs
TRANSFORMERS_WORKER = {"transcribe": {"whisper", "speech_to_text", "speech-encoder-decoder", "moonshine", "moonshine_streaming"},
                       "prompted": {"qwen3_asr", "canary", "cohere_asr_v2"},
                       "speak": {"vits", "bark", "fastspeech2_conformer_with_hifigan"},
                       "music": {"musicgen", "musicgen_melody"}}
WORKER = 1  # bump when the rules above change: every snapshot is read again
NOT_RUN = "the installed transformers knows it, but the studio's worker does not run it as it is (it needs prompts or parts of its own)"
_LOCK = threading.RLock()
_SAFE = re.compile(r"[^\w .,:;()'\"/+=<>\-\[\]]")


def _manager():
    from kakapo.runtime import runtime_manager

    return runtime_manager


def native(runtime) -> bool:
    return runtime in NATIVE


def for_plugin(plugin_id):
    """The managed runtime a runtime plugin (kakapo.mlx-audio) is, when its versions are discovered natively."""
    return next((r for r, spec in _manager().CATALOG.items() if spec.get("plugin") == plugin_id and r in NATIVE), None)


def _platform():
    from kakapo.runtime import manifest_rules

    return manifest_rules.current_platform()


def _safe(text, most=200) -> str:
    """A reason fit to show: one line, no control characters, no paths beyond the file name."""
    line = " ".join(str(text or "").split())
    line = re.sub(r"(/[^\s/]+)+/([^\s/]+)", r"\2", line)
    return _SAFE.sub("", line)[:most]


def _file():
    return config.runtimes_dir() / "native.json"


def _read():
    with _LOCK:
        try:
            data = json.loads(_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            data = {"schema": SCHEMA, "runtimes": {}}
        if not isinstance(data.get("runtimes"), dict):
            data["runtimes"] = {}
        return data


def _write(data):
    with _LOCK:
        _file().parent.mkdir(parents=True, exist_ok=True)
        atomic_write(_file(), json.dumps(data, indent=1, sort_keys=True).encode())


def _dist(env, package):
    """(dist-info folder name, its modification time) of the package installed in an environment, or None."""
    want = re.sub(r"[-_.]+", "_", package).lower()
    for site in sorted(Path(env).glob("lib/python*/site-packages")) + [Path(env) / "Lib" / "site-packages"]:
        for d in site.glob("*.dist-info") if site.is_dir() else ():
            if d.name.lower().startswith(want + "-"):
                try:
                    return d.name, d.stat().st_mtime_ns
                except OSError:
                    return None
    return None


def identity(runtime, record, platform=None):
    """The snapshot identity of an installed version (an installs() record), or None when its package is not there."""
    if not record or not record.get("env"):
        return None
    package = _manager().runtime_spec(runtime)["package"]
    dist = _dist(record["env"], package)
    if dist is None:
        return None
    try:
        env = str(Path(record["env"]).resolve())
    except OSError:
        env = str(record["env"])
    probe = hashlib.sha256(PROBE.read_bytes()).hexdigest()[:16]
    raw = json.dumps([SCHEMA, WORKER, probe, runtime, platform or _platform(), env, *dist])
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _run(python, request, timeout=120):
    """native_probe.py in an environment: isolated (-I), no bytecode written into it (-B), offline, no Studio path."""
    env = {k: v for k, v in config.child_env().items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONNOUSERSITE="1")
    try:
        done = subprocess.run([str(python), "-I", "-B", str(PROBE)], input=json.dumps(request), capture_output=True,
                              text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"error": f"The check did not finish in {timeout} seconds."}
    except OSError as exc:
        return {"error": f"The environment's Python did not start ({type(exc).__name__})."}
    try:
        got = json.loads(done.stdout.strip().splitlines()[-1])
        return got if isinstance(got, dict) else {"error": "The check answered something other than a report."}
    except (ValueError, IndexError):
        return {"error": "The check failed: " + (done.stderr.strip().splitlines() or ["no output"])[-1]}


# ------------------------------------------------------------------------------------------------------ the rows

def mlx_rows(answer):
    """{contract: {family: row}}: what the MLX Audio worker can run, keyed and shaped as the families file is."""
    out = {}
    for kind, contract in CONTRACTS.items():
        part = (answer.get("families") or {}).get(kind) or {}
        fams = part.get("families") or {}
        remap = {str(k).lower(): str(v).lower() for k, v in (part.get("remapping") or {}).items()}
        for name, raw in fams.items():  # a family that loads another one's Model is that family under another name
            if raw.get("borrows"):
                remap[name] = raw["borrows"]
        rows = {}
        for name, raw in sorted(fams.items()):
            params = raw.get("generate")
            if raw.get("borrows") or (params is None and kind == "tts"):
                continue  # nothing of its own to call
            got = set(params or ())
            row = {key: p in got for p, key in MLX_TAKES[kind]}
            aliases = sorted(k for k, v in remap.items() if v == name and k != name)
            if aliases:
                row["aliases"] = aliases
            if raw.get("missing"):
                row["missing"] = sorted(raw["missing"])
            rows[name] = row
        out[contract] = rows
    return out


def _transformers_rows(answer):
    f = answer.get("families") or {}
    ctc, seq = set(f.get("ctc") or ()), set(f.get("seq2seq") or ())
    wave = set(f.get("waveform") or ()) | set(f.get("spectrogram") or ())
    w = TRANSFORMERS_WORKER
    transcribe = {x: {"kind": "ctc", "lang": False, "words": True} for x in ctc}
    for x in seq - ctc:
        transcribe[x] = {"kind": "seq2seq", "lang": False, "words": False}
        if x not in w["transcribe"] | w["prompted"]:
            transcribe[x]["unsupported"] = NOT_RUN
    speak = {x: {"kind": "waveform"} if x in w["speak"] else {"kind": "waveform", "unsupported": NOT_RUN}
             for x in wave - w["music"]}
    music = {x: {"kind": "waveform"} for x in w["music"] & wave}
    return {"transcribe/1": transcribe, "speak/1": speak, "music/1": music}


ROWS = {"mlx-audio": mlx_rows, "transformers": _transformers_rows}


# ------------------------------------------------------------------------------------------------------ snapshots

def _installed(runtime, state=None):
    m = _manager()
    return m.installs(runtime, state) if m.available(runtime) else {}


def build(runtime, vid, *, state=None, run=None, platform=None) -> dict:
    """Read an installed version's support in its own environment and keep it; returns summary(). Never raises for a
    version that is installed: a failed read is kept as `failed` with its reason. ValueError when it is not installed
    or the runtime has no native discovery."""
    if not native(runtime):
        raise ValueError("This runtime does not report what it supports.")
    record = _installed(runtime, state).get(vid)
    if not record or not record.get("env"):
        raise ValueError("This version is not installed.")
    here = platform or _platform()
    ident = identity(runtime, record, here)
    spec = _manager().runtime_spec(runtime)
    entry = {"identity": ident, "at": time.time(), "platform": here}
    if ident is None:
        entry.update(status="failed", reason=f"The environment has no {spec['package']}.")
    else:
        answer = (run or _run)(_manager().python_of(record["env"]), {"runtime": runtime, "package": spec["package"], "configs": {}})
        if answer.get("error"):
            entry.update(status="failed", reason=_safe(answer["error"]))
        else:
            try:
                rows = ROWS[runtime](answer)
                if not any(rows.values()):
                    raise ValueError("No recognizable families.")
            except Exception as exc:  # an answer of a shape this studio does not read
                entry.update(status="failed", reason=_safe(f"The report could not be read ({type(exc).__name__})."))
            else:
                entry.update(status="ready", version=str(answer.get("version") or ""), commit=answer.get("commit"),
                             python=str(answer.get("python") or ""), registry=answer.get("registry", ""),
                             ambiguous=sorted(answer.get("ambiguous") or []), families=rows, types={})
    with _LOCK:
        data = _read()
        mine = data["runtimes"].setdefault(runtime, {})
        installed = set(_installed(runtime, state))
        for other in [v for v in mine if v not in installed]:
            del mine[other]  # a version removed outside the manager
        mine[vid] = entry
        _write(data)
    return summary(runtime, vid, state)


def refresh(runtime, vid, state=None) -> dict:
    """Read a version again on request (Settings › Runtimes › Advanced), a version installed before snapshots existed
    included; returns summary()."""
    return build(runtime, vid, state=state)


def ensure(runtime, vid, state=None):
    """build() unless a snapshot of this very identity is kept. Never raises."""
    try:
        if native(runtime) and snapshot(runtime, vid, state, any_status=True) is None:
            build(runtime, vid, state=state)
    except Exception:
        pass


def drop(runtime, vid=None):
    """Forget a removed version's snapshot (every version's when vid is None)."""
    if not native(runtime):
        return
    with _LOCK:
        data = _read()
        if runtime not in data["runtimes"]:
            return
        if vid is None:
            data["runtimes"].pop(runtime, None)
        else:
            (data["runtimes"].get(runtime) or {}).pop(vid, None)
        try:
            _write(data)
        except OSError:
            pass  # A removed version also fails the installed identity check.


def snapshot(runtime, vid=None, state=None, any_status=False):
    """The kept snapshot of a version (the active one by default) while its identity holds, else None; only `ready`
    ones unless any_status."""
    if not native(runtime):
        return None
    m = _manager()
    found = _installed(runtime, state)
    if vid is None:
        vid = m.active_version(runtime, state, found=found)
    record = found.get(vid) if vid else None
    entry = (_read()["runtimes"].get(runtime) or {}).get(vid) if record else None
    if not isinstance(entry, dict) or entry.get("identity") != identity(runtime, record):
        return None
    return entry if any_status or entry.get("status") == "ready" else None


def summary(runtime, vid, state=None) -> dict:
    """{status, families, reason} for the runtime's settings: ready (a snapshot of this very version, `families` the
    families it can run), failed (the last read failed: reason) or unavailable (not read yet, changed since, not
    installed, or a runtime that does not report)."""
    if not native(runtime):
        return {"status": "unavailable", "families": 0, "reason": "This runtime does not report what it supports."}
    found = _installed(runtime, state)
    if vid not in found:
        return {"status": "unavailable", "families": 0, "reason": "This version is not installed."}
    entry = (_read()["runtimes"].get(runtime) or {}).get(vid)
    if not isinstance(entry, dict):
        return {"status": "unavailable", "families": 0, "reason": "Not checked yet. Refresh to read what it supports."}
    if entry.get("identity") != identity(runtime, found[vid]):
        return {"status": "unavailable", "families": 0, "reason": "This version changed since it was checked. Refresh it."}
    if entry.get("status") != "ready":
        return {"status": "failed", "families": 0, "reason": _safe(entry.get("reason") or "The check failed.")}
    count = sum(1 for rows in (entry.get("families") or {}).values() for row in rows.values() if not row.get("unsupported"))
    return {"status": "ready", "families": count, "reason": "", "version": entry.get("version", ""), "checked": entry.get("at")}


def families(runtime, contract, state=None):
    """{family: row} the active version of `runtime` runs for an operation, from its snapshot; None when there is none
    (the curated families file is then all there is)."""
    snap = snapshot(runtime, state=state)
    if snap is None:
        return None
    return dict((snap.get("families") or {}).get(contract) or {})


# what a runtime's snapshot reads from the library itself, so it wins over the families file: MLX Audio's generate
# parameters and its own aliases; only the kind of model for Transformers (what its worker passes a family, its language
# and word times, is the worker's, written by hand in the families file)
AUTHORITATIVE = {"mlx-audio": ("clone", "ref_text", "voice", "instruct", "lang", "speed", "words"), "transformers": ("kind",)}


def _module(requirement) -> str:
    return re.split(r"[\[<>=!~@ ;]", requirement, maxsplit=1)[0].strip().replace("-", "_").lower()


def overlay(runtime, native_rows, curated):
    """The families a version runs for an operation: its snapshot's rows, each with the curated row's keys laid over it
    where the library cannot say (packages set-up adds, languages, voices, conversions, layout, `tried`, a known reason
    it does not run), except what the library itself read (AUTHORITATIVE). Aliases are both's; `missing` is the
    snapshot's, less what the curated `requires` installs. A curated family the version lacks is not there."""
    keep = AUTHORITATIVE.get(runtime, ())
    out = {}
    for fam, nrow in native_rows.items():
        cur = curated.get(fam) or {}
        row = {**nrow, **{k: v for k, v in cur.items() if k not in keep and k not in ("missing", "aliases", "unsupported")}}
        aliases = sorted(set(cur.get("aliases") or ()) | set(nrow.get("aliases") or ()))
        if aliases:
            row["aliases"] = aliases
        covered = {_module(r) for r in cur.get("requires") or ()}
        missing = [m for m in nrow.get("missing") or () if m.replace("-", "_").lower() not in covered]
        if missing:
            row["missing"] = missing
        else:
            row.pop("missing", None)
        why = cur.get("unsupported") or nrow.get("unsupported")
        if why:
            row["unsupported"] = why
        row["native"] = True
        out[fam] = row
    return out


def facts(runtime, state=None):
    """{version, ambiguous, registry} of the active version's snapshot, or None."""
    snap = snapshot(runtime, state=state)
    return None if snap is None else {k: snap.get(k) for k in ("version", "ambiguous", "registry")}


# ------------------------------------------------------------------------------------------------- model types

def fallback_model_type(runtime, cfg):
    """The model_type a config resolves to, as mlx-audio 0.6.10's registry.model_type_from_config resolves it, for when
    no installed version can be asked: a Fluid Speech config (model_type parakeet or none, with a fluid_speech table),
    Nemotron's reuse config, Pocket TTS's and MiMo Audio's, named by their keys. Other runtimes: the config's own."""
    if not isinstance(cfg, dict):
        return None
    if runtime != "mlx-audio":
        t = cfg.get("model_type")
        return t if isinstance(t, str) else None
    t = cfg.get("model_type") or cfg.get("architecture")
    if t is not None and not isinstance(t, str):
        return None  # a model_type that is not a name names no family
    if t in (None, "parakeet") and isinstance(cfg.get("fluid_speech"), dict):
        return "fluid_speech"
    if t is None and isinstance(cfg.get("model_cfg"), dict) and "num_tfmamba" in cfg["model_cfg"] and "stft_cfg" in cfg:
        return "nemotron_reuse"
    if t is None and {"flow_lm", "mimi"} <= set(cfg):
        return "pocket_tts"
    keys = {"speech_vocab_size", "speech_zeroemb_idx", "input_local_layers", "local_layers", "group_size", "audio_channels",
            "delay_pattern"}
    archs = cfg.get("architectures")
    archs = archs if isinstance(archs, (list, tuple)) else ()  # a malformed config (an integer, a string) names none
    if t in (None, "qwen2", "mimo_audio") and ("MiMoAudioModel" in archs or keys <= set(cfg)):
        return "mimo_audio"
    return t if isinstance(t, str) else None


def config_digest(cfg) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:16]


def model_type(runtime, cfg, *, native_check=False, state=None, run=None):
    """The model_type the runtime would load a config as. native_check (an explicit inspection of one repository, never
    a listing): ask the active installed version's own registry, once per exact config (kept with its snapshot), and
    fall back to fallback_model_type when there is none or it fails."""
    guess = fallback_model_type(runtime, cfg)
    if not native_check or not native(runtime) or not isinstance(cfg, dict):
        return guess
    m = _manager()
    found = _installed(runtime, state)
    vid = m.active_version(runtime, state, found=found)
    snap = snapshot(runtime, vid, state) if vid else None
    if snap is None or snap.get("registry") != "native":
        return guess
    key = config_digest(cfg)
    if key in (snap.get("types") or {}):
        return snap["types"][key] or guess
    spec = m.runtime_spec(runtime)
    answer = (run or _run)(m.python_of(found[vid]["env"]), {"runtime": runtime, "package": spec["package"],
                                                            "configs": {key: cfg}}, 30)
    if answer.get("error"):
        return guess
    got = (answer.get("types") or {}).get(key)
    got = got if isinstance(got, str) else None
    with _LOCK:
        data = _read()
        entry = (data["runtimes"].get(runtime) or {}).get(vid)
        if isinstance(entry, dict) and entry.get("identity") == snap.get("identity"):
            types = entry.setdefault("types", {})
            if len(types) >= 256:
                types.clear()
            types[key] = got
            _write(data)
    return got or guess
