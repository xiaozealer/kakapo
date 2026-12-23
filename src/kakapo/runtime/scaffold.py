"""`kakapo plugins new` and `plugins shim`: the start of a plugin, for any operation the conformance kit has golden
requests for, and its copy of the worker shim.

What `new` writes is made here from the tables below, so it is part of the studio's package and works when Kakapo
is installed rather than run from a checkout. A folder it makes passes the kit as it is, with nothing installed in the
worker's Python beyond the standard library: the worker's stand-in results use the shim's read_audio and write_audio,
which read and write WAV files without numpy or soundfile.

    plugin.toml    the manifest in its short form (wave 1's defaults left out); each [[op]] key says what the studio does
                   with it, and "fill in" marks what only the author knows
    worker.py      load and run_item, a stand-in result and one "your model here"
    _vs_worker.py  the shim, copied unchanged (shim_source())
    LICENSE_SDK    Apache-2.0 for the SDK shim and starter material
    README.md      the next commands
"""
from __future__ import annotations

import importlib.util
import os
import re
import shlex
import textwrap
from dataclasses import dataclass
from pathlib import Path

from kakapo.config import STUDIO_PYTHON

SHIM = "_vs_worker.py"
BACKENDS = ("cpu", "mlx", "cuda")
SHIM_VERSION_LINE = re.compile(r"^SHIM_VERSION\s*=\s*(\d+)", re.M)
# the seven moods the studio's mood step reads (kakapo/emotion.py LABELS, services/steps.py VALUES)
MOODS = ("neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised")


@dataclass(frozen=True)
class Op:
    about: str          # one line for `plugins new --list`
    toml: str           # the [[op]] keys after contract, each "key = value  # what the studio does with it"
    body: str           # run_item's body (indented as a method's), a stand-in result with "your model here"
    step: str = ""      # the studio's step it can answer (services/steps.py)
    step_note: str = ""  # what keeps the scaffold's own declaration from answering that step, when something does
    consts: tuple = ()  # module constants the body uses: "SR", "DIM", "LABELS"


# Each body shows one way an item fails, marked "how an item fails" (a WorkerError with a code of the contracts and
# only the data its section in docs/PLUGINS.md names, or the shim's read_audio raising the contract's own error), and
# has one "# your model here". Each result is the shape of its section's result, flags included. Keys of an [[op]] that
# are optional are written commented out, so they are found here.
SR_LINE = "sample_rate = 24000               # the rate of the files it writes (SR in worker.py): the kit checks each file"
OPS = {
    "speak/1": Op(
        "text in, speech out: in the voice of the item's reference clips (--voice preset: in its own voices)",
        f'''languages = ["en", "zh"]         # the languages it speaks: the studio sends it text in these only
{SR_LINE}
[op.voice]
modes = ["clone"]                 # clone: in the voice of the item's clips (a chapter's narrator needs it) | preset
refs = {{min = 1, max = 1}}         # how many reference clips an item brings
# [op.direction]                  # what it does with each control: native | emulated; one not listed is dropped
# strength = "native"             # (the shim lists a dropped control under lowering.dropped for you)''',
        '''text = item["text"].strip()
if not text:
    raise WorkerError("invalid", "There is no text to speak.")  # how an item fails
# your model here: `text` said in the voice of item["voice"]["refs"][0]["audio"], as samples at SR
samples = tone(0.3 + 0.06 * len(text))
return {"audio": self.write_audio(item, samples, SR), "flags": []}''', consts=("SR",)),
    "design_voice/1": Op(
        "words about a voice and a line in, one take of that new voice saying the line out",
        f'''languages = ["en", "zh"]         # the languages it speaks: the studio sends it lines in these only
{SR_LINE}
# [op.direction]                  # style_text (how this take is said): native | emulated; not listed: dropped
# style_text = "emulated"''',
        '''# your model here: a voice as item["description"] says, saying item["text"], as samples at SR
samples = tone(0.3 + 0.06 * len(item["text"]))
if len(samples) > SR * (5 + 0.2 * len(item["text"])):  # how an item fails: a take far longer than its words
    raise WorkerError("failed", "The take ran on far past its words.", {"reason": "runaway"})
return {"audio": self.write_audio(item, samples, SR), "flags": []}''', consts=("SR",)),
    "edit_speech/1": Op(
        "a recording, its words and edits of spans of them in, the recording changed in the same voice out",
        '''languages = ["en", "zh"]         # the languages of the recordings it edits
sample_rate = 24000               # the rate it works at and writes (SR in worker.py): the kit checks each file''',
        '''x, sr = self.read_audio(item, sr=SR, cut=False)  # the recording, mono floats at SR
if not item.get("edits") and not options.get("instructions") and not options.get("enhance"):
    raise WorkerError("invalid", "There is nothing to change: the item has no edits.")  # how an item fails
# your model here: x changed as item["edits"] say (the stand-in keeps x and lists every edit as dropped)
dropped = [e["kind"] for e in item.get("edits") or []]
audio = self.write_audio(item, x, sr)
return {"audio": audio, "said": item["text"], "lowering": {"dropped": dropped}, "flags": []}''', consts=("SR",)),
    "sfx/1": Op(
        "words about a sound in, that sound effect out, as long as asked",
        f'''{SR_LINE}
# languages = ["en"]              # the languages its descriptions may be in''',
        '''if not item.get("prompt") or not item.get("dur_s"):
    raise WorkerError("invalid", "The item needs a prompt and a dur_s.")  # how an item fails
# your model here: the sound item["prompt"] describes, item["dur_s"] seconds long, as samples at SR
samples = tone(float(item["dur_s"]), hz=440.0)
return {"audio": self.write_audio(item, samples, SR), "flags": []}''', consts=("SR",)),
    "music/1": Op(
        "words about music (and lyrics to sing) in, that music out, as long as asked",
        f'''{SR_LINE}
# languages = ["en", "zh"]        # the languages of the lyrics it sings
[op.controls]                     # what it does with each: native | emulated | none
dur_s = "native"                  # makes music as long as the item's dur_s
# lyrics = "native"               # sings the item's lyrics''',
        '''if not item.get("prompt") or not item.get("dur_s"):
    raise WorkerError("invalid", "The item needs a prompt and a dur_s.")  # how an item fails
# your model here: the music item["prompt"] describes, item["dur_s"] seconds long, as samples at SR
samples = tone(float(item["dur_s"]), hz=330.0)
lowering = {"applied": ["prompt", "dur_s"], "dropped": ["lyrics"] if item.get("lyrics") else []}
return {"audio": self.write_audio(item, samples, SR), "lowering": lowering, "flags": []}''',
        consts=("SR",)),
    "separate/1": Op(
        "a recording in, one file per stem out (speech, music, other), each as long as the recording",
        '''stems = ["speech", "music", "other"]  # the stems it makes; the studio's step keeps the voice, "speech"''',
        '''x, sr = self.read_audio(item, mono=False, cut=False)  # frames x channels (how an item fails: unreadable)
# your model here: x split into item["stems"] (the stand-in: all of it is speech, the rest silence)
stems = {s: x if s == "speech" else [[0.0] * len(f) for f in x] for s in item["stems"]}
return {"stems": {s: self.write_audio(item, y, sr, key=("out", s)) for s, y in stems.items()}, "flags": []}''',
        step="separate"),
    "transcribe/1": Op(
        "a recording in, its words with their times out",
        '''languages = ["en", "zh"]         # the languages it hears; an item may also ask it to find out (lang null)
# untimed = true                  # it skips timing when an item asks times = false (the judge step needs it ...
# own_text = true                 # ... and this: every answer gives `text`, the model's own whole text)''',
        '''x, sr = self.read_audio(item)  # mono floats (how an item fails: no recording there, or unreadable)
# your model here: the words heard in x, with their times in seconds (none for words: words [] and a flag)
text, dur = "stand-in words", round(len(x) / sr, 3)
seg = {"id": "0", "start": 0.0, "end": dur, "text": text, "speaker": None, "words": []}
return {"lang": item.get("lang") or "en", "text": text, "segments": [seg], "flags": ["no_word_times"]}''',
        step="asr"),
    "embed_speaker/1": Op(
        "a recording of one speaker in, a voiceprint (a vector) out",
        '''dim = 192                         # the numbers in each vector: the kit checks every vector has this many
space = "{id}"            # what its vectors mean: the studio compares a vector only with ones of the same space
sample_rate = 16000               # the rate it hears at (read_audio's sr in worker.py)
# max_s = 30                      # the longest part it hears whole; a longer one is heard on its first max_s seconds''',
        '''# its start..end, mono floats at 16 kHz; how an item fails: shorter than 0.5 s, or silent (invalid)
x, sr = self.read_audio(item, sr=16000, shortest_s=0.5, silent_ok=False)
# your model here: the voiceprint of x, DIM numbers
vector = [1.0] + [0.0] * (DIM - 1)
return {"vector": vector, "normalised": True, "flags": []}''',
        step="voiceprint", step_note='the voiceprint step uses it only with space = "funasr.campplus:mean-1.5s"', consts=("DIM",)),
    "score_quality/1": Op(
        "a recording of speech in, one number for how well it sounds out",
        '''measure = "{id}"          # what the score means; only "utmos22-strong" answers the studio's quality step
scale = {lowest = 1, highest = 5, better = "higher"}  # where scores lie: the kit checks every score is on it
sample_rate = 16000               # the rate it hears at (read_audio's sr in worker.py)
# max_s = 30                      # the longest part it scores whole; a longer one is scored on its first max_s seconds''',
        '''# its start..end, mono floats at 16 kHz; how an item fails: shorter than 0.2 s, or silent (invalid)
x, sr = self.read_audio(item, sr=16000, shortest_s=0.2, silent_ok=False)
# your model here: how well x sounds, on the scale of plugin.toml
score = 3.0
return {"score": score, "flags": []}''',
        step="quality", step_note='the quality step uses it only with measure = "utmos22-strong"'),
    "emotion/1": Op(
        "a clip of speech in, how strongly each mood is heard in it out",
        '''labels = [{moods}]  # every mood its scores name (these seven: the studio's mood step)
# max_s = 30                      # the longest clip it hears whole; a longer one is scored on its first max_s seconds''',
        '''x, sr = self.read_audio(item)  # the clip, mono floats (how an item fails: not there, or unreadable)
# your model here: how strongly each of LABELS is heard in x, from 0 to 1, adding up to about 1
scores = {label: 1 / len(LABELS) for label in LABELS}
return {"scores": scores, "flags": []}''',
        step="emotion", consts=("LABELS",)),
    "diarize/1": Op(
        "a recording in, who speaks when out",
        '''max_speakers = 4                  # the most speakers it tells apart (the kit holds every answer to it)
# overlap = true                  # its turns may overlap (two people speaking at once)''',
        '''x, sr = self.read_audio(item)  # mono floats (how an item fails: no recording there, or unreadable)
# your model here: the turns of each speaker in x, labelled "0", "1", ... (the one who speaks most first)
if not any(x):  # no speech: no turns, and the flag
    return {"turns": [], "speakers": [], "flags": ["no_speech"]}
turns = [{"start": 0.0, "end": round(len(x) / sr, 3), "speaker": "0"}]
return {"turns": turns, "speakers": ["0"], "flags": []}''',
        step="diarize"),
    "chat/1": Op(
        "a message in, the model's answer out, as text (as JSON that fits a schema, when the item gives one)",
        '''# json_schema = "prompted"        # how it keeps an answer to an item's schema: constrained | prompted | none''',
        '''prompt = item["prompt"]
if len(prompt) > 100_000:
    raise WorkerError("invalid", "The message is too long.")  # how an item fails
# your model here: the answer to `prompt`, at most item["max_tokens"] tokens (cut there: flag "cut_off")
text = "A stand-in answer."
usage = {"prompt_tokens": len(prompt.split()), "completion_tokens": len(text.split())}
return {"text": text, "usage": usage, "flags": []}''',
        step="chat"),
    "enhance/1": Op(
        "a recording in, the same recording cleaned up (noise and room echo out) out, exactly as long",
        '''# sample_rate = 48000             # the rate of the files it writes: the kit then checks each file has it''',
        '''x, sr = self.read_audio(item, cut=False)  # mono floats (how an item fails: not there, or unreadable)
# your model here: x with its noise and room echo taken out, exactly as long as x
return {"audio": self.write_audio(item, x, sr), "flags": []}'''),
    "convert_voice/1": Op(
        "a recording in, the same performance (speech or singing) in the voice of a clip out, exactly as long",
        '''# sample_rate = 44100             # the rate of the files it writes: the kit then checks each file has it
[op.voice]
modes = ["clone"]                 # it converts to the voice of the item's clip
refs = {min = 1, max = 1}         # how many reference clips an item brings''',
        '''x, sr = self.read_audio(item, cut=False)  # mono floats (how an item fails: not there, or unreadable)
target = item["voice"]["refs"][0]["audio"]  # the clip of the voice to change it to
# your model here: x in the voice of `target`, item["pitch_shift"] semitones up (the stand-in keeps x)
lowering = {"dropped": ["voice", "pitch_shift"]}  # what it did with each: applied | approximated | dropped
return {"audio": self.write_audio(item, x, sr), "lowering": lowering, "flags": []}'''),
    "translate/1": Op(
        "text in segments in, each segment in another language out (its id kept, so times carry over)",
        '''languages = ["en", "zh"]         # the languages it translates between: the studio asks only for these''',
        '''if not item.get("to") or not isinstance(item.get("segments"), list):
    raise WorkerError("invalid", "The item needs a language (to) and segments.")  # how an item fails
# your model here: each segment's text from item["from"] into item["to"], short enough to say in its dur_s
segments = [{"id": s["id"], "text": f"[{item['to']}] {s['text']}"} for s in item["segments"]]
return {"segments": segments, "flags": []}'''),
}
# speak/1 with --voice preset: a model that speaks in its own voices only. It is not offered as a chapter's narrator
# (services/speak.py narrates() needs "clone"); clips an item brings are listed under lowering.dropped, never an error.
SPEAK_PRESET = Op(
    OPS["speak/1"].about,
    f'''languages = ["en", "zh"]         # the languages it speaks: the studio sends it text in these only
{SR_LINE}
[op.voice]
modes = ["preset"]                # preset: in its own voices only, so never a chapter's narrator (that needs clone)
# [op.direction]                  # what it does with each control: native | emulated; one not listed is dropped
# strength = "native"             # (the shim lists a dropped control under lowering.dropped for you)''',
    '''text = item["text"].strip()
if not text:
    raise WorkerError("invalid", "There is no text to speak.")  # how an item fails
# your model here: `text` said in one of its own voices (for item["lang"]), as samples at SR
samples = tone(0.3 + 0.06 * len(text))
clips = (item.get("voice") or {}).get("refs")  # it does not clone: clips sent are dropped, never an error
lowering = {"dropped": ["voice.refs"] if clips else []}
return {"audio": self.write_audio(item, samples, SR), "lowering": lowering, "flags": []}''', consts=("SR",))
VOICES = ("clone", "preset")  # --voice: whose voice speak/1 speaks in
CONSTS = {"SR": "SR = 24000  # the rate of the audio your model makes",
          "DIM": "DIM = 192  # as dim in plugin.toml",
          "LABELS": "LABELS = {moods}  # as labels in plugin.toml"}
TONE = '''def tone(seconds, hz=220.0):
    """A quiet tone at SR: the stand-in for what the model makes."""
    return [0.2 * math.sin(2 * math.pi * hz * i / SR) for i in range(max(1, int(seconds * SR)))]'''


class Refused(ValueError):
    """What `plugins new` will not make; the message is one plain sentence."""


OPS_DIR = Path(__file__).resolve().parents[1] / "ops"  # the studio's operations: <name>_<version>.json, a schema each
NO_SCAFFOLD = ("no scaffold yet: the conformance kit has no requests for it, so a folder made for it could not be "
               "shown to pass; write one from its section of docs/PLUGINS.md")


def known() -> list:
    """Every operation the studio knows (a schema in kakapo/ops), those with a scaffold first, in OPS's order."""
    found = sorted(re.sub(r"_(\d+)$", r"/\1", f.stem) for f in OPS_DIR.glob("*_*.json") if f.stem != "protocol_1")
    return [*OPS, *(c for c in found if c not in OPS)]


def contract(name: str) -> str:
    """An operation as typed ("score_quality", "score_quality/1") -> its contract; Refused when there is none, or when
    the studio knows it but `new` cannot make it yet."""
    c = name if "/" in name else f"{name}/1"
    if c in OPS:
        return c
    if c in known():
        raise Refused(f"{c}: {NO_SCAFFOLD}.")
    raise Refused(f"There is no operation {name!r}; the operations are {', '.join(OPS)} (`kakapo plugins new --list`).")


def listing() -> str:
    """One line per operation the studio knows: what it is for, or why `new` cannot make it yet."""
    ops = known()
    width = max(map(len, ops))
    return "\n".join(f"{c.ljust(width)}  {OPS[c].about if c in OPS else '(' + NO_SCAFFOLD + ')'}" for c in ops)


def op_def(c: str, voice: str | None = None) -> Op:
    """The scaffold of contract `c`; speak/1's in its preset shape for voice "preset"."""
    return SPEAK_PRESET if c == "speak/1" and voice == "preset" else OPS[c]


def _class_name(pid: str) -> str:
    return "".join(w.capitalize() for w in re.split(r"[^a-z0-9]+", pid.split(".", 1)[1]) if w) or "Plugin"


def _title(pid: str) -> str:
    return " ".join(w.capitalize() for w in re.split(r"[^a-z0-9]+", pid.split(".", 1)[1]) if w)


COL = 34  # where a key's comment starts


def _kv(code: str, why: str = "") -> str:
    """One line of plugin.toml: the key and value, then what it is for, from column COL."""
    return (code.ljust(COL - 2) + "  # " + why) if why else code


def _op_lines(pid: str, o: Op) -> list:
    moods = ", ".join(f'"{m}"' for m in MOODS)
    out = []
    for line in o.toml.replace("{id}", pid).replace("{moods}", moods).splitlines():
        code, why = (re.split(r"\s{2,}# ", line, maxsplit=1) + [""])[:2]
        out.append(_kv(code.rstrip(), why))
    return out


def manifest(pid: str, ops: list, backends: list, voice: str | None = None) -> str:
    """plugin.toml for plugin `pid` doing `ops` on `backends` (`voice`: speak/1's, clone or preset)."""
    lines = [
        "# What the studio knows of this plugin before it starts its worker (docs/PLUGINS.md). \"fill in\" marks what only",
        "# you know; `kakapo plugins check <folder>` says what is missing or wrong.",
        "[plugin]",
        f'id = "{pid}"',
        f'name = "{_title(pid)}"',
        'version = "0.1.0"',
        _kv('code_licence = "fill in"', 'the licence of this folder\'s code, such as "MIT"'),
        "",
        _kv("[about]", "what the studio shows about it"),
        'en = "fill in: what it does, in one sentence for a listener"',
        'zh = "fill in: the same sentence in Chinese"',
        "",
        _kv("[licence]", "of the weights and of what they make: until you fill it in, the cautious answers"),
        _kv('weights = "fill in"', 'the weights\' licence, such as "CC-BY-4.0" ("none": a model with no weights)'),
        _kv('commercial_use = "no"', "yes | conditional | no"),
        _kv('outputs = "non-commercial"', "unrestricted | non-commercial | conditional | attribution"),
        "",
    ]
    shared = [_kv(f'python = "{STUDIO_PYTHON}"', "its environment's Python; packages go in requirements.in, then `plugins lock`"),
              _kv("memory_gb = 1", "the most memory it takes while it runs, in GB (fill in)"),
              _kv(f"# [[{'variant' if len(backends) == 1 else 'variant_defaults'}.weights]]",
                  "what set-up downloads; the worker finds it with self.weights_dir()"),
              _kv('# repo = "publisher/model"', "on Hugging Face"),
              "# size_mb = 1000"]
    if len(backends) == 1:
        lines += ["[[variant]]", _kv(f'backend = "{backends[0]}"', "cpu | mlx (a Mac's GPU) | cuda (NVIDIA)"), *shared]
    else:
        lines += [_kv("[variant_defaults]", "what every [[variant]] below shares"), *shared]
        for b in backends:
            lines += ["", "[[variant]]", f'backend = "{b}"']
    for c in ops:
        lines += ["", "[[op]]", f'contract = "{c}"', *_op_lines(pid, op_def(c, voice))]
    return "\n".join(lines) + "\n"


def _indent(text: str, n: int) -> str:
    return "\n".join((" " * n + x) if x else x for x in text.splitlines())


def worker(pid: str, ops: list, voice: str | None = None) -> str:
    """worker.py: load and run_item, with a stand-in result for each of `ops` (`voice`: speak/1's, clone or preset)."""
    defs = [op_def(c, voice) for c in ops]
    consts = [k for k in ("SR", "DIM", "LABELS") if any(k in o.consts for o in defs)]
    tone = any("tone(" in o.body for o in defs)
    cls = _class_name(pid)
    about = textwrap.fill(f"{_title(pid)}: {', '.join(ops)}. Stand-in results until your model is in (docs/PLUGINS.md).",
                          114, break_on_hyphens=False)
    errors = any("WorkerError" in o.body for o in defs)
    head = [f'"""{about}"""', *(["import math", ""] if tone else []),
            "from _vs_worker import Worker" + (", WorkerError" if errors else "")]
    if consts:
        head += ["", *(CONSTS[k].format(moods="(" + ", ".join(f'"{m}"' for m in MOODS) + ")") for k in consts)]
    run = [_indent(defs[0].body, 8)] if len(ops) == 1 else \
        [x for c, o in zip(ops, defs) for x in (f'        if op == "{c}":', _indent(o.body, 12))]
    klass = [f"class {cls}(Worker):",
             "    def load(self, weights, cache, tmp, options, progress):",
             "        return {}  # load your model here, from self.weights_dir(); import its packages here, not at the top",
             "",
             "    def run_item(self, op, item, options, progress):", *run]
    parts = ["\n".join(head), "\n".join(klass), *([TONE] if tone else []),
             f'if __name__ == "__main__":\n    {cls}().serve()']
    return "\n\n\n".join(parts) + "\n"


# the text `kakapo plugins try` is given for an operation it runs on a text (runtime/plugin_try.py SAID); it runs
# those of plugin_try.HEARD on a recording, and the others not yet: their results are seen in the kit's (`check --run`)
TRY_TEXT = {"speak/1": "Hello there.", "sfx/1": "Rain on a tin roof.", "music/1": "A calm piano tune.",
            "translate/1": "We bake every morning."}
TRY_TO = {"translate/1": " --to zh"}  # what else its try line needs
PRESET_NOTE = ("it speaks in its own voices only, so it is not offered as a chapter's narrator (that needs \"clone\" "
               "in [op.voice] modes)")


def next_commands(pid: str, folder: str, ops: list, voice: str | None = None) -> list:
    """(command, what it is for) of what to do next, in order: write the "fill in" values, the kit, adding the folder
    in place, then `plugins try` on a recording or a text, one line per operation it runs, with a note where the
    studio would not use the plugin for that operation's step (`voice`: speak/1's, clone or preset)."""
    from kakapo.runtime import plugin_try as pt

    f = shlex.quote(folder)
    toml = shlex.quote(str(Path(folder) / "plugin.toml"))
    untried = [c for c in ops if c not in pt.HEARD and c not in pt.SAID]
    seen = (f"; for {', '.join(untried)} it is how to see results (`plugins try` does not run "
            f"{'it' if len(untried) == 1 else 'them'})") if untried else ""
    out = [(f"edit {toml}", 'write each value that says "fill in": check fails and add refuses until then'),
           (f"kakapo plugins check {f} --run", f"the conformance kit, after each edit{seen}"),
           (f"kakapo plugins add {f} --link --setup", "once: the studio uses this folder in place")]
    for c in ops:
        if c in untried:
            continue
        o = op_def(c, voice)
        which = f" --op {c}" if len(ops) > 1 else ""
        if c in pt.SAID:
            cmd = f'kakapo plugins try {f}{which} --text "{TRY_TEXT[c]}"{TRY_TO.get(c, "")}'
            why = "its worker on a text; it prints " + ("each line's translation" if c == "translate/1" else "the WAV it wrote")
        else:
            cmd, why = f"kakapo plugins try {f}{which} clip.wav", "its worker on a recording of yours; it prints the result"
        note = PRESET_NOTE if c == "speak/1" and voice == "preset" else o.step_note
        out.append((cmd, why + (f"; {note}" if note else "")))
    return out


def readme(pid: str, ops: list, voice: str | None = None) -> str:
    cmds = next_commands(pid, ".", ops, voice)
    width = max(len(c) for c, _ in cmds)
    return "\n".join([f"# {pid} · {', '.join(ops)}", "",
                      'Replace the stand-in at "your model here" in worker.py. See docs/PLUGINS.md.', "",
                      *[f"    {c.ljust(width)}  # {why}" for c, why in cmds], "",
                      "SDK starter files and _vs_worker.py · Copyright 2026 Zile Xiao · Apache-2.0. Keep LICENSE_SDK and mark changes.", ""])


# ---------------- the shim
def shim_source() -> Path | None:
    """The SDK's worker shim: sdk/kakapo_plugin/_vs_worker.py beside this source, else the installed
    kakapo_plugin package's, else a bundled plugin's copy (the studio's package carries those; tests keep every
    copy the same file). None when none is found."""
    here = Path(__file__).resolve()
    beside = here.parents[3] / "sdk" / "kakapo_plugin" / SHIM
    if beside.is_file():
        return beside
    try:
        spec = importlib.util.find_spec("kakapo_plugin")
    except (ImportError, ValueError):
        spec = None
    for place in (spec.submodule_search_locations or []) if spec else []:
        if (Path(place) / SHIM).is_file():
            return Path(place) / SHIM
    copies = sorted((here.parents[1] / "plugins").glob(f"*/{SHIM}"))
    return max(copies, key=lambda p: shim_version(p) or 0) if copies else None


def shim_version(file) -> int | None:
    """The SHIM_VERSION a shim file says (1: one from before it said so); None when the file is not there."""
    try:
        text = Path(file).read_text(encoding="utf-8")
    except OSError:
        return None
    m = SHIM_VERSION_LINE.search(text)
    return int(m.group(1)) if m else 1


def shim_state(folder) -> tuple:
    """(same, theirs, ours): whether the folder's shim copy is the SDK's file, and the version of each (theirs None:
    the folder has none)."""
    src = shim_source()
    if src is None:
        raise Refused("The worker shim is not found here (sdk/kakapo_plugin/_vs_worker.py).")
    mine = Path(folder) / SHIM
    same = mine.is_file() and mine.read_bytes() == src.read_bytes()
    return same, shim_version(mine), shim_version(src)


def write_shim(folder) -> None:
    src = shim_source()
    if src is None:
        raise Refused("The worker shim is not found here (sdk/kakapo_plugin/_vs_worker.py).")
    # Keep the SDK terms separate from the plugin author's own LICENSE.
    terms = src.with_name("LICENSE")
    if src.parent.name != "kakapo_plugin":
        # Fallback for an installation with only the bundled worker copies.
        terms = src.parent.parent / "generic.http-speech" / "LICENSE"
    license_file = Path(folder) / "LICENSE_SDK"
    content = terms.read_bytes()
    if license_file.exists():
        if not license_file.is_file() or license_file.read_bytes() != content:
            raise Refused(f"{license_file} already exists with different terms. Check it before refreshing the SDK.")
    else:
        with license_file.open("xb") as stream:
            stream.write(content)
    dest = Path(folder) / SHIM
    tmp = dest.with_name(SHIM + ".part")
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp, dest)


# ---------------- the folder
def make(pid: str, ops: list, backends: list, folder, voice: str | None = None) -> Path:
    """Write a new plugin folder; returns it. `voice` (--voice): whose voice speak/1 speaks in, "clone" (the default:
    the item's clips) or "preset" (its own). Refused for an id that is not publisher.name, an operation the kit has no
    requests for, a voice without speak/1, or a folder that exists and is not empty."""
    from kakapo.runtime import manifest as mf
    from kakapo.runtime import registry as rg

    if not mf.ID.match(pid or ""):
        raise Refused(f"{pid!r} is not a plugin id: write publisher.name in lowercase letters, digits and dashes, like \"me.mymodel\".")
    if (rg.BUNDLED / pid).is_dir():
        raise Refused(f"{pid} is a plugin bundled with the studio; choose another id.")
    ops = list(dict.fromkeys(contract(o) for o in ops))
    if not ops:
        raise Refused("Name the operation it does with --op, such as --op score_quality/1 (`kakapo plugins new --list`).")
    bad = [b for b in backends if b not in BACKENDS]
    if bad:
        raise Refused(f"There is no backend {bad[0]!r}; they are {', '.join(BACKENDS)}.")
    if voice is not None and voice not in VOICES:
        raise Refused(f"There is no voice {voice!r}; it is clone (from the item's clips) or preset (its own voices).")
    if voice is not None and "speak/1" not in ops:
        raise Refused(f"--voice is for speak/1 only: it chooses whose voice text is spoken in (its [op.voice] modes), "
                      f"which {', '.join(ops)} does not do. Leave --voice out, or add --op speak/1.")
    backends = list(dict.fromkeys(backends)) or ["cpu"]
    folder = Path(folder).expanduser()
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise Refused(f"{folder} exists and is not empty; give another folder with --dir, or another id.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.toml").write_text(manifest(pid, ops, backends, voice), encoding="utf-8")
    (folder / "worker.py").write_text(worker(pid, ops, voice), encoding="utf-8")
    write_shim(folder)
    (folder / "README.md").write_text(readme(pid, ops, voice), encoding="utf-8")
    return folder
