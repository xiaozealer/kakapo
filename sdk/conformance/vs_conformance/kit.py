"""The checks: run a plugin's worker through the protocol as the studio would, without the studio.

    report = run("/path/to/plugin")      # or: python -m vs_conformance /path/to/plugin
    report.ok, report.findings, print(report.text())
"""
from __future__ import annotations

import array
import copy
import json
import math
import re
import shutil
import struct
import sys
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

from . import manifest_rules as rules
from . import schema
from .host import WorkerProcess, environment, identity_env
from .toml import loads as toml_loads

CODES = ("cancelled", "out_of_memory", "invalid", "unsupported", "failed")
TEXTS = {
    "en": ["Hello. This is a short test.", "The quick brown fox jumps over the lazy dog, and then it rests.", "Is this the third golden line? Yes, it is."],
    "zh": ["你好，这是一句简短的测试。", "今天天气很好，我们一起去公园散步吧。", "这是第三句吗？是的，就是它。"],
}
LONG_TEXT = ("This sentence is long on purpose, so that the run is still working when the kit cancels it. " * 7)[:600]
ORDER = ["manifest", "recipes", "baseline", "shim", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "dropped", "invalid",
         "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"]


# the operations the kit builds requests for (golden, a failing item, a cancel); others get the protocol checks only
GOLDEN_OPS = ("speak/1", "separate/1", "sfx/1", "music/1", "design_voice/1", "edit_speech/1", "transcribe/1", "embed_speaker/1",
              "score_quality/1", "emotion/1", "diarize/1", "chat/1", "enhance/1", "convert_voice/1", "translate/1")
MADE_OPS = ("sfx/1", "music/1")  # audio made from a description: {prompt, dur_s, out} -> audio
HEARD_OPS = ("transcribe/1", "embed_speaker/1", "score_quality/1", "emotion/1", "diarize/1")  # a recording in, words or numbers out
SAME_LENGTH = ("enhance/1", "convert_voice/1")  # a recording in, a file exactly as long out
WRITES = ("speak/1", "separate/1", "sfx/1", "music/1", "design_voice/1", "edit_speech/1", *SAME_LENGTH)  # items name the file(s) to write
# items that hand the worker a recording to read: `audio`, or speak/1's reference clips. Of each one's golden requests
# at least one hands it over as a 32-bit float WAV, as the studio does, whatever tests/golden.json holds
RECORDED = ("speak/1", "separate/1", "edit_speech/1", *HEARD_OPS, *SAME_LENGTH)
PROMPTS = {  # what the golden sfx/1 and music/1 requests ask for, in the op's first language
    "sfx/1": {"en": ["A wooden door creaks open, then slams shut.", "Rain on a tin roof.", "Footsteps on gravel, walking away."],
              "zh": ["木门吱呀一声打开，然后砰地关上。", "雨点打在铁皮屋顶上。", "脚步踩着碎石渐渐走远。"]},
    "music/1": {"en": ["A calm solo piano melody.", "An upbeat acoustic guitar loop.", "A slow ambient synth pad."],
                "zh": ["平静的钢琴独奏旋律。", "轻快的木吉他循环。", "缓慢的氛围合成器铺底。"]},
}
MADE_DUR = {"sfx/1": 2.0, "music/1": 5.0}  # seconds asked for; the long cancel run asks for more
DESCRIPTIONS = {"en": ["A calm, warm voice of a woman in her forties.", "A young man, bright and quick.", "An old storyteller, low and slow."],
                "zh": ["一位四十多岁女性的声音，平静而温暖。", "一个年轻男人，明快利落。", "一位年长的说书人，低沉而缓慢。"]}
REF_TEXT = {"en": "This is the reference clip.", "zh": "这是一段参考录音。"}  # what the kit's reference clip is said to say
EDITS = {  # three edits of REF_TEXT: a word replaced, one said otherwise, one deleted
    "en": [{"kind": "replace", "start": 12, "end": 21, "text": "test"}, {"kind": "emotion", "start": 0, "end": 27, "desc": "warm and calm"},
           {"kind": "delete", "start": 11, "end": 21}],
    "zh": [{"kind": "replace", "start": 4, "end": 6, "text": "测试"}, {"kind": "emotion", "start": 0, "end": 9, "desc": "温暖平静"},
           {"kind": "delete", "start": 2, "end": 4}]}
QUESTIONS = {"en": ["Answer in one word: what colour is the sky on a clear day?", "Name one fruit.", "Say hello."],
             "zh": ["用一个词回答：晴天的天空是什么颜色？", "说出一种水果。", "打个招呼。"]}
ANSWER_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def has_golden(op: str) -> bool:
    return op in GOLDEN_OPS and schema.op_schema(op) is not None


@dataclass
class Check:
    name: str
    ok: bool | None  # None: skipped
    detail: str = ""


@dataclass
class Report:
    plugin_dir: str
    checks: dict = field(default_factory=dict)
    stderr_tail: list = field(default_factory=list)  # the worker's last stderr lines
    stderr_lines: list = field(default_factory=list)  # every stderr line of the worker, in order
    marks: list = field(default_factory=list)  # (stage, where in stderr_lines it began): what the kit was doing when
    failed_in: dict = field(default_factory=dict)  # check -> the index in marks of the stage it first failed in

    def add(self, name: str, ok: bool | None, detail: str = ""):
        if ok is False and self.marks and name not in self.failed_in:
            self.failed_in[name] = len(self.marks) - 1
        old = self.checks.get(name)
        if old is None:
            self.checks[name] = Check(name, ok, detail)
            return
        if ok is False or old.ok is None:
            old.ok = ok if old.ok is not False else False
        if detail and detail not in old.detail:
            old.detail = f"{old.detail}; {detail}" if old.detail else detail

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok is not False for c in self.checks.values())

    @property
    def findings(self) -> list[str]:
        """Names of the checks that failed."""
        return [c.name for c in self.ordered() if c.ok is False]

    def ordered(self) -> list[Check]:
        rank = {n: i for i, n in enumerate(ORDER)}
        return sorted(self.checks.values(), key=lambda c: rank.get(c.name, len(ORDER)))

    def stderr_of(self, name: str) -> list:
        """What the worker wrote on stderr during the stage of the run in which the check `name` first failed."""
        i = self.failed_in.get(name)
        if i is None:
            return []
        end = self.marks[i + 1][1] if i + 1 < len(self.marks) else len(self.stderr_lines)
        return self.stderr_lines[self.marks[i][1]:end]

    def failing_stderr(self) -> tuple:
        """(check, lines): the first failing check, in the report's order, during which the worker wrote on stderr."""
        for name in self.findings:
            lines = self.stderr_of(name)
            if lines:
                return name, lines
        return None, []

    def text(self) -> str:
        lines = [f"Conformance of {self.plugin_dir}"]
        for c in self.ordered():
            mark = "PASS" if c.ok else ("SKIP" if c.ok is None else "FAIL")
            lines.append(f"  {mark}  {c.name}" + (f": {c.detail}" if c.detail else ""))
        lines.append("Result: " + ("conforms" if self.ok else f"{len(self.findings)} finding(s): {', '.join(self.findings)}"))
        name, err = self.failing_stderr() if not self.ok else (None, [])
        if err:
            lines.append(f"What the worker wrote on stderr during the {name} check" + (" (the last 15 lines):" if len(err) > 15 else ":"))
            lines += [f"  | {x}" for x in err[-15:]]
        return "\n".join(lines)

    def to_dict(self) -> dict:
        name, err = self.failing_stderr() if not self.ok else (None, [])
        return {"plugin_dir": self.plugin_dir, "ok": self.ok, "findings": self.findings,
                "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.ordered()],
                **({"stderr": {"check": name, "lines": err[-50:]}} if err else {})}


# ----- the manifest -----

def read_manifest(plugin_dir: Path) -> tuple[dict | None, list[str]]:
    """The manifest with its defaults filled in, and what is wrong with it. It is judged by manifest_rules, the studio's
    own rules (a copy of src/kakapo/runtime/manifest_rules.py), so what passes here is what the studio reads; the
    studio's environments are not known here, so a variant's `env` is taken by any name. Then what the kit itself needs:
    the files the manifest names, a worker of protocol 1."""
    f = plugin_dir / "plugin.toml"
    if not f.is_file():
        return None, ["there is no plugin.toml: write one in the plugin folder (sdk/template has one to start from)"]
    try:
        m = toml_loads(f.read_text(encoding="utf-8"))
    except Exception as ex:
        return None, [f"plugin.toml cannot be read: {ex}"]
    errs = []
    variants = m.get("variant") if isinstance(m.get("variant"), list) else []
    shared = m.get(rules.VARIANT_DEFAULTS) if isinstance(m.get(rules.VARIANT_DEFAULTS), dict) else {}
    # only the studio's own plugins run in one of its environments; they may add a package pinned to a commit's address
    own = any(isinstance(v, dict) and isinstance({**shared, **v}.get("env"), str) for v in variants)
    parsed, problems = rules.check(m, f, envs=None, trusted=own)
    errs += ["plugin.toml: " + str(ex)[len(ex.file) + 2:] for ex in problems]
    if parsed is not None:
        errs += rules.folder_problems(parsed, plugin_dir)
        if parsed.protocol != 1:
            errs.append("[plugin] protocol must be 1 for the kit, which drives workers of protocol 1: leave it out (it is 1)")
    if isinstance(m.get("licence"), dict) and m["licence"].get("verified") is True:
        errs.append("[licence] verified is set by the registry maintainer, never by the plugin: leave it out")
    return rules.expand(m, plugin_dir), errs


RECIPE_GROUPS = ("improve", "add", "translate")
RECIPE_ID = re.compile(r"^[a-z][a-z0-9-]*$")


def read_recipes(plugin_dir: Path, m: dict | None) -> list[str]:
    """What is wrong with the tasks the plugin adds to the studio's menus: the files of its recipes/ folder (having
    none is fine). The shape is checked here; the studio checks the rest (parameters, references between steps) when
    the plugin is added."""
    folder = plugin_dir / "recipes"
    if not folder.is_dir():
        return []
    pid = ((m or {}).get("plugin") or {}).get("id")
    ours = {str(o.get("contract", "")).split("/")[0] for o in (m or {}).get("op", []) if isinstance(o, dict)}
    errs, count = [], 0

    def two(v, where, most):
        if not isinstance(v, dict) or not all(isinstance(v.get(k), str) and v[k].strip() for k in ("en", "zh")):
            errs.append(f"{where} needs words in English and in Chinese (en and zh)")
        elif any(len(v[k]) > most for k in ("en", "zh")):
            errs.append(f"{where} may be up to {most} characters long")

    for f in sorted(folder.glob("*.toml")):
        try:
            data = toml_loads(f.read_text(encoding="utf-8"))
        except Exception as ex:
            errs.append(f"recipes/{f.name} cannot be read: {ex}")
            continue
        if data.get("group") not in RECIPE_GROUPS:
            errs.append(f"recipes/{f.name}: group must be one of {', '.join(RECIPE_GROUPS)}")
        intents = data.get("intent", [])
        for d in intents if isinstance(intents, list) else []:
            count += 1
            w = f"recipes/{f.name}, intent {d.get('id') if isinstance(d, dict) else d!r}"
            if not isinstance(d, dict) or not isinstance(d.get("id"), str) or not RECIPE_ID.match(d["id"]):
                errs.append(f"{w}: an intent needs an id of lowercase letters, digits and -")
                continue
            two(d.get("title"), f"{w}: its title", 60)
            two(d.get("about"), f"{w}: its about", 300)
            needs = d.get("needs", "clip")
            if needs not in ("clip", "none"):
                errs.append(f"{w}: needs is clip or none")
            if needs == "clip" and not d.get("kinds"):
                errs.append(f"{w}: kinds lists the clip kinds it applies to")
            steps = d.get("step")
            if not isinstance(steps, list) or not steps:
                errs.append(f"{w}: an intent needs at least one step")
                continue
            does = False
            for i, s in enumerate(steps):
                if not isinstance(s, dict) or not isinstance(s.get("op"), str) or not s["op"]:
                    errs.append(f"{w}, step {i}: each step needs an op")
                    continue
                two(s.get("what"), f"{w}, step {i}: its what", 300)
                if s.get("plugin") not in (None, pid):
                    errs.append(f"{w}, step {i}: a plugin's task can name only the plugin itself")
                does = does or s["op"].split("/")[0] in ours
            if not does:
                errs.append(f"{w}: at least one step must use an operation this plugin does ({', '.join(sorted(ours))})")
    if count > 12:
        errs.append(f"recipes/: a plugin may bring up to 12 tasks, and this one has {count}")
    return errs


BASELINE = Path(__file__).resolve().parent / "baseline"  # <backend>-py<XY>.txt: what the studio's own environments install
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;\\]+)")


def read_pins(text: str) -> dict:
    """{package: version} of the name==version lines of a lock or constraints file (names lowercase, - for _ and .)."""
    out = {}
    for line in text.splitlines():
        m = PIN.match(line.strip())
        if m:
            out[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return out


def baseline_note(plugin_dir: Path, variant: dict | None, folder: Path = BASELINE) -> str | None:
    """How a variant's lock compares with the studio's baseline, in one sentence: advice, never a fault. Packages pinned
    as the studio's own environments have them are the same files, and the same files cost disk once; another version,
    or another Python, takes its own space. None when there is nothing to compare: a remote variant, no lock, a lock
    that pins none of the baseline's packages, or no baseline for its backend."""
    v = variant or {}
    backend = v.get("backend")
    if backend in (None, "remote") or not isinstance(v.get("lock"), str):
        return None
    if backend == "cpu":  # runs beside the models of whatever this computer has
        backend = "mlx" if sys.platform == "darwin" else "cuda"
    files = sorted(folder.glob(f"{backend}-py*.txt")) if folder.is_dir() else []
    try:
        lock = read_pins((plugin_dir / v["lock"]).read_text(encoding="utf-8"))
    except OSError:
        return None
    if not files or not lock:
        return None
    py = str(v.get("python") or "").strip()
    want = next((f for f in files if f.stem.endswith("py" + py.replace(".", ""))), None)
    base = read_pins((want or files[0]).read_text(encoding="utf-8"))
    same = sorted(k for k in lock if base.get(k) == lock[k])
    other = sorted(k for k in lock if k in base and base[k] != lock[k])
    if not same and not other:
        return None
    if want is None:
        theirs = files[0].stem.rsplit("-py", 1)[1]
        return (f"advice only: it runs on Python {py}, the studio's own models on {theirs[0]}.{theirs[1:]}; packages built for "
                "another Python are other files, so its large packages take their own disk space")
    if not other:
        return f"its lock agrees with the studio's baseline ({want.name}): {', '.join(same)} cost no more disk than the studio's own"
    diff = ", ".join(f"{k} {lock[k]} (baseline {base[k]})" for k in other[:4]) + (f" and {len(other) - 4} more" if len(other) > 4 else "")
    return (f"advice only: its lock pins {diff}; those take their own disk space. Locking against {want.name} "
            f"(uv pip compile -c) would share them with the studio's own models")


SHIM_VERSION = 5  # the SDK's worker shim, sdk/kakapo_plugin/_vs_worker.py (tests/test_scaffold.py keeps them equal)
SHIM_LINE = re.compile(r"^SHIM_VERSION\s*=\s*(\d+)", re.M)


def shim_note(plugin_dir: Path) -> str | None:
    """A sentence when the folder's copy of the worker shim (_vs_worker.py) is older than the SDK's: advice, never a
    fault. None when it is as new, or the folder carries no copy (its worker imports the shim from elsewhere)."""
    try:
        text = (plugin_dir / "_vs_worker.py").read_text(encoding="utf-8")
    except OSError:
        return None
    m = SHIM_LINE.search(text)
    have = int(m.group(1)) if m else 1  # 1: the shim before it said its version
    if have >= SHIM_VERSION:
        return None
    return (f"advice only: its _vs_worker.py is shim {have}, the SDK's is {SHIM_VERSION}; "
            f"`kakapo plugins shim {plugin_dir}` copies the new one in")


def pick_variant(m: dict, name: str | None = None) -> tuple[dict | None, str]:
    """The variant (of the manifest with its defaults filled in) to start: the one named, else the first that fits this
    computer (it names no platforms, or names this one), as the studio and the shim pick it."""
    variants = [v for v in m.get("variant", []) if isinstance(v, dict)]
    if name:
        for v in variants:
            if v.get("name") == name:
                return v, ""
        return None, f"there is no variant named {name!r}: the manifest has {', '.join(repr(v.get('name')) for v in variants)}"
    here = rules.current_platform()
    for v in variants:
        if isinstance(v.get("platforms") or [], list) and rules.fits(v, here):
            return v, ""
    for v in variants:
        if v.get("backend") == "cpu":
            return v, f"no variant lists {here}; using the cpu variant {v.get('name')!r}"
    return (variants[0], f"no variant lists {here}; trying {variants[0].get('name')!r} (give --variant to pick one)") if variants else (None, "no variant")


# ----- audio for the requests -----

def write_wav(file: Path, seconds: float, sr: int = 24000, channels: int = 1, frames: int | None = None, freq: float = 220.0,
              float32: bool = False):
    """A tone. float32: as a 32-bit float WAV (format 3, with its fact chunk, as soundfile writes subtype="FLOAT"), which is
    what the studio hands a worker when the recording is one it made (a quality score, a cut of a mixdown); else 16-bit PCM."""
    n = frames if frames is not None else int(round(seconds * sr))
    if float32:
        data = bytearray()
        for i in range(n):
            data += struct.pack("<f", 0.25 * math.sin(2 * math.pi * freq * i / sr)) * channels
        write_float_wav(file, bytes(data), sr, channels)
        return
    with wave.open(str(file), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        block = bytearray()
        for i in range(n):
            s = struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * i / sr)))
            block += s * channels
            if len(block) > 1 << 16:
                w.writeframes(bytes(block))
                block = bytearray()
        w.writeframes(bytes(block))


def write_float_wav(file, data: bytes, sr: int, channels: int):
    """A 32-bit float WAV file (format 3, with its fact chunk, as soundfile writes subtype="FLOAT") of `data`, the
    little-endian float32 samples, frames of `channels` values."""
    fmt = struct.pack("<HHIIHHH", 3, channels, sr, sr * channels * 4, channels * 4, 32, 0)
    with open(file, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 4 + (8 + len(fmt)) + 12 + (8 + len(data))) + b"WAVE")
        f.write(b"fmt " + struct.pack("<I", len(fmt)) + fmt)
        f.write(b"fact" + struct.pack("<II", 4, len(data) // (4 * channels)))
        f.write(b"data" + struct.pack("<I", len(data)) + data)


def to_float_wav(src, dest) -> bool:
    """A copy of the WAV file `src` as a 32-bit float WAV at `dest`: the same rate, channels and samples (PCM scaled to
    -1..1). False, and nothing written, when `src` is not a PCM 8/16/24/32-bit or 64-bit float WAV file."""
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return False
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return False
    pos, fmt, raw = 12, None, None
    while pos + 8 <= len(data):
        kind, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if kind == b"fmt " and len(body) >= 16:
            tag, channels, sr, _, _, bits = struct.unpack("<HHIIHH", body[:16])
            if tag == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE: the real format is in its sub-format
                tag = struct.unpack("<H", body[24:26])[0]
            fmt = (tag, channels, sr, bits)
        elif kind == b"data":
            raw = body
            break
        pos += 8 + size + (size & 1)
    if fmt is None or raw is None or not fmt[1] or not fmt[2]:
        return False
    tag, channels, sr, bits = fmt
    if (tag, bits) in ((1, 16), (1, 32), (3, 64)):
        a = array.array({16: "h", 32: "i", 64: "d"}[bits])
        a.frombytes(raw[:len(raw) - len(raw) % a.itemsize])
        if sys.byteorder == "big":
            a.byteswap()
        scale = 1.0 if tag == 3 else 2.0 ** (bits - 1)
        values = [x / scale for x in a]
    elif (tag, bits) == (1, 8):
        values = [(b - 128) / 128.0 for b in raw]
    elif (tag, bits) == (1, 24):
        values = [int.from_bytes(raw[i:i + 3], "little", signed=True) / 2.0 ** 23 for i in range(0, len(raw) - 2, 3)]
    else:
        return False
    out = array.array("f", values[:len(values) - len(values) % channels])
    if sys.byteorder == "big":
        out.byteswap()
    write_float_wav(dest, out.tobytes(), sr, channels)
    return True


def wav_info(file: str) -> tuple[dict | None, str]:
    """{sample_rate, channels, frames, dur, float} of a WAV file, PCM or 32/64-bit float, read from its header."""
    try:
        with open(file, "rb") as f:
            head = f.read(12)
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None, "not a valid WAV file (no RIFF/WAVE header)"
            fmt = None
            while True:
                chunk = f.read(8)
                if len(chunk) < 8:
                    return None, "not a valid WAV file (" + ("no data chunk" if fmt else "no fmt chunk") + ")"
                kind, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
                if kind == b"fmt ":
                    body = f.read(size + (size & 1))
                    if len(body) < 16:
                        return None, "not a valid WAV file (a short fmt chunk)"
                    tag, channels, sr, _, align, bits = struct.unpack("<HHIIHH", body[:16])
                    if tag == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE: the real format is in its sub-format
                        tag = struct.unpack("<H", body[24:26])[0]
                    if tag not in (1, 3) or not channels or not sr or not align:
                        return None, f"not a valid WAV file (unknown format: {tag})"
                    fmt = (tag, channels, sr, align)
                elif kind == b"data":
                    if fmt is None:
                        return None, "not a valid WAV file (data before fmt)"
                    here = f.tell()
                    f.seek(0, 2)
                    size = min(size, f.tell() - here)  # a header written before the end was known says more than there is
                    tag, channels, sr, align = fmt
                    frames = size // align
                    return {"sample_rate": sr, "channels": channels, "frames": frames, "dur": frames / sr, "float": tag == 3}, ""
                else:
                    f.seek(size + (size & 1), 1)
    except FileNotFoundError:
        return None, "the file was not written"
    except Exception as ex:
        return None, f"not a valid WAV file ({ex})"


def _plain(ref: str) -> str:
    from urllib.parse import unquote, urlparse

    return unquote(urlparse(ref).path) if isinstance(ref, str) and ref.startswith("file://") else ref


# ----- the run -----

def _entry_args(folder: Path, variant: dict) -> list | None:
    """A variant's entry as arguments after the Python: a file of `folder`, or `-m module`, then its args; None when
    there is nothing to start."""
    entry = variant.get("entry")
    entry = [entry] if isinstance(entry, str) else entry
    if not isinstance(entry, list) or not entry or not all(isinstance(x, str) and x for x in entry):
        return None
    entry = entry[1:] if entry[0] in ("python", "python3") else entry
    if not entry or (not entry[0].startswith("-") and not (folder / entry[0]).is_file()):
        return None
    args = variant.get("args") if isinstance(variant.get("args"), list) else []
    return [entry[0] if entry[0].startswith("-") else str(folder / entry[0]), *entry[1:], *args]


class _Kit:
    def __init__(self, plugin_dir: Path, python: str, variant: str | None, timeout: float, load_timeout: float, weights: dict | None = None):
        self.dir, self.python, self.variant_name = plugin_dir, python, variant
        self.timeout, self.load_timeout = timeout, load_timeout
        self.given_weights = dict(weights or {})  # weights name -> a folder already downloaded; the others get an empty one
        self.r = Report(str(plugin_dir))
        self.tmp = Path(tempfile.mkdtemp(prefix="vs-conformance-"))
        self.n = 0
        self.floats = set()  # recordings of tests/golden.json the kit converted to 32-bit float WAV (with_float)
        self.golden_note = {}  # op -> what with_float did to its golden requests

    def stage(self, name: str):
        """Mark where in the worker's stderr the part of the run that checks `name` begins: a check that fails shows
        what the worker wrote during its own part, not the last lines of the whole run."""
        w = getattr(self, "w", None)
        if w is not None:
            self.r.marks.append((name, w.stderr_mark()))

    def path(self, name: str) -> str:
        self.n += 1
        return str(self.tmp / "out" / f"{self.n:03d}-{name}")

    # requests per operation
    def lang(self, o: dict, table: dict) -> str:
        """The op's first language the kit has words in, else English."""
        return next((x for x in (o.get("languages") or []) if x in table), "en")

    def golden(self, op: str, o: dict) -> list[dict]:
        custom = []
        g = self.dir / "tests" / "golden.json"
        if g.is_file():
            try:
                custom = json.loads(g.read_text(encoding="utf-8")).get(op, [])[:3]
            except Exception as ex:
                self.r.add("golden", False, f"tests/golden.json cannot be read: {ex}")
        items = []
        for i in range(3):
            base = copy.deepcopy(custom[i]) if i < len(custom) else self.default_fields(op, o, i)
            items.append(self.item(op, o, f"golden-{i}", **base))
        if custom and op in RECORDED:
            self.golden_note[op] = self.with_float(op, o, items)
        return items

    def recordings(self, op: str, item: dict) -> list:
        """(holder, key) of each recording `item` hands over: its `audio`, or speak/1's reference clips."""
        if op == "speak/1":
            refs = item["voice"].get("refs") if isinstance(item.get("voice"), dict) else None
            return [(r, "audio") for r in (refs if isinstance(refs, list) else []) if isinstance(r, dict) and isinstance(r.get("audio"), str)]
        return [(item, "audio")] if op in RECORDED and isinstance(item.get("audio"), str) else []

    def local(self, ref: str) -> Path | None:
        """The file a recording reference names (a path, a file:// URI, or a path in the plugin folder); None if none."""
        p = Path(_plain(ref))
        return next((f for f in (p, self.dir / p) if f.is_file()), None)

    def with_float(self, op: str, o: dict, items: list) -> str:
        """When none of the golden `items` hands over a 32-bit float WAV (tests/golden.json named only others), the
        last recording the kit can read goes as one, converted, so that a worker reading PCM alone does not pass; when
        it can read none, the kit's own request with a float WAV is added. What it did, in a few words ("" for nothing)."""
        held = [(i, h, k) for i, it in enumerate(items) for h, k in self.recordings(op, it)]
        if not held or any((wav_info(str(self.local(h[k]) or ""))[0] or {}).get("float") for _, h, k in held):
            return ""
        for i, h, k in reversed(held):
            src, dest = self.local(h[k]), self.tmp / f"golden-{i}-float.wav"
            if src is not None and to_float_wav(src, dest):
                h[k] = str(dest)
                self.floats.add(str(dest))
                return f"golden {i}'s recording ({src.name}) went as a 32-bit float WAV, as the studio sends one"
        items.append(self.item(op, o, "golden-3", **self.default_fields(op, o, 2)))
        return ("golden 3 is the kit's own request, with a 32-bit float WAV, as the studio sends one: no recording of "
                "tests/golden.json is a WAV file the kit can convert")

    def default_fields(self, op: str, o: dict, i: int) -> dict:
        """The fields of the kit's own i-th request of `op` (0 to 2), before its key and output paths."""
        if op == "speak/1":
            langs = o.get("languages") or ["en"]
            voice = {"voice": {"refs": [{"audio": str(self.ref_float), "text": REF_TEXT["en"]}]}} if i == 2 else {}
            return {"text": TEXTS.get(langs[0], TEXTS["en"])[i], "lang": langs[0], "seed": i + 1, **voice}
        if op == "separate/1":
            return {"stems": list(o.get("stems") or ["speech", "music"]), **({"audio": str(self.mix_float)} if i == 2 else {})}  # every stem it declares
        if op in MADE_OPS:
            lang = (o.get("languages") or ["en"])[0]
            return {"prompt": PROMPTS[op].get(lang, PROMPTS[op]["en"])[i], "dur_s": MADE_DUR[op], "seed": i + 1}
        if op == "design_voice/1":
            lang = self.lang(o, DESCRIPTIONS)
            return {"description": DESCRIPTIONS[lang][i], "text": TEXTS[lang][i], "lang": lang, "seed": i + 1}
        if op == "edit_speech/1":
            lang = self.lang(o, REF_TEXT)
            return {"audio": str(self.recording(i)), "text": REF_TEXT[lang], "edits": [EDITS[lang][i]], "seed": i + 1}
        if op == "chat/1":
            lang = self.lang(o, QUESTIONS)
            asks = o.get("json_schema") in ("constrained", "prompted")
            return {"prompt": QUESTIONS[lang][i], "max_tokens": 60, **({"schema": ANSWER_SCHEMA} if asks and i == 1 else {})}
        if op == "translate/1":  # from its first language the kit has words in, to another it declares
            frm = self.lang(o, TEXTS)
            to = next((x for x in o.get("languages") or ["en", "zh"] if x != frm), frm)
            segments = [{"id": f"s{j + 1}", "text": TEXTS[frm][j], "dur_s": 3.0} for j in range(i + 1)]
            return {"from": frm, "to": to, "segments": segments, **({"context": "a test of a translation plugin"} if i == 1 else {})}
        if op == "convert_voice/1":
            return {"audio": str(self.recording(i)), "voice": {"refs": [{"audio": str(self.ref), "text": REF_TEXT["en"]}]},
                    "pitch_shift": [0, 2, -3][i]}
        fields = {"audio": str(self.recording(i))}  # HEARD_OPS, enhance/1: the reference clip, whole or a part of it
        if op == "transcribe/1":
            if o.get("languages"):
                fields["lang"] = o["languages"][0]
            fields.update([{}, {"times": False}, {"words": False}][i])
        elif op in ("embed_speaker/1", "score_quality/1"):
            fields.update([{}, {"start": 0.5, "end": 1.5}, {"start": 1.0, "end": None}][i])
        elif op == "diarize/1":
            fields.update([{}, {"max_speakers": 2}, {"max_speakers": None}][i])
        return fields

    def recording(self, i: int) -> Path:
        """The reference clip the i-th golden request hands over: the third is a 32-bit float WAV, the others 16-bit PCM,
        for the studio sends both (a recording it made itself is float)."""
        return self.ref_float if i == 2 else self.ref

    def float_note(self, item: dict) -> str:
        """What to do when an item holding a float WAV failed: read the recording with something that reads those."""
        held = json.dumps(item)
        if any(str(f) in held for f in (self.ref_float, self.mix_float, *self.floats)):
            return (" (its recording is a 32-bit float WAV, as the studio sends a recording it made: read it with "
                    "soundfile, or the shim's read_audio, not the wave module, which reads PCM only)")
        return ""

    def item(self, op: str, o: dict, key: str, **fields) -> dict:
        """A request item of `op` with its key and, for an op that writes files, where to write them."""
        if op == "speak/1":
            return self.speak_item(key, **fields)
        if op == "separate/1":
            return self.separate_item(key, **fields)
        if op in MADE_OPS:
            return self.made_item(op, key, **fields)
        item = {"key": key, **fields}
        if op in WRITES:
            item.setdefault("out", self.path(f"{key}.wav"))
        return item

    def long_items(self, op: str, o: dict) -> list[dict]:
        """50 requests long enough that a cancel lands while the run is working."""
        if op == "speak/1":
            lang = (o.get("languages") or ["en"])[0]
            return [self.speak_item(f"long-{i}", text=LONG_TEXT, lang=lang) for i in range(50)]
        if op in MADE_OPS:
            # Use a known prompt and duration. A preset instrument may reject a generic
            # prompt immediately, finishing the entire batch before cancel can land.
            if (self.dir / "tests" / "golden.json").is_file():
                good = self.golden(op, o)[0]
                fields = {k: v for k, v in good.items() if k not in ("key", "out")}
                return [self.made_item(op, f"long-{i}", **fields) for i in range(50)]
            return [self.made_item(op, f"long-{i}", dur_s=4 * MADE_DUR[op]) for i in range(50)]
        if op == "separate/1":
            return [self.separate_item(f"long-{i}", audio=str(self.long_mix), stems=list(o.get("stems") or ["speech", "music"])) for i in range(50)]
        base = self.default_fields(op, o, 0)
        if op in HEARD_OPS or op in SAME_LENGTH:
            base["audio"] = str(self.long_mix)
        elif op == "translate/1":
            base["segments"] = [{"id": f"s{j + 1}", "text": LONG_TEXT, "dur_s": 30.0} for j in range(5)]
        elif op == "design_voice/1":
            base["text"] = LONG_TEXT
        elif op == "chat/1":
            base.update(prompt=base["prompt"] + " " + LONG_TEXT, max_tokens=800)
        return [self.item(op, o, f"long-{i}", **base) for i in range(50)]

    def failing(self, op: str, item: dict) -> dict:
        """`item` changed so that it must fail on its own: its output cannot be written, its recording is not there, or
        (chat/1) it asks nothing."""
        bad = dict(item, key="fails")
        blocker = self.tmp / "out" / "not-a-folder"
        if not blocker.exists():
            blocker.write_text("a file, so nothing can be written under it")
        if op == "separate/1":
            bad["out"] = {s: str(blocker / f"{s}.wav") for s in bad["stems"]}
        elif op in WRITES:
            bad["out"] = str(blocker / "x.wav")
        elif op == "chat/1":
            bad["prompt"] = ""
        elif op == "translate/1":
            bad.pop("segments", None)
        else:
            bad["audio"] = str(self.tmp / "no-such-recording.wav")
        return bad

    def made_item(self, op: str, key: str, **fields) -> dict:
        item = {"key": key, "prompt": PROMPTS[op]["en"][0], "dur_s": MADE_DUR[op], "seed": 1, **fields}
        if op == "music/1":
            item.setdefault("lyrics", None)
        item.setdefault("out", self.path(f"{key}.wav"))
        return item

    def speak_item(self, key: str, **fields) -> dict:
        item = {"key": key, "text": "Hello.", "lang": "en", "seed": 1,
                "voice": {"refs": [{"audio": str(self.ref), "text": "This is the reference clip."}]}, **fields}
        item.setdefault("out", self.path(f"{key}.wav"))
        return item

    def separate_item(self, key: str, audio: str | None = None, **fields) -> dict:
        item = {"key": key, "audio": audio or str(self.mix), "stems": ["speech", "music"], **fields}
        item.setdefault("out", {s: self.path(f"{key}-{s}.wav") for s in item["stems"]})
        return item

    def check_item(self, op: str, item: dict, res: dict, where: str) -> list[str]:
        """Schema of the result item, and the files it names against what it says (the outputs check)."""
        s = schema.op_schema(op)
        if s is not None:
            for e in schema.validate(res, s, "#/$defs/result")[:3]:
                self.r.add("schema", False, f"{where}: {e}")
        if not res.get("ok"):
            return []
        problems = []
        if res.get("key") != item.get("key"):
            problems.append(f"{where}: the result's key is {res.get('key')!r}, not {item.get('key')!r}")
        if op == "speak/1":
            audio = res.get("audio") or {}
            problems += self.check_file(item["out"], audio, where, self.op.get("sample_rate"))
        elif op in MADE_OPS:
            audio = res.get("audio") or {}
            problems += self.check_file(item["out"], audio, where, self.op.get("sample_rate"))
            info, _ = wav_info(_plain(item["out"]))
            want = item.get("dur_s")
            if info and isinstance(want, (int, float)) and abs(info["dur"] - want) > max(0.5, 0.25 * want):
                problems.append(f"{where}: {info['dur']:.2f} s long, {want} s was asked for")
        elif op in ("design_voice/1", "edit_speech/1"):
            problems += self.check_file(item["out"], res.get("audio") or {}, where, self.op.get("sample_rate"))
        elif op in HEARD_OPS:
            problems += self.check_heard(op, item, res, where)
        elif op == "chat/1":
            problems += self.check_answer(item, res, where)
        elif op in SAME_LENGTH:
            problems += self.check_file(item["out"], res.get("audio") or {}, where, self.op.get("sample_rate"))
            inp, _ = wav_info(_plain(item["audio"]))
            info, _ = wav_info(_plain(item["out"]))
            if info and inp and abs(info["dur"] - inp["dur"]) > 0.5 / min(info["sample_rate"], inp["sample_rate"]) + 1e-9:
                problems.append(f"{where}: {info['dur']:.4f} s long, the input {inp['dur']:.4f} s: the output keeps the input's length exactly")
        elif op == "translate/1":
            want = [s.get("id") for s in item.get("segments") or []]
            got = [s.get("id") for s in res.get("segments") or [] if isinstance(s, dict)]
            if got != want:
                problems.append(f"{where}: segments {got[:4]} come back for {want[:4]}: one segment out per segment in, with its id, in order")
        elif op == "separate/1":
            inp, _ = wav_info(_plain(item["audio"]))
            stems = res.get("stems") or {}
            extra = [s for s in stems if s not in item["stems"]]
            if extra:
                problems.append(f"{where}: stems {extra[:4]} were not asked for: one stem out per stem asked, no more")
            for s in item["stems"]:
                if s not in stems:
                    problems.append(f"{where}: no {s} stem in the result")
                    continue
                problems += self.check_file(item["out"][s], stems[s], f"{where} {s}", None)
                info, _ = wav_info(_plain(item["out"][s]))
                if info and inp and abs(info["dur"] - inp["dur"]) > 0.5 / inp["sample_rate"] + 1e-9:
                    problems.append(f"{where} {s}: {info['frames']} frames at {info['sample_rate']} Hz, not as long as the input ({inp['frames']} at {inp['sample_rate']} Hz)")
        return problems

    def check_heard(self, op: str, item: dict, res: dict, where: str) -> list[str]:
        """What a result about a recording says against the recording and the manifest: times inside it, a vector of
        the declared length, untimed text when no times were asked for, the model's own text when [[op]] promises it, a
        score on the declared scale, exactly the declared emotion labels, no more speakers than were allowed."""
        problems = []
        info, _ = wav_info(_plain(item["audio"]))
        dur = (info or {}).get("dur")
        if dur is not None:
            dur = (item.get("end") if isinstance(item.get("end"), (int, float)) else dur) - (item.get("start") or 0.0)

        def spans(things, what):
            for t in things or []:
                a, b = t.get("start"), t.get("end")
                if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or b < a:
                    problems.append(f"{where}: a {what} runs from {a} to {b}")
                elif dur is not None and (a < -0.05 or b > dur + 0.5):
                    problems.append(f"{where}: a {what} runs from {a} to {b} s, outside the {dur:.2f} s it was given")

        if op == "transcribe/1":
            if item.get("times") is False and not isinstance(res.get("text"), str):
                problems.append(f"{where}: no times were asked for, so the result must give the words as text")
            elif self.op.get("own_text") is True and not isinstance(res.get("text"), str):
                problems.append(f"{where}: [[op]] says own_text = true, so every result gives the model's whole text as text: "
                                "add it, or leave own_text out")
            for seg in res.get("segments") or []:
                spans([seg], "segment")
                spans(seg.get("words"), "word")
        elif op == "embed_speaker/1":
            vec, dim = res.get("vector") or [], self.op.get("dim")
            if res.get("dim") != len(vec):
                problems.append(f"{where}: dim is {res.get('dim')}, the vector has {len(vec)} numbers")
            if isinstance(dim, int) and len(vec) != dim:
                problems.append(f"{where}: the vector has {len(vec)} numbers, the manifest says dim = {dim}")
            norm = math.sqrt(sum(float(x) ** 2 for x in vec)) if vec else 0.0
            if res.get("normalised") is True and abs(norm - 1.0) > 1e-3:
                problems.append(f"{where}: said to be unit length, the vector's length is {norm:.4f}")
        elif op == "score_quality/1":
            scale, score = self.op.get("scale") or {}, res.get("score")
            lo, hi = scale.get("lowest"), scale.get("highest")
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (score, lo, hi)) and not lo <= score <= hi:
                problems.append(f"{where}: the score {score} is off the manifest's scale, {lo} to {hi}: return a score on that "
                                "scale, or declare the one the model scores on in [[op]] scale")
        elif op == "emotion/1":
            labels, scores = self.op.get("labels") or [], res.get("scores")
            if labels and isinstance(scores, dict):
                extra, missing = sorted(set(scores) - set(labels)), sorted(set(labels) - set(scores))
                if extra:
                    problems.append(f"{where}: scores {extra[:4]}, which [[op]] labels does not list: add them to labels, or "
                                    "leave them out of the result")
                if missing:
                    problems.append(f"{where}: no score for {missing[:4]}, which [[op]] labels lists: give every label a "
                                    "score (0 when it is not heard), or take it out of labels")
        elif op == "diarize/1":
            spans(res.get("turns"), "turn")
            named = [x for x in res.get("speakers") or [] if x != "OTHER"]  # beyond max_speakers the rest is labelled OTHER
            for most, said in ((item.get("max_speakers"), "the request's max_speakers"), (self.op.get("max_speakers"), "[[op]] max_speakers")):
                if isinstance(most, int) and not isinstance(most, bool) and len(named) > most:
                    problems.append(f"{where}: {len(named)} speakers, more than {said} ({most}): keep the {most} who speak "
                                    "most and label the others' turns OTHER")
            known = set(res.get("speakers") or [])
            strange = sorted({t.get("speaker") for t in res.get("turns") or []} - known, key=str)
            if strange:
                problems.append(f"{where}: turns name speakers that are not in speakers: {strange[:3]}")
        return problems

    def check_answer(self, item: dict, res: dict, where: str) -> list[str]:
        """chat/1: an answer asked for with a schema, from a model whose manifest says it keeps to one, fits it."""
        if not item.get("schema") or self.op.get("json_schema") not in ("constrained", "prompted"):
            return []
        try:
            answer = json.loads(res.get("text") or "")
        except ValueError:
            return [f"{where}: a schema was given and json_schema = {self.op.get('json_schema')!r}, but the answer is not JSON"]
        return [f"{where}: the answer does not fit the schema it was given: {e}" for e in schema.validate(answer, item["schema"])[:2]]

    def check_file(self, out: str, audio: dict, where: str, manifest_sr) -> list[str]:
        info, why = wav_info(_plain(out))
        if info is None:
            return [f"{where}: {why}"]
        problems = []
        if audio.get("sample_rate") != info["sample_rate"]:
            problems.append(f"{where}: reports {audio.get('sample_rate')} Hz, the file is {info['sample_rate']} Hz")
        if manifest_sr and info["sample_rate"] != manifest_sr:
            problems.append(f"{where}: the file is {info['sample_rate']} Hz, the manifest says {manifest_sr}")
        if audio.get("channels") != info["channels"]:
            problems.append(f"{where}: reports {audio.get('channels')} channel(s), the file has {info['channels']}")
        dur = audio.get("dur")
        if not isinstance(dur, (int, float)) or abs(dur - info["dur"]) > max(0.02, 1.0 / info["sample_rate"]):
            problems.append(f"{where}: reports {dur} s, the file lasts {info['dur']:.3f} s")
        if info["frames"] == 0:
            problems.append(f"{where}: the file is empty")
        return problems

    def item_failure(self, op: str, o: dict, said: str):
        """A good item, one that must fail on its own, another good one: the run answers all three."""
        r = self.r
        good = self.golden(op, o)
        items = [good[0], self.failing(op, good[0]), good[1]]
        reply, _, why = self.run_op(op, items)
        if reply is None or "result" not in reply:
            r.add("item_failure", False, said + (why or f"one failing item failed the whole run: {reply.get('error')}"))
            return
        res = reply["result"].get("items") or []
        problems = []
        if len(res) != 3:
            problems.append(f"{len(res)} results for 3 items")
        else:
            if not res[0].get("ok") or not res[2].get("ok"):
                problems.append("a good item next to a failing one failed too")
            if res[1].get("ok"):
                problems.append({"chat/1": "an item that asks nothing answered ok", "translate/1": "an item without segments answered ok"}.get(
                                    op, "an item whose recording is not there answered ok")
                                if op not in WRITES else "an item whose output cannot be written answered ok")
            elif (res[1].get("error") or {}).get("code") not in CODES:
                problems.append(f"the failed item's error code is {(res[1].get('error') or {}).get('code')!r}")
            for it, rs in zip(items, res):
                self.check_item(op, it, rs, "item_failure")
        r.add("item_failure", not problems, said + "; ".join(problems) if problems else "")


    def cancel(self, op: str, o: dict, said: str) -> bool:
        """Cancel a long run of `op` in mid-run, then ask for one more item. False when the worker is gone."""
        r, w = self.r, self.w
        items = self.long_items(op, o)
        state = {"sent": None}
        rid = w.next_id

        def cancel_once(p):
            if state["sent"] is None:
                state["sent"] = time.time()
                w.send({"method": "cancel", "params": {"id": rid}})

        t0 = time.time()
        reply, progress, why = self.run_op(op, items, max(self.timeout, 300), cancel_once)
        took = time.time() - t0
        code = (reply or {}).get("error", {}).get("code") if reply else None
        if state["sent"] is None:
            r.add("cancel", False, said + (why or "the run reported no progress, so it could not be cancelled in mid-run"))
        elif code == "cancelled":
            r.add("cancel", True, f"{said}answered cancelled {took:.2f} s after the run started")
        elif reply is not None and "result" in reply and time.time() - state["sent"] < 0.25:
            r.add("cancel", None, f"{said}the run of 50 items was done {took:.2f} s after it started, before a cancel could land: not checked")
        elif reply is not None and "result" in reply:
            r.add("cancel", False, said + "the run was cancelled in mid-run but answered with a full result, not error code cancelled")
        else:
            r.add("cancel", False, said + (why or f"answered {json.dumps(reply)[:160]} instead of error code cancelled"))
        if w.dead:
            r.add("serves_after_cancel", False, said + "the worker is not running after the cancel")
            return False
        item = self.golden(op, o)[0]
        reply, _, why = self.run_op(op, [item])
        res = ((reply or {}).get("result") or {}).get("items") or [{}]
        ok = reply is not None and "result" in reply and res[0].get("ok")
        r.add("serves_after_cancel", bool(ok), "" if ok else said + (why or f"the next run answered {json.dumps(reply)[:160]}"))
        if ok:
            problems = self.check_item(op, item, res[0], f"{said}after cancel")
            r.add("outputs", not problems, "; ".join(problems[:4]))
        return True

    def run_op(self, op: str, items: list, timeout: float | None = None, on_progress=None):
        reply, progress, why = self.w.request("run", {"op": op, "options": {}, "items": items}, timeout or self.timeout, on_progress)
        if reply is not None and "result" in reply:
            for e in schema.validate(reply["result"], schema.load("protocol_1.json"), "#/$defs/run_result")[:3]:
                self.r.add("schema", False, f"run result: {e}")
        return reply, progress, why

    def command(self) -> list | None:
        """The variant's entry as arguments after the Python, as the studio starts it (registry.command): a file of the
        plugin folder, or `-m module`; for a variant run by a runtime ([[variant]] runtime), the runtime's worker told
        the plugin's folder, family and adapter. None when there is nothing to start."""
        runtime = self.variant.get("runtime")
        if isinstance(runtime, str) and runtime:
            return self._runtime_command(runtime)
        return _entry_args(self.dir, self.variant)

    def _runtime_command(self, runtime: str) -> list | None:
        """The runtime's worker for this variant: the runtime is the plugin folder of that id beside this one (as the
        studio's bundled plugins are), its variant the one of the same name, else of the same backend."""
        folder = self.dir.parent / runtime
        m, errs = read_manifest(folder) if (folder / "plugin.toml").is_file() else (None, ["missing"])
        if m is None or errs:
            return None
        same = [v for v in m.get("variant", []) if isinstance(v, dict) and v.get("backend") == self.variant.get("backend")]
        rv = next((v for v in same if v.get("name") == self.variant.get("name")), same[0] if same else None)
        args = _entry_args(folder, rv) if rv is not None else None
        if args is None:
            return None
        adapter = self.variant.get("adapter")
        return [*args, "--model", str(self.dir), "--family", str(self.variant.get("family") or ""),
                *(["--adapter", str(self.dir / adapter)] if isinstance(adapter, str) and adapter else [])]

    def start(self) -> WorkerProcess:
        argv = [self.python, *self.command()]
        cwd = self.tmp / "cwd"
        cwd.mkdir(exist_ok=True)
        return WorkerProcess(argv, str(cwd), environment(identity_env(self.manifest, self.variant)))

    def go(self) -> Report:
        try:
            self._go()
        finally:
            w = getattr(self, "w", None)
            if w is not None:
                w.__exit__(None, None, None)
                self.r.stderr_tail = list(w.stderr)
                self.r.stderr_lines = list(w.stderr_lines)
            shutil.rmtree(self.tmp, ignore_errors=True)
        return self.r

    def _go(self):
        r = self.r
        m, errs = read_manifest(self.dir)
        r.add("manifest", not errs, "; ".join(errs[:6]))
        if m is None:
            return
        if (self.dir / "recipes").is_dir():  # the tasks it adds to the studio's menus, when it brings any
            errs2 = read_recipes(self.dir, m)
            r.add("recipes", not errs2, "; ".join(errs2[:6]))
        self.manifest = m  # the worker is started told its identity from it (host.identity_env)
        self.variant, note = pick_variant(m, self.variant_name)
        if self.variant is None or self.command() is None:
            r.add("manifest", False, note or f"the variant {self.variant.get('name')!r} has no entry file to start: write worker.py "
                  "in the plugin folder, or name the worker's file with entry = \"...\"")
            return
        if note:
            r.add("manifest", None if not errs else False, note)
        advice = baseline_note(self.dir, self.variant)
        if advice:  # what its lock shares with the studio's own models: never a fault
            r.add("baseline", True, advice)
        old = shim_note(self.dir)
        if old:  # its copy of the shim is older than the SDK's: never a fault
            r.add("shim", True, old)
        ops = [o for o in m.get("op", []) if isinstance(o, dict) and isinstance(o.get("contract"), str)]
        (self.tmp / "out").mkdir()
        self.ref = self.tmp / "ref.wav"
        write_wav(self.ref, 2.0, 24000)
        self.ref_float = self.tmp / "ref-float.wav"
        write_wav(self.ref_float, 2.0, 16000, float32=True)  # as the studio's quality step hands a clip over
        self.mix = self.tmp / "mix.wav"
        write_wav(self.mix, 0, 44100, channels=2, frames=88201)  # an odd length, so rounding shows
        self.mix_float = self.tmp / "mix-float.wav"
        write_wav(self.mix_float, 0, 44100, channels=2, frames=88201, float32=True)
        self.long_mix = self.tmp / "long-mix.wav"
        write_wav(self.long_mix, 30.0, 44100, channels=2)
        proto = schema.load("protocol_1.json")
        self.w = w = self.start()
        r.marks.append(("describe", 0))  # from the worker's start: an import that fails is told during describe

        # describe, before anything is loaded
        t0 = time.time()
        reply, _, why = w.request("describe", None, self.timeout)
        took = time.time() - t0
        if reply is None or "result" not in reply:
            r.add("describe", False, why or f"answered with an error: {reply.get('error')}")
            return
        d = reply["result"]
        errs = schema.validate(d, proto, "#/$defs/describe_result")
        for e in errs[:3]:
            r.add("schema", False, f"describe: {e}")
        if d.get("loaded") is not False:
            r.add("describe", False, "describe says the model is already loaded: it must answer without loading")
        elif took > 15:
            r.add("describe", False, f"describe took {took:.1f} s; it must answer without loading the model")
        else:
            r.add("describe", True, f"answered in {took:.2f} s")
        want_plugin = f"{m.get('plugin', {}).get('id')}@{m.get('plugin', {}).get('version')}"
        mism = []
        if d.get("plugin") != want_plugin:
            mism.append(f"plugin is {d.get('plugin')!r}, the manifest says {want_plugin!r}")
        if d.get("variant") != self.variant.get("name"):
            mism.append(f"variant is {d.get('variant')!r}, the manifest's is {self.variant.get('name')!r}")
        if sorted(d.get("ops") or []) != sorted(o["contract"] for o in ops):
            mism.append(f"ops are {d.get('ops')}, the manifest declares {[o['contract'] for o in ops]}")
        if 1 not in (d.get("protocols") or []):
            mism.append("protocols does not include 1")
        r.add("describe_matches_manifest", not mism, "; ".join(mism))

        # run before load
        self.stage("run_before_load")
        first = ops[0]["contract"] if ops else "speak/1"
        reply, _, why = self.run_op(first, [])
        code = (reply or {}).get("error", {}).get("code") if reply else None
        r.add("run_before_load", code == "invalid", "" if code == "invalid" else (why or f"answered {json.dumps(reply)[:160]} instead of error code invalid"))

        # load
        self.stage("load")
        weights = {}
        for wt in self.variant.get("weights", []) or []:
            if isinstance(wt, dict) and isinstance(wt.get("name"), str):
                if wt["name"] in self.given_weights:  # a real model's downloaded weights (--weights NAME=FOLDER)
                    weights[wt["name"]] = str(Path(self.given_weights[wt["name"]]).resolve())
                    continue
                folder = self.tmp / "weights" / wt["name"]
                folder.mkdir(parents=True, exist_ok=True)
                weights[wt["name"]] = str(folder)
        (self.tmp / "cache").mkdir()
        (self.tmp / "tmp").mkdir()
        reply, progress, why = w.request("load", {"weights": weights, "cache": str(self.tmp / "cache"), "tmp": str(self.tmp / "tmp"), "options": {}}, self.load_timeout)
        if reply is None or "result" not in reply:
            r.add("load", False, why or f"load answered with an error: {reply.get('error')}")
            return
        lr = reply["result"]
        for e in schema.validate(lr, proto, "#/$defs/load_result")[:3]:
            r.add("schema", False, f"load: {e}")
        problems = []
        if not progress:
            problems.append("no progress was reported while loading")
        fracs = [p.get("frac") for p in progress]
        if any(not isinstance(f, (int, float)) for f in fracs) or fracs != sorted(fracs):
            problems.append(f"load progress must be numbers that only increase: {fracs[:8]}")
        mem = lr.get("memory")
        if not isinstance(mem, dict) or not any(isinstance(mem.get(k), (int, float)) for k in ("live_mb", "peak_mb")):
            problems.append("the load result has no memory figures (memory.live_mb / peak_mb)")
        r.add("load", not problems, "; ".join(problems) or f"{lr.get('load_s')} s, memory {mem}")

        # golden requests
        self.stage("golden")
        for o in ops:
            op = o["contract"]
            self.op = o
            if not has_golden(op):
                r.add("golden", None, f"the kit has no golden requests for {op}")
                continue
            items = self.golden(op, o)
            if self.golden_note.get(op):  # tests/golden.json's requests, one of them with a float WAV
                r.add("golden", True, f"{op}: {self.golden_note[op]}")
            for i, item in enumerate(items):
                for e in schema.validate(item, schema.op_schema(op), "#/$defs/item")[:2]:
                    r.add("golden", False, f"golden request {i} is not a valid {op} item: {e}")
                reply, progress, why = self.run_op(op, [item])
                if reply is None or "result" not in reply:
                    r.add("golden", False, f"{op} golden {i}: " + (why or f"error {reply.get('error')}"))
                    continue
                res = (reply["result"].get("items") or [None])[0]
                if not isinstance(res, dict) or not res.get("ok"):
                    r.add("golden", False, f"{op} golden {i}: the item failed: {json.dumps(res, ensure_ascii=False)[:200]}{self.float_note(item)}")
                    continue
                r.add("golden", True)
                problems = self.check_item(op, item, res, f"{op} golden {i}")
                r.add("outputs", not problems, "; ".join(problems[:4]))

        # an unsupported control is dropped, not an error
        self.stage("dropped")
        speak = next((o for o in ops if o["contract"] == "speak/1"), None)
        if speak is None:
            r.add("dropped", None, "the plugin does not serve speak/1")
        else:
            self.op = speak
            declared = speak.get("direction") or {}
            values = {"style_text": "tired, almost a whisper", "mood": {"primary": "sad", "intensity": 0.6, "secondary": None, "mix": 0.0},
                      "exemplar": {"audio": str(self.ref), "text": "This is the reference clip."}, "events": [{"kind": "sigh", "at": "start"}],
                      "strength": 0.8, "takes": 1}
            direction = {k: v for k, v in values.items() if declared.get(k, "none") == "none"}
            direction["pitch"] = 0.1  # a reserved control no plugin of protocol 1 is asked to honour
            item = self.speak_item("dropped", text=TEXTS.get((speak.get("languages") or ["en"])[0], TEXTS["en"])[0],
                                   lang=(speak.get("languages") or ["en"])[0], direction=direction)
            reply, _, why = self.run_op("speak/1", [item])
            if reply is None or "result" not in reply:
                r.add("dropped", False, why or f"the run answered with an error instead of listing the controls as dropped: {reply.get('error')}")
            else:
                res = (reply["result"].get("items") or [{}])[0]
                if not res.get("ok"):
                    r.add("dropped", False, f"controls the plugin does not support ({', '.join(direction)}) failed the item instead of being dropped: {(res.get('error') or {}).get('message')}")
                else:
                    self.check_item("speak/1", item, res, "dropped")
                    dropped = (res.get("lowering") or {}).get("dropped") or []
                    missing = [k for k in direction if not any(x == k or str(x).startswith(k + ".") for x in dropped)]
                    r.add("dropped", not missing, f"not listed under lowering.dropped: {', '.join(missing)}" if missing else f"dropped {dropped}")

        # invalid requests
        self.stage("invalid")
        if ops:
            op = ops[0]["contract"]
            self.op = ops[0]
            reply, _, why = w.request("run", {"op": op, "options": {}}, self.timeout)
            code = (reply or {}).get("error", {}).get("code") if reply else None
            r.add("invalid", code == "invalid", "" if code == "invalid" else (why or f"a run without items answered {json.dumps(reply)[:160]}, not error code invalid"))
            reply, _, why = self.run_op(op, [{"key": "no-fields"}])
            code = (reply or {}).get("error", {}).get("code") if reply else None
            item_code = (((reply or {}).get("result") or {}).get("items") or [{}])[0].get("error", {}).get("code") if reply and "result" in reply else None
            ok = code == "invalid" or item_code == "invalid"
            r.add("invalid", ok, "" if ok else (why or f"an item with no fields answered {json.dumps(reply)[:160]}, not code invalid"))
            reply, _, why = self.run_op("nothing/1", [])
            code = (reply or {}).get("error", {}).get("code") if reply else None
            r.add("unsupported_op", code == "unsupported", "" if code == "unsupported" else (why or f"a run of an operation it does not do answered {json.dumps(reply)[:160]}"))

        # a failed item does not fail the run, and a cancel in mid-run stops it: on every operation the kit has requests for
        many = sum(has_golden(o["contract"]) for o in ops) > 1
        for o in ops:
            op = o["contract"]
            if not has_golden(op):
                continue
            self.op = o
            self.stage("item_failure")
            self.item_failure(op, o, f"{op}: " if many else "")
            self.stage("cancel")
            if not self.cancel(op, o, f"{op}: " if many else ""):
                break  # the worker is gone

        # shutdown
        self.stage("shutdown")
        reply, _, why = w.request("shutdown", None, self.timeout)
        code = w.wait(10)
        if reply is None or reply.get("result") != {}:
            r.add("shutdown", False, why or f"shutdown answered {json.dumps(reply)[:160]}, not an empty result")
        elif code is None:
            r.add("shutdown", False, "the worker did not exit within 10 s of shutdown")
            w.kill()
        else:
            r.add("shutdown", code == 0, f"exited with code {code}" if code else "")

        # stdin closing ends a worker too (a second, short-lived one)
        with self.start() as w2:
            reply, _, why = w2.request("describe", None, self.timeout)
            w2.close_stdin()
            code = w2.wait(10)
            r.add("exits_on_stdin_close", code is not None, "" if code is not None else "the worker kept running after its stdin closed")
            w.noise += w2.noise
            w.envelope_errors += w2.envelope_errors

        r.add("stdout_clean", not w.noise, f"{len(w.noise)} line(s) on stdout that are not protocol messages, e.g. {w.noise[0]!r}" if w.noise else "")
        for e in w.envelope_errors[:3]:
            r.add("schema", False, e)
        r.add("schema", True)


def run(plugin_dir, python: str = sys.executable, variant: str | None = None, timeout: float = 60.0, load_timeout: float = 600.0,
        weights: dict | None = None) -> Report:
    """Run every check on the plugin in `plugin_dir`, starting its worker with `python`. Returns a Report. `weights` maps
    a weights name of the manifest to a folder that holds them (a real model's download); any other gets an empty folder."""
    return _Kit(Path(plugin_dir).resolve(), python, variant, timeout, load_timeout, weights).go()
