# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Zile Xiao
"""The rules of a plugin's manifest (plugin.toml): its keys, their values and their defaults, read and checked into
plain objects. One file, written once and used twice:

    src/kakapo/runtime/manifest_rules.py              the studio (runtime/manifest.py re-exports it)
    sdk/conformance/vs_conformance/manifest_rules.py       the conformance kit, a byte-identical copy

so the studio and the kit can never disagree about a manifest. scripts/sync_rules.py writes the copy and
tests/test_manifest_rules.py fails when it differs. Standard library only, no import of kakapo: the kit runs
without the studio installed (a plugin author's CI runs it alone).

The keys are those of docs/design/CONTRACTS.md section 4 (required) and docs/PLUGINS.md section 1 (optional). Where the
two spell a key differently both are read: a variant's `name` or `id`; `memory_gb` or `memory = {peak_gb, ...}`;
`batch = 4` or `batch = {max = 4, coupled = true}`; a direction control as "native" or, for events,
`{support = "native", vocab = [...]}`; `takes = true` for "native".

Defaults, so that a manifest says only what is its own (expand() writes them in; a key the manifest gives always wins):
- [plugin] protocol = 1; [licence] verified = false.
- [variant_defaults]: a table of keys every [[variant]] inherits, each of which a variant may give again to override
  it (weights included: a variant's own `weights` list replaces the inherited one whole). Its name is a table of its
  own because `[variant.defaults]` is not legal TOML beside an array of [[variant]] tables.
- a variant's `name` is its `backend`; its `platforms` follow the backend (mlx: darwin-arm64, cuda: linux-x86_64
  and, as a preview, windows-x86_64, cpu and remote: any); `entry = "worker.py"`; `lock` is locks/<name>.txt when that file (or locks/<name>.in, or a
  requirements.in, to make it from) is in the folder, and a variant with none of them gets an empty environment:
  a plugin that needs no packages needs no lock file.
- one variant may serve several systems (`platforms = ["linux-x86_64", "windows-x86_64"]`): its lock is then made for all
  of them, with what only one needs marked so. What else differs is said where it differs: a file with `platforms` is
  fetched only there, and `preview` may list the platforms the build is still being tested on. on() is the manifest as
  one platform has it, which is what load() gives.
- a weights entry's `name` is "main"; an [[op]] needs no [op.direction] (a control it does not list is "none").

Two extensions of the format:
- `env = "voxcpm"` in a variant: the studio's existing environment it runs in (models.ENV_HOMES[backend]); it stands in
  for `python` and `lock`. Every bundled plugin names one.
- `protocol = 0` in [plugin], with `module = "some_package.worker"` in each variant instead of `entry`: a legacy
  worker, started as `<env python> -m <module> [args]` and driven by the shapes it spoke before protocol 1. For older
  plugins only: no bundled plugin uses it now, and the studio's own steps and chapter lines ask protocol 1 plugins only.

Two kinds of folder besides a plugin with its own code (docs/design/RUNTIMES.md):
- a runtime, [runtime]: a library that runs many models of its kinds of work, with its worker and environment. It
  does no work of its own ([[op]] may be left out). `families` is the file that says what each family of model it
  knows takes; [[runtime.search]] how Hugging Face is asked for its models of a kind (task, pipeline_tag, library,
  contract); [runtime.match] how a repository is recognised (config keys, the repository's name, weights files),
  read and never run; [runtime.locks] the lock of a family that needs more packages than the runtime's own; `convert`
  the program in its folder that converts a model's weights at set-up (a family's original repository, published in
  another layout).
- a model of a runtime, [model] (runtime, family): data only. Its variants give its weights, memory and platforms
  and nothing that runs: their python, lock, entry and args are the runtime's variant of the same backend (the
  registry fills them in), with the family's lock when the runtime has one. `convert` names the runtime's converter
  its weights go through once they are downloaded; its lock is the runtime's lock of that name.
- a variant run by a runtime (docs/design/ADAPTERS.md): a plugin's [[variant]] may name `runtime` and `family`
  instead of its own worker and environment, which it then takes from the runtime as a model of it does, for that
  variant alone (another variant of the plugin may keep its own entry). `adapter` names a Python file of the plugin's
  folder that the runtime's worker loads to change what it does for this model; only a bundled plugin's adapter is
  run (the registry refuses one elsewhere). Such a variant gives no python, lock, no_deps, entry, module, args or env.

And one table the host reads for today's catalogue, [catalogue] (id, task, speech, default, order): the facts
models.CATALOGUE carries that have no place in the plugin format (registry.catalogue_entries).

Every problem is a ManifestError whose message is one plain sentence naming the file and the key.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

ID =re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
CONTRACT = re.compile(r"^[a-z][a-z0-9_-]*/[0-9]+$")
BACKENDS = ("mlx", "cuda", "cpu", "remote")
# a variant's no_deps: a package by name at one version, so the line can be neither an option of the installer nor an address
PINNED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9._!+-]*$")
NO_DEPS_MOST = 8
# a bundled plugin's no_deps may also be a package at an address of one commit: name @ https://.../<commit>.zip
PINNED_AT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]* @ https://[A-Za-z0-9._/~-]+$")
SUPPORT = ("native", "emulated", "none")
JSON_SCHEMA = ("constrained", "prompted", "none")  # chat/1: how a model keeps an answer to a schema
BETTER = ("higher", "lower")  # score_quality/1: which end of the scale is the better sound
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]*$")  # embed_speaker/1 space, score_quality/1 measure: one word, compared exactly
# separate/1 stems: ids a plugin declares in its own order (vocals, drums, bass, guitar, piano, other, ...). Lowercase so
# they are safe as file names, track names and JSON keys; at most MOST_STEMS
STEM = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MOST_STEMS = 16
CONTROLS = ("style_text", "mood", "exemplar", "events", "strength", "takes", "pace", "pitch", "spans")
MUSIC_CONTROLS = ("lyrics", "dur_s")  # music/1's [op.controls]
NOTES = ("mood", "style_text", "refs", "batch")  # [op.notes]: the studio's controls a model may say a sentence about
# every key an [[op]] table may have: any other is a problem (a typo such as `untimmed` would otherwise pass unread)
OP_KEYS = ("contract", "languages", "sample_rate", "max_chars", "batch", "self_guards", "voice", "direction", "options", "x", "quality",
           "auto", "notes", "labels", "max_s", "max_speakers", "overlap", "json_schema", "untimed", "own_text", "dim", "space", "scale",
           "measure", "stems", "controls")
COMMERCIAL = ("yes", "conditional", "no")
OUTPUTS = ("unrestricted", "non-commercial", "conditional", "attribution")
VOICE_MODES = ("clone", "design", "designed", "preset")
SOURCES = ("huggingface", "script", "library", "url", "external")
CONTENT = re.compile(r"^sha256:[0-9a-f]{64}$")  # the revision of source = "external": the digest of the files that were added
STORES = ("dir", "cache", "separator", "torch_hub")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
WEB = re.compile(r"^(https://[^/\s]+|http://(localhost|127\.0\.0\.1)(:[0-9]+)?)/\S*$")  # where a weights file may be fetched from
UNPACK = ("zip", "tar.gz")  # a [[variant.weights.files]] archive set-up unpacks into its path
PROTOCOLS = (0, 1)
# the kakapo.config functions a weights `folder` may name in an installed plugin: those the bundled manifests use
FOLDER_FUNCTIONS = ("speech_weights_dir", "cuda_weights_dir", "drama3_weights_dir", "breeze_weights_dir", "dots_mlx_weights")
# the defaults (module docstring)
PROTOCOL = 1
VARIANT_DEFAULTS = "variant_defaults"  # the table every [[variant]] inherits
PLATFORMS = {"mlx": ("darwin-arm64",), "cuda": ("linux-x86_64", "windows-x86_64")}  # a backend's platforms when a variant names none; cpu, remote: any
UNTRIED = {"cuda": ["windows-x86_64"]}  # ... and the ones it is then a preview on: its author did not say it runs there
ENTRY = "worker.py"
WEIGHTS_NAME = "main"
# what an operation's [[op]] must say beyond its contract: a vector or a score means nothing without its space or its
# scale and measure. (A speak/1 without languages speaks any; without sample_rate, the rate of its files is not checked.)
OP_NEEDS = {"embed_speaker/1": ("dim", "space"), "score_quality/1": ("scale", "measure")}


def inside(rel: str) -> bool:
    """Whether `rel`, a path a manifest gives, stays inside the plugin folder as written: relative, without `..`."""
    p = Path(rel)
    return bool(rel) and not rel.startswith(("/", "\\", "~")) and not p.is_absolute() and ".." not in p.parts \
        and not re.match(r"^[A-Za-z]:", rel) and "\x00" not in rel


def within(folder, rel) -> Path | None:
    """The file `rel` in `folder` when it is there and, symlinks followed, still inside `folder`; else None."""
    if not rel or not inside(rel):
        return None
    root = Path(folder).resolve()
    try:
        p = (root / rel).resolve()
    except (OSError, RuntimeError):
        return None
    return p if p.is_relative_to(root) else None


def links_leaving(folder) -> list:
    """The symlinks and Windows junctions under `folder` that point outside it (or nowhere it can tell), relative to it."""
    root = Path(folder).resolve()
    out = []
    for d, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(d) / name
            if p.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(p):  # any account can make a junction
                # os.walk can descend into junctions even with followlinks=False.
                if name in dirs:
                    dirs.remove(name)
                try:
                    ok = p.resolve().is_relative_to(root)
                except (OSError, RuntimeError):
                    ok = False
                if not ok:
                    out.append(str(p.relative_to(root)))
    return sorted(out)


class ManifestError(ValueError):
    """A manifest that cannot be used: `file` and `key` say where, the message says what, in one sentence."""

    def __init__(self, file, key, problem):
        self.file, self.key = str(file), key
        super().__init__(f"{file}: {key} {problem}.")


@dataclass(frozen=True)
class About:
    en: str
    zh: str
    good_for: tuple = ()
    not_for: tuple = ()
    examples: tuple = ()


@dataclass(frozen=True)
class Licence:
    weights: str                     # the weights' licence, by name ("Apache-2.0", "bilibili Model Use License")
    commercial_use: str              # yes | conditional | no
    outputs: str                     # unrestricted | non-commercial | conditional | attribution
    verified: bool = False           # set by the registry maintainer, never by the plugin
    url: str = ""
    text: str = ""                   # the licence text's file in the plugin folder
    files: tuple = ()                # or: the licence's files in the weights' Hugging Face repo, read from there (setup.py)
    hosted_service: str = ""         # yes | conditional | no; "" when the manifest does not say
    train_on_outputs: str = ""
    redistribute_weights: str = ""
    conditions: tuple = ()


@dataclass(frozen=True)
class File:
    """One file of a weights entry with source = "url": fetched from `url`, checked against `sha256`, kept at `path`
    inside the entry's folder (an archive with `unpack` is unpacked there instead)."""
    path: str
    url: str
    sha256: str
    size_mb: float
    unpack: str = ""
    platforms: tuple = ()            # fetched only on these platforms; empty: on all its variant runs on


@dataclass(frozen=True)
class Weights:
    name: str
    source: str                      # huggingface | script | library | url
    size_mb: float
    repo: str = ""
    revision: str = ""
    upstream: str = ""
    file: str = ""                   # source = "library": the file the library fetches
    store: str = ""                  # how the host keeps it today: dir | cache | separator ("" = not by the host)
    downloader: str = ""             # bundled worker module that prepares a complete snapshot
    shared: str = ""                 # sibling directory shared by versions of a scripted download
    folder: tuple = ()               # store dir: (config function name, *args) of the folder it goes into
    gated: bool = False              # huggingface: the repo is read only by an account that agreed to its terms there
    files: tuple = ()                # source = "url": the File()s, in the entry's own folder or, with store = "torch_hub", PyTorch's hub cache
    skip: tuple = ()                 # huggingface: patterns of the repo's files not downloaded ("*.bin": another copy of the weights)
    only: tuple = ()                 # huggingface: the repo's files downloaded, by pattern, when not all are (one model's of a repo of many)
    owner: str = ""                  # set by the registry, never written: the runtime whose entry this is (kept once, in its folder)


@dataclass(frozen=True)
class Variant:
    name: str
    backend: str                     # mlx | cuda | cpu | remote
    platforms: tuple = ()            # e.g. ("darwin-arm64",); empty: any
    python: str = ""
    lock: str = ""
    no_deps: tuple = ()             # pinned packages installed after the lock, each without its dependencies
    entry: tuple = ()                # protocol 1: argv after the env python, the first a file in the plugin folder
    module: str = ""                 # protocol 0: started as <env python> -m <module> <args>
    args: tuple = ()
    env: str = ""                    # one of the studio's own environments (models.ENV_HOMES[backend]); made from the runtime lock
    memory_gb: float = 0.0           # peak
    load_gb: float | None = None
    measured: bool = False
    measured_on: str = ""
    load_s: float | None = None
    network: str = "install"
    stack: str = ""
    weights: tuple = ()
    runtime: str = ""                # run by this runtime (its id), as a model of it: ADAPTERS.md
    family: str = ""                 # ... loaded as this family of the runtime's
    adapter: str = ""                # ... with this file of the plugin's folder loaded by the runtime's worker
    code: str = ""                   # set by the registry, never written: the folder of the runtime that runs it
    preview: bool | tuple = False    # still being tested there: the studio marks it experimental and picks a tested build
                                     # before it. A tuple names the platforms it is so on
    needs_gpu: bool = False          # it cannot fall back to the processor: not offered without its backend's GPU

    @property
    def size_mb(self) -> float:
        return sum(w.size_mb for w in self.weights)

    def previewed(self, platform) -> bool:
        """Whether it is still a preview on `platform`."""
        return self.preview if isinstance(self.preview, bool) else platform in self.preview

    def released(self):
        """This variant as it is offered while previews are not: without the platforms it is a preview on. None when
        it is one everywhere."""
        if not self.preview:
            return self
        left = () if self.preview is True else tuple(p for p in self.platforms if p not in self.preview)
        return replace(self, platforms=left, preview=False) if left else None


@dataclass(frozen=True)
class Preset:
    """One of a preset-voice model's own voices ([op.voice] presets): its id as the model takes it, the name shown, and
    the gender and language it is for, when known (a chapter's voices are given one by those)."""
    id: str
    label: str = ""
    gender: str = ""  # female | male | "" (not known)
    lang: str = ""


@dataclass(frozen=True)
class Voice:
    modes: tuple = ()
    refs_min: int = 0
    refs_max: int = 0
    needs_text: bool = False
    seconds: tuple = ()
    mood_matched: bool = False
    bank: str = "none"
    presets: tuple = ()  # Preset: the model's own voices, which a chapter's voices are given (modes has "preset")
    default_preset: str = ""


@dataclass(frozen=True)
class Scale:
    """score_quality/1: the range a score lies in and which end is better."""
    lowest: float
    highest: float
    better: str = "higher"           # higher | lower


@dataclass(frozen=True)
class Op:
    contract: str                    # "speak/1"
    languages: tuple = ()
    sample_rate: int | None = None
    max_chars: int | None = None
    batch: int = 1
    batch_coupled: bool = False
    self_guards: tuple = ()
    voice: Voice | None = None
    direction: dict = field(default_factory=dict)   # control -> native | emulated | none (every control in CONTROLS)
    events: tuple = ()               # the event kinds it can make
    conflicts: tuple = ()
    prompting: dict = field(default_factory=dict)
    # [op.direction.vocabulary]: the words this model understands for a degree or a pitch, by kind and language
    # ({"degree": {"en": {"slight": [...], ...}}}). Studio writes these words into a direction; it has none of its own.
    vocabulary: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    x: dict = field(default_factory=dict)            # [op.x]: the plugin's own controls (direction.x[<plugin id>]), by name
    quality: float | None = None     # a rank for automatic choice: higher is better
    auto: bool = True                # false: chosen only when named (select.choose), never offered as a chapter's speech model
    event_labels: dict = field(default_factory=dict)  # [op.direction] events labels: how the page shows a sound, {name: label}
    notes: dict = field(default_factory=dict)  # [op.notes]: {control: {"en", "zh"}}, what the page says at that control of this model
    stems: tuple = ()                # separate/1: the stems it can make
    controls: dict = field(default_factory=dict)  # music/1 [op.controls]: control -> native | emulated | none
    # What the listening and chat contracts let a plugin say about its model (docs/design/CONTRACTS.md, section 8):
    labels: tuple = ()               # emotion/1: every label its scores can name
    max_s: float | None = None       # emotion/1: the longest clip it hears whole; a longer one is cut there and flagged;
                                     # music/1 and sfx/1: the most it makes at once (a longer step goes to another model)
    max_speakers: int | None = None  # diarize/1: the most speakers it can tell apart
    overlap: bool = False            # diarize/1: its turns may overlap (two people speaking at once)
    json_schema: str = ""            # chat/1: how an answer is kept to a schema: constrained | prompted | none
    # transcribe/1's two additions within version 1, and the facts of the voiceprint and quality contracts (section 8);
    # sample_rate (the rate it works at) and max_s (the longest part it hears whole) are read for these too:
    untimed: bool = False            # transcribe/1: honours times = false (skips timing, answers with text only)
    own_text: bool = False           # transcribe/1: every answer carries text, the model's own whole text
    dim: int | None = None           # embed_speaker/1: the numbers in a vector
    space: str = ""                  # embed_speaker/1: the embedding space; vectors of two spaces are never compared
    scale: Scale | None = None       # score_quality/1: lowest, highest and which way is better
    measure: str = ""                # score_quality/1: what the score measures; scores of two measures are never compared

    @property
    def name(self) -> str:
        return self.contract.split("/")[0]


@dataclass(frozen=True)
class Search:
    """How a runtime asks Hugging Face for its models of one kind of work."""
    task: str                        # the kind of work (the studio's TASKS), e.g. "speech"
    pipeline_tag: str                # the Hub's tag for it, e.g. "text-to-speech"
    library: str = ""                # the Hub's filter for the weights the runtime loads, e.g. "mlx"
    contract: str = ""               # the operation its models serve, e.g. "speak/1"
    tags: tuple = ()                 # Hub tags asked for as well, each on its own ("diffusers:AceStepPipeline"): models that name no task
    listed: bool = False             # the runtime lists its models itself (its families file names each one's files): Hugging Face is not searched


@dataclass(frozen=True)
class Runtime:
    """[runtime]: a library that runs many models; its models' folders hold data only ([model])."""
    families: str                    # the file in the runtime's folder that says what each family takes
    search: tuple = ()               # Search, one per kind of work
    config: tuple = ("model_type", "architecture")  # [runtime.match] config.json keys that name a family, in order
    name: bool = True                # [runtime.match] else a part of the repository's name
    weights: tuple = ("*.safetensors",)  # [runtime.match] the files a repository must have (globs)
    skip: tuple = ()                 # [runtime.match] its files a model of it never downloads (globs: other copies of the weights)
    locks: dict = field(default_factory=dict)  # [runtime.locks] family (or converter) -> its lock in the runtime's folder
    convert: str = ""                # the program in its folder that converts a model's weights at set-up ("" none)

    def tasks(self) -> list:
        return [x.task for x in self.search]


@dataclass(frozen=True)
class ModelOf:
    """[model]: the runtime a data-only folder is run by, and the family it is loaded as."""
    runtime: str
    family: str
    convert: str = ""                # the runtime's converter its weights (entry "main") go through at set-up ("" none)
    program: str = ""                # set by the registry, never written: the runtime's [runtime] convert, in its folder


@dataclass(frozen=True)
class BookWorkflow:
    """A data-only plugin. Studio executes the reviewed steps against the user's chosen chapters."""
    title_zh: str
    steps: tuple
    layers: tuple
    place_voices: bool
    sparse_music: bool
    soft_backing: bool
    preview_lines: int


def _book_workflow(r, data):
    where = "[book_workflow]"
    spec = r.table(data, "book_workflow", where)
    if set(data) - {"plugin", "about", "licence", "book_workflow"}:
        r.fail(where, "must be a standalone workflow without workers, models or other operations")
    if set(spec) - set(BookWorkflow.__annotations__):
        r.fail(where, "has an unknown setting")
    order = ("split", "cast", "direct", "generate", "score", "export")
    steps = r.strs(spec, "steps", where, required=True, choices=order)
    if "score" not in steps or steps != tuple(k for k in order if k in steps):
        r.fail(where, "must include score and use each step once in production order")
    if "generate" not in steps and set(steps).intersection(("split", "cast", "direct")):
        r.fail(where, "requires generate after preparing narration")
    layers = r.strs(spec, "layers", where, required=True, choices=("music", "ambience", "effects"))
    if not layers or len(set(layers)) != len(layers):
        r.fail(where, "must choose distinct backing layers")
    count = r.int(spec, "preview_lines", where, required=False, default=8, minimum=1)
    if count > 20:
        r.fail(where, "preview_lines must be at most 20")
    return BookWorkflow(r.str(spec, "title_zh", where), steps, layers,
                        r.bool(spec, "place_voices", where, required=False),
                        r.bool(spec, "sparse_music", where, required=False, default=True),
                        r.bool(spec, "soft_backing", where, required=False), count)


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    protocol: int
    code_licence: str
    about: About
    licence: Licence
    variants: tuple
    ops: tuple
    homepage: str = ""
    catalogue: dict = field(default_factory=dict)
    file: str = ""
    folder: str = ""
    runtime: Runtime | None = None   # [runtime]: this folder is a runtime
    model: ModelOf | None = None     # [model]: this folder is a model of a runtime, data only
    book_workflow: BookWorkflow | None = None
    skills: tuple = ()               # [plugin] skills: markdown files of workflow guidance for the assistant

    def op(self, op):
        """The operation `op` ("speak" or "speak/1"), or None."""
        return next((o for o in self.ops if o.contract == op or o.name == op), None)

    def serves(self, op) -> bool:
        return self.op(op) is not None

    def on(self, platform=None):
        """This manifest as `platform` (default: this computer) has it: each variant with the files that platform needs.
        A variant that does not run there is given as its first platform has it."""
        here = platform or current_platform()
        return replace(self, variants=tuple(_variant_on(v, here) for v in self.variants))

    def variant_for(self, backend, platform=None):
        """The variant to run with `backend` on `platform` ("darwin-arm64"; None: any), or None. A variant of the backend
        itself first; else one for the CPU, then a remote one."""
        for b in (backend, "cpu", "remote"):
            for v in self.variants:
                if v.backend == b and (platform is None or not v.platforms or platform in v.platforms):
                    return v
        return None


def _variant_on(v, here):
    if v.platforms and here not in v.platforms:
        here = v.platforms[0]
    weights = []
    for w in v.weights:
        if any(f.platforms for f in w.files):
            files = tuple(f for f in w.files if not f.platforms or here in f.platforms)
            w = replace(w, files=files, size_mb=round(sum(f.size_mb for f in files), 3))
        weights.append(w)
    return replace(v, weights=tuple(weights))


def _preview(r, v, where, platforms):
    """`preview`: true, or the ones of the variant's platforms it is a preview on."""
    if not isinstance(v.get("preview"), list):
        return r.bool(v, "preview", where, required=False)
    named = r.strs(v, "preview", where)
    if not named or not set(named) <= set(platforms):
        r.fail(f"{where} preview", "must be true, false or a list of some of the variant's own platforms")
    return named


# ---------------- reading
class _Reader:
    def __init__(self, file, trusted=True):
        self.file = file
        self.trusted = trusted  # False for an installed (not bundled) plugin: its weights folders are limited

    def fail(self, key, problem):
        raise ManifestError(self.file, key, problem)

    def table(self, data, key, where, required=True):
        v = data.get(key)
        if v is None:
            if required:
                self.fail(f"[{where}]", "is missing")
            return {}
        if not isinstance(v, dict):
            self.fail(f"[{where}]", "must be a table")
        return v

    def str(self, data, key, where, required=True, default="", choices=None):
        v = data.get(key)
        if v is None:
            if required:
                self.fail(f"{where} {key}", "is missing")
            return default
        if not isinstance(v, str) or (required and not v.strip()):
            self.fail(f"{where} {key}", "must be a non-empty string")
        if choices and v not in choices:
            self.fail(f"{where} {key}", f"must be one of {', '.join(choices)}, not {v!r}")
        return v

    def bool(self, data, key, where, required=True, default=False):
        v = data.get(key)
        if v is None:
            if required:
                self.fail(f"{where} {key}", "is missing")
            return default
        if not isinstance(v, bool):
            self.fail(f"{where} {key}", "must be true or false")
        return v

    def num(self, data, key, where, required=True, default=None, minimum=0):
        v = data.get(key)
        if v is None:
            if required:
                self.fail(f"{where} {key}", "is missing")
            return default
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < minimum:
            self.fail(f"{where} {key}", f"must be a number of at least {minimum}")
        return v

    def int(self, data, key, where, required=True, default=None, minimum=0):
        v = self.num(data, key, where, required, default, minimum)
        if v is not None and not isinstance(v, int):
            self.fail(f"{where} {key}", "must be a whole number")
        return v

    def strs(self, data, key, where, required=False, choices=None):
        v = data.get(key)
        if v is None:
            if required:
                self.fail(f"{where} {key}", "is missing")
            return ()
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            self.fail(f"{where} {key}", "must be a list of strings")
        if choices:
            bad = [x for x in v if x not in choices]
            if bad:
                self.fail(f"{where} {key}", f"may hold only {', '.join(choices)}, not {bad[0]!r}")
        return tuple(v)


def _yes_no(r, data, key, where):
    v = data.get(key)
    if isinstance(v, bool):
        return "yes" if v else "no"
    return r.str(data, key, where, required=False, choices=COMMERCIAL)


def _about(r, data):
    a = r.table(data, "about", "about")
    examples = a.get("examples", [])
    if not isinstance(examples, list) or not all(isinstance(x, dict) for x in examples):
        r.fail("[about] examples", "must be a list of tables")
    return About(en=r.str(a, "en", "[about]"), zh=r.str(a, "zh", "[about]"), good_for=r.strs(a, "good_for", "[about]"),
                 not_for=r.strs(a, "not_for", "[about]"), examples=tuple(examples))


def _licence(r, data):
    lic = r.table(data, "licence", "licence")
    w = "[licence]"
    outputs = lic.get("outputs")
    if isinstance(outputs, str):
        outputs = outputs.replace("_", "-")
    verified = lic.get("verified", False)
    if not isinstance(verified, (bool, str)):
        r.fail(f"{w} verified", "must be true, false or a string")
    conditions = lic.get("conditions", [])
    if not isinstance(conditions, list):
        r.fail(f"{w} conditions", "must be a list")
    text = r.str(lic, "text", w, required=False)
    if text and not inside(text):
        r.fail(f"{w} text", "must be a file inside the plugin folder")
    files = r.strs(lic, "files", w)
    if any(not inside(f) for f in files):  # a path in the repo, never one that climbs out of it
        r.fail(f"{w} files", "must be files of the weights' repo, as paths inside it")
    return Licence(
        weights=r.str(lic, "weights", w) if "weights" in lic or "name" not in lic else r.str(lic, "name", w),
        commercial_use=r.str(lic, "commercial_use", w, choices=COMMERCIAL),
        outputs=r.str({"outputs": outputs} if outputs is not None else {}, "outputs", w, choices=OUTPUTS),
        verified=bool(verified),  # a key the format no longer has is read past, as any unknown key of [licence]
        url=r.str(lic, "url", w, required=False),
        text=text,
        files=files,
        hosted_service=_yes_no(r, lic, "hosted_service", w),
        train_on_outputs=_yes_no(r, lic, "train_on_outputs", w),
        redistribute_weights=_yes_no(r, lic, "redistribute_weights", w),
        conditions=tuple(conditions))


def _weights(r, data, where):
    platforms = r.strs(data, "platforms", where)
    out = []
    items = data.get("weights", [])
    if not isinstance(items, list):
        r.fail(f"{where} weights", "must be a list of [[variant.weights]] tables")
    for i, w in enumerate(items):
        at = f"{where} weights #{i + 1}"
        if not isinstance(w, dict):
            r.fail(at, "must be a table")
        source = w.get("source")
        source = "huggingface" if source == "hf" else source
        source = r.str({"source": source} if source is not None else {}, "source", at, choices=SOURCES)
        folder = w.get("folder", ())
        if isinstance(folder, str):
            folder = (folder,)
        elif isinstance(folder, list) and folder and all(isinstance(x, str) for x in folder):
            folder = tuple(folder)
        elif folder != ():
            r.fail(f"{at} folder", "must be a function name or a list of a function name and its arguments")
        if folder and not r.trusted and folder[0] not in FOLDER_FUNCTIONS:
            r.fail(f"{at} folder", f"names {folder[0]!r}; an installed plugin may name only {', '.join(FOLDER_FUNCTIONS)}")
        store = r.str(w, "store", at, required=False, choices=STORES)
        if store == "dir" and not folder:
            r.fail(f"{at} folder", f"is needed for store = {store!r}")
        repo = r.str(w, "repo", at, required=source == "huggingface")
        downloader = r.str(w, "downloader", at, required=False)
        shared = r.str(w, "shared", at, required=False)
        if downloader and (not r.trusted or source != "script" or store != "dir" or not repo
                           or not all(part.isidentifier() for part in downloader.split("."))):
            r.fail(f"{at} downloader", "must name a bundled worker module for a scripted directory download with a repo")
        if shared and (not downloader or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", shared)):
            r.fail(f"{at} shared", "must name a sibling cache directory for a downloader")
        if source == "external":  # a folder the user chose here: only Kakapo writes this, and it names no place to look
            if not r.trusted:
                r.fail(f"{at} source", "cannot be external: only the user adds a folder of this computer, in Kakapo")
            if set(w) - {"name", "source", "revision", "size_mb"} or not CONTENT.match(str(w.get("revision"))):
                r.fail(at, 'takes only a name, a size and revision = "sha256:..." for source = "external"')
        files = _files(r, w, at, source, store, platforms)
        size = r.num(w, "size_mb", at, required=not files)
        out.append(Weights(name=r.str(w, "name", at, required=False, default="main"), source=source,
                           size_mb=round(sum(f.size_mb for f in files), 3) if size is None else size, repo=repo,
                           revision=r.str(w, "revision", at, required=False), upstream=r.str(w, "upstream", at, required=False),
                           file=r.str(w, "file", at, required=source == "library"), store=store, folder=folder,
                           gated=bool(r.bool(w, "gated", at, required=False)), files=files, skip=r.strs(w, "skip", at),
                           only=r.strs(w, "only", at), downloader=downloader, shared=shared))
        if out[-1].gated and source != "huggingface":
            r.fail(f"{at} gated", "is for weights from Hugging Face")
        if out[-1].skip and source != "huggingface":
            r.fail(f"{at} skip", "is for weights from Hugging Face")
        if out[-1].only and source != "huggingface":
            r.fail(f"{at} only", "is for weights from Hugging Face")
    names = [w.name for w in out]
    if len(set(names)) != len(names):
        r.fail(f"{where} weights", "must give each weights entry its own name")
    return tuple(out)


def _files(r, w, at, source, store, platforms=()):
    """The [[variant.weights.files]] of an entry: required with source = "url", allowed with nothing else. Each names a
    web address (https), the sha256 of what it serves, its size and where it goes inside the entry's folder."""
    items = w.get("files")
    if source != "url":
        if items is not None:
            r.fail(f"{at} files", 'are for weights with source = "url"')
        if store == "torch_hub":
            r.fail(f"{at} store", 'torch_hub is for weights with source = "url"')
        return ()
    if store not in ("", "torch_hub"):
        r.fail(f"{at} store", f'must be torch_hub or left out for source = "url", not {store!r}')
    if not isinstance(items, list) or not items or not all(isinstance(f, dict) for f in items):
        r.fail(f"{at} files", 'must be one or more [[variant.weights.files]] tables for source = "url"')
    out = []
    for j, f in enumerate(items):
        where = f"{at} files #{j + 1}"
        named = r.strs(f, "platforms", where)  # may name others than the variant's: [variant_defaults] lists every system's
        path = r.str(f, "path", where)
        if not inside(path) or path.strip("/") in ("", "."):
            r.fail(f"{where} path", "must be a path inside the weights' folder, without ..")
        url = r.str(f, "url", where)
        if not WEB.match(url):
            r.fail(f"{where} url", "must be an https:// address (or http:// on this computer, to try a plugin out)")
        sha = r.str(f, "sha256", where).lower()
        if not SHA256.match(sha):
            r.fail(f"{where} sha256", "must be the file's SHA-256, 64 hexadecimal digits")
        out.append(File(path=path.strip("/"), url=url, sha256=sha, size_mb=r.num(f, "size_mb", where),
                        unpack=r.str(f, "unpack", where, required=False, choices=UNPACK), platforms=named))
    for here in platforms or ("this computer",):
        paths = [f.path for f in out if not f.platforms or here in f.platforms]
        if not paths:
            r.fail(f"{at} files", f"has no file for {here}, which is one of the variant's platforms")
        if any(a == b or a.startswith(b + "/") for i, a in enumerate(paths) for b in paths[:i] + paths[i + 1:]):
            r.fail(f"{at} files", "must each have a path of its own, none inside another")
    return tuple(out)


BORROWED = ("python", "lock", "no_deps", "entry", "module", "args", "env", "needs_gpu")  # what a model's variant takes from its runtime


def _variant(r, v, i, protocol, envs, borrowed=False):
    """One [[variant]]. borrowed: a model of a runtime's ([model]), whose code and environment are the runtime's."""
    where = f"[[variant]] #{i + 1}"
    if not isinstance(v, dict):
        r.fail(where, "must be a table")
    name = v.get("name", v.get("id"))
    name = r.str({"name": name} if name is not None else {}, "name", where)
    where = f"[[variant]] {name!r}"
    backend = r.str(v, "backend", where, choices=BACKENDS)
    if borrowed and "runtime" in v:
        r.fail(f"{where} runtime", "cannot be given in a model of a runtime ([model] runtime names the runtime of every variant)")
    if "runtime" in v:
        return _runtime_variant(r, v, where, name, backend)
    for k in ("family", "adapter"):
        if k in v:
            r.fail(f"{where} {k}", "needs runtime: the runtime that runs this variant, like runtime = \"kakapo.mlx-audio\"")
    if borrowed:
        given = next((k for k in BORROWED if k in v), None)
        if given:
            r.fail(f"{where} {given}", "comes from the runtime this model is run by ([model] runtime): leave it out")
        if backend == "remote":
            r.fail(f"{where} backend", "cannot be remote for a model of a runtime: the runtime runs it here")
        return Variant(name=name, backend=backend, platforms=r.strs(v, "platforms", where), memory_gb=r.num(v, "memory_gb", where),
                       measured=r.bool(v, "measured", where, required=False), load_s=r.num(v, "load_s", where, required=False),
                       weights=_weights(r, v, where), preview=_preview(r, v, where, r.strs(v, "platforms", where)))
    env = r.str(v, "env", where, required=False)
    python = r.str(v, "python", where, required=False)
    if env and envs is not None:  # envs None: the studio's environments are not known here (the kit), any name is taken
        known = envs.get(backend)
        if known is None:
            r.fail(f"{where} env", f"can only name an environment of the mlx or cuda backend, not of {backend!r}")
        if env not in known:
            r.fail(f"{where} env", f"must be one of the studio's environments ({', '.join(known)}), not {env!r}")
    elif not env and backend != "remote" and not python:
        r.fail(f"{where} python", "is missing: the Python version its environment is made with, like \"3.13\"")
    # no lock (expand() found no locks/<name>.txt, .in or requirements.in): an environment of the Python alone
    lock = r.str(v, "lock", where, required=False)
    if lock and not python:
        r.fail(f"{where} python", "is missing: the environment is made from the lock file with this Python")
    no_deps = r.strs(v, "no_deps", where)
    if no_deps and not lock:
        r.fail(f"{where} no_deps", "needs a lock file: the packages are added to the environment made from it")
    if len(no_deps) > NO_DEPS_MOST or not all(PINNED.match(x) or (r.trusted and PINNED_AT.match(x)) for x in no_deps):
        r.fail(f"{where} no_deps", f"must be at most {NO_DEPS_MOST} packages pinned as name==version (a name, not an address or an option)")
    entry, module = v.get("entry"), r.str(v, "module", where, required=False)
    if protocol == 0:
        if not module:
            r.fail(f"{where} module", "is needed by a legacy worker (protocol = 0)")
        if entry is not None:
            r.fail(f"{where} entry", "cannot be given with protocol = 0: a legacy worker is started by its module")
        if not env:
            r.fail(f"{where} env", "is needed by a legacy worker (protocol = 0): it runs in an existing environment")
        entry = ()
    else:
        if module:
            r.fail(f"{where} module", "is only for legacy workers (protocol = 0); give entry instead")
        if isinstance(entry, str) and entry:
            entry = (entry,)
        elif isinstance(entry, list) and entry and all(isinstance(x, str) and x for x in entry):
            entry = tuple(entry)
        else:
            r.fail(f"{where} entry", "is missing (the worker file in the plugin folder, or a list of arguments)")
        if entry[0] in ("python", "python3"):
            entry = entry[1:]  # an early manifest's ["python", "-m", ...]: the host supplies the env python
        if not entry:
            r.fail(f"{where} entry", "must name more than the Python executable")
        if entry[0].startswith("/") or ".." in Path(entry[0]).parts:
            r.fail(f"{where} entry", "must be a path inside the plugin folder")
    memory = v.get("memory", {})
    if not isinstance(memory, dict):
        r.fail(f"{where} memory", "must be a table")
    remote = backend == "remote"
    if "memory_gb" in v:
        memory_gb = r.num(v, "memory_gb", where)
    elif not memory and not remote:
        r.fail(f"{where} memory_gb", "is missing: the most memory it takes while it runs, in GB, like memory_gb = 2")
    else:
        memory_gb = r.num(memory, "peak_gb", f"{where} memory", required=not remote, default=0.0) if memory or not remote else 0.0
        if memory_gb is None:
            r.fail(f"{where} memory_gb", "is missing")
    weights = _weights(r, v, where)
    if protocol == 0 and not weights:  # a plugin may need none (the template, a tool that is all code); today's models all have some
        r.fail(f"{where} weights", "is missing: give at least one [[variant.weights]]")
    network = r.str(v, "network", where, required=False, default="install", choices=("install", "never", "run", "loopback"))
    # Only Studio's own reviewed clients can qualify as local while using a socket.
    if network == "loopback" and (not r.trusted or remote or env != "main" or weights or protocol != 1):
        r.fail(f"{where} network", "loopback requires a bundled protocol-1 client in the main environment without weights")
    return Variant(
        name=name, backend=backend, platforms=r.strs(v, "platforms", where), python=python, lock=lock, no_deps=no_deps, entry=entry, module=module,
        args=r.strs(v, "args", where), env=env, memory_gb=memory_gb,
        load_gb=r.num(memory, "load_gb", f"{where} memory", required=False),
        measured=r.bool(v, "measured", where, required=False) or r.bool(memory, "measured", f"{where} memory", required=False),
        measured_on=r.str(v, "measured_on", where, required=False) or r.str(memory, "on", f"{where} memory", required=False),
        load_s=r.num(v, "load_s", where, required=False), network=network,
        stack=r.str(v, "stack", where, required=False), weights=weights, preview=_preview(r, v, where, r.strs(v, "platforms", where)),
        needs_gpu=r.bool(v, "needs_gpu", where, required=False))


def _runtime_variant(r, v, where, name, backend):
    """A [[variant]] run by a runtime (runtime, family, optional adapter): its code and environment are the runtime's."""
    runtime = r.str(v, "runtime", where)
    if not ID.match(runtime):
        r.fail(f"{where} runtime", f"must be the id of the runtime plugin that runs it, like \"kakapo.mlx-audio\", not {runtime!r}")
    family = r.str(v, "family", where)
    if not NAME.match(family):
        r.fail(f"{where} family", f"must be the name of one of its runtime's families, like \"fish_drama3\", not {family!r}")
    given = next((k for k in BORROWED if k in v), None)
    if given:
        r.fail(f"{where} {given}", "comes from the runtime this variant is run by (runtime): leave it out")
    if backend == "remote":
        r.fail(f"{where} backend", "cannot be remote for a variant run by a runtime: the runtime runs it here")
    adapter = r.str(v, "adapter", where, required=False)
    if adapter and (not adapter.endswith(".py") or adapter.startswith("/") or ".." in Path(adapter).parts):
        r.fail(f"{where} adapter", f"must be a .py file inside the plugin folder, like \"adapter.py\", not {adapter!r}")
    return Variant(name=name, backend=backend, platforms=r.strs(v, "platforms", where), memory_gb=r.num(v, "memory_gb", where),
                   measured=r.bool(v, "measured", where, required=False), measured_on=r.str(v, "measured_on", where, required=False),
                   load_s=r.num(v, "load_s", where, required=False), weights=_weights(r, v, where),
                   runtime=runtime, family=family, adapter=adapter)


def _voice(r, data, where):
    v = data.get("voice")
    if v is None:
        return None
    where = f"{where} [op.voice]"
    if not isinstance(v, dict):
        r.fail(where, "must be a table")
    refs = v.get("refs", {})
    if not isinstance(refs, dict):
        r.fail(f"{where} refs", "must be a table like {min = 1, max = 1}")
    lo = r.int(refs, "min", f"{where} refs", required=False, default=0)
    hi = r.int(refs, "max", f"{where} refs", required=False, default=lo)
    if hi < lo:
        r.fail(f"{where} refs", f"has max {hi} below min {lo}")
    transcript = r.str(refs, "transcript", f"{where} refs", required=False, choices=("required", "optional", "none"))
    seconds = refs.get("seconds", [])
    if not isinstance(seconds, list) or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in seconds):
        r.fail(f"{where} refs seconds", "must be a list of numbers")
    policy = v.get("ref_policy", {})
    if not isinstance(policy, dict):
        r.fail(f"{where} ref_policy", "must be a table")
    presets = v.get("presets", [])
    if not isinstance(presets, list) or not all(isinstance(x, dict) for x in presets):
        r.fail(f"{where} presets", 'must be a list of tables like {id = "af_heart", label = "Heart", gender = "female", lang = "en"}')
    presets = tuple(Preset(id=r.str(x, "id", f"{where} presets"), label=r.str(x, "label", f"{where} presets", required=False),
                           gender=r.str(x, "gender", f"{where} presets", required=False, choices=("female", "male")),
                           lang=r.str(x, "lang", f"{where} presets", required=False)) for x in presets)
    ids = [x.id for x in presets]
    if len(set(ids)) != len(ids):
        r.fail(f"{where} presets", "names a voice twice")
    default_preset = r.str(v, "default_preset", where, required=False)
    if default_preset and default_preset not in ids:
        r.fail(f"{where} default_preset", f"is {default_preset!r}, which is not one of its presets")
    return Voice(modes=r.strs(v, "modes", where, choices=VOICE_MODES), refs_min=lo, refs_max=hi, presets=presets, default_preset=default_preset,
                 needs_text=r.bool(refs, "needs_text", f"{where} refs", required=False) or transcript == "required",
                 seconds=tuple(seconds), mood_matched=r.bool(policy, "mood_matched", f"{where} ref_policy", required=False),
                 bank=r.str(v, "bank", where, required=False, default="none", choices=("none", "measured")))


def _direction(r, data, where):
    d = data.get("direction", {})
    where = f"{where} [op.direction]"
    if not isinstance(d, dict):
        r.fail(where, "must be a table")
    out, events, labels = dict.fromkeys(CONTROLS, "none"), (), {}
    for k, v in d.items():
        if k in ("conflicts", "prompting", "vocabulary"):
            continue
        if k not in CONTROLS:
            r.fail(f"{where} {k}", f"is not a direction control (they are {', '.join(CONTROLS)})")
        if k == "events" and isinstance(v, dict):
            bad = sorted(set(v) - {"support", "vocab", "labels"})
            if bad:
                r.fail(f"{where} events {bad[0]}", "is not a key of events (they are support, vocab and labels)")
            events = r.strs(v, "vocab", f"{where} events")
            labels = v.get("labels", {})
            if not isinstance(labels, dict) or not all(isinstance(x, str) and x for x in labels.values()):
                r.fail(f"{where} events labels", "must be a table of a sound's name -> how the studio shows it")
            v = v.get("support", "native" if events else "none")
        if isinstance(v, bool):
            v = "native" if v else "none"
        if v not in SUPPORT:
            r.fail(f"{where} {k}", f"must be native, emulated or none, not {v!r}")
        out[k] = v
    conflicts = d.get("conflicts", [])
    if not isinstance(conflicts, list) or not all(isinstance(c, list) and all(x in CONTROLS for x in c) for c in conflicts):
        r.fail(f"{where} conflicts", "must be a list of lists of direction controls")
    prompting = d.get("prompting", {})
    if not isinstance(prompting, dict):
        r.fail(f"{where} prompting", "must be a table")
    vocabulary = d.get("vocabulary", {})

    def words(v):
        if isinstance(v, dict):
            return all(isinstance(k, str) and words(x) for k, x in v.items())
        return isinstance(v, str) or isinstance(v, list) and all(isinstance(x, str) and x for x in v)
    if not isinstance(vocabulary, dict) or not words(vocabulary):
        r.fail(f"{where} vocabulary", "must be a table of words (strings or lists of strings, by kind and language)")
    return out, events, tuple(tuple(c) for c in conflicts), prompting, dict(labels), vocabulary


def _scale(r, o, where, required):
    v = o.get("scale")
    if v is None:
        if required:
            r.fail(f"{where} scale", "is missing")
        return None
    where = f"{where} scale"
    if not isinstance(v, dict):
        r.fail(where, "must be a table like {lowest = 1, highest = 5, better = \"higher\"}")
    lo, hi = v.get("lowest"), v.get("highest")
    for k, x in (("lowest", lo), ("highest", hi)):
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            r.fail(f"{where} {k}", "must be a number")
    if hi <= lo:
        r.fail(where, f"has highest {hi} not above lowest {lo}")
    return Scale(lowest=lo, highest=hi, better=r.str(v, "better", where, choices=BETTER))


def _notes(r, o, where):
    """[op.notes]: a sentence for a control of the page, in English and Chinese."""
    n = o.get("notes", {})
    if not isinstance(n, dict):
        r.fail(f"{where} [op.notes]", "must be a table")
    for k, v in n.items():
        if k not in NOTES:
            r.fail(f"{where} [op.notes] {k}", f"is not a control the studio shows a note at (they are {', '.join(NOTES)})")
        if not isinstance(v, dict) or set(v) != {"en", "zh"} or not all(isinstance(x, str) and x.strip() for x in v.values()):
            r.fail(f"{where} [op.notes] {k}", "must be a table of two sentences, {en = \"...\", zh = \"...\"}")
    return {k: dict(v) for k, v in n.items()}


def _controls(r, o, where):
    """music/1's [op.controls]: what it honours of lyrics and dur_s."""
    c = o.get("controls", {})
    if not isinstance(c, dict):
        r.fail(f"{where} [op.controls]", "must be a table")
    for k, v in c.items():
        if k not in MUSIC_CONTROLS:
            r.fail(f"{where} [op.controls] {k}", f"is not a control (they are {', '.join(MUSIC_CONTROLS)})")
        if v not in SUPPORT:
            r.fail(f"{where} [op.controls] {k}", f"must be native, emulated or none, not {v!r}")
    return dict(c)


def _stems(r, o, contract, where):
    """separate/1's stems: the ids it can make, in the order its tracks are shown; unique, STEM, at most MOST_STEMS."""
    stems = r.strs(o, "stems", where)
    if stems and contract.split("/")[0] != "separate":
        r.fail(f"{where} stems", "is only for separate/1")
    bad = next((x for x in stems if not STEM.fullmatch(x)), None)
    if bad is not None:
        r.fail(f"{where} stems", f"must be lowercase ids of letters, digits and _ (like \"vocals\" or \"lead_guitar\"), not {bad!r}")
    if len(set(stems)) != len(stems):
        r.fail(f"{where} stems", "must not name a stem twice")
    if len(stems) > MOST_STEMS:
        r.fail(f"{where} stems", f"may name at most {MOST_STEMS} stems")
    return stems


def _named(r, o, key, where, required):
    v = r.str(o, key, where, required=required)
    if v and not NAME.match(v):
        r.fail(f"{where} {key}", f"must be one word of letters, digits and . _ : + - (it is compared exactly), not {v!r}")
    return v


def _op(r, o, i):
    where = f"[[op]] #{i + 1}"
    if not isinstance(o, dict):
        r.fail(where, "must be a table")
    contract = r.str(o, "contract", where)
    if not CONTRACT.match(contract):
        r.fail(f"{where} contract", f"must be an operation and its version, like \"speak/1\", not {contract!r}")
    where = f"[[op]] {contract!r}"
    unknown = [k for k in o if k not in OP_KEYS]
    if unknown:
        r.fail(f"{where} {unknown[0]}", f"is not a key of [[op]] (they are {', '.join(OP_KEYS)})")
    needs = OP_NEEDS.get(contract, ())
    batch, coupled = o.get("batch", 1), False
    if isinstance(batch, dict):
        coupled = r.bool(batch, "coupled", f"{where} batch", required=False)
        batch = r.int(batch, "max", f"{where} batch", required=False, default=1, minimum=1)
    else:
        batch = r.int(o, "batch", where, required=False, default=1, minimum=1)
    direction, events, conflicts, prompting, event_labels, vocabulary = _direction(r, o, where)
    options = o.get("options", {})
    if not isinstance(options, dict) or not all(isinstance(x, dict) for x in options.values()):
        r.fail(f"{where} [op.options]", "must be a table of option tables")
    x = o.get("x", {})  # the plugin's own per-item controls, sent in direction.x[<plugin id>]
    if not isinstance(x, dict) or not all(isinstance(v, dict) for v in x.values()):
        r.fail(f"{where} [op.x]", "must be a table of control tables")
    return Op(contract=contract, languages=r.strs(o, "languages", where), sample_rate=r.int(o, "sample_rate", where, required=False, minimum=1),
              max_chars=r.int(o, "max_chars", where, required=False, minimum=1), batch=batch, batch_coupled=coupled,
              self_guards=r.strs(o, "self_guards", where), voice=_voice(r, o, where), direction=direction, events=events,
              conflicts=conflicts, prompting=prompting, vocabulary=vocabulary, options=options, x=x, quality=r.num(o, "quality", where, required=False),
              auto=r.bool(o, "auto", where, required=False, default=True), event_labels=event_labels, notes=_notes(r, o, where),
              stems=_stems(r, o, contract, where), controls=_controls(r, o, where),
              labels=r.strs(o, "labels", where), max_s=r.num(o, "max_s", where, required=False),
              max_speakers=r.int(o, "max_speakers", where, required=False, minimum=1), overlap=r.bool(o, "overlap", where, required=False),
              json_schema=r.str(o, "json_schema", where, required=False, choices=JSON_SCHEMA),
              untimed=r.bool(o, "untimed", where, required=False), own_text=r.bool(o, "own_text", where, required=False),
              dim=r.int(o, "dim", where, required="dim" in needs, minimum=1), space=_named(r, o, "space", where, "space" in needs),
              scale=_scale(r, o, where, "scale" in needs), measure=_named(r, o, "measure", where, "measure" in needs))


def _catalogue(r, data):
    c = r.table(data, "catalogue", "catalogue", required=False)
    w = "[catalogue]"
    out = {}
    if not c:
        return out
    out["id"] = r.str(c, "id", w)
    # accepted_as retains the licence key used by older workspaces.
    for k in ("task", "speech", "optional_package", "repo_env", "install_note", "accepted_as"):
        if k in c:
            out[k] = r.str(c, k, w)
    if "optional_package" in out and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", out["optional_package"]):
        r.fail(f"{w} optional_package", "must be a package name")
    if "commands" in c:
        commands = r.table(c, "commands", w)
        for name, module in commands.items():
            if not r.trusted or not name.isidentifier() or not isinstance(module, str) or not all(p.isidentifier() for p in module.split(".")):
                r.fail(f"{w} commands", "must map bundled command names to Python modules")
        out["commands"] = commands
    if "default" in c:
        out["default"] = r.bool(c, "default", w)
    if "order" in c:
        out["order"] = r.num(c, "order", w)
    return out


# ---------------- the defaults
def _with_defaults(v, base, protocol, folder, borrowed=False):
    """One [[variant]] with what it inherits from [variant_defaults] and the defaults of the module docstring. borrowed:
    a model of a runtime's, which gets no entry or lock of its own."""
    v = {**base, **v}  # a key the variant gives wins whole: its own weights list replaces the inherited one
    backend = v.get("backend")
    if "name" not in v and "id" not in v and isinstance(backend, str):
        v["name"] = backend
    if "platforms" not in v and backend in PLATFORMS:
        v["platforms"] = list(PLATFORMS[backend])
        if backend in UNTRIED:
            v.setdefault("preview", list(UNTRIED[backend]))
    if borrowed or "runtime" in v:
        borrowed = True  # its code and environment are its runtime's: no entry or lock of its own
    elif protocol != 0 and "entry" not in v:
        v["entry"] = ENTRY
    name = v.get("name", v.get("id"))
    if not borrowed and "lock" not in v and not v.get("env") and backend != "remote" and folder is not None and isinstance(name, str) and inside(name):
        f = Path(folder)
        if (f / "locks" / f"{name}.txt").is_file() or (f / "locks" / f"{name}.in").is_file() or (f / "requirements.in").is_file():
            v["lock"] = f"locks/{name}.txt"  # from a .in alone: where `kakapo plugins lock` writes it
    if isinstance(v.get("weights"), list):
        v["weights"] = [{"name": WEIGHTS_NAME, **w} if isinstance(w, dict) else w for w in v["weights"]]
    return v


def expand(data, folder=None) -> dict:
    """The manifest `data` (parsed TOML) with its defaults written in and [variant_defaults] copied into every [[variant]],
    as a new dict (`data` is left as it was). folder: the plugin folder, where a variant's default lock is looked for
    (None: no lock is defaulted). A shape it cannot read is left as it is, for parse() to name."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    p = out.get("plugin")
    if isinstance(p, dict) and "protocol" not in p:
        out["plugin"] = p = {**p, "protocol": PROTOCOL}
    lic = out.get("licence")
    if isinstance(lic, dict) and "verified" not in lic:
        out["licence"] = {**lic, "verified": False}
    protocol = p.get("protocol") if isinstance(p, dict) else PROTOCOL
    base = out.pop(VARIANT_DEFAULTS, None)
    base = base if isinstance(base, dict) else {}
    borrowed = isinstance(out.get("model"), dict)
    if isinstance(out.get("variant"), list):
        out["variant"] = [_with_defaults(v, base, protocol, folder, borrowed) if isinstance(v, dict) else v for v in out["variant"]]
    return out


def fits(variant, platform=None) -> bool:
    """Whether a variant (of an expanded manifest, or a Variant) runs on `platform` (default: this computer): it names
    no platforms (any) or names this one."""
    platforms = variant.get("platforms") if isinstance(variant, dict) else variant.platforms
    return not platforms or (platform or current_platform()) in platforms


def folder_problems(m, folder) -> list:
    """What a manifest names that is not in its folder: a variant's entry file or its lock file. One sentence each, with
    what to do about it."""
    out, folder = [], Path(folder)
    rt = getattr(m, "runtime", None)
    if rt is not None:
        for what, rel in [("families", rt.families), *((f"locks {k}", x) for k, x in rt.locks.items()),
                          *([("convert", rt.convert)] if rt.convert else [])]:
            if not (folder / rel).is_file():
                out.append(f"[runtime] {what} {rel!r} is not a file in the runtime's folder.")
    for v in m.variants:
        where = f"[[variant]] {v.name!r}"
        if v.entry and not v.entry[0].startswith("-") and not (folder / v.entry[0]).is_file():
            out.append(f"{where} entry {v.entry[0]!r} is not a file in the plugin folder: write the worker there, or give "
                       "its file with entry = \"...\"")
        if v.adapter and not (folder / v.adapter).is_file():
            out.append(f"{where} adapter {v.adapter!r} is not a file in the plugin folder")
        if v.lock and not (folder / v.lock).is_file():
            out.append(f"{where} lock {v.lock!r} is not a file in the plugin folder: run `kakapo plugins lock "
                       f"{folder}` to write it from the requirements, or leave out lock when the worker needs no packages")
    return out


# ---------------- the whole manifest
def check(data: dict, file="plugin.toml", envs=None, trusted=True) -> tuple:
    """(the Manifest, []) when `data` (parsed TOML) is a manifest, else (None, the problems): as many as can be told at
    once, one per part ([plugin], [about], [licence], each [[variant]], each [[op]], [catalogue]), first the one parse()
    raises. The arguments are parse()'s."""
    r = _Reader(file, trusted)
    errors = []

    def part(read):
        try:
            return read()
        except ManifestError as e:
            errors.append(e)
            return None

    base = data.get(VARIANT_DEFAULTS) if isinstance(data, dict) else None
    if base is not None:
        if not isinstance(base, dict):
            part(lambda: r.fail(f"[{VARIANT_DEFAULTS}]", "must be a table of the keys every [[variant]] inherits"))
        else:
            for k in ("name", "id"):
                if k in base:
                    part(lambda k=k: r.fail(f"[{VARIANT_DEFAULTS}] {k}", "is each variant's own: give it in its [[variant]]"))
    data = expand(data if isinstance(data, dict) else {}, Path(file).parent)
    p = part(lambda: r.table(data, "plugin", "plugin"))
    pid = protocol = None
    if p is not None:
        pid = part(lambda: _plugin_id(r, p))
        protocol = part(lambda: _protocol(r, p))
    workflow = part(lambda: _book_workflow(r, data)) if "book_workflow" in data else None
    variants = data.get("variant")
    if workflow is not None:
        variants = []
    elif not isinstance(variants, list) or not variants:
        part(lambda: r.fail("[[variant]]", "is missing: give at least one"))
        variants = []
    runtime, model = part(lambda: _runtime(r, data)), part(lambda: _model(r, data))
    if runtime is not None and model is not None:
        part(lambda: r.fail("[model]", "cannot be given with [runtime]: a folder is a runtime or a model of one"))
    borrowed = model is not None
    variants = [part(lambda v=v, i=i: _variant(r, v, i, PROTOCOL if protocol is None else protocol, envs, borrowed)) for i, v in enumerate(variants)]
    names = [v.name for v in variants if v is not None]
    if len(set(names)) != len(names):
        part(lambda: r.fail("[[variant]] name", "must differ between variants"))
    ops = data.get("op")
    if (runtime is not None or workflow is not None) and ops is None:  # a runtime does no work of its own: its models do
        ops = []
    elif not isinstance(ops, list) or not ops:
        part(lambda: r.fail("[[op]]", "is missing: give at least one operation"))
        ops = []
    ops = [part(lambda o=o, i=i: _op(r, o, i)) for i, o in enumerate(ops)]
    contracts = [o.contract for o in ops if o is not None]
    if len(set(contracts)) != len(contracts):
        part(lambda: r.fail("[[op]] contract", "must not name the same operation twice"))
    head = {}
    if p is not None:
        head = {"version": part(lambda: _version(r, p)), "name": part(lambda: r.str(p, "name", "[plugin]")),
                "code_licence": part(lambda: r.str(p, "code_licence", "[plugin]")),
                "homepage": part(lambda: r.str(p, "homepage", "[plugin]", required=False)),
                "skills": part(lambda: _skills(r, p))}
    about, licence, catalogue = part(lambda: _about(r, data)), part(lambda: _licence(r, data)), part(lambda: _catalogue(r, data))
    if errors:
        return None, errors
    return Manifest(id=pid, protocol=protocol, about=about, licence=licence, variants=tuple(variants), ops=tuple(ops),
                    catalogue=catalogue, file=str(file), folder=str(Path(file).parent), runtime=runtime, model=model, book_workflow=workflow, **head), []


MAX_SKILLS = 16


def _skills(r, p):
    """[plugin] skills: up to MAX_SKILLS markdown files inside the plugin folder. Guidance only, never code."""
    files = r.strs(p, "skills", "[plugin]")
    if len(files) > MAX_SKILLS:
        r.fail("[plugin] skills", f"may list at most {MAX_SKILLS} files")
    for rel in files:
        if not inside(rel) or not rel.endswith(".md"):
            r.fail("[plugin] skills", f"must list .md files inside the plugin folder, not {rel!r}")
    if len(set(files)) != len(files):
        r.fail("[plugin] skills", "must not list a file twice")
    return files


def _runtime(r, data):
    """[runtime], or None."""
    t = r.table(data, "runtime", "runtime", required=False)
    if not t:
        return None
    w = "[runtime]"
    families = r.str(t, "families", w)
    rows = t.get("search", [])
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        r.fail("[[runtime.search]]", "must be a list of tables")
    search = []
    for x in rows:
        task = r.str(x, "task", "[[runtime.search]]")
        contract = r.str(x, "contract", "[[runtime.search]]", required=False)
        if contract and not CONTRACT.match(contract):
            r.fail("[[runtime.search]] contract", f"must be an operation like \"speak/1\", not {contract!r}")
        search.append(Search(task=task, pipeline_tag=r.str(x, "pipeline_tag", "[[runtime.search]]"),
                             library=r.str(x, "library", "[[runtime.search]]", required=False), contract=contract,
                             tags=r.strs(x, "tags", "[[runtime.search]]"),
                             listed=bool(r.bool(x, "listed", "[[runtime.search]]", required=False))))
    if len({x.task for x in search}) != len(search):
        r.fail("[[runtime.search]] task", "must not name the same kind of work twice")
    m = r.table(t, "match", "runtime.match", required=False)
    locks = r.table(t, "locks", "runtime.locks", required=False)
    for k, v in locks.items():
        if not isinstance(v, str) or not inside(v):
            r.fail(f"[runtime.locks] {k}", "must be a file inside the runtime's folder")
    convert = r.str(t, "convert", w, required=False)
    for key, rel in (("families", families), ("convert", convert)):
        if rel and not inside(rel):
            r.fail(f"{w} {key}", "must be a file inside the runtime's folder")
    return Runtime(families=families, search=tuple(search), config=r.strs(m, "config", "[runtime.match]") or Runtime.config,
                   name=r.bool(m, "name", "[runtime.match]", required=False, default=True),
                   weights=r.strs(m, "weights", "[runtime.match]") or Runtime.weights, skip=r.strs(m, "skip", "[runtime.match]"),
                   locks=dict(locks), convert=convert)


def _model(r, data):
    """[model], or None."""
    t = r.table(data, "model", "model", required=False)
    if not t:
        return None
    runtime = r.str(t, "runtime", "[model]")
    if not ID.match(runtime):
        r.fail("[model] runtime", f"must be the id of the runtime plugin that runs it, like \"kakapo.mlx-audio\", not {runtime!r}")
    convert = r.str(t, "convert", "[model]", required=False)
    if convert and not NAME.match(convert):
        r.fail("[model] convert", f"must be the name of one of its runtime's converters, like \"kokoro-torch\", not {convert!r}")
    return ModelOf(runtime=runtime, family=r.str(t, "family", "[model]"), convert=convert)


def _plugin_id(r, p):
    pid = r.str(p, "id", "[plugin]")
    if not ID.match(pid):
        r.fail("[plugin] id", f"must be publisher.name in lowercase letters, digits, dots and dashes, like \"openbmb.voxcpm2\", not {pid!r}")
    return pid


def _protocol(r, p):
    protocol = r.int(p, "protocol", "[plugin]")
    if protocol not in PROTOCOLS:
        r.fail("[plugin] protocol", f"must be 1 (or 0 for a legacy worker), not {protocol}")
    return protocol


def _version(r, p):
    version = r.str(p, "version", "[plugin]")
    if not re.match(r"^\d+(\.\d+)*([-+.][0-9A-Za-z.-]+)?$", version):
        r.fail("[plugin] version", f"must be a version number like \"1.0.0\", not {version!r}")
    return version


def parse(data: dict, file="plugin.toml", envs=None, trusted=True) -> Manifest:
    """A manifest from its parsed TOML, its defaults filled in (expand); its first problem raised as a ManifestError.
    file: the plugin.toml it was read from; its folder is where a default lock is looked for. envs: the studio's own
    environments by backend, {backend: names} (None: not known here, any `env` name is taken; runtime/manifest.parse
    passes models.ENV_HOMES). trusted: False for a plugin that is not bundled with the studio, whose weights `folder`
    may then name only one of FOLDER_FUNCTIONS."""
    m, errors = check(data, file, envs, trusted)
    if errors:
        raise errors[0]
    return m


def current_platform() -> str:
    """This computer as a variant's platforms name it: darwin-arm64, linux-x86_64, linux-aarch64, windows-x86_64, ..."""
    import platform
    import sys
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
