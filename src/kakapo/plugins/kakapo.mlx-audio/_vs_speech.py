"""How a runtime's worker makes the lines of speak/1, the same for every model it runs (docs/design/ADAPTERS.md).

Private to the runtime's worker (worker.py beside this file): the studio and the protocol never see it. It imports
neither MLX nor PyTorch; the runtime hands it its functions (load, lower, speak, release, publish) and a model's
adapter may replace some of them.

    hooks = resolve(adapter_module, defaults, ops=declared, batch=manifest_batch)   # once, when the model loads
    result = line(hooks, model, item, settings, out, progress, path=..., release=..., publish=...)
    results = lines(hooks, model, items, settings, batch, progress, ...)            # several, a batch at a time

A line: lower it once; make every take at its seed (request.seeds, in order); assess each attempt; retry an attempt
marked "retry" alone at the take's seed plus each RETRY_OFFSETS in turn; keep the first take accepted, else (speak/1)
the shortest attempt that ran on (reason "runaway"), else fail with the reason. Temporary files are removed and the
runtime's release() runs on every way out. Only the chosen file is published.
"""
from __future__ import annotations

import inspect
import math
import os
import struct
import traceback
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SpeechRequest:
    text: str                         # the words, for assessing a take: without a model's own cues
    params: dict                      # what the decoder is given, but the seed
    seeds: tuple                      # one per take, in order; at least one


@dataclass(frozen=True)
class TakeResult:
    path: str                         # a temporary WAV the worker named
    seconds: float
    piece_retries: int = 0            # pieces the decoder made again because they ran on (flag retried_runaway)


@dataclass(frozen=True)
class Assessment:
    action: Literal["accept", "retry"]
    reason: str = ""                  # required with "retry", e.g. "runaway"


ACCEPT = Assessment("accept")
HOOKS = ("load_model", "lower", "speak", "speak_together", "assess")
SIGNATURES = {"load_model": 1, "lower": 2, "speak": 5, "speak_together": 6, "assess": 2}  # positional parameters each takes
DURATION_SLACK_S = 0.05               # a take's reported seconds may differ this much from its frames


class Invalid(ValueError):
    """The item cannot be made as given (no text, lowering refused it): the protocol's "invalid"."""


class LineFailed(Exception):
    """No attempt of a line qualified; reason says why ("runaway", "silent", "invalid audio", ...)."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Hooks:
    load_model: object
    lower: object
    speak: object
    speak_together: object            # None: lines are made one at a time
    assess: object
    defaults: dict
    retry_offsets: tuple
    ops: dict
    adapted: tuple                    # the hooks and declarations the adapter supplied


def _check_signature(name, fn, argc, **kwargs):
    """Check the actual call, including keyword-only arguments, before loading the weights."""
    if not callable(fn):
        raise ValueError(f"The adapter's {name} is not a function.")
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return
    try:
        sig.bind(*([None] * argc), **kwargs)
    except TypeError as ex:
        raise ValueError(f"The adapter's {name} cannot be called with {argc} arguments: {ex}") from None


def resolve(adapter, defaults, *, ops=(), batch=1) -> Hooks:
    """The functions a model is run with: the adapter module's where it has them, else the runtime's (`defaults`: a dict
    with load_model, lower and speak, and optionally speak_together and assess). ops: the operations the model's
    manifest declares besides speak/1 and transcribe/1, each needing an adapter handler. batch: the most lines the
    manifest lets share a step. ValueError, one sentence, for a combination that cannot work."""
    got = {k: getattr(adapter, k, None) for k in HOOKS} if adapter is not None else dict.fromkeys(HOOKS)
    for k, f in got.items():
        if f is not None:
            _check_signature(k, f, SIGNATURES[k], **({"ref_dur": None} if k == "lower" else {}))
    together = got["speak_together"] or defaults.get("speak_together")
    if got["speak_together"] is not None and batch <= 1:
        raise ValueError("The adapter makes lines together (speak_together), but the model's manifest lets no batch above one.")
    offsets = tuple(getattr(adapter, "RETRY_OFFSETS", ()) or ())
    if not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in offsets):
        raise ValueError("The adapter's RETRY_OFFSETS must be positive whole numbers.")
    own = dict(getattr(adapter, "DEFAULTS", {}) or {})
    handlers = dict(getattr(adapter, "OPS", {}) or {})
    undeclared = sorted(set(handlers) - set(ops))
    if undeclared:
        raise ValueError(f"The adapter handles {undeclared[0]}, which the model's manifest does not declare.")
    missing = sorted(set(ops) - set(handlers))
    if missing:
        raise ValueError(f"The model's manifest declares {missing[0]}, which nothing handles: its adapter needs a handler in OPS.")
    for op_name, handler in handlers.items():
        _check_signature(op_name, handler, 5)
    return Hooks(load_model=got["load_model"] or defaults["load_model"], lower=got["lower"] or defaults["lower"],
                 speak=got["speak"] or defaults["speak"], speak_together=together if batch > 1 else None,
                 assess=got["assess"] or defaults.get("assess") or (lambda request, result: ACCEPT),
                 defaults=own, retry_offsets=offsets, ops=handlers,
                 adapted=tuple(k for k in HOOKS if got[k] is not None) + tuple(k for k in ("DEFAULTS", "RETRY_OFFSETS", "OPS") if hasattr(adapter, k)))


def settings_of(hooks, *layers) -> dict:
    """The settings a line is lowered with: the adapter's DEFAULTS overridden by each layer of options in turn (load,
    then run), each value of a default's type; without DEFAULTS, the options as they are."""
    if not hooks.defaults:
        out = {}
        for layer in layers:
            out.update(layer or {})
        return out
    out = dict(hooks.defaults)
    for layer in layers:
        out.update({k: type(v)((layer or {})[k]) for k, v in hooks.defaults.items() if k in (layer or {})})
    return out


# ---------------- audio facts, standard library only
def wav_facts(path, *, peak=True):
    """(sample rate, frames, peak or None) of a WAV file of PCM or float samples; None when it cannot be read as one."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            end = os.fstat(f.fileno()).st_size
            fmt = None
            while True:
                ch = f.read(8)
                if len(ch) < 8:
                    return None
                cid, size = ch[:4], struct.unpack("<I", ch[4:])[0]
                if cid == b"fmt ":
                    if size < 16 or f.tell() + size > end:
                        return None
                    raw = f.read(min(size, 40))
                    f.seek(size + (size & 1) - len(raw), 1)
                    tag, channels, rate = struct.unpack("<HHI", raw[:8])
                    bits = struct.unpack("<H", raw[14:16])[0]
                    if tag == 0xFFFE and len(raw) >= 26:  # extensible: the real format is in the sub-format
                        tag = struct.unpack("<H", raw[24:26])[0]
                    fmt = (tag, channels, rate, bits)
                elif cid == b"data":
                    if fmt is None or not fmt[1] or not fmt[3]:
                        return None
                    tag, channels, rate, bits = fmt
                    if not rate or not ((tag == 1 and bits in (8, 16, 24, 32)) or (tag == 3 and bits in (32, 64))):
                        return None
                    frame_bytes = channels * (bits // 8)
                    if size % frame_bytes or f.tell() + size > end:
                        return None
                    frames = size // frame_bytes
                    if not peak:  # duration and validation need only the header and file length
                        return rate, frames, None
                    data = f.read(min(size, 4_000_000))
                    return rate, frames, _peak(data, tag, bits)
                else:
                    f.seek(size + (size & 1), 1)
    except (OSError, struct.error):
        return None


def _peak(data, tag, bits):
    """The largest sample, 0..1, of the bytes read (enough to tell silence); None for a format not known here."""
    try:
        if tag == 1 and bits == 16:
            xs = struct.unpack(f"<{len(data) // 2}h", data[: len(data) // 2 * 2])
            return max((abs(x) for x in xs), default=0) / 32768
        if tag == 3 and bits == 32:
            xs = struct.unpack(f"<{len(data) // 4}f", data[: len(data) // 4 * 4])
            return max((abs(x) for x in xs), default=0.0)
    except struct.error:
        return None
    return None


def valid(result) -> str:
    """"" when a take's file is readable audio that agrees with its seconds, else why not."""
    if not isinstance(result, TakeResult):
        return "the decoder gave no take"
    w = wav_facts(result.path, peak=False)
    if w is None:
        return "the take is not a readable WAV file"
    rate, frames, _ = w
    if frames <= 0:
        return "the take has no audio"
    if not math.isfinite(result.seconds) or result.seconds <= 0:
        return "the decoder reported an invalid duration"
    if abs(frames / rate - float(result.seconds)) > DURATION_SLACK_S:
        return f"the take is {frames / rate:.2f} s long, not the {float(result.seconds):.2f} s the decoder said"
    return ""


def seconds_of(path):
    """A clip's length in seconds, or None: WAV read here, other formats through soundfile when it is there."""
    w = wav_facts(path, peak=False)
    if w is not None:
        return w[1] / w[0]
    try:
        import soundfile

        return soundfile.info(path).duration
    except Exception:  # noqa: BLE001 - a length is a hint to lowering, not needed
        return None


def plain_paths(item, path):
    """The item with its clips as plain paths (they may arrive as file:// URIs): voice.refs and direction.exemplar."""
    item = dict(item)
    voice = dict(item.get("voice") or {})
    voice["refs"] = [dict(r, audio=path(r["audio"])) if isinstance(r, dict) and r.get("audio") else r for r in voice.get("refs") or []]
    item["voice"] = voice
    d = item.get("direction")
    if isinstance(d, dict) and isinstance(d.get("exemplar"), dict) and d["exemplar"].get("audio"):
        item["direction"] = dict(d, exemplar=dict(d["exemplar"], audio=path(d["exemplar"]["audio"])))
    return item


def _remove(paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


# ---------------- one line
def prepare(hooks, item, settings, path):
    """(the item with plain paths, its SpeechRequest, its report): lowered once. ValueError from lowering is the item's."""
    if not str(item.get("text") or "").strip():
        raise Invalid("There is no text to speak.")
    item = plain_paths(item, path)
    refs = (item.get("voice") or {}).get("refs") or []
    ref_dur = seconds_of(refs[0]["audio"]) if refs and isinstance(refs[0], dict) and refs[0].get("audio") else None
    try:
        request, report = hooks.lower(item, settings, ref_dur=ref_dur)
    except Invalid:
        raise
    except (ValueError, TypeError, KeyError) as ex:
        raise Invalid(str(ex)) from None
    if not isinstance(request, SpeechRequest) or not request.seeds:
        raise ValueError("Lowering gave no request with seeds to make.")
    return item, request, report


def line(hooks, model, item, settings, out, progress, *, path, release, publish, request=None, report=None, batched=None):
    """One speak/1 item -> its result {audio, lowering, flags}. request/report: when the item was lowered already
    (lines()); batched: the TakeResult of its first take, made with other lines. release() runs on every way out;
    publish(chosen path, item) -> the audio facts, once, for the chosen take only."""
    made = [batched.path] if batched is not None else []
    try:
        if request is None:
            item, request, report = prepare(hooks, item, settings, path)
        report = dict(report or {})
        flags = list(report.pop("flags", []) or [])
        n = len(request.seeds)
        attempts = []            # (take index, TakeResult, action, reason) in the order made
        chosen, retried, pieces = None, set(), 0
        for k, seed in enumerate(request.seeds):
            def step(frac, stage, k=k):
                progress((k + frac) / n, stage if n == 1 else f"take {k + 1} of {n}: {stage}")

            tries = [seed] + [seed + off for off in hooks.retry_offsets]
            for j, s in enumerate(tries):
                if k == 0 and j == 0 and batched is not None:
                    r = batched
                else:
                    part = f"{out}.take{k}.part.wav" if j == 0 else f"{out}.take{k}.again{j}.part.wav"
                    made.append(part)
                    r = hooks.speak(model, request, s, part, step)
                    if isinstance(r, TakeResult) and r.path != part:
                        raise ValueError("speak must return the assigned output path.")
                why = valid(r)
                if why:  # not audio that can be kept: never accepted, never kept by its length, not made again
                    attempts.append((k, r, "invalid", why))
                    break
                a = hooks.assess(request, r)
                if not isinstance(a, Assessment) or a.action not in ("accept", "retry") or (a.action == "retry" and not a.reason):
                    raise ValueError("The adapter's assess gave no Assessment (accept, or retry with a reason).")
                pieces += int(r.piece_retries or 0)
                attempts.append((k, r, a.action, a.reason))
                if a.action == "accept":
                    chosen = chosen or (k, r)  # the first take accepted; the later ones are made all the same
                    break
                if j + 1 < len(tries):
                    retried.add(a.reason)
        if chosen is None:
            runaway = [(k, r) for k, r, action, reason in attempts if action == "retry" and reason == "runaway"]
            if not runaway:
                last = attempts[-1][3] if attempts else "no take was made"
                raise LineFailed(f"No take of this line could be kept: {last}.", last)
            chosen = min(runaway, key=lambda x: float(x[1].seconds))
        k, r = chosen
        native = report.get("native")
        if isinstance(native, dict) and "seeds" in native:  # the model's own report shows its seeds: say which take was kept
            native = report["native"] = dict(native)
            native["chosen"] = k
            if batched is not None:
                native["batched"] = True
        if pieces:  # pieces made again inside a take ran on
            retried.add("runaway")
        flags += [f"retried_{x}" for x in sorted(retried) if f"retried_{x}" not in flags]
        audio = publish(r.path, item)
        return {"audio": audio, "lowering": report, "flags": flags}
    finally:
        _remove(made)
        release()


def lines(hooks, model, items, settings, batch, progress, *, path, release, publish, stops_run):
    """Several speak/1 items -> one result or exception each, in order. Items of one take that lower cleanly are made
    `batch` at a time with speak_together (when the hooks have it); a last group of one, and the lines of a group that
    failed, are made alone. An exception for which stops_run(ex) is true (a cancel, running out of memory) stops the
    whole run instead."""
    n = max(1, len(items))
    lowered, failures = {}, {}
    for i, it in enumerate(items):
        try:
            lowered[i] = prepare(hooks, it, settings, path)
        except Exception as ex:  # keep the first failure rather than lowering the item twice
            if stops_run(ex):
                raise
            failures[i] = ex
    plain = [i for i, (_, req, _) in lowered.items()  # one take, and a folder to write it in: a line that fails alone
             if len(req.seeds) == 1 and items[i].get("out") and os.path.isdir(os.path.dirname(path(items[i]["out"])) or ".")]
    made = {}
    if hooks.speak_together is not None and batch > 1 and len(plain) > 1:
        for lo in range(0, len(plain), batch):
            group = plain[lo:lo + batch]
            if len(group) < 2:
                break
            outs = [path(items[i]["out"]) + f".batch{lo + j}.part.wav" for j, i in enumerate(group)]

            def step(frac, stage, lo=lo, size=len(group)):
                progress((lo + size * frac) / n, stage)

            try:
                got = hooks.speak_together(model, [lowered[i][1] for i in group], [lowered[i][1].seeds[0] for i in group], outs, batch, step)
                if (not isinstance(got, list) or len(got) != len(group)
                        or any(not isinstance(x, TakeResult) or x.path != p for x, p in zip(got, outs))):
                    raise ValueError("speak_together must give one TakeResult per line, in order.")
            except BaseException as ex:  # the worker shim's Cancelled inherits directly from BaseException
                _remove(outs)
                if not isinstance(ex, Exception) or stops_run(ex):
                    _remove([r.path for r in made.values()])
                    raise
                traceback.print_exc()
                continue  # these lines are made one at a time instead
            finally:
                release()
            made.update(zip(group, got))
    done, results = len(made) / n, []
    try:
        for i, it in enumerate(items):
            b = made.pop(i, None)
            base, span = done, (0.0 if b is not None else 1 / n)
            done += span
            try:
                out = path(it["out"])
                if i in failures:
                    results.append(failures[i])
                    release()
                    continue
                x, req, rep = lowered[i]
                results.append(line(hooks, model, x, settings, out, lambda f, s, base=base, span=span: progress(base + span * f, s),
                                    path=path, release=release, publish=publish, request=req, report=rep, batched=b))
            except Exception as ex:  # noqa: BLE001 - one line's failure is its own result
                if stops_run(ex):
                    raise
                results.append(ex)
        return results
    finally:
        _remove([r.path for r in made.values()])


def op(hooks, name, model, item, settings, out, progress, *, path, release, publish):
    """Another operation of the model (its adapter's OPS handler): (TakeResult, report, flags) -> its result. The
    handler writes out + ".part.wav" and raises to refuse. Cleanup and release() run either way."""
    part = f"{out}.part.wav"
    try:
        item = plain_paths(item, path)
        r, report, flags = hooks.ops[name](model, item, settings, out, progress)
        if isinstance(r, TakeResult) and r.path != part:
            raise ValueError(f"{name} must return the assigned temporary output path.")
        why = valid(r)
        if why:
            raise LineFailed(f"No take could be kept: {why}.", "invalid audio")
        return {"audio": publish(r.path, item), "lowering": report, "flags": list(flags)}
    finally:
        _remove([part])
        release()


__all__ = ["SpeechRequest", "TakeResult", "Assessment", "Hooks", "Invalid", "LineFailed", "resolve", "settings_of", "line", "lines",
           "op", "valid", "wav_facts", "seconds_of", "plain_paths"]
