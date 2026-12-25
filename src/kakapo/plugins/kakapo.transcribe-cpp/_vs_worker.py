# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Zile Xiao
"""The Kakapo worker shim: protocol v1 for a plugin's worker, in one file, standard library only.

Copy this file next to your worker (or import it) and write two methods:

    from _vs_worker import Worker, Cancelled

    class Mine(Worker):
        def load(self, weights, cache, tmp, options, progress): ...   # returns a settings dict
        def run_item(self, op, item, options, progress): ...          # returns the result item; may raise

    if __name__ == "__main__":
        Mine().serve()

What the worker is (`plugin` "<id>@<version>", `variant`, `ops`) need not be written: the shim takes each from, in
order, a class attribute the author set (it always wins), the variables VS_PLUGIN, VS_VARIANT and VS_OPS (comma
separated) that the studio and the conformance kit set when they start a worker, the plugin.toml beside the worker's
file (the variant: the first whose platforms fit this computer, else the first; Python 3.11+ reads it whole, an older
one the few plain keys it needs), and last the defaults below.

Optionally, a third method takes several items at once, for a model that is faster on a batch:

        def run_items(self, op, items, options, progress): ...        # returns one result (or exception) per item

The shim does the rest of the protocol (docs/design/CONTRACTS.md section 1):

- Replies go to a duplicate of the original stdout; once `serve()` starts, everything else printed (by Python, C code
  or progress bars) goes to stderr. Import heavy libraries inside `load`, so `describe` is quick and nothing they print
  at import time reaches the protocol stream.
- `describe` is answered at once, also while a run is working, and never loads the model. `run` before `load`
  answers `invalid`.
- `progress(text=...)` sends visible output as it is generated (a chat answer's prose the host asked for): a progress
  notification with `text`, the run's current `frac` and the item's index. Any thread may call it; it never raises.
- A reader thread takes `cancel` while a run is working. The author sees it as `Cancelled`, raised from `progress(...)`
  (or checked with `self.cancelled()`); with `interrupt_on_cancel` (the default) it is also raised in the main thread
  between two Python statements, as SIGINT does for the legacy workers. SIGINT still cancels too. No signal is needed,
  so a Windows worker is possible.
- Each item answers on its own: an exception fails that item (`failed`, or the code of a `WorkerError`), not the run.
- `run_items`, when the worker has it, is handed the run's items in chunks of the op's `batch` in plugin.toml (beside
  the worker's file; `batch_size` says it, 1 when it cannot be read); an op whose batch is 1 still goes to `run_item`
  when the worker has one. It returns a list with one entry per item, in order: a result, or an exception for an item
  that failed. What it raises fails every item of the chunk, except a cancel and an out-of-memory error, which stop the
  run as above. Items lacking a required field fail before the chunk is handed over. Each item's result is still sent
  as it is known, with its index, once the chunk is done; `progress` covers the chunk.
  An out-of-memory error stops the run with `out_of_memory` (the host restarts the worker and retries once), and a
  cancel stops it with `cancelled`; both carry the items finished so far in `error.data.items`.
- A direction control the item carries and the result's `lowering` does not mention is added to `lowering.dropped`,
  so an unsupported control is never an error (speak/1, design_voice/1).
- An embed_speaker/1 vector or a score_quality/1 score may be returned as numpy values: the shim makes them plain numbers and
  fills in `dim`; a number that is not finite fails the item.
- Memory figures go in every load and run result: MLX or torch counters when the worker has already imported them
  (the shim never imports them), else the process's own size.
- `shutdown` answers and exits; so does a closed stdin.

- A failure that is not a WorkerError says where it happened: "This item failed: KeyError 'language' at worker.py:29."
- TQDM_DISABLE=1 is set (unless it is set already), so progress bars stay out of the log.
- `describe` also says which shim this is (`shim`, SHIM_VERSION).

Helpers every worker gets (methods of Worker, for `load` and `run_item`). The shim imports only the standard library
when it is loaded; a helper imports numpy, soundfile or scipy the first time it needs one, with the cancel interrupt
held off (a cancel landing inside a first import would leave the library half-imported), and works without them where
it says so:

- `path(ref)`: a file:// URI or a path -> a path. `audio_facts(file, uri)`: what a result says about a WAV file.
  `torch_device()`: the device the studio runs its own PyTorch steps on (imports torch).
- `read_audio(item, key="audio", *, sr=None, mono=True, cut=True, shortest_s=None, silent_ok=True) -> (samples, sr)`:
  the item's recording as float32 samples. soundfile reads it when it is installed (sf.read, dtype float32, always
  2-D), else a reader of WAV files here (PCM 8/16/24/32-bit, float 32/64-bit); without numpy the samples are a list of
  floats (a list of frames, each a list of channel values, when mono=False). mono: the channels' mean. sr: resampled to
  it (scipy's resample_poly when scipy is installed, else linear interpolation). cut: only the item's start..end
  (seconds), cut after resampling. Fails the item (`invalid`) with the contracts' sentences when the item has no
  recording, the file is not there, it cannot be read ({"type"}), it is shorter than shortest_s
  ({"reason": "too_short", "dur"}), or, with silent_ok=False, it is silent: no sample (of the part) reaches SILENT
  (1e-4 of full scale, -80 dBFS) ({"reason": "silent", "dur"}). `input_path(item, key="audio")`: the first half alone,
  the checked plain path, for a model that reads the file itself.
- `write_audio(item, samples, sr, key="out", *, subtype="PCM_16") -> facts`: the samples to the item's output as a WAV
  file (soundfile when installed, else a writer here: PCM_16, PCM_24, PCM_32 or FLOAT), written to "<out>.part" and
  renamed when complete, removed when it fails or is cancelled; returns the result's `audio` facts.
  `with self.output(item, key="out") as part:` is the same for a model that writes the file itself (to `part`, a path;
  pass format="WAV" to a writer that goes by the extension); `part.facts` after the block. A key may be a tuple to
  reach into the item, e.g. ("out", "speech") for a separate/1 stem.
- `weights_dir(name="main")`: the folder (or file) the host passed for that weight, or a failure that says to set the
  model up under Models. `self.tmp`: the run's temporary folder, always one that exists. `free_memory()`: Python's
  garbage and the MLX / PyTorch caches of what is already imported. `preload = ("soundfile", ...)`: modules imported
  before `load`, with the cancel interrupt held off.
"""
from __future__ import annotations

import contextlib
import gc
import json
import math
import os
import queue
import signal
import struct
import sys
import tempfile
import threading
import time
import traceback
import wave
from urllib.parse import unquote, urlparse

PROTOCOL = 1
SHIM_VERSION = 6  # this file's version; 1 was the shim before it said so; 3: read_audio(silent_ok=False); 4: progress(text=); 5: progress.units(); 6: Windows stdin and C++ libraries
SILENT = 1e-4  # read_audio(silent_ok=False): a part none of whose samples reaches this (of full scale, -80 dBFS) is silent
CODES = ("cancelled", "out_of_memory", "invalid", "unsupported", "failed")
# how a failed allocation reads in MLX, PyTorch (CUDA, MPS) and C libraries
OOM_WORDS = ("out of memory", "unable to allocate", "insufficient memory", "failed to allocate", "cannot allocate memory")
# the fields an item of each operation must have before the author sees it (the full schemas are in kakapo/ops/)
REQUIRED = {"speak/1": ("key", "text", "lang", "out"), "separate/1": ("key", "audio", "stems", "out"),
            "embed_speaker/1": ("key", "audio"), "score_quality/1": ("key", "audio"), "design_voice/1": ("key", "description", "text", "lang", "out"),
            "transcribe/1": ("key", "audio"), "emotion/1": ("key", "audio"), "diarize/1": ("key", "audio"),
            "edit_speech/1": ("key", "audio", "text", "out"), "chat/1": ("key", "prompt")}
_EOF = object()


class Cancelled(BaseException):
    """The host cancelled the request being worked on. A BaseException, so `except Exception` in model code lets it by."""


class WorkerError(Exception):
    """Raise this from `load` or `run_item` to answer with a given code (see CODES) and a plain sentence a user can read."""

    def __init__(self, code: str, message: str, data: dict | None = None):
        super().__init__(message)
        self.code = code if code in CODES else "failed"
        self.message = message
        self.data = data or {}


def path(ref: str) -> str:
    """A file:// URI or a plain path -> a plain path."""
    if isinstance(ref, str) and ref.startswith("file://"):
        return unquote(urlparse(ref).path)
    return ref


def audio_facts(file: str, uri: str | None = None) -> dict:
    """What a result says about a WAV file: {"uri", "sample_rate", "channels", "dur"}. Python's wave module reads only
    PCM; a float or extensible WAV is read from its header here."""
    try:
        with wave.open(path(file), "rb") as w:
            sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
    except wave.Error:
        fmt, start, size = _wav_layout(path(file))
        sr, ch, n = fmt["rate"], fmt["channels"], size // fmt["block"]
    return {"uri": uri or file, "sample_rate": sr, "channels": ch, "dur": round(n / sr, 4)}


# ----- WAV files without soundfile
_FLOAT_TAG, _PCM_TAG, _EXTENSIBLE = 3, 1, 0xFFFE
_WRITE = {"PCM_16": (_PCM_TAG, 16), "PCM_24": (_PCM_TAG, 24), "PCM_32": (_PCM_TAG, 32), "FLOAT": (_FLOAT_TAG, 32)}


def _wav_layout(file: str):
    """({"tag", "channels", "rate", "bits", "block"}, where the samples start, how many bytes they take) of a RIFF WAV.
    ValueError when it is not one this reader knows."""
    with open(file, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("not a RIFF WAV file")
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                raise ValueError("a WAV file with no data")
            cid, size = h[:4], struct.unpack("<I", h[4:])[0]
            if cid == b"fmt ":
                body = f.read(size)
                tag, ch, rate, _, block, bits = struct.unpack("<HHIIHH", body[:16])
                if tag == _EXTENSIBLE and len(body) >= 26:
                    tag = struct.unpack("<H", body[24:26])[0]  # the first two bytes of the sub-format GUID
                fmt = {"tag": tag, "channels": ch, "rate": rate, "bits": bits, "block": block}
                f.seek(size % 2, 1)
            elif cid == b"data":
                if fmt is None:
                    raise ValueError("a WAV file whose data comes before its format")
                if (fmt["tag"], fmt["bits"]) not in ((_PCM_TAG, 8), (_PCM_TAG, 16), (_PCM_TAG, 24), (_PCM_TAG, 32), (_FLOAT_TAG, 32), (_FLOAT_TAG, 64)):
                    raise ValueError(f"WAV samples of format {fmt['tag']} with {fmt['bits']} bits")
                start = f.tell()
                left = os.fstat(f.fileno()).st_size - start
                return fmt, start, min(size, left) // fmt["block"] * fmt["block"]
            else:
                f.seek(size + size % 2, 1)


def _read_wav(file: str, np=None):
    """(samples, rate) of a WAV file as soundfile gives them with dtype float32 and always_2d: frames x channels, PCM
    scaled to -1..1. numpy: an array; None: a list of frames, each a list of floats."""
    fmt, start, size = _wav_layout(file)
    with open(file, "rb") as f:
        f.seek(start)
        raw = f.read(size)
    tag, bits, ch = fmt["tag"], fmt["bits"], fmt["channels"]
    if np is not None:
        if bits == 24:
            b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
            v = (b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) << 8 >> 8  # sign from the top byte
            y = v.astype(np.float32) / 2.0**23
        elif tag == _FLOAT_TAG:
            y = np.frombuffer(raw, "<f4" if bits == 32 else "<f8").astype(np.float32)
        elif bits == 8:
            y = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            y = np.frombuffer(raw, "<i2" if bits == 16 else "<i4").astype(np.float32) / (2.0 ** (bits - 1))
        return y.reshape(-1, ch), fmt["rate"]
    if bits == 24:
        flat = [int.from_bytes(raw[i:i + 3], "little", signed=True) / 2.0**23 for i in range(0, len(raw), 3)]
    elif bits == 8:
        flat = [(b - 128) / 128.0 for b in raw]
    else:
        code = {(_FLOAT_TAG, 32): "f", (_FLOAT_TAG, 64): "d", (_PCM_TAG, 16): "h", (_PCM_TAG, 32): "i"}[(tag, bits)]
        flat = list(struct.unpack(f"<{len(raw) // (bits // 8)}{code}", raw))
        if tag == _PCM_TAG:
            flat = [x / 2.0 ** (bits - 1) for x in flat]
        else:
            flat = [struct.unpack("<f", struct.pack("<f", x))[0] for x in flat] if bits == 64 else flat  # as float32
    return [flat[i:i + ch] for i in range(0, len(flat), ch)], fmt["rate"]


def _write_wav(file: str, frames, sr: int, subtype: str = "PCM_16"):
    """Samples (a list of floats, or of frames each a list of channel values) -> a WAV file, clipped to -1..1."""
    if subtype not in _WRITE:
        raise ValueError(f"this writer knows {', '.join(_WRITE)}, not {subtype}")
    tag, bits = _WRITE[subtype]
    frames = [f if isinstance(f, (list, tuple)) else [f] for f in frames]
    ch = len(frames[0]) if frames else 1
    out = bytearray()
    top = 2 ** (bits - 1)
    for frame in frames:
        for x in frame:
            x = min(1.0, max(-1.0, float(x)))
            if tag == _FLOAT_TAG:
                out += struct.pack("<f", x)
            else:
                out += max(-top, min(top - 1, int(round(x * top)))).to_bytes(bits // 8, "little", signed=True)
    block = ch * bits // 8
    fmt = struct.pack("<HHIIHH", tag, ch, int(sr), int(sr) * block, block, bits)
    with open(file, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt) + 8 + len(out) + len(out) % 2) + b"WAVE")
        f.write(b"fmt " + struct.pack("<I", len(fmt)) + fmt)
        f.write(b"data" + struct.pack("<I", len(out)) + bytes(out) + (b"\0" if len(out) % 2 else b""))


def _mean_channels(y, np=None):
    if np is not None:
        return y.mean(axis=1)
    return [sum(f) / len(f) for f in y]


def _peak(y, np=None) -> float:
    """The largest magnitude among the samples (an array, a list of floats or a list of frames); 0.0 when there are none."""
    if np is not None and hasattr(y, "size"):
        return float(np.abs(y).max()) if y.size else 0.0
    return max((abs(v) for f in y for v in (f if isinstance(f, (list, tuple)) else (f,))), default=0.0)


def _linear(y, rate: int, sr: int, np=None):
    """Resampled by linear interpolation: for a worker without scipy."""
    n = len(y)
    m = int(round(n * sr / rate))
    if np is not None:
        t = np.arange(m, dtype=np.float64) * (rate / sr)
        if y.ndim == 1:
            return np.interp(t, np.arange(n), y).astype(np.float32)
        return np.stack([np.interp(t, np.arange(n), y[:, c]) for c in range(y.shape[1])], axis=1).astype(np.float32)
    out = []
    for i in range(m):
        t = i * rate / sr
        a = min(int(t), n - 1)
        b = min(a + 1, n - 1)
        w = t - a
        if isinstance(y[a], list):
            out.append([y[a][c] * (1 - w) + y[b][c] * w for c in range(len(y[a]))])
        else:
            out.append(y[a] * (1 - w) + y[b] * w)
    return out


# ----- who the worker is
def this_platform() -> str:
    """This computer as a variant's platforms name it: darwin-arm64, linux-x86_64, linux-aarch64, windows-x86_64, ..."""
    import platform
    import sysconfig

    system = {"darwin": "darwin", "linux": "linux", "win32": "windows"}.get(sys.platform, sys.platform)
    machine = platform.machine().lower()
    if system == "windows":  # what this Python is built for: Windows on ARM runs x86_64 programs, and names its own chip
        machine = sysconfig.get_platform().removeprefix("win-")
    if machine in ("arm64", "aarch64"):
        machine = "arm64" if system == "darwin" else "aarch64"
    elif machine in ("amd64", "x64"):  # what Windows calls x86_64
        machine = "x86_64"
    return f"{system}-{machine}"


# where a variant that does not list its platforms runs (the manifest's rule): by its backend; others anywhere
BACKEND_PLATFORMS = {"mlx": ["darwin-arm64"], "cuda": ["linux-x86_64", "windows-x86_64"]}


def _plain_toml(text: str) -> dict:
    """The few keys identity needs, for a Python without tomllib: [plugin] id and version, each [[variant]]'s name,
    backend and platforms, each [[op]]'s contract (and [variant_defaults]'s), written as a plain string or a one-line
    array of strings."""
    data, cur = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[["):
            name = line[2:line.find("]]")].strip()
            cur = {} if name in ("variant", "op") else None
            if cur is not None:
                data.setdefault(name, []).append(cur)
            continue
        if line.startswith("["):
            name = line[1:line.find("]")].strip()
            cur = data.setdefault(name, {}) if name in ("plugin", "variant_defaults") else None
            continue
        if cur is None or "=" not in line:
            continue
        key, value = (s.strip() for s in line.split("=", 1))
        if key not in ("id", "version", "name", "backend", "platforms", "contract"):
            continue
        for end in range(len(value), 0, -1):  # the value without a comment after it
            try:
                cur[key] = json.loads(value[:end])
                break
            except ValueError:
                continue
    return data


def read_toml(path) -> dict:
    """Read a manifest or family table with the interpreter's available TOML parser."""
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


def manifest_identity(folder: str, platform: str | None = None) -> dict:
    """{"plugin", "variant", "ops"} as far as `folder`/plugin.toml says them ({} when there is none): the plugin as
    "<id>@<version>", the first variant whose platforms fit `platform` (default this computer; else the first variant),
    the [[op]] contracts."""
    path = os.path.join(folder, "plugin.toml")
    try:
        try:
            data = read_toml(path)
        except ImportError:
            # An isolated worker may lack both parsers. Identity needs only a few fields.
            with open(path, encoding="utf-8", errors="replace") as f:
                data = _plain_toml(f.read())
    except (OSError, ValueError):
        return {}
    out = {}
    p = data.get("plugin") if isinstance(data.get("plugin"), dict) else {}
    if isinstance(p.get("id"), str) and isinstance(p.get("version"), str):
        out["plugin"] = f"{p['id']}@{p['version']}"
    here = platform or this_platform()
    base = data.get("variant_defaults") if isinstance(data.get("variant_defaults"), dict) else {}
    for v in data.get("variant") or []:
        v = {**base, **v} if isinstance(v, dict) else {}
        name = v.get("name") or v.get("backend")
        fits = v.get("platforms", BACKEND_PLATFORMS.get(v.get("backend"), []))
        if isinstance(name, str):
            out.setdefault("variant", name)  # none fits this computer: the first is still the plugin's own name
            if isinstance(fits, list) and (not fits or here in fits):
                out["variant"] = name
                break
    ops = [o["contract"] for o in data.get("op") or [] if isinstance(o, dict) and isinstance(o.get("contract"), str)]
    if ops:
        out["ops"] = ops
    return out


def _where(ex: BaseException, folder: str | None) -> str:
    """Where an exception was raised, as "worker.py:29": the deepest line in the plugin's folder, else the deepest line
    outside this file; "" when there is no traceback."""
    frames = traceback.extract_tb(ex.__traceback__) if ex.__traceback__ is not None else []
    me = os.path.abspath(__file__)
    mine = [f for f in frames if not f.filename.startswith("<") and os.path.abspath(f.filename) != me]
    inside = [f for f in mine if folder and os.path.abspath(f.filename).startswith(os.path.join(folder, ""))]
    f = (inside or mine or [None])[-1]
    if f is None:
        return ""
    name = os.path.relpath(os.path.abspath(f.filename), folder) if inside else os.path.basename(f.filename)
    return f"{name}:{f.lineno}"


def _located(ex: BaseException, prefix: str, folder: str | None) -> str:
    """A failure that is not a WorkerError, said with its type and place: "<prefix>KeyError 'language' at worker.py:29."."""
    text = " ".join(str(ex).split())
    if len(text) > 240:
        text = text[:237] + "..."
    where = _where(ex, folder)
    said = f"{prefix}{type(ex).__name__}{' ' + text if text else ''}{' at ' + where if where else ''}"
    return said if said.endswith((".", "!", "?")) else said + "."


def torch_device(mps_fallback: bool = True) -> str:
    """The device for a PyTorch model, as the studio picks it for its own PyTorch steps (kakapo.config.device):
    KAKAPO_DEVICE when it is set, else the Apple GPU, else CUDA, else the CPU. With mps_fallback the few operations
    the Apple GPU lacks run on the CPU instead of failing (PYTORCH_ENABLE_MPS_FALLBACK=1, unless it is set already):
    PyTorch reads it when it is imported, so call this before your code imports torch. Imports torch; call it in `load`."""
    if mps_fallback:
        os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    forced = os.environ.get("KAKAPO_DEVICE")
    if forced:
        return forced
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def manifest_batches(folder: str) -> dict:
    """{op: batch} of the [[op]] tables of `folder`/plugin.toml (`batch = 4` or `batch = {max = 4}`); {} when there is
    none or it cannot be read."""
    try:
        ops = read_toml(os.path.join(folder, "plugin.toml")).get("op") or []
    except (OSError, ImportError, ValueError):
        return {}
    out = {}
    for o in ops if isinstance(ops, list) else []:
        b = o.get("batch", 1) if isinstance(o, dict) else 1
        b = b.get("max", 1) if isinstance(b, dict) else b
        if isinstance(o, dict) and isinstance(o.get("contract"), str) and isinstance(b, int) and not isinstance(b, bool) and b >= 1:
            out[o["contract"]] = b
    return out


def is_out_of_memory(ex: BaseException) -> bool:
    if isinstance(ex, MemoryError) or "outofmemory" in type(ex).__name__.lower():
        return True
    text = str(ex).lower()
    return any(w in text for w in OOM_WORDS)


def memory() -> dict:
    """{"live_mb", "peak_mb"} as well as can be told, from counters of libraries already imported, never importing one."""
    out = {}
    mx = sys.modules.get("mlx.core")
    if mx is not None:
        try:
            get = getattr(mx, "get_active_memory", None) or mx.metal.get_active_memory
            peak = getattr(mx, "get_peak_memory", None) or mx.metal.get_peak_memory
            out = {"live_mb": round(get() / 2**20), "peak_mb": round(peak() / 2**20), "source": "mlx"}
        except Exception:
            out = {}
    torch = sys.modules.get("torch")
    if not out and torch is not None:
        try:
            if torch.cuda.is_available() and torch.cuda.is_initialized():
                out = {"live_mb": round(torch.cuda.memory_allocated() / 2**20), "peak_mb": round(torch.cuda.max_memory_allocated() / 2**20), "source": "torch-cuda"}
            elif getattr(torch, "mps", None) is not None and torch.backends.mps.is_available():
                live = round(torch.mps.current_allocated_memory() / 2**20)
                out = {"live_mb": live, "peak_mb": round(torch.mps.driver_allocated_memory() / 2**20), "source": "torch-mps"}
        except Exception:
            out = {}
    rss = _rss_mb()
    if not out:
        out = {"live_mb": rss[0] if rss[0] is not None else rss[1], "peak_mb": rss[1], "source": "process"}
        out = {k: v for k, v in out.items() if v is not None}
    if rss[1] is not None:
        out["process_peak_mb"] = rss[1]
    return out


def _rss_mb():
    """(current, peak) resident size of this process in MB; either may be None."""
    live = peak = None
    try:
        import resource

        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak = round(r / 2**20) if sys.platform == "darwin" else round(r / 2**10)  # bytes on macOS, KB on Linux
    except Exception:
        pass
    try:
        with open("/proc/self/statm") as f:
            live = round(int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20)
    except Exception:
        pass
    return live, peak


def _sentence(ex: BaseException, prefix: str) -> str:
    text = " ".join(str(ex).split()) or type(ex).__name__
    if len(text) > 240:
        text = text[:237] + "..."
    return f"{prefix}{text}" if text.endswith((".", "!", "?")) else f"{prefix}{text}."


IDENTITY = {"plugin": "VS_PLUGIN", "variant": "VS_VARIANT", "ops": "VS_OPS"}  # what describe says, and its variable


def _get(item, key):
    """item[key], or for a tuple key item[k1][k2]...; None when it is not there."""
    for k in key if isinstance(key, (tuple, list)) else (key,):
        item = item.get(k) if isinstance(item, dict) else None
    return item


def _key_name(key) -> str:
    return ".".join(key) if isinstance(key, (tuple, list)) else str(key)


class _Part(str):
    """The temporary file `output` gives: a path, with the result's `audio` facts once the block is done."""
    facts = None


def report_units(progress, completed, total, unit, stage, *, legacy=None):
    """Report exact stage work, retaining the monotone request fraction for old hosts and two-argument callbacks."""
    if not (type(total) in (float, int) and type(completed) in (float, int) and 0 < total < math.inf
            and 0 <= completed <= total and isinstance(unit, str) and unit):
        return progress(None, stage)
    frac = legacy if legacy is not None else completed / total
    if "units" in getattr(progress, "__dict__", {}):
        return progress.units(frac, stage, completed, total, unit)
    return progress(frac, stage)


class Worker:
    """Subclass, write `load` and `run_item`; then call `serve()`. `plugin`, `variant` and `ops` come from plugin.toml
    (or the host) unless the subclass sets them."""

    # the defaults, when neither the class, the host nor a plugin.toml beside the worker says otherwise
    plugin = "publisher.name@0.0.0"  # <manifest id>@<manifest version>
    variant = "cpu"  # the [[variant]] name in plugin.toml this worker serves
    ops: list = []  # e.g. ["speak/1"]
    interrupt_on_cancel = True  # also raise Cancelled in the main thread when a cancel arrives (as SIGINT did)
    preload: tuple = ()  # modules imported before `load`, with the cancel interrupt held off, e.g. ("soundfile",)

    # ----- what the author writes -----
    def load(self, weights: dict, cache: str, tmp: str, options: dict, progress) -> dict:
        """Load the model. `weights` maps each weight name of the manifest to a folder or file. Returns a settings dict."""
        return {}

    def run_item(self, op: str, item: dict, options: dict, progress) -> dict:
        """Do one item of `op`; write the file(s) the item names; return the result item (`ok` and `key` are filled in)."""
        raise WorkerError("unsupported", f"This plugin does not do {op}.")

    run_items = None  # optional: def run_items(self, op, items, options, progress) -> [result or exception per item]

    def batch_size(self, op: str) -> int:
        """How many items `run_items` is handed at once: the op's `batch` in the plugin.toml beside the file that defines
        this worker's class (or one it derives from), else 1."""
        if self._batches is None:
            folder = self._manifest_folder()
            self._batches = manifest_batches(folder) if folder else {}
        return self._batches.get(op, 1)

    def _manifest_folder(self):
        """The folder of the plugin.toml beside the file that defines this worker's class (or one it derives from)."""
        for cls in type(self).__mro__:
            mod = sys.modules.get(cls.__module__)
            f = getattr(mod, "__file__", None)
            if f and os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(f)), "plugin.toml")):
                return os.path.dirname(os.path.abspath(f))
        return None

    def _code_folder(self):
        """Where the plugin's code is: the manifest's folder, else the folder of the worker's own file."""
        folder = self._manifest_folder()
        if folder:
            return folder
        f = getattr(sys.modules.get(type(self).__module__), "__file__", None)
        return os.path.dirname(os.path.abspath(f)) if f else None

    def _identity(self):
        """Fill in plugin, variant and ops that the class did not set: the host's variables, then plugin.toml."""
        unset = [k for k in IDENTITY if k not in vars(self) and not any(k in vars(c) for c in type(self).__mro__ if c is not Worker)]
        if not unset:
            return
        toml = None
        for k in unset:
            given = os.environ.get(IDENTITY[k], "").strip()
            if given:
                value = [s.strip() for s in given.split(",") if s.strip()] if k == "ops" else given
            else:
                if toml is None:
                    folder = self._manifest_folder()
                    toml = manifest_identity(folder) if folder else {}
                if k not in toml:
                    continue
                value = toml[k]
            setattr(self, k, value)

    # ----- helpers for the author -----
    def cancelled(self) -> bool:
        """True once the host has cancelled the request being worked on."""
        return self._cancel.is_set()

    path = staticmethod(path)
    audio_facts = staticmethod(audio_facts)
    torch_device = staticmethod(torch_device)

    @contextlib.contextmanager
    def held(self):
        """A block the cancel interrupt does not land in (a first import, a file being renamed). A cancel that came
        meanwhile is raised as Cancelled when the block ends, if author code was running."""
        with self._state:
            was, self._in_author = self._in_author, False
        try:
            yield
        finally:
            with self._state:
                self._in_author = was
        if was and self._cancel.is_set():
            raise Cancelled()

    def _imported(self, name):
        """A module imported with the cancel interrupt held off; None when it is not installed."""
        if name in sys.modules:
            return sys.modules[name]
        import importlib

        with self.held():
            try:
                return importlib.import_module(name)
            except ImportError:
                return None

    def input_path(self, item: dict, key="audio") -> str:
        """The plain path of the item's recording (`key`; a tuple reaches into the item), checked to be a file. Fails
        the item (invalid) when the item has none or the file is not there."""
        ref = _get(item, key)
        if not isinstance(ref, str) or not ref:
            raise WorkerError("invalid", f"The item has no {_key_name(key)}.")
        src = path(ref)
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The input audio file does not exist.")
        return src

    def read_audio(self, item: dict, key="audio", *, sr=None, mono=True, cut=True, shortest_s=None, silent_ok=True):
        """(samples, rate) of the item's recording, float32: one channel (the channels' mean) when mono, else frames x
        channels; resampled to `sr` when given (scipy.signal.resample_poly, else linear); only the item's start..end
        when cut. Uses numpy, soundfile and scipy when they are installed; reads WAV without them. silent_ok=False: a
        part with no sample reaching SILENT fails as the contracts say ({"reason": "silent", "dur"}). See the top of
        this file for what each case gives and the failures."""
        src = self.input_path(item, key)
        np, sf = self._imported("numpy"), self._imported("soundfile")
        signal_ = self._imported("scipy.signal") if sr is not None and np is not None else None
        try:
            if sf is not None and np is not None:
                y, rate = sf.read(src, dtype="float32", always_2d=True)
            else:
                y, rate = _read_wav(src, np)
            if mono:
                y = _mean_channels(y, np)
            if sr is not None and rate != sr:
                if signal_ is not None:
                    g = np.gcd(int(rate), int(sr))
                    y = signal_.resample_poly(y, int(sr) // g, int(rate) // g, **({} if mono else {"axis": 0})).astype(np.float32)
                else:
                    y = _linear(y, int(rate), int(sr), np)
                rate = sr
        except Exception as ex:
            raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
        if cut:
            start, end = item.get("start"), item.get("end")
            if not isinstance(start, (int, float, type(None))) or not isinstance(end, (int, float, type(None))) or isinstance(start, bool) or isinstance(end, bool):
                raise WorkerError("invalid", "start and end must be numbers of seconds.")
            start = start or 0.0
            if start or end is not None:
                y = y[int(round(start * rate)):None if end is None else int(round(end * rate))]
        if shortest_s is not None and len(y) / rate < shortest_s:
            raise WorkerError("invalid", "The recording is too short.", {"reason": "too_short", "dur": round(len(y) / rate, 4)})
        if not silent_ok and _peak(y, np) < SILENT:
            raise WorkerError("invalid", "The recording is silent.", {"reason": "silent", "dur": round(len(y) / rate, 4)})
        return y, rate

    @contextlib.contextmanager
    def output(self, item: dict, key="out"):
        """`with self.output(item) as part:` write the item's output file to `part` ("<out>.part"); it is renamed to
        the output when the block ends and removed when the block fails or is cancelled. `part.facts` afterwards: the
        result's `audio` facts. Fails the item when it names no output or its folder does not exist."""
        ref = _get(item, key)
        if not isinstance(ref, str) or not ref:
            raise WorkerError("invalid", f"The item has no {_key_name(key)}.")
        out = path(ref)
        if not os.path.isdir(os.path.dirname(out) or "."):
            raise WorkerError("failed", "The folder this item's audio should go into does not exist.")
        part = _Part(out + ".part")
        try:
            yield part
            os.replace(part, out)
        finally:
            if os.path.exists(part):
                os.remove(part)
        part.facts = audio_facts(out, uri=ref)

    def write_audio(self, item: dict, samples, sr: int, key="out", *, subtype: str = "PCM_16") -> dict:
        """The samples (1-D, or frames x channels) at rate `sr` as the item's output WAV file, written whole under a
        temporary name; the result's `audio` facts. soundfile writes it when installed, else the writer here (PCM_16,
        PCM_24, PCM_32, FLOAT; samples clipped to -1..1)."""
        sf = self._imported("soundfile")
        with self.output(item, key) as part:
            if sf is not None:
                sf.write(part, samples, sr, subtype=subtype, format="WAV")
            else:
                _write_wav(part, samples.tolist() if hasattr(samples, "tolist") else samples, sr, subtype)
        return part.facts

    def weights_dir(self, name: str = "main") -> str:
        """The folder (or file) the host passed for the weight `name` of the manifest; fails when it is not there."""
        got = (self._weights or {}).get(name)
        if not got or not os.path.exists(got):
            raise WorkerError("failed", f"The weights ({name}) of {self.plugin} are not here: set the model up under Models.")
        return got

    @staticmethod
    def free_memory():
        """Let go of what the model no longer holds: Python's garbage, then the caches of MLX and PyTorch when the worker
        has imported them (never importing them)."""
        gc.collect()
        mx = sys.modules.get("mlx.core")
        if mx is not None:
            clear = getattr(mx, "clear_cache", None) or getattr(getattr(mx, "metal", None), "clear_cache", None)
            if clear is not None:
                clear()
        torch = sys.modules.get("torch")
        if torch is not None:
            try:
                if torch.cuda.is_available() and torch.cuda.is_initialized():
                    torch.cuda.empty_cache()
                elif getattr(torch, "mps", None) is not None and torch.backends.mps.is_available():
                    torch.mps.empty_cache()
            except Exception:
                pass

    # ----- the protocol -----
    def __init__(self):
        self._lock = threading.Lock()  # one writer at a time on the reply stream
        self._state = threading.Lock()  # current / pending / in_author
        self._inbox: queue.Queue = queue.Queue()
        self._cancel = threading.Event()
        self._current = None  # id of the request being worked on
        self._pending: set = set()  # ids received and not answered yet (a cancel of one of them counts)
        self._doomed: set = set()  # ids cancelled before they started
        self._in_author = False
        self._loaded = False
        self._load_result = None
        self._out = None
        self._frac = 0.0
        self._batches = None  # {op: batch} of the manifest, read when first needed
        self._weights = None  # load's weights, for weights_dir
        self.tmp = tempfile.gettempdir()  # load's tmp, once it is given
        self._identity()

    def describe(self) -> dict:
        return {"protocols": [PROTOCOL], "plugin": self.plugin, "variant": self.variant, "ops": list(self.ops), "loaded": self._loaded,
                "shim": SHIM_VERSION}

    def serve(self):
        """Answer requests until `shutdown` or stdin closes, then exit the process. Does not return."""
        os.environ.setdefault("TQDM_DISABLE", "1")  # no progress bars in the worker's log
        self._take_stdout()
        if os.name == "nt":  # an environment brings the Microsoft C++ libraries its packages load (msvc-runtime) in its own folder
            os.add_dll_directory(sys.prefix)
        if threading.current_thread() is threading.main_thread():
            try:
                signal.signal(signal.SIGINT, self._on_sigint)
            except (ValueError, OSError):
                pass
        threading.Thread(target=self._read, args=(self._take_stdin(),), name="vs-reader", daemon=True).start()
        code = 0
        while True:
            try:
                msg = self._inbox.get()
                if msg is _EOF or not self._handle(msg):
                    break
            except Cancelled:  # a cancel that landed between requests: nothing is running, nothing to stop
                continue
            except KeyboardInterrupt:
                continue
            except BaseException:  # a bug in the shim itself: say so on stderr and stop
                traceback.print_exc()
                code = 1
                break
        try:
            sys.stderr.flush()
            self._out.flush()
        finally:
            os._exit(code)

    def _take_stdout(self):
        if self._out is not None:
            return
        try:
            sys.stdout.flush()
        except Exception:
            pass
        self._out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
        os.dup2(2, 1)  # anything printed from here on, also by C code, goes to stderr
        sys.stdout = sys.stderr

    def _take_stdin(self):
        """The requests, as a binary file. On Windows it is a duplicate, and the process's own stdin becomes empty: a library
        that looks at stdin as it is loaded (numpy does) would otherwise wait for as long as the reader thread waits there."""
        if os.name != "nt":
            return sys.stdin.buffer
        own = os.fdopen(os.dup(0), "rb")
        empty = os.open(os.devnull, os.O_RDONLY)
        os.dup2(empty, 0)
        os.close(empty)
        return own

    def _say(self, obj: dict):
        line = json.dumps({"v": PROTOCOL, **obj}, ensure_ascii=False, allow_nan=False, default=str)
        with self._lock:
            try:
                self._out.write(line + "\n")
                self._out.flush()
            except (BrokenPipeError, ValueError):  # the host has gone; stdin closing ends the worker
                pass

    def _error(self, rid, code: str, message: str, data: dict | None = None, **extra):
        err = {"code": code, "message": message, **extra}
        if data:
            err["data"] = data
        self._say({"id": rid, "error": err})

    # reader thread: everything on stdin passes through here
    def _read(self, stdin):
        for raw in iter(stdin.readline, b""):
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._error(None, "invalid", "A line from the host could not be read as JSON.")
                continue
            if not isinstance(msg, dict):
                self._error(None, "invalid", "A message from the host was not a JSON object.")
                continue
            rid, method = msg.get("id"), msg.get("method")
            if msg.get("v") != PROTOCOL:
                if rid is not None:
                    self._error(rid, "unsupported", "This worker speaks protocol version 1 only.", {"supported": [PROTOCOL]})
                continue
            if method == "cancel":
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                self._cancel_id(params.get("id"))
                continue
            if rid is None:  # a notification this worker does not know: ignored
                continue
            if not isinstance(rid, int) or isinstance(rid, bool):
                self._error(None, "invalid", "A request's id must be an integer.")
                continue
            if method == "describe":  # answered here, so it is answered while a run is working
                self._say({"id": rid, "result": self.describe()})
                continue
            with self._state:
                self._pending.add(rid)
            if method == "shutdown":  # stop what is running, then answer in turn
                self._cancel_id(self._current)
            self._inbox.put(msg)
        self._cancel_id(self._current)  # the host is gone
        self._inbox.put(_EOF)

    def _cancel_id(self, rid):
        if rid is None or isinstance(rid, bool) or not isinstance(rid, int):
            return
        with self._state:
            if rid == self._current:
                self._cancel.set()
                interrupt = self.interrupt_on_cancel and self._in_author
            elif rid in self._pending:
                self._doomed.add(rid)
                interrupt = False
            else:
                return  # not running: ignored
        if interrupt:
            import _thread

            _thread.interrupt_main()  # lands in _on_sigint in the main thread

    def _on_sigint(self, signum, frame):
        if self._current is None:
            return  # idle: nothing to stop
        self._cancel.set()
        if self._in_author:
            raise Cancelled()

    # main thread
    def _handle(self, msg: dict) -> bool:
        rid, method = msg["id"], msg.get("method")
        params = msg.get("params", {})
        with self._state:
            self._current = rid
            self._cancel.clear()
            if rid in self._doomed:
                self._doomed.discard(rid)
                self._cancel.set()
        try:
            if not isinstance(params, dict):
                self._error(rid, "invalid", "The request's params must be a JSON object.")
            elif method == "shutdown":
                self._say({"id": rid, "result": {}})
                return False
            elif self._cancel.is_set():
                self._error(rid, "cancelled", "stopped", {"items": []} if method == "run" else None)
            elif method == "load":
                self._do_load(rid, params)
            elif method == "run":
                self._do_run(rid, params)
            else:
                self._error(rid, "unsupported", f"This worker does not know the method {method!r}.")
            return True
        finally:
            with self._state:
                self._current = None
                self._pending.discard(rid)
                self._cancel.clear()

    def _progress_for(self, rid, base=0.0, span=1.0, item=None):
        self._frac = base

        last = None

        def progress(frac: float = None, stage: str | None = None, text: str | None = None, *, work=None):
            nonlocal last
            if text:
                # Visible output the item adds as the model writes it (the host asked for it, as chat/1's `prose`).
                # Any thread may send it; it never raises, so a model thread is not interrupted by a cancel here.
                params = {"id": rid, "frac": round(self._frac, 4), "text": str(text)}
                if item is not None:
                    params["item"] = item
                self._say({"method": "progress", "params": params})
                if frac is None and stage is None:
                    return
            if self._cancel.is_set():
                raise Cancelled()
            if frac is not None:
                self._frac = min(1.0, max(self._frac, base + span * min(1.0, max(0.0, float(frac)))))
            if frac is None and not stage:
                return
            params = {"id": rid, "frac": round(self._frac, 4)}
            if stage:
                params["stage"] = str(stage)
            if item is not None:
                params["item"] = item
            if work is not None:
                params["work"] = work
            # Repeated polling for cancellation must not flood the protocol pipe.
            if params != last:
                last = params
                self._say({"method": "progress", "params": params})

        def units(frac, stage, completed, total, unit):
            progress(frac, stage, work={"completed": completed, "total": total, "unit": unit})

        progress.units = units
        return progress

    def _author(self, fn, *args):
        """Call author code, with cancel by interrupt allowed only while it runs."""
        with self._state:
            self._in_author = True
        try:
            return fn(*args)
        except KeyboardInterrupt:
            if self._cancel.is_set():
                raise Cancelled() from None
            raise
        finally:
            with self._state:
                self._in_author = False

    def _do_load(self, rid, params):
        if self._loaded:
            self._say({"id": rid, "result": self._load_result})
            return
        weights = params.get("weights") or {}
        options = params.get("options") or {}
        if not isinstance(weights, dict) or not isinstance(options, dict):
            self._error(rid, "invalid", "load needs weights and options as JSON objects.")
            return
        weights = {k: path(v) for k, v in weights.items()}
        cache, tmp = path(params.get("cache") or ""), path(params.get("tmp") or "")
        self._weights = weights
        self.tmp = tmp if tmp and os.path.isdir(tmp) else tempfile.gettempdir()
        progress = self._progress_for(rid)
        t0 = time.time()
        try:
            progress(0.0, "loading the model")
            for name in self.preload or ():
                with self.held():
                    __import__(name)
            if self._cancel.is_set():
                raise Cancelled()
            settings = self._author(self.load, weights, cache, tmp, options, progress)
        except Cancelled:
            self._error(rid, "cancelled", "stopped")
            return
        except WorkerError as ex:
            traceback.print_exc()
            self._error(rid, ex.code, ex.message, ex.data)
            return
        except Exception as ex:
            traceback.print_exc()
            if is_out_of_memory(ex):
                self._error(rid, "out_of_memory", _sentence(ex, "There was not enough memory to load the model: "), {"type": type(ex).__name__}, retryable=True)
            else:
                self._error(rid, "failed", _located(ex, "The model could not be loaded: ", self._code_folder()), {"type": type(ex).__name__})
            return
        self._loaded = True
        self._load_result = {"load_s": round(time.time() - t0, 2), "memory": memory(), "settings": settings if isinstance(settings, dict) else {}}
        progress(1.0, "loaded")
        self._say({"id": rid, "result": self._load_result})

    def _do_run(self, rid, params):
        op, items, options = params.get("op"), params.get("items"), params.get("options") or {}
        if not self._loaded:
            self._error(rid, "invalid", "The model is not loaded yet; send load first.")
            return
        if not isinstance(op, str) or not isinstance(items, list) or not isinstance(options, dict):
            self._error(rid, "invalid", "run needs an op, a list of items and options as a JSON object.")
            return
        if op not in self.ops:
            self._error(rid, "unsupported", f"This plugin does not do {op}.")
            return
        if callable(self.run_items):
            size = max(1, int(self.batch_size(op)))
            if size > 1 or type(self).run_item is Worker.run_item:
                self._run_chunks(rid, op, items, options, size)
                return
        t0, done, n = time.time(), [], max(1, len(items))
        for i, item in enumerate(items):
            progress = self._progress_for(rid, i / n, 1 / n, i)
            key = item.get("key") if isinstance(item, dict) else None
            try:
                if self._cancel.is_set():
                    raise Cancelled()
                missing = [k for k in REQUIRED.get(op, ("key",)) if not isinstance(item, dict) or item.get(k) in (None, "")]
                if missing:
                    raise WorkerError("invalid", f"The item has no {', '.join(missing)}.")
                res = self._author(self.run_item, op, item, options, progress)
                res = self._finish(op, item, res)
            except Cancelled:
                self._error(rid, "cancelled", "stopped", {"items": done})
                return
            except WorkerError as ex:
                if ex.code in ("cancelled", "out_of_memory"):
                    self._error(rid, ex.code, ex.message, {**ex.data, "items": done}, **({"retryable": True} if ex.code == "out_of_memory" else {}))
                    return
                res = {"ok": False, "key": key, "error": {"code": ex.code, "message": ex.message, **({"data": ex.data} if ex.data else {})}}
            except Exception as ex:
                traceback.print_exc()
                if is_out_of_memory(ex):
                    self._error(rid, "out_of_memory", _sentence(ex, "There was not enough memory: "), {"items": done, "type": type(ex).__name__}, retryable=True)
                    return
                res = {"ok": False, "key": key, "error": {"code": "failed", "message": _located(ex, "This item failed: ", self._code_folder()), "data": {"type": type(ex).__name__}}}
            done.append(res)
            self._frac = max(self._frac, (i + 1) / n)
            self._say({"method": "progress", "params": {"id": rid, "frac": round(self._frac, 4), "stage": "item finished", "item": i, "result": res}})
        if self._cancel.is_set():  # the cancel came while the last item was being finished: the run still answers it
            self._error(rid, "cancelled", "stopped", {"items": done})
            return
        self._say({"id": rid, "result": {"secs": round(time.time() - t0, 2), "memory": memory(), "items": done}})

    def _run_chunks(self, rid, op, items, options, size):
        """A run through `run_items`: the items `size` at a time, each answering on its own as in _do_run."""
        t0, done, n = time.time(), [], max(1, len(items))
        for lo in range(0, len(items), size):
            chunk = items[lo:lo + size]
            got = [None] * len(chunk)
            given = []
            for j, item in enumerate(chunk):
                missing = [k for k in REQUIRED.get(op, ("key",)) if not isinstance(item, dict) or item.get(k) in (None, "")]
                if missing:
                    got[j] = WorkerError("invalid", f"The item has no {', '.join(missing)}.")
                else:
                    given.append(j)
            progress = self._progress_for(rid, lo / n, len(chunk) / n)
            try:
                if self._cancel.is_set():
                    raise Cancelled()
                if given:
                    try:
                        answers = self._author(self.run_items, op, [chunk[j] for j in given], options, progress)
                        if not isinstance(answers, (list, tuple)) or len(answers) != len(given):
                            raise WorkerError("failed", "The plugin returned another number of results than it was given items.")
                    except (Cancelled, KeyboardInterrupt):
                        raise
                    except BaseException as ex:  # the chunk failed as a whole: each of its items with it
                        if self._stops_run(ex):
                            raise
                        traceback.print_exc()
                        answers = [ex] * len(given)
                    for j, res in zip(given, answers):
                        got[j] = res
                for j, item in enumerate(chunk):
                    res = self._settle(op, item, got[j])
                    done.append(res)
                    self._frac = max(self._frac, (lo + j + 1) / n)
                    self._say({"method": "progress", "params": {"id": rid, "frac": round(self._frac, 4), "stage": "item finished", "item": lo + j, "result": res}})
            except Cancelled:
                self._error(rid, "cancelled", "stopped", {"items": done})
                return
            except WorkerError as ex:  # cancelled or out_of_memory, said by the plugin
                self._error(rid, ex.code, ex.message, {**ex.data, "items": done}, **({"retryable": True} if ex.code == "out_of_memory" else {}))
                return
            except Exception as ex:  # out of memory
                self._error(rid, "out_of_memory", _sentence(ex, "There was not enough memory: "), {"items": done, "type": type(ex).__name__}, retryable=True)
                return
        if self._cancel.is_set():
            self._error(rid, "cancelled", "stopped", {"items": done})
            return
        self._say({"id": rid, "result": {"secs": round(time.time() - t0, 2), "memory": memory(), "items": done}})

    @staticmethod
    def _stops_run(ex) -> bool:
        """Whether what an item came to stops the whole run: a cancel, or running out of memory."""
        if isinstance(ex, WorkerError):
            return ex.code in ("cancelled", "out_of_memory")
        return isinstance(ex, Cancelled) or (isinstance(ex, Exception) and is_out_of_memory(ex))

    def _settle(self, op, item, res) -> dict:
        """One item's answer from what run_items gave for it: its result finished, or its failure. A cancel or an
        out-of-memory error is raised, to stop the run."""
        key = item.get("key") if isinstance(item, dict) else None
        if isinstance(res, BaseException):
            if isinstance(res, Cancelled):
                raise res
            if self._stops_run(res):
                raise res
            if isinstance(res, WorkerError):
                return {"ok": False, "key": key, "error": {"code": res.code, "message": res.message, **({"data": res.data} if res.data else {})}}
            return {"ok": False, "key": key, "error": {"code": "failed", "message": _located(res, "This item failed: ", self._code_folder()), "data": {"type": type(res).__name__}}}
        try:
            return self._finish(op, item, res)
        except WorkerError as ex:
            return {"ok": False, "key": key, "error": {"code": ex.code, "message": ex.message, **({"data": ex.data} if ex.data else {})}}

    def _finish(self, op, item, res) -> dict:
        if not isinstance(res, dict):
            raise WorkerError("failed", "The plugin returned no result for this item.")
        res = dict(res)
        res.setdefault("ok", True)
        res["key"] = item.get("key")
        if op == "embed_speaker/1" and res["ok"]:
            vec = res.get("vector")
            vec = vec.tolist() if hasattr(vec, "tolist") else vec  # a numpy array, without importing numpy
            try:
                vec = [float(x) for x in vec]
            except (TypeError, ValueError):
                raise WorkerError("failed", "The plugin returned a voiceprint that is not a list of numbers.") from None
            if not vec or not all(math.isfinite(x) for x in vec):
                raise WorkerError("failed", "The plugin returned an empty voiceprint or one with a number that is not finite.")
            res["vector"] = vec
            res.setdefault("dim", len(vec))
        if op == "score_quality/1" and res["ok"]:
            try:
                res["score"] = float(res.get("score"))
            except (TypeError, ValueError):
                raise WorkerError("failed", "The plugin returned no quality score.") from None
            if not math.isfinite(res["score"]):
                raise WorkerError("failed", "The plugin returned a quality score that is not a finite number.")
        if op in ("speak/1", "design_voice/1") and res["ok"]:
            low = dict(res.get("lowering") or {})
            applied, dropped = list(low.get("applied") or []), list(low.get("dropped") or [])
            named = applied + dropped + list((low.get("approximated") or {}).keys())
            direction = item.get("direction") if isinstance(item.get("direction"), dict) else {}
            for k, v in direction.items():
                if v is None or any(n == k or n.startswith(k + ".") for n in named):
                    continue
                dropped.append(k)  # never mentioned by the plugin: it did not use it
            low["applied"], low["dropped"] = applied, dropped
            low.setdefault("approximated", {})
            low.setdefault("native", {})
            res["lowering"] = low
            res.setdefault("flags", [])
        return res


def serve(worker: Worker):
    worker.serve()
