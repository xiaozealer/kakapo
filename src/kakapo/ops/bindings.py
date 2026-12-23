"""What the executor (runtime/executor.py) cannot know generically about an operation: one binding per operation.

A binding says, for a plan step ({op, plugin?, args, clip?}) on a project:
- static(step): the checks that need no project (the shape of args); run at start for a step whose clips are still
  references to earlier steps (CONTRACTS.md section 9.1), which are resolved only when the step starts;
- validate(step, project, artifacts): whether the step can run at all (StepError, one plain sentence, otherwise);
- needs(step, project): what select.choose must find in a plugin ("lang:zh", "voice:clone", ...); the step may still
  hold references, so a binding reads only what it can;
- prepare(step, project, ctx) -> [Prepared]: the protocol items, with output paths in ctx.tmp, and for each the
  artifact keys of its inputs (by the path the item names them with);
- outputs(result item) -> {name: path}: the files a result item made;
- collect(result item, prepared) -> {name: path}: what the executor stores for a result item; outputs() by default.
  An operation whose result is not audio (transcribe/1, translate/1) is a DataBinding: collect writes the whole result
  item (without "ok" and "key") as one JSON file, which the executor keeps in the artifact store like any output, under
  the item's request key, so the same request again is a cache hit that runs nothing;
- apply(store, project_id, step, prepared, keys) -> [clip ids]: what was made ({name: artifact key}) put on the
  timeline; a DataBinding reads its JSON back with self.data(store, keys);
- fail(store, project_id, step, prepared, sentence) -> [clip ids]: a failed item marked on the timeline.

Bindings are registered by operation name (BINDINGS, binding_for): a later operation is one more entry.
Nothing here knows any particular model."""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from kakapo.runtime import select
from kakapo.runtime.manifest_rules import MOST_STEMS
from kakapo.runtime.manifest_rules import STEM as STEM_ID

STEMS = select.LEGACY_STEMS
STEM_TRACK_KIND = {"speech": "dialogue", "music": "music", "other": "effects"}  # with those stems; any other stem is music
ORIGINAL = ("keep", "mute")  # separate/1 args.original: the source plays on (as before), or is kept muted beside its stems
SHORTEST_VOICE_S = 1.0   # a segment shorter than this borrows the voice of the nearest longer one of the same speaker
# The longest music or effect a step may ask for is a project's own length. Each model declares the most it makes at
# once ([op] max_s), and a step's length is one of its needs (Describe.needs): a longer one goes to a model that can.
MAX_DUR_S = 86400.0


class StepError(ValueError):
    """A plan step that cannot run; the message is one plain sentence a user can read."""


@dataclass
class Prepared:
    item: dict                                     # the protocol item (the executor adds its "key")
    inputs: dict = field(default_factory=dict)     # {path in the item: artifact key}
    outputs: dict = field(default_factory=dict)    # {output name: path the worker (or collect) writes}
    target: dict = field(default_factory=dict)     # what apply and fail need (the binding's own)


@dataclass
class Context:
    tmp: Path                                      # a folder of this step's own, for output paths
    artifacts: object                              # the ArtifactStore
    store: object                                  # the ProjectStore


def path_of(uri: str) -> str:
    return uri[len("file://"):] if isinstance(uri, str) and uri.startswith("file://") else uri


def is_ref(x) -> bool:
    """Whether a value is a reference to what an earlier step made: {"step": n, "pick"?: name | index}."""
    return isinstance(x, dict) and "step" in x


def _args(step) -> dict:
    a = step.get("args") or {}
    if not isinstance(a, dict):
        raise StepError("A step's args must be an object.")
    return a


def _number(v, what, minimum=0.0, maximum=None, positive=False):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise StepError(f"{what} must be a number of seconds.") from None
    if v < minimum or (positive and v <= 0) or (maximum is not None and v > maximum):
        if positive:
            raise StepError(f"{what} must be more than zero seconds" + (f" and at most {maximum:g}." if maximum else "."))
        raise StepError(f"{what} cannot be before zero.")
    return v


def mark(store, pid, cid, status, error=None):
    """Set a clip's status, with the plain sentence of what went wrong (error) kept beside it, or cleared."""
    with store.lock:
        p = store.load(pid)
        c = p.clips.get(cid)
        if c is None:
            return
        c.status = status
        if error:
            c.extra["error"] = error
        else:
            c.extra.pop("error", None)
        store.save(p)


def find_track(store, pid, named, kind, default_name):
    """The id of the track named (by id or by name), made with `kind` when there is none; a new track called
    default_name when nothing is named."""
    p = store.load(pid)
    if named:
        if any(t.id == named for t in p.tracks):
            return named
        matches = [t.id for t in p.tracks if t.name == named]
        if len(matches) > 1:
            raise StepError("More than one track has that name. Choose a track by ID.")
        if matches:
            return matches[0]
        return store.add_track(pid, str(named), kind, "anchored")[1].id
    return store.add_track(pid, default_name, kind, "anchored", automatic=True)[1].id


# ---------------- audio pieces made by the host: cuts of a take
def cut(artifacts, tmp, key, start_s, end_s, name=""):
    """The artifact of take `key` between start_s and end_s (seconds into it): `key` itself when that is all of it,
    otherwise a new artifact (origin made, op "cut", the take as its only input, its licence carried over, so whatever
    limits the take limits the cut too)."""
    import soundfile as sf

    src = artifacts.path(key)
    info = sf.info(str(src))
    start = max(0, int(round(float(start_s or 0.0) * info.samplerate)))
    stop = info.frames if end_s is None else min(info.frames, int(round(float(end_s) * info.samplerate)))
    if start <= 0 and stop >= info.frames:
        return key
    if stop <= start:
        raise StepError("A piece of a recording to cut must end after it starts.")
    x, sr = sf.read(str(src), start=start, stop=stop, dtype="float32", always_2d=True)
    Path(tmp).mkdir(parents=True, exist_ok=True)
    out = Path(tmp) / f"cut-{key[:12]}-{start}-{stop}.wav"
    sf.write(str(out), x, sr, subtype=info.subtype if info.subtype in ("PCM_16", "PCM_24", "FLOAT") else "PCM_16", format="WAV")
    rec = artifacts.record(key)
    return artifacts.put(out, name=name or f"cut of {rec.get('name') or key[:8]}.wav", origin="made", op="cut",
                         args={"start_s": round(start / sr, 6), "end_s": round(stop / sr, 6)}, inputs=[key],
                         licence=rec.get("licence"), move=True)


def voice_file(ref, artifacts) -> str:
    """The path of a file given as a voice reference. Only a recording inside the workspace is taken: a plan arrives
    over HTTP, and a path anywhere else would let it copy any file of this computer into the studio (and, in a project
    that allows it, send it to another computer). A recording elsewhere is imported first and named by its key."""
    path = path_of(ref)
    if not os.path.isfile(path):
        raise StepError(f"The voice reference {ref} is not a file that exists.")
    real, home = os.path.realpath(path), os.path.realpath(str(artifacts.workspace))
    if os.path.commonpath([real, home]) != home:
        raise StepError(f"The voice reference {ref} is outside the workspace: import the recording, then name its clip.")
    import soundfile as sf

    try:
        sf.info(real)
    except Exception:
        raise StepError(f"The voice reference {ref} is not a recording this can read.") from None
    return real


def clip_words(c) -> str:
    """What a clip says, for a model that needs the words of a voice's clip: the text it was spoken from, else the
    transcript of the take in use, within the clip's trim ("" when neither is known: transcribe it first)."""
    said = str((c.payload or {}).get("text") or "").strip()
    if said:
        return said
    tr = (c.checks or {}).get("transcript") or {}
    if tr.get("take") not in (None, c.take):
        return ""  # the transcript is of another take
    lo, hi = float(c.trim.get("start_s") or 0.0), c.trim.get("end_s")
    parts = []
    for seg in tr.get("segments") or []:
        try:
            a, b = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if b <= lo or (hi is not None and a >= float(hi)):
            continue
        if str(seg.get("text") or "").strip():
            parts.append(str(seg["text"]).strip())
    spaced = str(tr.get("lang") or "").split("-")[0] not in ("zh", "ja", "yue")  # written without spaces between sentences
    return (" " if spaced else "").join(parts)


def _bank_reference(ref, project, artifacts):
    """Resolve a bank selection again at execution, never accept a client-supplied path for it."""
    from kakapo.tts import banks

    if project is None or project.policy != "personal" or project.remote:
        raise StepError("Saved voices require a local personal project. Check the voice and project permissions.")
    try:
        key = json.loads(ref.removeprefix("bank:"))
    except (ValueError, RecursionError):
        key = None
    if not isinstance(key, list) or len(key) != 3 or not all(isinstance(x, str) and x for x in key):
        raise StepError("Choose a saved voice from the active bank.")
    bank, name, clip_id = key
    root = artifacts.workspace
    if bank != banks.active(root):
        raise StepError("The voice bank changed. Choose the voice again.")
    visible, _ = banks.visible_clips(*banks.read_clips(root, bank))
    chosen = [r for r in visible.get(name, ()) if r.get("id") == clip_id]
    if len(chosen) != 1 or not chosen[0].get("audio"):
        raise StepError("Choose an available recording of this voice.")
    if banks.rights(root, bank, [name])[name]["basis"] == "unknown":
        raise StepError("Record permission for this voice in Voices before using it.")
    return voice_file(str(Path(root) / chosen[0]["audio"]), artifacts), chosen[0].get("text") or ""


def check_voice_ref(ref, project, artifacts):
    """A voice reference given in args: an artifact key, a clip id (with a take), or a recording in the workspace."""
    if not isinstance(ref, str) or not ref:
        raise StepError("Each voice reference needs its audio: an artifact key, a clip or a file.")
    if project is not None and ref in project.clips:
        if not project.clips[ref].take:
            raise StepError(f"Clip {ref} has no recording to take a voice from.")
    elif artifacts.valid_key(ref):
        if not artifacts.exists(ref):
            raise StepError(f"There is no artifact {ref}.")
    elif ref.startswith("bank:"):
        _bank_reference(ref, project, artifacts)
    else:
        voice_file(ref, artifacts)


def voice_key(ref, project, ctx):
    """(artifact key, what it says) of a voice reference: a key as it is; a clip's chosen take, cut as the clip is
    trimmed; a file kept as an imported artifact, so the request key names its content."""
    if project is not None and ref in project.clips:
        c = project.clips[ref]
        key = cut(ctx.artifacts, ctx.tmp, c.take, c.trim.get("start_s") or 0.0, c.trim.get("end_s"), name=f"voice of {c.name or c.id}.wav")
        return key, clip_words(c)
    if ctx.artifacts.valid_key(ref):
        return ref, ""
    if ref.startswith("bank:"):
        path, text = _bank_reference(ref, project, ctx.artifacts)
    else:
        path, text = voice_file(ref, ctx.artifacts), ""
    return ctx.artifacts.put(path, name=os.path.basename(path), origin="imported"), text


def validate_voice_selection(step, plugin, op):
    """Check picker selections against the actual model, both at plan and execution time."""
    from kakapo.runtime.voice_reference import validate_ranges

    voice = _args(step).get("voice")
    refs = voice.get("refs") if isinstance(voice, dict) else None
    if isinstance(refs, list) and any(isinstance(r, dict) and "selection" in r for r in refs):
        reviewed = _voice_refs(_args(step))
        if not all("selection" in r for r in reviewed):
            raise StepError("Review all the voice references together.")
        try:
            validate_ranges(plugin, op, [r["selection"]["end_s"] - r["selection"]["start_s"] for r in reviewed])
        except ValueError as exc:
            raise StepError(str(exc)) from None


def selected_voice_key(ref, project, ctx):
    """Recheck the live bank permission / clip selection before reproducing the reviewed range."""
    key, said = voice_key(ref["audio"], project, ctx)
    if "selection" not in ref:
        return key, said
    import soundfile as sf

    selection = ref["selection"]
    start, end = selection["start_s"], selection["end_s"]
    info = sf.info(ctx.artifacts.path(key))
    if end > info.duration + .00001:
        raise StepError("The recording has changed. Choose the reference again.")
    selected = cut(ctx.artifacts, ctx.tmp, key, start, min(end, info.duration))
    if selected != selection["key"]:
        raise StepError("The selected reference changed. Review it again.")
    # A full transcript would mislabel a shorter excerpt.
    return selected, said if selected == key else ""


def _voice_refs(a, pending=False):
    """[{audio, text}] of the voice in args. pending: references to earlier steps not resolved yet are allowed, and
    stand in the list as {"audio": None, "ref": {...}}."""
    voice = a.get("voice") or {}
    refs = voice.get("refs") if isinstance(voice, dict) else None
    refs = refs if refs is not None else a.get("refs") or []
    if not isinstance(refs, list):
        raise StepError("A voice's references are a list of clips.")
    out = []
    for r in refs:
        if pending and is_ref(r):
            out.append({"audio": None, "ref": r})
            continue
        r = {"audio": r} if isinstance(r, str) else r
        if not isinstance(r, dict) or not isinstance(r.get("audio"), str) or not r["audio"]:
            raise StepError("Each voice reference needs its audio: an artifact key, a clip or a file.")
        entry = {"audio": r["audio"], "text": str(r.get("text") or "")}
        if "selection" in r:
            sel = r["selection"]
            if not isinstance(sel, dict) or not isinstance(sel.get("key"), str) or not all(
                type(sel.get(k)) in (int, float) and 0 <= sel[k] <= 1e12 and math.isfinite(sel[k])
                for k in ("start_s", "end_s")
            ) or sel["end_s"] <= sel["start_s"]:
                raise StepError("Choose a valid range for the voice reference.")
            entry["selection"] = sel
        out.append(entry)
    return out


class Binding:
    op = ""

    @property
    def name(self) -> str:
        return self.op.split("/")[0]

    def static(self, step):
        _args(step)

    def validate(self, step, project, artifacts):
        self.static(step)

    def needs(self, step, project=None) -> list:
        return []

    def prepare(self, step, project, ctx) -> list:
        raise NotImplementedError

    def outputs(self, result) -> dict:
        raise NotImplementedError

    def collect(self, result, prepared) -> dict:
        return self.outputs(result)

    def apply(self, store, pid, step, prepared, keys) -> list:
        raise NotImplementedError

    def fail(self, store, pid, step, prepared, sentence) -> list:
        return []

    def requires(self, step) -> list:
        """Needs a model must meet even when the step names it (select.supports)."""
        return []

    def check(self, result, prepared):
        """One sentence when a result item must not be kept (nothing of it is stored or placed), else None."""
        return None

    def observed(self, result, prepared) -> dict:
        """The capabilities a checked result exercised, kept as verified (runtime/discovery.record_run)."""
        return {}

    # shared by the bindings that work on one clip's chosen take
    @staticmethod
    def source(step):
        return step.get("clip") or _args(step).get("clip")

    def source_clip(self, step, project, artifacts, verb):
        cid = self.source(step)
        if not cid:
            raise StepError(f"Choose the clip to {verb}.")
        if not isinstance(cid, str):
            raise StepError("A step's clip is a clip id or a reference to an earlier step.")
        c = project.clips.get(cid)
        if c is None:
            raise StepError(f"This project has no clip {cid}.")
        if not c.take or not artifacts.exists(c.take):
            raise StepError(f"Clip {cid} has no recording to {verb}.")
        return c


class AudioOut:
    """The one "audio" output of operations that make one file per item."""

    def outputs(self, result):
        uri = (result.get("audio") or {}).get("uri")
        return {"audio": path_of(uri)} if uri else {}


class DataBinding(Binding):
    """An operation whose result is not audio: the whole result item is kept as one JSON artifact (see collect). Its
    extension is EXT, not "json": an artifact's record is <key>.json beside its file, so a file named so would be its
    own record."""

    RESULT = "result"
    EXT = "result"

    def result_path(self, ctx, stem):
        return str(ctx.tmp / f"{stem}.{self.EXT}")

    def outputs(self, result):
        return {}

    def collect(self, result, prepared):
        path = prepared.outputs[self.RESULT]
        data = {k: v for k, v in result.items() if k not in ("ok", "key")}
        Path(path).write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
        return {self.RESULT: path}

    def data(self, store, keys) -> dict:
        with open(store.artifacts.path(keys[self.RESULT]), encoding="utf-8") as f:
            return json.load(f)

    def plugin_of(self, store, keys):
        """The plugin id (without its version) that made a result."""
        try:
            return (store.artifacts.record(keys[self.RESULT]).get("plugin") or "").split("@")[0] or None
        except KeyError:
            return None


# ---------------- separate/1
def _input_facts(path):
    """(frames, sample rate) of a recording, or None when it cannot be read."""
    try:
        import soundfile as sf

        info = sf.info(path)
        return int(info.frames), int(info.samplerate)
    except Exception:
        return None


class Separate(Binding):
    """The chosen take of a clip into stems: one new clip per stem on a dedicated track per source,
    placed at the source clip's start with its trim, so the stems stay aligned with it. Run again (another
    plugin, other settings), the stems become new takes of the clips made the first time.

    args.stems: stem ids, in the order the tracks are made (default speech and music); the model must declare each
    (its [[op]] stems; select's "stem:<id>" needs), even when the step names the plugin. args.original: "keep" (the
    default: the source is left as it is) or "mute" (the stems replace it in playback: the source's track is muted when
    the source is its only clip, else the source moves, at its own time and trim, to a muted track of its own; nothing
    of it is changed or deleted). args.solo selects only the requested outputs in the mixer.

    A result is checked before anything is kept (check): exactly the stems asked for, each the file the step named,
    readable, and as long as the input. Every change to the project is one save (apply): a result that cannot be placed
    leaves the project as it was, and a failed run changes nothing (fail)."""

    op = "separate/1"

    def _stems(self, step):
        a = _args(step)
        stems = a["stems"] if "stems" in a else ["speech", "music"]  # given, it is checked: an empty list is refused
        if not isinstance(stems, list) or not stems or not all(isinstance(s, str) and STEM_ID.fullmatch(s) for s in stems):
            raise StepError("Stems are lowercase names such as vocals, drums or bass.")
        stems = list(dict.fromkeys(stems))
        if len(stems) > MOST_STEMS:
            raise StepError(f"A separation makes at most {MOST_STEMS} tracks.")
        return stems

    def _original(self, step):
        v = _args(step).get("original", "keep")
        if v not in ORIGINAL:
            raise StepError("The original is either kept playing or muted.")
        return v

    def static(self, step):
        self._stems(step)
        self._original(step)
        if not isinstance(_args(step).get("solo", False), bool):
            raise StepError("Solo must be true or false.")

    def validate(self, step, project, artifacts):
        self.source_clip(step, project, artifacts, "separate")
        self.static(step)

    def needs(self, step, project=None) -> list:
        return [f"stem:{s}" for s in self._stems(step)]

    def requires(self, step) -> list:
        """Needs a model must meet even when the step names it: it makes every stem asked for."""
        return self.needs(step)

    def prepare(self, step, project, ctx):
        cid = self.source(step)
        c = project.clip(cid)
        src = str(ctx.artifacts.path(c.take))
        stems = self._stems(step)
        out = {s: str(ctx.tmp / f"{s}.wav") for s in stems}
        item = {"audio": src, "stems": stems, "out": dict(out)}
        return [Prepared(item=item, inputs={src: c.take}, outputs=out,
                         target={"source": cid, "stems": stems, "original": self._original(step), "input": _input_facts(src)})]

    def outputs(self, result):
        stems = result.get("stems")
        if not isinstance(stems, dict):
            return {}
        return {name: path_of(s.get("uri")) for name, s in stems.items() if isinstance(s, dict) and s.get("uri")}

    def check(self, result, prepared):
        """None when the result is what was asked for; else one sentence, and nothing of it is kept."""
        want = prepared.target["stems"]
        got = result.get("stems")
        if not isinstance(got, dict):
            return "The model gave no tracks."
        missing = [s for s in want if s not in got]
        extra = [s for s in got if s not in want]
        if missing:
            return f"The model did not make the {', '.join(missing)} track{'s' if len(missing) > 1 else ''}."
        if extra:
            return f"The model made tracks it was not asked for ({', '.join(map(str, extra[:4]))})."
        inp = prepared.target.get("input")
        for s in want:
            uri = got[s].get("uri") if isinstance(got[s], dict) else None
            path = path_of(uri) if isinstance(uri, str) else None
            if not path or os.path.realpath(path) != os.path.realpath(prepared.outputs[s]) or not os.path.isfile(path):
                return f"The model did not write the {s} track where it was asked to."
            facts = _input_facts(path)
            if facts is None or facts[1] <= 0:
                return f"The {s} track the model made cannot be read."
            if inp is not None:
                (n, sr), (n0, sr0) = facts, inp
                if abs(n / sr - n0 / sr0) > 0.5 / min(sr, sr0) + 1e-9:
                    return f"The {s} track is {n / sr:.3f} s long and the recording {n0 / sr0:.3f} s: the tracks would not stay in sync."
        return None

    def observed(self, result, prepared) -> dict:
        """What a checked result shows the model can do: the stems it made."""
        return {"stems": list(prepared.target["stems"])}

    @staticmethod
    def _stem_clip(p, source, stem):
        """The clip a run before made of this stem of this source, on whatever track it is now."""
        for t in p.tracks:
            for cid in t.clips:
                c = p.clips.get(cid)
                if c is not None and c.payload.get("source") == source and c.payload.get("stem") == stem:
                    return c
        return None

    @staticmethod
    def _mute_original(store, p, src):
        """Keep the source silent beside its stems without changing it: its track muted when it is the only clip there,
        else the source moved (same time, same trim) to a muted track of its own."""
        from kakapo.project import store as ps

        t = p.track(src.track)
        ps._open(t)
        if t.clips != [src.id]:
            times = store.times(p)
            start = times[src.id][0]
            # Removing a clip from a flow track closes its gap. Keep later clips at their original times.
            following = t.clips[t.clips.index(src.id) + 1:] if t.layout == "flow" else []
            t = store._new_track(p, f"{src.name or 'Recording'} (original)", t.kind if t.kind != "reference" else "dialogue", "anchored")
            store._move(p, src, t.id, start)
            if following:
                after = p.clip(following[0])
                shift = times[after.id][0] - store.times(p)[after.id][0]
                sr = p.sample_rate or 44100
                gap = after.placement["gap_s"]
                after.placement["gap_s"] = (int(gap * sr) + round(shift * sr) + 0.5) / sr
        t.mute, t.solo = True, False

    def apply(self, store, pid, step, prepared, keys):
        from kakapo.project import store as ps
        from kakapo.project.model import Clip, ProjectNotFound

        source, stems = prepared.target["source"], prepared.target.get("stems") or list(keys)
        for k in keys.values():
            if not store.artifacts.exists(k):
                raise ProjectNotFound(f"There is no artifact {k}.")
        legacy = set(stems) <= set(STEMS)
        touched = []
        with store.lock:  # one save: every stem placed, or (anything refused) the project as it was
            p = store.load(pid)
            src = p.clip(source)
            start = store.times(p).get(source, (0.0, 0.0))[0]
            for stem in stems:
                key = keys[stem]
                existing = self._stem_clip(p, source, stem)
                if existing is not None:
                    ps._open(p.track(existing.track))
                    if key not in existing.takes:
                        existing.takes.append(key)
                    ps._select(existing, existing.takes.index(key))
                    existing.status = "ok"
                    existing.extra.pop("error", None)
                    touched.append(existing.id)
                    continue
                kind = STEM_TRACK_KIND.get(stem, "effects") if legacy else ("dialogue" if stem == "speech" else "music")
                track = store.stem_track(p, src, stem, kind)
                c = Clip(id=p.next_clip_id(), track=track.id, kind="audio", name=track.name,
                         payload={"source": source, "stem": stem}, takes=[key], chosen=0, status="ok",
                         gain_db=src.gain_db, pan=src.pan)
                track.gain_db = p.track(src.track).gain_db
                store._insert(p, track, c, start, 0.0)
                c.trim = ps._trim(dict(src.trim), c.trim, store.take_dur(key))
                touched.append(c.id)
            if prepared.target.get("original") == "mute":
                self._mute_original(store, p, src)
            if _args(step).get("solo"):
                store.solo_stems(p, touched)
            store.save(p)
        return touched

    def fail(self, store, pid, step, prepared, sentence):
        """A failed run changes nothing: the source is untouched and stems made before stay as they were (the step
        carries the sentence)."""
        return []


# ---------------- enhance/1 and convert_voice/1: a new take on the clip, chosen
class NewTake(AudioOut, Binding):
    """The chosen take of a clip made again (cleaned, or in another voice): the result, as long as the take, becomes a
    new take of the same clip and is chosen, so the clip's place and trim still hold. A failure leaves the clip as it
    was; the step says what went wrong."""

    verb = ""

    def validate(self, step, project, artifacts):
        self.static(step)
        self.source_clip(step, project, artifacts, self.verb)

    def item(self, step, project, ctx, src):
        return {"audio": src}, {}

    def prepare(self, step, project, ctx):
        c = project.clip(self.source(step))
        src = str(ctx.artifacts.path(c.take))
        out = str(ctx.tmp / f"{self.name}.wav")
        item, inputs = self.item(step, project, ctx, src)
        item["out"] = out
        return [Prepared(item=item, inputs={src: c.take, **inputs}, outputs={"audio": out}, target={"clip": c.id})]

    def apply(self, store, pid, step, prepared, keys):
        cid = prepared.target["clip"]
        store.add_take(pid, cid, keys["audio"], choose=True)
        mark(store, pid, cid, "ok")
        return [cid]


class Enhance(NewTake):
    op, verb = "enhance/1", "clean up"


class ConvertVoice(NewTake):
    """args.voice.refs: artifact keys, clip ids (their chosen take, trimmed as the clip is) or absolute paths;
    args.pitch_mode: preserve, match or manual. Resolve a fixed shift for the entire take."""

    op, verb = "convert_voice/1", "give another voice"

    def static(self, step):
        a = _args(step)
        refs = _voice_refs(a, pending=True)
        if not refs:
            raise StepError("Choose the voice to change to.")
        try:
            shift = float(a.get("pitch_shift") or 0)
        except (TypeError, ValueError):
            raise StepError("A pitch shift is a number of semitones.") from None
        if not math.isfinite(shift):
            raise StepError("Choose a finite pitch shift.")
        mode = a.get("pitch_mode") or ("manual" if shift else "preserve")
        if mode not in ("preserve", "match", "manual") or (shift and mode != "manual"):
            raise StepError("Choose manual pitch for a fixed semitone shift.")
        if mode == "match" and len(refs) != 1:
            raise StepError("Choose one voice reference to match its pitch.")

    def validate(self, step, project, artifacts):
        super().validate(step, project, artifacts)
        for r in _voice_refs(_args(step)):
            check_voice_ref(r["audio"], project, artifacts)

    def item(self, step, project, ctx, src):
        a = _args(step)
        refs, inputs = [], {}
        for r in _voice_refs(a):
            key, said = selected_voice_key(r, project, ctx)
            path = str(ctx.artifacts.path(key))
            inputs[path] = key
            refs.append({"audio": path, "text": r["text"] or said or None})
        shift = a.get("pitch_shift") or 0
        if a.get("pitch_mode") == "match":
            from kakapo.runtime.voice_reference import reference_shift

            # Auditions run in a private store with a short excerpt as their current take.
            full_source = getattr(ctx.store, "audition_pitch_source", None) or src
            try:
                shift = reference_shift(full_source, refs[0]["audio"])
            except ValueError as exc:
                raise StepError(str(exc)) from None
        return {"audio": src, "voice": {"refs": refs}, "pitch_shift": float(shift) if shift else 0}, inputs


# ---------------- edit_speech/1: the words of a take, or how they are said, changed in the same voice
EDIT_MAX_S = 40.0  # the longest recording an editing model is given at once (dots.tts.edit's playground: 40 s)


def take_script(c) -> str:
    """Authored words for the active take. Transcripts need separate selection and timing checks."""
    payload = c.payload or {}
    said = payload.get("said")
    edited = said.get(c.take) if isinstance(said, dict) and c.take else None
    if isinstance(edited, str) and edited.strip():
        return edited
    text = payload.get("text")
    return text.strip() if isinstance(text, str) else ""


def take_words(c) -> str:
    """What the clip's take in use says, all of it (the trim is not applied: an edit works on the whole take): the
    words an earlier edit made it say, the text it was spoken from, else its transcript; "" when none is known."""
    if script := take_script(c):
        return script
    tr = (c.checks or {}).get("transcript") or {}
    if tr.get("take") not in (None, c.take):
        return ""
    parts = [str(s.get("text") or "").strip() for s in tr.get("segments") or []]
    spaced = str(tr.get("lang") or "").split("-")[0] not in ("zh", "ja", "yue")
    return (" " if spaced else "").join(p for p in parts if p)


_CJK = "぀-ヿ㐀-鿿가-힯"
_TOKEN = re.compile(rf"[{_CJK}]|[^\W{_CJK}]+|\s+|[^\w\s]")  # a word (one character in Chinese, Japanese, Korean), a space, a mark


def word_edits(old: str, new: str) -> list:
    """The one edit that turns the words `old` into `new`: the whole words between what the two share at the start
    and at the end, replaced, inserted or deleted. [] when they are the same."""
    if old == new:
        return []
    o = [m.span() for m in _TOKEN.finditer(old)]
    n = [m.span() for m in _TOKEN.finditer(new)]
    tok = lambda s, sp: s[sp[0]:sp[1]]  # noqa: E731
    p = 0
    while p < min(len(o), len(n)) and tok(old, o[p]) == tok(new, n[p]):
        p += 1
    s = 0
    while s < min(len(o), len(n)) - p and tok(old, o[-1 - s]) == tok(new, n[-1 - s]):
        s += 1
    a = o[p][0] if p < len(o) else len(old)
    b = o[len(o) - s][0] if s else len(old)
    words = new[(n[p][0] if p < len(n) else len(new)):(n[len(n) - s][0] if s else len(new))]
    if a == b:
        return [{"kind": "insert", "start": a, "end": a, "text": words}]
    if not words.strip():
        return [{"kind": "delete", "start": a, "end": b}]
    return [{"kind": "replace", "start": a, "end": b, "text": words}]


class EditSpeech(NewTake):
    """args: words? (what the take should say: changed where it differs from what it says now), how? (how it should be
    said, in words: given to the model over all of it), edits? (the edits themselves, by character offsets into what
    it says: CONTRACTS.md section 8; then words and how are not used), text? (with edits: the words their offsets
    count in, as the editor showed them; refused when the take says something else now), seed?. What the take says is known from the text
    it was spoken from, an earlier edit, or its transcript. The result is a new take, chosen; what it says is kept on
    the clip (payload.said, by take) for the next edit."""

    op, verb = "edit_speech/1", "edit"

    def static(self, step):
        a = _args(step)
        if a.get("edits") is not None and not (isinstance(a["edits"], list) and a["edits"]):
            raise StepError("The edits are a list of at least one edit.")
        for k in ("words", "how", "text"):
            if a.get(k) is not None and not isinstance(a[k], str):
                raise StepError(f"“{k}” is text.")
        if not a.get("edits") and not str(a.get("words") or "").strip() and not str(a.get("how") or "").strip():
            raise StepError("Say what it should say, or how it should be said.")

    def edits(self, step, c):
        """(what the take says, the checked edits, what the result will say); StepError when they cannot be made."""
        from kakapo import speech_edit

        old = take_words(c)
        if not old:
            raise StepError("The editing model needs the words of the recording: transcribe the clip first.")
        a = _args(step)
        if a.get("edits"):
            if a.get("text") is not None and a["text"] != old:  # the edits count in other words: they would land elsewhere
                raise StepError("The clip says something else now than when these edits were made: open the editor again.")
            ops = list(a["edits"])
        else:
            words = " ".join(str(a.get("words") or "").split())
            ops = word_edits(old, words) if words else []
            how = " ".join(str(a.get("how") or "").split())
            if how:
                ops.insert(0, {"kind": "emotion", "start": 0, "end": len(old), "desc": how})
            if not ops:
                raise StepError("The words are the same as the recording's: change them, or say how it should be said.")
        try:
            c_ = speech_edit.compile_edit(old, ops)
        except speech_edit.EditError as ex:
            raise StepError(str(ex)[:1].upper() + str(ex)[1:] + ".") from None
        return old, c_["ops"], c_["target_text"]

    def validate(self, step, project, artifacts):
        super().validate(step, project, artifacts)
        c = project.clip(self.source(step))
        path = artifacts.path(c.take)
        try:
            import soundfile as sf

            dur = sf.info(str(path)).duration
        except Exception:  # noqa: BLE001 - a recording that cannot be read is the worker's to report
            dur = 0.0
        if dur > EDIT_MAX_S:
            raise StepError(f"The recording is {dur:.0f} s; the editing model changes at most {EDIT_MAX_S:.0f} s at once: split the clip first.")
        self.edits(step, c)

    def item(self, step, project, ctx, src):
        old, ops, _ = self.edits(step, project.clip(self.source(step)))
        item = {"audio": src, "text": old, "edits": ops}
        if _args(step).get("seed") is not None:
            item["seed"] = int(_args(step)["seed"])
        return item, {}

    def prepare(self, step, project, ctx):
        out = super().prepare(step, project, ctx)
        out[0].target["said"] = self.edits(step, project.clip(self.source(step)))[2]
        return out

    def apply(self, store, pid, step, prepared, keys):
        cid = prepared.target["clip"]
        p, c = store.add_take(pid, cid, keys["audio"], choose=True)
        payload = dict(c.payload or {})
        payload["said"] = {**(payload.get("said") if isinstance(payload.get("said"), dict) else {}), keys["audio"]: prepared.target["said"]}
        store.change_clip(pid, cid, payload=payload, status="ok")
        return [cid]


# ---------------- transcribe/1
class Transcribe(DataBinding):
    """The words of a clip's chosen take, with times (in seconds into the take): kept on the clip under
    checks.transcript = {lang, segments, by (plugin id), take (the artifact key heard), artifact (the result's key)}.
    No audio is made."""

    op = "transcribe/1"

    def static(self, step):
        a = _args(step)
        if a.get("lang") is not None and not isinstance(a["lang"], str):
            raise StepError("A language is given as a code, like en or zh.")

    def validate(self, step, project, artifacts):
        self.static(step)
        self.source_clip(step, project, artifacts, "transcribe")

    def needs(self, step, project=None):
        """The language given; else the clip's, when it is known (its words' language, or an earlier transcript's);
        else a model that finds the language out (select.DETECT), never one that hears a single language."""
        lang = (step.get("args") or {}).get("lang")
        if not (isinstance(lang, str) and lang) and project is not None and isinstance(step.get("clip"), str):
            c = project.clips.get(step["clip"])  # a clip that is gone is reported by validate
            tr = (c.checks or {}).get("transcript") if c else None
            lang = ((c.payload or {}).get("lang") if c else None) or (tr or {}).get("lang")
        return [f"lang:{lang}"] if isinstance(lang, str) and lang else [select.DETECT]

    def prepare(self, step, project, ctx):
        a = _args(step)
        c = project.clip(self.source(step))
        src = str(ctx.artifacts.path(c.take))
        item = {"audio": src, "lang": a.get("lang") or None, "words": True, "speakers": bool(a.get("speakers"))}
        return [Prepared(item=item, inputs={src: c.take}, outputs={self.RESULT: self.result_path(ctx, "transcript")},
                         target={"clip": c.id, "take": c.take})]

    def apply(self, store, pid, step, prepared, keys):
        data = self.data(store, keys)
        cid = prepared.target["clip"]
        store.save_transcript(pid, cid, prepared.target["take"], {
            "lang": data.get("lang"), "segments": list(data.get("segments") or []),
            "by": self.plugin_of(store, keys), "artifact": keys[self.RESULT],
        })
        return [cid]


# ---------------- translate/1
class Translate(DataBinding):
    """The transcript of a clip into another language, segment by segment: a dialogue track named
    "<source track> (<to>)" gets one pending speech clip per segment, at the time the segment is heard on the timeline,
    with payload {text, lang, source {clip, segment}, fit_s, voice {refs}, direction}. The voice is args.voice when
    given, otherwise a cut of the source take over that segment (a segment shorter than a second borrows the nearest
    longer one of the same speaker), so the dub keeps each speaker's voice. Run again, the clips made the first time
    are updated (a clip whose words changed becomes stale)."""

    op = "translate/1"

    def static(self, step):
        a = _args(step)
        if not isinstance(a.get("to"), str) or not a["to"].strip():
            raise StepError("Choose the language to translate into.")
        if a.get("voice") is not None:
            _voice_refs(a, pending=True)

    def validate(self, step, project, artifacts):
        self.static(step)
        c = self.source_clip(step, project, artifacts, "translate")
        if not self._segments(c):
            raise StepError(f"Clip {c.id} has no transcript with words yet; transcribe it first.")
        for r in _voice_refs(_args(step)) if _args(step).get("voice") is not None else []:
            check_voice_ref(r["audio"], project, artifacts)

    def needs(self, step, project=None):
        a = step.get("args") or {}
        out = [f"lang:{a['to']}"] if isinstance(a.get("to"), str) and a["to"] else []
        cid = self.source(step)
        if project is not None and isinstance(cid, str) and cid in project.clips:
            lang = ((project.clips[cid].checks or {}).get("transcript") or {}).get("lang")
            if lang and f"lang:{lang}" not in out:
                out.append(f"lang:{lang}")
        return out

    @staticmethod
    def _segments(c):
        """The transcript's segments heard within the clip's trim, with words; in take time."""
        tr = (c.checks or {}).get("transcript") or {}
        if tr.get("take") and tr["take"] != c.take:
            return []  # it describes another take
        lo = float(c.trim.get("start_s") or 0.0)
        hi = c.trim.get("end_s")
        out = []
        for s in tr.get("segments") or []:
            try:
                start, end = float(s["start"]), float(s["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if not str(s.get("text") or "").strip() or end <= lo or (hi is not None and start >= float(hi)) or end <= start:
                continue
            out.append({**s, "start": start, "end": end})
        return out

    @staticmethod
    def _voice_span(seg, segs):
        """Where to cut a segment's voice from: itself, or when it is shorter than SHORTEST_VOICE_S the nearest longer
        segment of the same speaker (itself when there is none)."""
        if seg["end"] - seg["start"] >= SHORTEST_VOICE_S:
            return seg["start"], seg["end"]
        mid = (seg["start"] + seg["end"]) / 2
        longer = [s for s in segs if s.get("speaker") == seg.get("speaker") and s["end"] - s["start"] >= SHORTEST_VOICE_S]
        if not longer:
            return seg["start"], seg["end"]
        best = min(longer, key=lambda s: abs((s["start"] + s["end"]) / 2 - mid))
        return best["start"], best["end"]

    def prepare(self, step, project, ctx):
        a = _args(step)
        c = project.clip(self.source(step))
        tr = c.checks["transcript"]
        segs = self._segments(c)
        to = a["to"].strip()
        item = {"from": tr.get("lang") or None, "to": to, "context": str(a.get("context") or ""),
                "segments": [{"id": str(s["id"]), "text": str(s["text"]), "dur_s": round(s["end"] - s["start"], 3)} for s in segs]}
        if a.get("voice") is not None:
            given = [selected_voice_key(r, project, ctx)[0] for r in _voice_refs(a)]
            voices = {str(s["id"]): given for s in segs}
        else:
            voices = {}
            for s in segs:
                lo, hi = self._voice_span(s, segs)
                voices[str(s["id"])] = [cut(ctx.artifacts, ctx.tmp, c.take, lo, hi, name=f"voice of {c.name or c.id} {lo:.2f}-{hi:.2f}.wav")]
        return [Prepared(item=item, outputs={self.RESULT: self.result_path(ctx, "translation")},
                         target={"clip": c.id, "to": to, "segments": segs, "voices": voices})]

    def apply(self, store, pid, step, prepared, keys):
        tg = prepared.target
        texts = {str(s.get("id")): str(s.get("text") or "") for s in self.data(store, keys).get("segments") or []}
        p = store.load(pid)
        src = p.clip(tg["clip"])
        start = store.times(p).get(src.id, (0.0, 0.0))[0]
        lo = float(src.trim.get("start_s") or 0.0)
        name = f"{p.track(src.track).name} ({tg['to']})"
        # A renamed dub still belongs to its source and language. A matching name alone is unrelated.
        track = next((c.track for c in p.clips.values() if c.payload.get("lang") == tg["to"]
                      and isinstance(c.payload.get("source"), dict)
                      and c.payload["source"].get("clip") == src.id and "segment" in c.payload["source"]), None)
        tid = track or find_track(store, pid, None, "dialogue", name)
        touched = []
        for s in tg["segments"]:
            sid = str(s["id"])
            text = texts.get(sid, "").strip()
            if not text:
                continue
            payload = {"text": text, "lang": tg["to"], "voice": {"refs": list(tg["voices"][sid])}, "direction": {},
                       "source": {"clip": src.id, "segment": sid}, "fit_s": round(s["end"] - s["start"], 3)}
            at = max(0.0, start + s["start"] - lo)
            p = store.load(pid)
            old = next((p.clips[x] for x in p.track(tid).clips if (p.clips[x].payload or {}).get("source") == payload["source"]), None)
            if old is None:
                _, c = store.add_clip(pid, tid, [], name=text.splitlines()[0][:40], kind="speech", payload=payload,
                                      start_s=at, status="pending")
                touched.append(c.id)
                continue
            if old.payload != payload:
                changed = (old.payload or {}).get("text") != text
                store.change_clip(pid, old.id, payload=payload, start_s=at,
                                  status=("stale" if old.takes else "pending") if changed else None)
            touched.append(old.id)
        return touched


# ---------------- speak/1
class Speak(AudioOut, Binding):
    """Text said in a voice. With args.clips (speech clips; references allowed), one item per clip: each clip's payload
    supplies the text, language, voice and direction (args fill in what a payload leaves out), and the take is added to
    that clip. With a clip, a take added to it (the args win over its payload). Otherwise a new clip on the named track
    (an id or a name; made when missing) or on a new dialogue track, at args.start_s. A take longer than the clip's
    payload.fit_s records checks.overrun_s. Voice references are artifact keys, clip ids or paths to audio files."""

    op = "speak/1"
    FIELDS = ("text", "lang", "voice", "direction", "seed")

    def _targets(self, step):
        """The clips the step speaks: [clip id, ...] (args.clips), [clip id], or [None] for a new clip. References not
        yet resolved are left out."""
        a = _args(step)
        if a.get("clips") is not None:
            return [c for c in (a["clips"] if isinstance(a["clips"], list) else []) if isinstance(c, str)]
        return [step["clip"] if isinstance(step.get("clip"), str) else None]

    def _many(self, step):
        return _args(step).get("clips") is not None

    def _spec(self, step, project, cid):
        """What is said for one target: the args and the clip's payload, the payload winning for args.clips."""
        a = {k: v for k, v in _args(step).items() if k != "clips"}
        many = self._many(step)
        payload = (project.clips[cid].payload or {}) if cid and project is not None and cid in project.clips else {}
        for k in self.FIELDS:
            if payload.get(k) is not None and (many or a.get(k) is None):
                a[k] = payload[k]
        a["fit_s"] = payload.get("fit_s")
        return a

    def static(self, step):
        a = _args(step)
        clips = a.get("clips")
        if clips is not None and not is_ref(clips):
            if not isinstance(clips, list) or not clips or not all(isinstance(c, str) or is_ref(c) for c in clips):
                raise StepError("The clips to speak are a list of clip ids.")
        if a.get("direction") is not None and not isinstance(a["direction"], dict):
            raise StepError("A direction must be an object.")
        _voice_refs(a, pending=True)
        if a.get("start_s") is not None:
            try:
                if float(a["start_s"]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise StepError("A start time must be a number of seconds, not before zero.") from None

    def validate(self, step, project, artifacts):
        self.static(step)
        many = self._many(step)
        for cid in self._targets(step):
            if cid is not None and cid not in project.clips:
                raise StepError(f"This project has no clip {cid}.")
            a = self._spec(step, project, cid)
            text = a.get("text")
            if not isinstance(text, str) or not text.strip():
                raise StepError(f"Clip {cid} has no text to say." if many else "Give the text to say.")
            if a.get("direction") is not None and not isinstance(a["direction"], dict):
                raise StepError("A direction must be an object.")
            for r in _voice_refs(a):
                check_voice_ref(r["audio"], project, artifacts)

    def needs(self, step, project=None):
        a = step.get("args") or {}
        langs, clone = [], bool(a.get("voice") or a.get("refs"))
        for cid in self._targets(step) or [None]:
            spec = self._spec(step, project, cid)
            langs.append(spec.get("lang") or "zh")
            clone = clone or bool(_voice_refs(spec, pending=True))
        return [f"lang:{x}" for x in dict.fromkeys(langs)] + (["voice:clone"] if clone else [])

    def prepare(self, step, project, ctx):
        out = []
        for n, cid in enumerate(self._targets(step)):
            a = self._spec(step, project, cid)
            refs, inputs = [], {}
            for r in _voice_refs(a):
                key, said = selected_voice_key(r, project, ctx)
                path = str(ctx.artifacts.path(key))
                inputs[path] = key
                refs.append({"audio": path, "text": r["text"] or said})
            wav = str(ctx.tmp / f"speech-{n}.wav")
            item = {"text": a["text"], "lang": a.get("lang") or "zh", "seed": int(a.get("seed") or 0),
                    "voice": {"refs": refs}, "direction": dict(a.get("direction") or {}), "out": wav}
            target = {"clip": cid, "track": a.get("track"), "start_s": a.get("start_s"), "fit_s": a.get("fit_s"),
                      "payload": {"text": item["text"], "lang": item["lang"],
                                  "voice": {"refs": [{"audio": inputs[x["audio"]], "text": x["text"]} for x in refs]},
                                  "direction": item["direction"]}}
            out.append(Prepared(item=item, inputs=inputs, outputs={"audio": wav}, target=target))
        return out

    def _new_clip(self, store, pid, prepared, takes, status):
        tg = prepared.target
        tid = find_track(store, pid, tg.get("track"), "dialogue", "Speech")
        name = tg["payload"]["text"].strip().splitlines()[0][:40]
        start = float(tg["start_s"]) if tg.get("start_s") is not None else None
        _, c = store.add_clip(pid, tid, takes, name=name, kind="speech", payload=tg["payload"], start_s=start, status=status)
        return c.id

    def _overrun(self, store, pid, cid, key, fit_s):
        with store.lock:
            c = store.load(pid).clip(cid)
            checks = dict(c.checks)
            dur = store.take_dur(key)
            over = round(dur - float(fit_s), 3) if fit_s and dur is not None else 0.0
            if over > 0:
                checks["overrun_s"] = over
            elif "overrun_s" not in checks:
                return
            else:
                checks.pop("overrun_s")
            store.change_clip(pid, cid, checks=checks)

    def apply(self, store, pid, step, prepared, keys):
        key = keys["audio"]
        cid = prepared.target.get("clip")
        if cid:
            store.add_take(pid, cid, key, choose=True)
            mark(store, pid, cid, "ok")
        else:
            cid = self._new_clip(store, pid, prepared, [key], "ok")
        self._overrun(store, pid, cid, key, prepared.target.get("fit_s"))
        return [cid]

    def fail(self, store, pid, step, prepared, sentence):
        cid = prepared.target.get("clip")
        if not cid:
            cid = self._new_clip(store, pid, prepared, [], "failed")
        mark(store, pid, cid, "failed", sentence)
        return [cid]


# ---------------- music/1 and sfx/1: a new clip from a description
def written_in(text) -> str:
    """The language a description is written in, as an operation's `languages` names it: by its script (kana: ja,
    hangul: ko, other Han characters: zh); else en."""
    s = str(text or "")
    if re.search(r"[぀-ヿ]", s):
        return "ja"
    if re.search(r"[가-힯]", s):
        return "ko"
    if re.search(r"[一-鿿㐀-䶿]", s):
        return "zh"
    return "en"


class Describe(AudioOut, Binding):
    """Audio from a description: a new clip of `kind` on the named track (an id or a name; made when missing) or on a
    new track of track_kind, at args.start_s (default: after the track's last clip). With a clip of this kind, a new
    take on it instead, its payload supplying what the args leave out."""

    kind = track_kind = track_name = ""
    FIELDS = ("prompt",)

    def _spec(self, step, project):
        a = dict(_args(step))
        cid = step.get("clip")
        if isinstance(cid, str) and project is not None and cid in project.clips:
            payload = project.clips[cid].payload or {}
            for k in self.FIELDS:
                if a.get(k) is None and payload.get(k) is not None:
                    a[k] = payload[k]
        return a

    def _check(self, a):
        if not isinstance(a.get("prompt"), str) or not a["prompt"].strip():
            raise StepError(f"Describe the {self.what} to make.")
        if a.get("dur_s") is None:
            raise StepError(f"Say how long the {self.what} should be, in seconds.")
        _number(a["dur_s"], "A length", positive=True, maximum=MAX_DUR_S)
        if a.get("start_s") is not None:
            _number(a["start_s"], "A start time")

    def static(self, step):
        a = _args(step)
        if a.get("dur_s") is not None:
            _number(a["dur_s"], "A length", positive=True, maximum=MAX_DUR_S)
        if a.get("start_s") is not None:
            _number(a["start_s"], "A start time")

    def validate(self, step, project, artifacts):
        cid = step.get("clip")
        if cid is not None and cid not in project.clips:
            raise StepError(f"This project has no clip {cid}.")
        self._check(self._spec(step, project))

    def item(self, a):
        return {"prompt": a["prompt"].strip(), "dur_s": float(a["dur_s"]), "seed": int(a.get("seed") or 0)}

    def needs(self, step, project=None):
        """The language the description is written in (and the lyrics, for music): a model that reads only English is
        not given a description in Chinese, where it would make something unrelated."""
        try:
            a = self._spec(step, project)
        except Exception:  # a clip that is gone is reported by validate
            a = _args(step)
        langs = [written_in(a.get(k)) for k in self.FIELDS if isinstance(a.get(k), str) and a[k].strip()]
        length = a.get("dur_s")
        sized = [select.length_need(length)] if isinstance(length, (int, float)) and not isinstance(length, bool) and length > 0 else []
        return [f"lang:{x}" for x in dict.fromkeys(langs)] + sized

    def prepare(self, step, project, ctx):
        a = self._spec(step, project)
        wav = str(ctx.tmp / f"{self.name}.wav")
        item = {**self.item(a), "out": wav}
        payload = {k: item.get(k) for k in self.FIELDS}
        return [Prepared(item=item, outputs={"audio": wav},
                         target={"clip": step.get("clip"), "track": a.get("track"), "start_s": a.get("start_s"), "payload": payload})]

    def _new_clip(self, store, pid, prepared, takes, status):
        tg = prepared.target
        tid = find_track(store, pid, tg.get("track"), self.track_kind, self.track_name)
        start = float(tg["start_s"]) if tg.get("start_s") is not None else None
        _, c = store.add_clip(pid, tid, takes, name=tg["payload"]["prompt"].splitlines()[0][:40], kind=self.kind,
                              payload=tg["payload"], start_s=start, status=status)
        return c.id

    def apply(self, store, pid, step, prepared, keys):
        cid = prepared.target.get("clip")
        if cid:
            store.add_take(pid, cid, keys["audio"], choose=True)
            mark(store, pid, cid, "ok")
            return [cid]
        return [self._new_clip(store, pid, prepared, [keys["audio"]], "ok")]

    def fail(self, store, pid, step, prepared, sentence):
        cid = prepared.target.get("clip") or self._new_clip(store, pid, prepared, [], "failed")
        mark(store, pid, cid, "failed", sentence)
        return [cid]


class Music(Describe):
    """args: prompt, lyrics?, dur_s, seed?, start_s?, track?"""

    op, what = "music/1", "music"
    kind, track_kind, track_name = "music", "music", "Music"
    FIELDS = ("prompt", "lyrics")

    def item(self, a):
        lyrics = a.get("lyrics")
        return {**super().item(a), "lyrics": lyrics if isinstance(lyrics, str) and lyrics.strip() else None}


class Sfx(Describe):
    """args: prompt, dur_s, seed?, start_s?, track?"""

    op, what = "sfx/1", "sound"
    kind, track_kind, track_name = "effect", "effects", "Effects"


BINDINGS = {b.op: b for b in (Separate(), Enhance(), EditSpeech(), Transcribe(), Translate(), Speak(), ConvertVoice(), Music(), Sfx())}


def binding_for(op):
    """The binding of an operation given as "separate/1" or "separate"; None when there is none."""
    if not isinstance(op, str):
        return None
    if op in BINDINGS:
        return BINDINGS[op]
    return next((b for b in BINDINGS.values() if b.name == op), None)
