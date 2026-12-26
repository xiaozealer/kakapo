"""The plugins the studio knows of: bundled ones (src/kakapo/plugins/<id>/) and installed ones
(<workspace>/work/plugins/<id>/, put there by `kakapo plugins add`). An installed plugin added with --link is a link
there to the author's own folder: it is read and run from that folder (Plugin.linked names it), checked as a copy is,
and on every scan again for links that lead out of it, since its files may change after it was added.

A model of a runtime ([model], data only: docs/design/RUNTIMES.md) is given its runtime's code here: each of its
variants takes the python, lock, entry and args of the runtime's variant of the same backend (the family's own lock
when the runtime has one), and Plugin.code names the runtime's folder, where those files are. Its worker is started as
the runtime's, with `--model <its folder>`. A model whose runtime is not here is a Problem.

A plugin's variant may also be run by a runtime ([[variant]] runtime, family, adapter: docs/design/ADAPTERS.md). That
variant alone takes its runtime's code and environment as above (Variant.code names the runtime's folder), and its
worker is started as the runtime's with `--model <the plugin's folder> --family <family>`, and `--adapter <file>` when
it has one. An adapter is code the runtime's worker runs, so only a bundled plugin's is taken, and only a file inside
its folder. A variant whose runtime is not here, or whose adapter is refused, is left out of its plugin (a Problem
says why); the plugin's other variants are kept.

Each folder's plugin.toml is read and checked (runtime/manifest.py); a plugin that fails is kept as a Problem, one plain
sentence, and the rest load as usual. For each plugin the variant for the backend in use (config.backend) and, when
asked, the platform is picked: one of the backend itself, else one for the CPU, else a remote one (a model that runs
somewhere else), so a plugin whose variants are all remote is found whatever the backend, and one with both a local
and a remote variant gets the local one. Whether a remote variant may be used is decided per project by
select.choose (`remote`), never here. Plugins are read and started by path, never imported.

    reg = registry.load()              # the backend and platform in use
    reg.plugins()                      # every plugin that loaded
    reg.serving("speak")               # those with a variant here that serve an operation ("speak" or "speak/1")
    reg.get("openbmb.voxcpm2")
    reg.problems                       # [Problem(folder, message)]
    reg.runtimes("speech")             # the runtimes ([runtime]) that run models of a kind of work found on Hugging Face
    reg.catalogue_entries("mlx")       # shaped exactly as models.CATALOGUE's entries
    files_stamp(plugin.folder)         # what changes when the plugin's code is edited (runtime/pool.py restarts its worker)
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, replace
from pathlib import Path

from kakapo.runtime import manifest as mf
from kakapo.runtime import select

BUNDLED = Path(__file__).resolve().parents[1] / "plugins"
# the kind of work each operation is: the group of the Models sheet its models are in, and the kind of model a task asks
# for when it has none (the model picker). The one table: the page reads it from the server (a plugin's, an intent's
# and a plan step's `task`)
TASKS = {"speak": "speech", "edit_speech": "editing", "design_voice": "designing", "separate": "cleaning", "transcribe": "listening",
         "enhance": "cleaning", "emotion": "listening", "diarize": "listening", "chat": "llm", "embed_speaker": "listening",
         "score_quality": "listening", "music": "music", "sfx": "sfx", "convert_voice": "convert", "translate": "translate"}


def task_of(op) -> str | None:
    """The kind of work of an operation ("music/1" or "music"), or None for one the table does not name."""
    return TASKS.get(str(op or "").split("/")[0])


def previews() -> bool:
    """Whether builds still being tested on this system (a variant's `preview`) are offered, marked experimental. They
    are, unless KAKAPO_PREVIEW_BUILDS=0."""
    return os.environ.get("KAKAPO_PREVIEW_BUILDS", "").strip() != "0"


def experimental(v, platform=None) -> bool:
    """Whether the build `v` is still being tested on this system: what the studio marks so."""
    return v is not None and v.previewed(platform or mf.current_platform())


def _runtime_builds(rt, v) -> list:
    """The builds of the runtime `rt` that run the variant `v`, [(build, the platforms it runs v on)]: for each platform
    v names, its namesake there, else the first of its backend. A platform with no build is left out, so v is never set
    up from another system's lock. A variant that names no platforms gets its namesake's, else its backend's first."""
    same = sorted((x for x in rt.manifest.variants if x.backend == v.backend), key=lambda x: x.name != v.name)
    if not v.platforms:
        return [(x, x.platforms) for x in same[:1]]
    found = {}
    for platform in v.platforms:
        rv = next((x for x in same if not x.platforms or platform in x.platforms), None)
        if rv is not None:
            found.setdefault(rv.name, (rv, []))[1].append(platform)
    return [(rv, tuple(platforms)) for rv, platforms in found.values()]


def _built(v, builds, locks, lock_of, owner, own_word=True, **more) -> list:
    """The variant `v` with the code, environment and lock of each of the runtime's `builds`: one variant for each.
    own_word: the studio's own model says itself where it is a preview; any other is one wherever its runtime's build is."""
    out = []
    for i, (rv, platforms) in enumerate(builds):
        own = tuple(replace(w, owner=owner) for w in rv.weights if w.name not in {x.name for x in v.weights})  # its program
        if not own_word:
            more["preview"] = tuple(p for p in platforms if rv.previewed(p)) or (rv.preview is True and not platforms)
        out.append(replace(v, name=rv.name if i else v.name, python=rv.python, lock=locks.get(lock_of, rv.lock), no_deps=rv.no_deps,
                           entry=rv.entry, args=rv.args, env=rv.env, network=rv.network, stack=rv.stack, platforms=platforms, needs_gpu=rv.needs_gpu,
                           weights=v.weights + own, **more))
    return out


def installed_dir(workspace=None) -> Path:
    """Where `kakapo plugins add` puts plugins: <workspace>/work/plugins."""
    if workspace is None:
        from kakapo import config

        workspace = config.workspace()
    return Path(workspace) / "work" / "plugins"


# what a plugin's worker can import or is started from: its Python files and plugin.toml (never its weights, which are
# kept elsewhere); the folders skipped are those `plugins add` never copies, and hidden ones
STAMP_SKIP = (".git", "__pycache__", ".venv", "node_modules")
STAMP_MOST = 5000  # files looked at, at most: a folder this big is not a plugin's code


def plugin_stamp(plugin) -> str:
    """files_stamp of what the plugin's worker runs from: its folder, and for a model of a runtime the runtime's too."""
    folder = getattr(plugin, "folder", None)
    v = getattr(plugin, "variant", None)
    code = getattr(plugin, "code", "") or getattr(v, "code", "")
    return files_stamp(folder) + (files_stamp(code) if code else "")


def files_stamp(folder) -> str:
    """A short digest of the names, sizes and modification times of the files of a plugin folder its worker runs from
    (*.py and plugin.toml, in any subfolder but hidden ones and those in STAMP_SKIP). It changes when one is edited,
    added or removed; nothing is read but the folder's listing, so it is cheap to ask on every use. "" when there is
    no such folder."""
    if not folder or not os.path.isdir(folder):
        return ""
    rows, seen = [], 0
    for d, dirs, files in os.walk(folder):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in STAMP_SKIP and not x.startswith(".venv"))
        for name in sorted(files):
            if not (name.endswith(".py") or name == "plugin.toml"):
                continue
            seen += 1
            if seen > STAMP_MOST:
                break
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            rows.append(f"{os.path.relpath(p, folder)}\t{st.st_size}\t{st.st_mtime_ns}")
        if seen > STAMP_MOST:
            break
    return hashlib.sha256("\n".join(rows).encode("utf-8", "surrogateescape")).hexdigest()[:16]


@dataclass(frozen=True)
class Problem:
    folder: str
    message: str


@dataclass(frozen=True)
class Plugin:
    """A plugin that loaded: its manifest, the variant picked here (None when none runs here), and where it came from."""
    manifest: mf.Manifest
    variant: mf.Variant | None
    source: str                      # bundled | installed | external (the user's own folder: runtime/external.py)
    folder: str
    linked: str | None = None        # installed with --link: the author's folder its files are read from
    code: str = ""                   # a model of a runtime ([model]): the runtime's folder, its worker and locks

    @property
    def code_folder(self) -> str:
        """Where the worker and the lock files of the picked variant are: the runtime's folder for a model of one, or for
        a variant run by a runtime."""
        return (self.variant.code if self.variant is not None and self.variant.code else "") or self.code or self.folder

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def ops(self) -> list:
        return [o.contract for o in self.manifest.ops]

    def op(self, op):
        return self.manifest.op(op)

    @property
    def remote(self) -> bool:
        """The picked variant runs somewhere else (backend = "remote"): what it is given leaves this computer."""
        return self.variant is not None and self.variant.backend == "remote"

    def using(self, variant):
        """This plugin with another of its variants picked (the one select.choose chose, e.g. its remote one)."""
        if variant is None or variant is self.variant:
            return self
        if variant not in self.manifest.variants:
            raise ValueError(f"{self.name} has no variant {getattr(variant, 'name', variant)!r}")
        return replace(self, variant=variant)

    def command(self, python) -> list:
        """How the picked variant's worker is started with the environment's `python`: [python, -m, module, *args] for a
        legacy worker, [python, <folder>/<entry>, ...] otherwise."""
        v = self.variant
        if v is None:
            raise ValueError(f"{self.name} has no variant that runs here")
        if v.module:
            return [python, "-m", v.module, *v.args]
        first = v.entry[0] if v.entry[0].startswith("-") else str(Path(self.code_folder) / v.entry[0])
        model = ["--model", str(self.folder)] if self.code or v.code else []
        if v.code:  # a variant run by a runtime: its family, and its adapter (checked by the registry)
            model += ["--family", v.family, *(["--adapter", str(Path(self.folder) / v.adapter)] if v.adapter else [])]
        return [python, first, *v.entry[1:], *v.args, *model]


class ConfigFolder:
    """A weights folder that today's code computes with a config function: ConfigFolder("speech_weights_dir", "2.0")()
    is config.speech_weights_dir("2.0"). Called on each use, so the settings in force then are honoured."""

    def __init__(self, fn, *args):
        self.fn, self.args = fn, args

    def __call__(self):
        from kakapo import config

        return getattr(config, self.fn)(*self.args)

    def __eq__(self, other):
        return isinstance(other, ConfigFolder) and (self.fn, self.args) == (other.fn, other.args)

    def __hash__(self):
        return hash((self.fn, self.args))

    def __repr__(self):
        return f"ConfigFolder({self.fn!r}{''.join(', ' + repr(a) for a in self.args)})"


class HubFolder:
    """PyTorch's hub cache (store = "torch_hub"): runtime/files.hub_dir(), asked on each use as ConfigFolder is."""

    def __call__(self):
        from kakapo.runtime import files

        return files.hub_dir()

    def __eq__(self, other):
        return isinstance(other, HubFolder)

    def __hash__(self):
        return hash("torch_hub")

    def __repr__(self):
        return "HubFolder()"


def _weights_entry(m: mf.Manifest, v: mf.Variant):
    """The `weights` of a catalogue entry: ("dir", repo, folder()), ("cache", [repos]),
    ("separator", file) or ("files", (File, ...), folder()): files fetched by address into a folder the studio shares
    with a library (store = "torch_hub": PyTorch's hub cache)."""
    from kakapo import config

    kept = [w for w in v.weights if w.store]
    if not kept:
        raise mf.ManifestError(m.file, f"[[variant]] {v.name!r} weights", "must say how the host keeps one of them (store) to be in the catalogue")
    kinds = {w.store for w in kept}
    if len(kinds) > 1:
        raise mf.ManifestError(m.file, f"[[variant]] {v.name!r} weights", "must all be kept the same way (store) to be in the catalogue")
    kind = kinds.pop()
    if kind == "cache":
        return ("cache", [w.repo for w in kept])
    if kind == "separator":
        return ("separator", kept[0].file)
    if kind == "torch_hub":
        return ("files", tuple(f for w in kept for f in w.files), HubFolder())
    w = kept[0]
    if not callable(getattr(config, w.folder[0], None)):
        raise mf.ManifestError(m.file, f"[[variant]] {v.name!r} weights folder", f"names {w.folder[0]!r}, which is not a function of kakapo.config")
    return (kind, w.repo, ConfigFolder(*w.folder))


def catalogue_entry(m: mf.Manifest, v: mf.Variant) -> dict:
    """One models.CATALOGUE entry for a manifest's variant (the manifest needs a [catalogue] table)."""
    c = m.catalogue
    task = c.get("task") or TASKS.get(m.ops[0].name, m.ops[0].name)
    e = {"id": c["id"], "plugin": m.id, "name": m.name, "task": task, "mb": v.size_mb, "memory_gb": v.memory_gb, "about": m.about.en,
         "about_zh": m.about.zh, "licence": c.get("accepted_as") or m.licence.weights, "licence_name": m.licence.weights,
         "licence_url": m.licence.url, "env": v.env, "backend": v.backend, "weights": _weights_entry(m, v)}
    if c.get("default"):
        e["default"] = True
    if v.measured:
        e["measured"] = True
    backends = {x.backend for x in m.variants if x.network != "loopback"}
    if len(backends) == 1:
        e["only"] = v.backend
    if c.get("speech"):
        e["speech"] = c["speech"]
    for weights in v.weights:
        if weights.downloader:
            e["downloader"] = weights.downloader
            if weights.shared:
                e["shared"] = weights.shared
    return e


class Registry:
    def __init__(self, backend=None, platform=None, workspace=None, bundled=BUNDLED, installed=None, envs=None):
        """backend: default config.backend(). platform: e.g. "darwin-arm64" to pick only variants that run on it; None
        (default) ignores platforms, as models.entries does. installed: the installed plugins' folder (default
        installed_dir(workspace)); False for none. The models used in place (runtime/external.py) come with the default."""
        if backend is None:
            from kakapo import config

            backend = config.backend()
        self.backend, self.platform = backend, platform
        self.bundled_dir = Path(bundled) if bundled else None
        self.installed_dir = None if installed is False else Path(installed) if installed else installed_dir(workspace)
        self.workspace, self.in_place = workspace, installed is None
        self._envs = envs
        self._plugins: dict[str, Plugin] = {}
        self.problems: list[Problem] = []
        self._lent = {}  # runtime id -> its build that a bundled model runs on here, where it is a preview for the others
        self._scan()

    def _scan(self):
        every = {}  # plugin id -> its variants, those still previews too
        found = [(source, folder) for source, root in (("bundled", self.bundled_dir), ("installed", self.installed_dir))
                 if root is not None and root.is_dir()
                 for folder in sorted(p for p in root.iterdir() if (p.is_dir() or p.is_symlink()) and not p.name.startswith((".", "_")))]
        try:
            if self.in_place:
                from kakapo.runtime import external

                found += [("external", folder) for folder in external.descriptors(self.workspace)]
        except OSError as e:  # a damaged list of local models takes none of the others with it
            self.problems.append(Problem("local-models", str(e)))
        for source, folder in found:
            linked = None
            if source == "installed" and folder.is_symlink():  # added with --link: the author's folder, checked again
                linked = os.path.realpath(folder)
                why = _link_problem(folder, linked)
                if why:
                    self.problems.append(Problem(str(folder), why))
                    continue
            try:
                m = mf.load(folder / "plugin.toml", self._envs, trusted=source in ("bundled", "external"), platform=self.platform)
            except mf.ManifestError as e:
                self.problems.append(Problem(str(folder), str(e)))
                continue
            except Exception as e:  # a broken installed plugin is reported, never fatal
                self.problems.append(Problem(str(folder), f"{folder / 'plugin.toml'}: the file could not be read ({e})."))
                continue
            # Optional workers use a Studio-owned manifest. Never load a third-party
            # manifest with bundled privileges or import a worker into the host.
            if source == "bundled" and any(v.env for v in m.variants):
                from kakapo import models

                if any(v.env and not models.package_available(v.env) for v in m.variants):
                    continue
            if m.id != folder.name:
                self.problems.append(Problem(str(folder), f"{m.file}: [plugin] id is {m.id!r}, but its folder is named {folder.name!r}; they must match."))
                continue
            if m.id in self._plugins:
                self.problems.append(Problem(str(folder), f"{m.file}: [plugin] id {m.id!r} is already taken by the {self._plugins[m.id].source} plugin of that name, so this one is ignored."))
                continue
            every[m.id] = m.variants
            if not previews() and any(v.preview for v in m.variants):
                m = replace(m, variants=tuple(r for v in m.variants if (r := v.released())))
                if not m.variants:
                    continue  # every build of it is still being tested
            if source != "bundled" and m.licence.verified:
                # verified is the registry maintainer's to set, never the plugin's
                m = _replace_licence(m, verified=False)
            self._plugins[m.id] = Plugin(m, select.variant_for(m, self.backend, self.platform, remote=True), source, str(folder), linked)
        for p in [p for p in self._plugins.values() if p.manifest.model is not None]:
            try:
                self._plugins[p.id] = self._with_runtime(p, every)
            except mf.ManifestError as e:
                del self._plugins[p.id]
                self.problems.append(Problem(p.folder, str(e)))
        for p in [p for p in self._plugins.values() if any(v.runtime for v in p.manifest.variants)]:
            self._with_variant_runtimes(p)

    def _with_runtime(self, p, every) -> Plugin:
        """A model of a runtime with its runtime's code: each variant takes the python, lock, entry and args of the
        runtime's variant of the same name (else of the same backend), its platforms when it names none, the family's
        lock when the runtime has one (a model whose weights are converted at set-up: its converter's lock, which has
        what converting needs), and the runtime variant's own weights (a program it runs: kept once, in the runtime's
        folder of weights, for all its models). every: all the variants of each plugin, previews too. The studio's own
        model may name a platform its runtime's build is still a preview on: that build was tested with this model, and
        stays hidden for the others."""
        m, want = p.manifest, p.manifest.model
        rt = self._plugins.get(want.runtime)
        if rt is None or rt.manifest.runtime is None:
            raise mf.ManifestError(m.file, "[model] runtime", f"names {want.runtime!r}, which is not a runtime here: add that runtime first")
        if p.source == "bundled" and rt.source == "bundled":
            named = {x for v in m.variants for x in v.platforms}
            extra = tuple(v for v in every[rt.id] if v.preview and named & set(v.platforms))
            rt = replace(rt, manifest=replace(rt.manifest, variants=tuple(v for v in rt.manifest.variants if v not in extra) + extra))
        spec = rt.manifest.runtime
        if want.convert and not spec.convert:
            raise mf.ManifestError(m.file, "[model] convert", f"names a converter, but the runtime {rt.name} converts no weights")
        if want.convert and want.convert not in spec.locks:
            raise mf.ManifestError(m.file, "[model] convert", f"names {want.convert!r}, which is not one of the runtime {rt.name}'s converters")
        lock_of = want.convert or want.family
        variants = []
        for v in m.variants:
            if not any(x.backend == v.backend for x in rt.manifest.variants):
                raise mf.ManifestError(m.file, f"[[variant]] {v.name!r}", f"is for {v.backend}, which the runtime {rt.name} has no build for")
            variants += _built(v, _runtime_builds(rt, v), spec.locks, lock_of, rt.id, own_word=p.source == "bundled")
        m = replace(m, variants=tuple(variants), protocol=rt.manifest.protocol,
                    model=replace(want, program=spec.convert if want.convert else ""))
        mine = select.variant_for(m, self.backend, self.platform, remote=True)
        if rt.variant is None and mine is not None and p.source == rt.source == "bundled":
            self._lent[rt.id] = next((v for v in rt.manifest.variants if v.backend == mine.backend and set(mine.platforms) <= set(v.platforms)
                                      and all(replace(w, owner=rt.id) in mine.weights for w in v.weights)), None)
        return replace(p, manifest=m, variant=mine, code=rt.folder)

    def _with_variant_runtimes(self, p):
        """A plugin whose variants may name a runtime: each such variant with its runtime's code (as _with_runtime gives
        a model of one), the runtime's folder in Variant.code. A variant that cannot be run so is left out, with a
        Problem; the plugin is dropped only when no variant is left."""
        m, kept, wrong = p.manifest, [], False
        for v in m.variants:
            if not v.runtime:
                kept.append(v)
                continue
            why = self._runtime_variant_problem(p, v)
            if why:
                wrong = True
                self.problems.append(Problem(p.folder, f"{m.file}: [[variant]] {v.name!r} {why}"))
                continue
            rt = self._plugins[v.runtime]
            spec = rt.manifest.runtime
            kept += _built(v, _runtime_builds(rt, v), spec.locks, v.family, rt.id, own_word=p.source == "bundled", code=rt.folder)
        if wrong and not kept:
            del self._plugins[p.id]
            return
        m = replace(m, variants=tuple(kept))
        self._plugins[p.id] = replace(p, manifest=m, variant=select.variant_for(m, self.backend, self.platform, remote=True))

    def _runtime_variant_problem(self, p, v) -> str:
        """Why the variant `v` of `p` cannot be run by its runtime, as the end of a sentence; "" when it can."""
        rt = self._plugins.get(v.runtime)
        if rt is None or rt.manifest.runtime is None:
            return f"names the runtime {v.runtime!r}, which is not a runtime here: add that runtime first"
        if not any(x.backend == v.backend for x in rt.manifest.variants):
            return f"is for {v.backend}, which the runtime {rt.name} has no build for"
        if v.adapter:
            if p.source != "bundled":
                return "names an adapter, which only a plugin bundled with the studio may run inside a runtime's worker"
            folder = Path(p.folder).resolve()
            f = (folder / v.adapter).resolve()
            if folder not in f.parents or not f.is_file():
                return f"names the adapter {v.adapter!r}, which is not a file inside the plugin's folder"
        return ""

    def plugins(self) -> list:
        """Every plugin that loaded, bundled first, each group by id."""
        return list(self._plugins.values())

    def get(self, plugin_id):
        return self._plugins.get(plugin_id)

    def runtimes(self, task=None) -> list:
        """The runtimes here ([runtime]); with `task`, those that can find models of that kind of work on Hugging Face."""
        return [p for p in self._plugins.values() if p.manifest.runtime is not None and (task is None or task in p.manifest.runtime.tasks())]

    def programs(self) -> list:
        """The runtimes with the build their models run on here: a runtime's own, else the one a bundled model of it does."""
        return [replace(p, variant=p.variant or self._lent.get(p.id)) for p in self.runtimes()]

    def serving(self, op) -> list:
        """The plugins with a variant here that serve `op` ("speak" or "speak/1")."""
        return [p for p in self._plugins.values() if p.variant is not None and p.manifest.serves(op)]

    def catalogue_entries(self, backend=None) -> list:
        """The catalogue entries the manifests with a [catalogue] table give for `backend` (default this registry's),
        shaped exactly as models.CATALOGUE's, in their [catalogue] order. Platforms are not filtered, as in models.entries."""
        b = backend or self.backend
        out = []
        for p in self._plugins.values():
            m = p.manifest
            if not m.catalogue:
                continue
            for v in m.variants:
                if v.backend == b and v.network != "loopback":  # service weights are managed outside Kakapo
                    try:
                        out.append((m.catalogue.get("order", 1e9), m.id, catalogue_entry(m, v)))
                    except mf.ManifestError as e:
                        if not any(x.message == str(e) for x in self.problems):
                            self.problems.append(Problem(p.folder, str(e)))
                    break
        return [e for *_, e in sorted(out, key=lambda t: (t[0], t[1]))]


def _link_problem(link, target) -> str | None:
    """Why a linked plugin is not loaded, or None: its folder is gone, or now holds a link that leads out of it (what
    `plugins add` refuses in a folder it copies)."""
    if not os.path.isdir(target):
        return (f"{link} is linked to {target}, which is not there any more; `kakapo plugins remove {Path(link).name}` "
                "takes the link away.")
    leaving = mf.links_leaving(target)
    if leaving:
        return (f"{target} (linked as {Path(link).name}) holds a link that leads out of the plugin folder "
                f"({', '.join(leaving[:3])}); copy the files in instead.")
    return None


def _replace_licence(m, **changes):
    return replace(m, licence=replace(m.licence, **changes))


def load(backend=None, platform=None, workspace=None, **kw) -> Registry:
    """Filter live builds by host. Explicit backend overrides also support cross-platform catalogue inspection."""
    if platform is None and backend is None and not os.environ.get("KAKAPO_BACKEND"):
        platform = mf.current_platform()
    return Registry(backend=backend, platform=platform, workspace=workspace, **kw)
