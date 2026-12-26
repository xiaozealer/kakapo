"""`kakapo plugins list | check <folder|id> | lock <folder> | add <folder> | setup <id> | remove <id> | disk | new <id>
| shim <folder> | try <id|folder>`: the plugins the studio knows of, and the start of a new one.

    new <id> --op CONTRACT [--op ...] [--backend cpu|mlx|cuda ...] [--voice clone|preset] [--dir FOLDER]   (or: new --list)
                               make a plugin folder (default ./<id>) that passes the conformance kit as it is: a short
                               plugin.toml, a worker.py of load and run_item giving stand-in results, the shim, a README
                               of the next commands (runtime/scaffold.py). Several --op: one plugin doing them all; two
                               backends: a [[variant]] each, sharing [variant_defaults]. --list: the operations
    shim <folder> [--check]    copy the SDK's worker shim into the folder over its copy; --check: exit 1 when they differ

    list                       every plugin: id, name, operations, bundled, installed or linked, its state (ready: its
                               environment and weights are here) and the kit's last run on it, licence facts; and any
                               that failed to load
    check <folder|id> [--run [--variant NAME] [--weights NAME=FOLDER] [--python PATH]]
                               check a plugin folder's plugin.toml (as an installed plugin's) and that no link leads out
                               of it; nothing in it is run. With --run, then run the conformance kit on it, which runs
                               the plugin's worker on this computer (the kit, sdk/conformance, installed or beside this
                               source; otherwise say how to run it). For an installed plugin's id, or a folder whose id
                               is installed, the kit uses that plugin's environment and downloaded weights, so a real
                               model loads; it says which Python it starts. The result is remembered for `list`
                               (<workspace>/work/plugin_checks.json), and for the folder, so `add` of the very files it
                               ran on keeps it. A value of plugin.toml that still starts with "fill in" is named in one
                               line. The exit code is 1 for an invalid manifest, a "fill in" left, or when the kit finds
                               problems (--strict, which said the last, is still accepted)
    try <id|folder> [--op CONTRACT] FILE [FILE ...]   or   try <id|folder> --text "..." [--lang en] [-o out.wav]
                               run that plugin's worker on recordings (each a 32-bit float WAV, as the studio sends
                               one), or on a text (speak/1; sfx/1 and music/1 as the prompt), and print each item's
                               result in a line and any file written (runtime/plugin_try.py). It starts a real worker,
                               as check --run starts it: in its own environment when installed or linked
    lock <folder> [--variant NAME] [--no-baseline]
                               write each variant's lock (every package pinned, with hashes) from locks/<lock>.in or
                               requirements.in, with `uv pip compile` for the variant's Python and platform, held to the
                               studio's baseline so the big packages are the same files as the studio's own models'
    add <folder> [--link] [--replace] [--setup]
                               check it, copy the folder into <workspace>/work/plugins/<id>/ (a link that leads out of
                               it is refused; links inside it stay links), and with --setup set it up. With --link the
                               folder is used where it is (work/plugins/<id> is a link to it, checked as a copy is): an
                               edit is used on the plugin's next run (runtime/pool.py starts a new worker). It says
                               whether set-up is still needed. Refused while plugin.toml still says "fill in"; the kit's
                               last run on the folder is kept when it ran on these very files (registry.files_stamp)
    setup <id>                 make its environment and download its weights (runtime/setup.py), then check that its
                               worker starts; its licence is named, and weights gated on Hugging Face say where to agree
    remove <id>                delete an installed plugin: what setup made (environment, weights), then its folder (of a
                               linked one, only the link: the author's folder is never deleted)
    disk [--share]             what the environments really take on disk, each shared block counted once, and how much
                               is the same files kept twice; with --share, make those files share their space
                               (runtime/share.py: copy-on-write clones, the bytes an environment reads do not change)
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from kakapo.runtime import lockfiles
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su

KIT_HINT = "PYTHONPATH=sdk/conformance python -m vs_conformance {folder}"
# as the Add a Plugin sheet says it (studio/index.html)
TRUST = "A plugin's worker is a program. Setting it up and using it runs it on this computer, with your permissions. Add only plugins you trust."


def _licence(m) -> str:
    lic = m.licence
    ver = "" if lic.verified else ", unverified"
    return f"weights {lic.weights}; commercial use {lic.commercial_use}; outputs {lic.outputs}{ver}"


def _summary(m, out):
    print(f"{m.id} {m.version}  {m.name}", file=out)
    if m.book_workflow:
        print(f"  book workflow: {', '.join(m.book_workflow.steps)}", file=out)
    else:
        print(f"  operations: {', '.join(o.contract for o in m.ops)}", file=out)
    print(f"  licence: code {m.code_licence}; {_licence(m)}", file=out)
    for v in m.variants:
        size = f"{v.size_mb / 1000:.1f} GB download" if v.weights else "nothing to download"
        print(f"  variant {v.name}: {v.backend} {', '.join(v.platforms) or 'any platform'}, peak {v.memory_gb:g} GB, {size}", file=out)
    print(f"  {m.about.en}", file=out)


def state_words(p, workspace=None) -> str:
    """A plugin's state in a few words, for one line of `list`. "ready" says only that its environment and weights are
    here: whether its worker works is what the kit's last run says (kit_words)."""
    try:
        st = su.state(p, workspace)
    except su.SetupError as e:
        return str(e)
    if p.manifest.book_workflow:
        return "ready in Books"
    if st["ready"]:
        return "ready (environment and weights here)"
    if not st["runs_here"]:
        return "does not run here"
    parts = []
    if not st["environment"]["ready"]:
        parts.append("environment")
    if st["missing_mb"]:
        parts.append(su._size(st["missing_mb"])[0] + " to download")
    elif not all(w["present"] for w in st["weights"]):
        parts.append("weights")
    return "needs " + " and ".join(parts) if parts else "needs set-up"


# ---------------- the kit's last run on each plugin, for `list`
def checks_file(workspace=None) -> Path:
    """Where the last `plugins check --run` of each plugin is remembered: <workspace>/work/plugin_checks.json."""
    return su._ws(workspace) / "work" / "plugin_checks.json"


def _checks(workspace=None) -> dict:
    try:
        data = json.loads(checks_file(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


FOLDERS = "folders"  # in plugin_checks.json: the kit's last run on each folder, by its absolute path (never a plugin id,
#                     which has a dot), so `add` of a folder the kit just passed keeps that result


def _write_checks(workspace, data):
    f = checks_file(workspace)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")


def remember_check(workspace, pid, ok, folder, python, own_env, variant=None):
    """Remember a kit run on plugin `pid` (None: on the folder, whatever its id, for `add`): whether it passed, and
    the files_stamp of the folder it ran on, so `list` can tell a result about the plugin's files now from one about
    files edited since."""
    data = _checks(workspace)
    rec = {"ok": bool(ok), "files": rg.files_stamp(folder), "python": python, "own_env": bool(own_env),
           "variant": variant, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if pid is None:
        folders = data.get(FOLDERS) if isinstance(data.get(FOLDERS), dict) else {}
        folders[str(Path(folder).resolve())] = rec
        data[FOLDERS] = folders
    else:
        data[pid] = rec
    _write_checks(workspace, data)


def forget_check(workspace, pid):
    data = _checks(workspace)
    if data.pop(pid, None) is not None:
        _write_checks(workspace, data)


def keep_folder_check(workspace, pid, src, before, dest) -> dict | None:
    """After `add` installed folder `src` as plugin `pid` (at `dest`, a copy or a link): the kit's last run on that
    folder becomes the plugin's when it ran on the very files added (its files_stamp is `before`, the folder's stamp
    when add began, and still the folder's now); the record kept, or None. Otherwise a record of the plugin's that is
    about other files is dropped, so `list` says "kit not run" rather than speak of files that are not these."""
    data = _checks(workspace)
    rec = (data.get(FOLDERS) or {}).get(str(Path(src).resolve())) if isinstance(data.get(FOLDERS), dict) else None
    now = rg.files_stamp(dest)
    if isinstance(rec, dict) and before and rec.get("files") == before == rg.files_stamp(src):
        data[pid] = {**rec, "files": now}  # the copy's own stamp: the same files, copied (their times kept)
        _write_checks(workspace, data)
        return data[pid]
    old = data.get(pid)
    if isinstance(old, dict) and old.get("files") != now:
        forget_check(workspace, pid)
    return None


def kit_words(p, workspace=None, checks=None) -> str:
    """What the kit's last run said of a plugin: "kit passed", "kit failed", "kit not run", or "kit not run since an
    edit" when its files changed after that run; "(not in its environment)" when the kit ran it with another Python."""
    r = (checks if checks is not None else _checks(workspace)).get(p.id)
    if not isinstance(r, dict):
        return "kit not run"
    if r.get("files") != rg.files_stamp(p.folder):
        return "kit not run since an edit"
    return ("kit passed" if r.get("ok") else "kit failed") + ("" if r.get("own_env") else " (not in its environment)")


def cmd_list(args, out=None) -> int:
    out = out or sys.stdout
    reg = rg.load(workspace=args.workspace)
    plugins = reg.plugins()
    if not plugins:
        print("No plugins found.", file=out)
    checks = _checks(args.workspace)

    def state(p):
        words = state_words(p, args.workspace)
        if p.source == "installed" or p.id in checks:  # a bundled plugin's kit result is shown once it has one
            words += "; " + kit_words(p, args.workspace, checks)
        return words

    rows = [(p.id, p.name, "book workflow" if p.manifest.book_workflow else ", ".join(p.ops),
             p.source + (", linked" if p.linked else "") + ("" if p.variant or p.manifest.book_workflow else " (does not run here)"),
             state(p), _licence(p.manifest)) for p in plugins]
    head = ("id", "name", "operations", "where", "state", "licence")
    widths = [max(len(r[i]) for r in [head, *rows]) for i in range(len(head) - 1)]
    for r in [head, *rows]:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)) + "  " + r[-1], file=out)
    for p in plugins:
        if p.linked:
            print(f"{p.id} is linked: its files are read from {p.linked}.", file=out)
    for prob in reg.problems:
        print(f"not loaded: {prob.message}", file=out)
    return 0


KIT_DIR = Path(__file__).resolve().parents[3] / "sdk" / "conformance"  # the kit beside the studio's source, when it runs from it


def _conformance():
    """The conformance kit (sdk/conformance's vs_conformance) when it can be imported, from this checkout's sdk folder
    when it is not installed; else None."""
    try:
        import vs_conformance
    except ImportError:
        if not (KIT_DIR / "vs_conformance" / "__init__.py").is_file():
            return None
        sys.path.insert(0, str(KIT_DIR))
        try:
            import vs_conformance
        except ImportError:
            return None
    return vs_conformance


def _installed_run(p, ws, python) -> dict:
    """How the kit runs an installed plugin as the studio would: its environment's Python (unless one is given) and
    the weights set-up downloaded, so a real model loads. Says what is missing."""
    v, ws = p.variant, su._ws(ws)
    out = {"python": python, "variant": v.name if v else None, "weights": {}, "notes": [], "own_env": False,
           "why": "given with --python" if python else ""}
    if v is None:
        out["notes"].append(f"{p.name} has no variant for this computer.")
        return out
    if python is None:
        if su.env_ready(p, ws):
            out["python"], out["own_env"], out["why"] = su.env_python(p, ws), True, f"{p.id}'s environment, variant {v.name}"
        else:
            out["notes"].append(f"{p.name}'s environment is not made yet, or not from its lock now (variant {v.name}; "
                                f"`kakapo plugins setup {p.id}`): the kit starts its worker with this Python instead.")
    have = {w.name for w in v.weights if su._present(p, w, ws)}
    out["weights"] = {k: f for k, f in su.weights_paths(p, ws).items() if k in have}
    missing = [w.name for w in v.weights if w.name not in have]
    if missing:
        out["notes"].append(f"Not downloaded yet: {', '.join(missing)}; the kit gives those an empty folder.")
    return out


def _untrusted(src) -> str | None:
    """Why a plugin folder that is not bundled cannot be taken as it is, or None: its manifest, checked as an installed
    plugin's, and no symlink that leads out of the folder."""
    try:
        mf.load(src, trusted=False)
    except mf.ManifestError as e:
        return str(e)
    leaving = mf.links_leaving(src)
    if leaving:
        return f"{src} holds a link that leads out of the plugin folder ({', '.join(leaving[:3])}); copy the files in instead."
    return None


def cmd_check(args, out=None) -> int:
    out = out or sys.stdout
    run = getattr(args, "run", False)
    if run:
        print("This runs the plugin's worker on this computer; run only a plugin you trust.", file=out)
    plugin, ws = None, getattr(args, "workspace", None)
    if not Path(args.folder).expanduser().exists() and mf.ID.match(args.folder or ""):  # an id: the plugin as installed here
        plugin = rg.load(workspace=ws).get(args.folder)
        if plugin is None:
            print(f"No folder or plugin is called {args.folder!r}; `kakapo plugins list` shows the plugins.", file=sys.stderr)
            return 1
        args.folder = str(plugin.folder)
    try:
        m = mf.load(args.folder)
    except mf.ManifestError as e:
        print(str(e), file=sys.stderr)
        return 1
    _summary(m, out)
    src = Path(args.folder).expanduser()
    bundled = src.resolve().parent == rg.BUNDLED.resolve()  # one of the studio's own: checked as the studio loads it
    problem = None if bundled else _untrusted(src)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    missing = mf.folder_problems(m, src)  # what it names that is not in the folder (the kit says the same)
    if missing:
        for x in missing:
            print(x, file=sys.stderr)
        return 1
    fill = fill_ins(src)
    if fill:  # the form is right, but what only the author knows is not written yet: exit 1, after the kit if asked
        print(fill_line(fill, "check exits with 1 until then"), file=out)
    else:
        print("The manifest is valid.", file=out)
    code = 1 if fill else 0
    if (src / "recipes").is_dir():
        from kakapo import recipes

        try:
            intents = recipes.of_plugin(rg.Plugin(m, None, "installed", str(src)))
        except recipes.RecipeError as exc:
            print(f"Recipes unavailable. {exc.message}", file=out)
        else:
            try:
                from kakapo.studio.conversation import recipe_ops
            except ImportError:
                print("Install the Studio dependencies to check assistant compatibility.", file=out)
            else:
                for intent in intents:
                    print(f"AI Kakapo · {intent['id']} · {recipe_ops.compatibility(intent)}", file=out)
    if m.book_workflow:
        print("Studio runs this workflow directly. It has no worker to test.", file=out)
        return code
    if not run:
        print("Its worker was not run; add --run to run the conformance kit, which runs the plugin's worker on this computer.", file=out)
        return code
    kit = _conformance()
    if kit is None:
        print("The conformance kit is not importable here; run it with: " + KIT_HINT.format(folder=args.folder), file=out)
        return code
    folder = src.resolve()
    target = plugin or rg.load(workspace=ws).get(m.id)  # a folder whose id is installed: run as that plugin is
    try:
        how = run_how(m, folder, target, ws, getattr(args, "python", None), getattr(args, "variant", None),
                      getattr(args, "weights", None) or [], "the kit")
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    for note in how["notes"]:
        print(note, file=out)
    python = how["python"]
    print(f"The kit starts the worker with {python} ({how['why']}).", file=out, flush=True)
    report = kit.run(str(folder), python=python, variant=how["variant"], weights=how["weights"] or None)
    print(report.text(), file=out)
    try:  # remembered for `plugins list`, with the files it ran on: by id when installed, and by folder for `add`
        if target is not None:
            remember_check(ws, target.id, report.ok, str(folder), python, how["own_env"], how["variant"])
        remember_check(ws, None, report.ok, str(folder), python, how["own_env"], how["variant"])
    except OSError:
        pass
    if report.ok:
        print("The conformance kit passed.", file=out)
        return code
    print("The conformance kit found problems: the plugin does not conform yet.", file=out)
    return 1


def run_how(m, folder, target, ws, python=None, variant=None, weights=(), who="the kit") -> dict:
    """How a plugin folder's worker is started on this computer, as `check --run` and `try` start it: {python, why,
    variant, weights, own_env, notes}. For an installed plugin (`target`, the plugin of the folder's id), or a folder
    whose id is installed, its environment's Python and its downloaded weights; else the studio's own Python, which
    `why` says. python, variant: given with --python, --variant; weights: --weights NAME=FOLDER given. ValueError with
    the sentence for a variant the folder has not, or a bad --weights."""
    given = _weights_args(weights)
    if variant and not any(v.name == variant for v in m.variants):
        raise ValueError(f"{m.name} has no variant {variant!r}; its variants are {', '.join(v.name for v in m.variants)}.")
    how = {"python": python, "variant": variant, "weights": {}, "own_env": False, "notes": [],
           "why": "given with --python" if python else ""}
    if target is not None:
        v = next((x for x in target.manifest.variants if x.name == variant), None) if variant else target.variant
        if variant and v is None:
            how["notes"].append(f"The installed {target.id} has no variant {variant!r}, so neither its environment nor its weights are used.")
        else:
            how = _installed_run(target.using(v), ws, python)
            if Path(target.folder).resolve() != Path(folder).resolve():
                how["notes"].append(f"{m.id} is installed (in {target.folder}): {who} runs this folder with that plugin's "
                                    "environment and weights." + _lock_differs(m, Path(folder), target, how["variant"]))
    how["weights"] = {**(how["weights"] or {}), **given}
    how["python"] = how["python"] or sys.executable
    if not how["why"]:
        how["why"] = ("this Python, the studio's own, not an environment made from the plugin's lock: a package the lock "
                      "lacks may be found here; `kakapo plugins add <folder> --link --setup` makes its environment")
    return how


FILL_IN = "fill in"  # what `plugins new` writes where only the author knows the value (runtime/scaffold.py)


def fill_ins(folder) -> list:
    """The values of a plugin folder's plugin.toml that still start with "fill in", each named as "[table] key" (a key
    of a table in a list as "[[op]] key"; a nested key with dots). [] when there are none, or it cannot be read (what
    is wrong with it is said by the manifest's own check)."""
    f = Path(folder).expanduser()
    f = f if f.is_file() else f / "plugin.toml"
    if mf.tomllib is None:
        return []
    try:
        data = mf.tomllib.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []

    def placeholder(v):
        return isinstance(v, str) and v.strip().lower().startswith(FILL_IN)

    def walk(table, d, prefix=""):
        for k, v in d.items():
            key = prefix + str(k)
            for x in (v if isinstance(v, list) else [v]):
                if isinstance(x, dict):
                    walk(table, x, key + ".")
                elif placeholder(x):
                    out.append(f"{table} {key}")

    for k, v in data.items():
        if isinstance(v, dict):
            walk(f"[{k}]", v)
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            for x in v:
                walk(f"[[{k}]]", x)
        elif placeholder(v) or (isinstance(v, list) and any(placeholder(x) for x in v)):
            out.append(str(k))
    return list(dict.fromkeys(out))


def fill_line(names, then) -> str:
    """The one line `check` and `add` say of the values that still say "fill in"."""
    return (f"plugin.toml still says \"{FILL_IN}\" for {', '.join(names)}: write what only you know there "
            f"(docs/PLUGINS.md, section 1); {then}.")


def _weights_args(given) -> dict:
    """--weights NAME=FOLDER (repeatable) -> {name: absolute folder}; ValueError with the sentence for a bad one."""
    out = {}
    for x in given:
        name, sep, folder = x.partition("=")
        if not (sep and name.strip() and folder.strip()):
            raise ValueError(f"--weights takes NAME=FOLDER, not {x!r}.")
        f = Path(folder.strip()).expanduser()
        if not f.is_dir():
            raise ValueError(f"--weights {name.strip()}: {f} is not a folder.")
        out[name.strip()] = str(f.resolve())
    return out


def _lock_differs(m, folder, target, variant) -> str:
    """" Its lock differs ..." when the folder's lock for `variant` is not the installed copy's (the environment was
    made from the installed one); "" otherwise."""
    mine = next((v for v in m.variants if v.name == variant), None)
    theirs = next((v for v in target.manifest.variants if v.name == variant), None)
    if mine is None or theirs is None or not (mine.lock or theirs.lock):
        return ""
    try:
        same = (folder / mine.lock).read_bytes() == (Path(target.folder) / theirs.lock).read_bytes()
    except OSError:
        same = False
    return "" if same else (" Its lock differs from the installed copy's, whose environment this is: add it again "
                            "(--replace, or --link) and set it up to test this lock.")


# what is never copied in with a plugin folder (by `add`, and by the Models sheet's Add Plugin, page and server)
SKIP_DIRS = (".git", "__pycache__", ".venv", "node_modules")
SKIP_FILES = (".DS_Store",)
SKIP_PATTERNS = (*SKIP_DIRS, ".venv*", "*.pyc", *SKIP_FILES)


class AddRefused(Exception):
    """A plugin folder `add` will not copy in; the message is one plain sentence."""


class AlreadyInstalled(AddRefused):
    """An installed plugin of the same id is there and replacing it was not asked for."""

    def __init__(self, m, dest):
        self.manifest, self.dest = m, dest
        super().__init__(f"{m.id} is already installed in {dest}.")


def check_folder(src, workspace=None) -> tuple:
    """(manifest or None, problems): what `add` checks in a plugin folder before copying it, nothing in it run. The
    manifest (as an installed plugin's), that its id is not a bundled plugin's, that no link leads out of it, and that
    the tasks it brings (its recipes/ folder, kakapo.recipes.of_plugin) are right.
    problems: plain sentences, the first being the one `add` refuses with."""
    src = Path(src)
    try:
        m = mf.load(src)
    except mf.ManifestError as e:
        return None, [str(e)]
    problems = []
    if (rg.BUNDLED / m.id).is_dir():
        problems.append(f"{m.id} is bundled with the studio; it cannot be installed over.")
    problem = _untrusted(src)
    if problem:
        problems.append(problem)
    if m.model is not None and not any(p.id == m.model.runtime for p in rg.load(workspace=workspace).runtimes()):
        problems.append(f"{m.name} is a model of the runtime {m.model.runtime}, which is not here: add that runtime first.")
    from kakapo import recipes

    try:
        recipes.of_plugin(rg.Plugin(m, None, "installed", str(src)))
    except recipes.RecipeError as ex:
        problems.append(ex.message)
    return m, problems


def install(src, workspace=None, replace=False):
    """Copy a plugin folder into <workspace>/work/plugins/<id>/ after check_folder; returns (manifest, dest). Nothing in
    it is run, no environment is made and nothing is downloaded. Raises AddRefused (AlreadyInstalled when an installed
    plugin of that id is there and `replace` is false)."""
    src = Path(src).expanduser().resolve()
    m, problems = check_folder(src, workspace)
    if problems:
        raise AddRefused(problems[0])
    dest = rg.installed_dir(workspace) / m.id
    if os.path.lexists(dest) and not replace:
        raise AlreadyInstalled(m, dest)
    if not dest.is_symlink() and dest.resolve() == src:
        raise AddRefused(f"{src} is already where installed plugins are kept.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{m.id}.part")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, symlinks=True, ignore=shutil.ignore_patterns(*SKIP_PATTERNS))
    remove_folder(dest)
    tmp.rename(dest)
    return m, dest


def link(src, workspace=None, replace=False):
    """Install a plugin folder in place (`add --link`): <workspace>/work/plugins/<id> becomes a link to it, so the
    studio reads its files from there and an edit needs no second add. The same checks as install(); nothing in it is
    run. Returns (manifest, dest, made): made is False when that link was there already. Raises AddRefused
    (AlreadyInstalled when another copy or link of that id is there and `replace` is false)."""
    src = Path(src).expanduser().resolve()
    m, problems = check_folder(src)
    if problems:
        raise AddRefused(problems[0])
    root = rg.installed_dir(workspace)
    dest = root / m.id
    if dest.is_symlink() and Path(os.path.realpath(dest)) == src:
        return m, dest, False
    if os.path.lexists(dest) and not replace:
        raise AlreadyInstalled(m, dest)
    if src == root.resolve() or src.is_relative_to(root.resolve()):
        raise AddRefused(f"{src} is already where installed plugins are kept.")
    root.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{m.id}.link")
    remove_folder(tmp)
    try:
        os.symlink(src, tmp, target_is_directory=True)
    except OSError as e:
        raise AddRefused(f"A link to {src} cannot be made in {root} ({e.strerror or e}); add the folder without --link, as a copy.") from None
    remove_folder(dest)
    tmp.rename(dest)
    return m, dest, True


def remove_folder(path) -> str | None:
    """Take an installed plugin's folder away: a link (`add --link`) is unlinked and the folder it leads to is left as
    it is; a copy is deleted. Returns the folder a link led to, else None."""
    path = Path(path)
    if path.is_symlink():
        target = os.readlink(path)
        path.unlink()
        return target
    if path.exists():
        shutil.rmtree(path)
    return None


def _set_up_before(workspace, folder):
    """Whether the installed plugin a folder would replace is set up now (False when there is none)."""
    try:
        old = rg.load(workspace=workspace).get(mf.load(Path(folder).expanduser()).id)
        return old is not None and old.source == "installed" and bool(su.state(old, workspace)["ready"])
    except Exception:  # the folder's own problem is said by add
        return False


def cmd_add(args, out=None, run=None, fetch=None) -> int:
    out = out or sys.stdout
    linking = getattr(args, "link", False)
    fill = fill_ins(args.folder) if Path(args.folder).expanduser().is_dir() else []
    if fill:  # what only the author knows is not written yet: nothing is added
        print(fill_line(fill, "add refuses until then"), file=sys.stderr)
        return 1
    was_ready = _set_up_before(args.workspace, args.folder)
    before = rg.files_stamp(Path(args.folder).expanduser().resolve())  # the files a kit run on this folder must be about
    made = True
    try:
        if linking:
            m, dest, made = link(args.folder, args.workspace, replace=args.replace)
        else:
            m, dest = install(args.folder, args.workspace, replace=args.replace)
    except AlreadyInstalled as e:
        how = "link this folder in its place" if linking else "install this copy over it"
        print(f"{e.manifest.id} is already installed in {e.dest}; add --replace to {how}.", file=sys.stderr)
        return 1
    except AddRefused as e:
        print(str(e), file=sys.stderr)
        return 1
    _summary(m, out)
    print(TRUST, file=out)
    src = Path(args.folder).expanduser().resolve()
    if not linking:
        print(f"Installed {m.id} in {dest}.", file=out)
    elif made:
        print(f"Linked {m.id}: {dest} leads to {src}. The studio reads its files from there, so an edit is used on the "
              f"plugin's next run with no second add; `kakapo plugins remove {m.id}` takes the link away and leaves "
              "the folder.", file=out)
    else:
        print(f"{m.id} is linked to {src} already; nothing was changed. An edit there is used on the plugin's next run.", file=out)
    try:
        kept = keep_folder_check(args.workspace, m.id, src, before, dest)
    except OSError:
        kept = None
    if kept is not None:
        p = rg.load(workspace=args.workspace).get(m.id)
        words = kit_words(p, args.workspace) if p is not None else ("kit passed" if kept["ok"] else "kit failed")
        print(f"The conformance kit ran on these very files (`plugins check {src} --run`, {kept.get('at')}); "
              f"`plugins list` says: {words}.", file=out)
    args.id = m.id
    if m.book_workflow:
        print("Ready in Books. No separate worker setup is needed.", file=out)
        return 0
    if getattr(args, "setup", False):
        return cmd_setup(args, out, run=run, fetch=fetch)
    p = rg.load(workspace=args.workspace).get(m.id)
    try:
        st = su.state(p, args.workspace) if p is not None else None
    except su.SetupError:
        st = None
    if st is not None and st["ready"]:
        print(("It is still set up: its lock and weights did not change, so there is nothing to set up again." if was_ready
               else "Its environment and weights are here already: there is nothing to set up."), file=out)
    elif was_ready:
        print(f"Its lock or weights changed, so it must be set up again: run `kakapo plugins setup {m.id}`.", file=out)
    else:
        print(f"Its environment and weights are not set up by this command yet: run `kakapo plugins setup {m.id}`, "
              "or add it with --setup.", file=out)
    return 0


TRIPLES = {"darwin-arm64": "aarch64-apple-darwin", "darwin-x86_64": "x86_64-apple-darwin",
           "linux-x86_64": "x86_64-unknown-linux-gnu", "linux-aarch64": "aarch64-unknown-linux-gnu",
           "windows-x86_64": "x86_64-pc-windows-msvc"}  # a manifest's platform as uv's --python-platform names it
# The macOS a darwin lock is resolved for. uv takes aarch64-apple-darwin to mean macOS 13 (macosx_13_0_arm64), and has
# no platform value that names a later one; torch 2.15's Mac wheels, the studio's baseline, are macosx_14_0_arm64.
MACOS_TARGET = "14.0"


def lock_platforms(variants) -> tuple:
    """Every platform the lock these variants share is written for, each once."""
    return tuple(dict.fromkeys(p for v in variants for p in v.platforms))


def shared_lock(variant) -> tuple:
    """The platforms a variant's lock is written for together, when there are several; () for one of a single platform."""
    named = tuple(p for p in variant.platforms if p in lockfiles.ENVIRONMENTS)
    return named if len(named) > 1 else ()


def lock_command(folder, variant, requirements, baseline=None, tool="uv", project=None) -> list:
    """The `uv pip compile` that writes a variant's lock: every package pinned with its hashes, for the Python and the
    platform the variant names, or for all of them at once (shared_lock; `project` is then a folder whose pyproject.toml
    says which, as uv takes that from nowhere else). An existing lock's versions are kept where they still fit; with the studio's baseline as constraints, so the big packages it shares with the
    studio's own models are the same files (and cost disk once)."""
    cmd = [tool, "pip", "compile", str(requirements), "--generate-hashes", "--python-version", variant.python,
           "-o", str(Path(folder) / variant.lock), "--custom-compile-command", f"kakapo plugins lock {Path(folder).name}"]
    if shared_lock(variant):
        cmd += ["--universal", *(["--project", str(project)] if project else [])]
    elif variant.platforms and variant.platforms[0] in TRIPLES:
        cmd += ["--python-platform", TRIPLES[variant.platforms[0]]]
    if (ours := lockfiles.overrides(Path(folder) / variant.lock)) is not None:
        cmd += ["--override", str(ours)]
    if baseline is not None:
        cmd += ["-c", str(baseline)]
    return cmd


def lock_env(variant, environ=None) -> dict:
    """The variables `uv pip compile` runs with for a variant's lock: a darwin variant is resolved for macOS 14
    (MACOSX_DEPLOYMENT_TARGET), unless MACOSX_DEPLOYMENT_TARGET is set already, which then wins."""
    environ = os.environ if environ is None else environ
    if variant.platforms and variant.platforms[0].startswith("darwin-") and not environ.get("MACOSX_DEPLOYMENT_TARGET"):
        return {"MACOSX_DEPLOYMENT_TARGET": MACOS_TARGET}
    return {}


def _requirements_in(folder, variant) -> Path | None:
    """What the lock is compiled from: locks/<lock name>.in beside the lock, else requirements.in in the folder."""
    lock = Path(folder) / variant.lock
    for f in (lock.with_suffix(".in"), Path(folder) / "requirements.in"):
        if f.is_file():
            return f
    return None


def cmd_lock(args, out=None, run=None) -> int:
    """Write the lock of each variant (or the one named) from its requirements, with uv. run: the command runner."""
    out = out or sys.stdout
    folder = Path(args.folder).expanduser().resolve()  # uv runs in the workspace: a relative folder would not be found there
    try:
        m = mf.load(folder)
    except mf.ManifestError as e:
        print(str(e), file=sys.stderr)
        return 1
    variants = [v for v in m.variants if v.lock and (not args.variant or v.name == args.variant)]
    if not variants:
        print(f"{m.name} has no variant {args.variant!r} with a lock file." if args.variant else f"{m.name} has no variant with a lock file.",
              file=sys.stderr)
        return 1
    groups = {}
    for v in m.variants:  # a lock several variants name is written once, for the platforms of all of them
        groups.setdefault((v.lock, v.python), []).append(v)
    seen = {(v.lock, v.python): v for v in reversed(variants)}
    variants = [replace(v, platforms=lock_platforms(groups[key])) for key, v in reversed(seen.items())]
    from kakapo import models
    tool = models.uv() or "uv"
    kit = None if args.no_baseline else _conformance()
    for v in variants:
        req = _requirements_in(folder, v)
        if req is None:
            print(f"There is nothing to lock for {v.name}: write the packages its worker needs, one per line, in "
                  f"{Path(v.lock).with_suffix('.in')} or requirements.in.", file=sys.stderr)
            return 1
        base = None
        if kit is not None:
            b = kit.kit.BASELINE / f"{v.backend}-py{v.python.replace('.', '')}.txt"
            base = b if b.is_file() else None
        print(f"{v.name}: locking {req.relative_to(folder)} for Python {v.python}" + (f", against the studio's baseline ({base.name})" if base else ""), file=out, flush=True)
        try:
            with tempfile.TemporaryDirectory() as project:
                (Path(project) / "pyproject.toml").write_text(lockfiles.project(shared_lock(v), v.python), encoding="utf-8")
                (run or su.run_command)(lock_command(folder, v, req, base, tool, project), env=lock_env(v))
        except Exception as e:  # uv's own words: a version the baseline pins may not suit this model
            lines = [re.sub(r"^(cause|hint):\s*", "", x.strip()) for x in str(e).strip().splitlines() if x.strip()]
            why = [x for x in lines if x.lower().startswith(("because", "and because"))] or lines[-1:]  # its reasoning
            print(f"Locking {v.name} failed: " + " ".join(why[:4] or [str(e)]), file=sys.stderr)
            if base:
                print("If a package must be another version than the studio's own, run again with --no-baseline.", file=sys.stderr)
            return 1
        lock = folder / v.lock
        if shared_lock(v) and lock.is_file():
            lock.write_text(lockfiles.tidy(lock.read_text(encoding="utf-8"), shared_lock(v), v.python), encoding="utf-8")
        print(f"{v.name}: wrote {v.lock}", file=out)
    return 0


def _plugin(args):
    reg = rg.load(workspace=args.workspace)
    p = reg.get(args.id) if mf.ID.match(args.id or "") else None
    if p is None:
        prob = next((x.message for x in reg.problems if Path(x.folder).name == args.id), None)
        print(prob or f"No plugin is called {args.id!r}; `kakapo plugins list` shows them.", file=sys.stderr)
    return p


def cmd_setup(args, out=None, run=None, fetch=None) -> int:
    """Set a plugin up. run and fetch: the command runner and the downloader (runtime/setup.py's by default)."""
    out = out or sys.stdout
    p = _plugin(args)
    if p is None:
        return 1
    if p.manifest.book_workflow:
        print("Studio runs this workflow directly. No separate worker setup is needed.", file=out)
        return 0
    view = su.licence_view(p, args.workspace) if p.manifest.licence.files or su.gated_repos(p, args.workspace) else None
    if view and view["hf"]:  # Hugging Face would refuse the download (or the licence) until its terms are agreed to there
        print(view["hf"]["en"], file=sys.stderr)
        return 1
    if view and view["problem"]:
        print(view["problem"], file=sys.stderr)
        return 1
    lic = p.manifest.licence
    if lic.weights and lic.weights.lower() != "none":  # named, never asked to be accepted
        print(f"{p.name} is under the {lic.weights}" + (f" ({lic.url})." if lic.url else "."), file=out)
    last = [None]

    def progress(frac, stage):
        if stage != last[0]:
            last[0] = stage
            print(f"{p.id}: {stage} ({frac:.0%})", file=out, flush=True)

    try:
        r = su.set_up(p, args.workspace, progress=progress, run=run, fetch=fetch)
    except KeyboardInterrupt:
        print("Stopped. Nothing half-made was kept; a download goes on from where it stopped next time.", file=sys.stderr)
        return 1
    except su.SetupError as e:
        print(str(e), file=sys.stderr)
        return 1
    for name, f in (r.get("weights") or {}).items():  # weights that were on this computer already
        if f:
            how = "nothing was downloaded" if f["complete"] else "it was checked, and only what it lacked was downloaded"
            print(f"{p.id}: {name} came from the copy in {f['from']}; {how}.", file=out)
    print(r["said"]["en"], file=out)
    return 0


def cmd_remove(args, out=None) -> int:
    from kakapo.runtime import external

    out = out or sys.stdout
    if external.get(args.id, args.workspace) is not None:
        try:
            record = external.forget(args.id, args.workspace)
        except OSError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if not record:
            return 1
        folder = record["folder"]
        print(f"Removed {args.id} from Kakapo. Its files are still in {folder}.", file=out)
        return 0
    dest = rg.installed_dir(args.workspace) / args.id
    if not mf.ID.match(args.id) or not (dest.is_dir() or dest.is_symlink()):
        if mf.ID.match(args.id) and (rg.BUNDLED / args.id).is_dir():
            print(f"{args.id} is bundled with the studio and cannot be removed.", file=sys.stderr)
        else:
            print(f"No installed plugin is called {args.id!r}; `kakapo plugins list` shows them.", file=sys.stderr)
        return 1
    p = rg.load(workspace=args.workspace).get(args.id)
    gone = su.remove(p, args.workspace) if p is not None and p.source == "installed" else []
    target = remove_folder(dest)
    forget_check(args.workspace, args.id)
    also = f"; also deleted {', '.join(gone)}" if gone else ""
    if target is not None:
        print(f"Removed {args.id} (the link {dest}; the folder it led to, {target}, is left as it is){also}.", file=out)
    else:
        print(f"Removed {args.id} ({dest}){also}.", file=out)
    return 0


def _gb(n) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


def cmd_disk(args, out=None) -> int:
    from kakapo.runtime import share as sh

    out = out or sys.stdout
    ws = su._ws(args.workspace)
    plugins = rg.load(workspace=args.workspace).plugins()
    if args.share:
        r = sh.share(sh.folders(ws))
        if not r["supported"]:
            print("This disk cannot share files between environments (it has no copy-on-write clones); nothing was changed.", file=out)
        else:
            print(f"{r['files']} files now share their space: {_gb(r['bytes'])} given back.", file=out)
    rep = sh.report(ws, plugins)
    if not rep["environments"]:
        print("No environments have been made in this workspace yet.", file=out)
        return 0
    rows = [(e["name"], _gb(e["bytes"]), _gb(e["own"]) if rep["exact"] else "?", ", ".join(e["plugins"])) for e in rep["environments"]]
    head = ("environment", "size", "its own", "used by")
    widths = [max(len(r[i]) for r in [head, *rows]) for i in range(len(head) - 1)]
    for r in [head, *rows]:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)) + "  " + r[-1], file=out)
    if rep["exact"]:
        print(f"They list as {_gb(rep['shown'])} and take {_gb(rep['on_disk'])} on disk; \"its own\" is what deleting one frees.", file=out)
    else:
        print(f"They list as {_gb(rep['shown'])}; this disk does not say what they share.", file=out)
    if rep["twice"]:
        print(f"{_gb(rep['twice'])} is the same files kept twice: `kakapo plugins disk --share` makes them share it.", file=out)
    return 0


def cmd_new(args, out=None) -> int:
    """Make a plugin folder that passes the conformance kit as it is (runtime/scaffold.py); --list: the operations."""
    from kakapo.runtime import scaffold as sc

    out = out or sys.stdout
    if args.list:
        print(sc.listing(), file=out)
        return 0
    if not args.id:
        print("Give the plugin's id, publisher.name, like: kakapo plugins new me.mymodel --op score_quality/1", file=sys.stderr)
        return 1
    folder = args.dir or args.id
    try:
        made = sc.make(args.id, args.op or [], args.backend or ["cpu"], folder, voice=args.voice)
    except sc.Refused as e:
        print(str(e), file=sys.stderr)
        return 1
    ops = [sc.contract(o) for o in dict.fromkeys(args.op)]
    print(f"Made {made}: plugin.toml, worker.py, {sc.SHIM} (the shim, unchanged) and README.md, for {', '.join(ops)}. "
          "It passes the conformance kit as it is: its worker gives stand-in results until your model is in "
          "(worker.py, at \"your model here\"), and \"fill in\" in plugin.toml marks what only you know.", file=out)
    print("Next:", file=out)
    cmds = sc.next_commands(args.id, folder, ops, args.voice)
    width = max(len(c) for c, _ in cmds)
    for c, why in cmds:
        print(f"  {c.ljust(width)}  # {why}", file=out)
    return 0


def cmd_shim(args, out=None) -> int:
    """Refresh a plugin folder's copy of the worker shim from the SDK's; with --check only say whether it is the same."""
    from kakapo.runtime import scaffold as sc

    out = out or sys.stdout
    folder = Path(args.folder).expanduser()
    if not (folder / "plugin.toml").is_file() and not (folder / sc.SHIM).is_file():
        print(f"{folder} is not a plugin folder (it has no plugin.toml).", file=sys.stderr)
        return 1
    try:
        same, theirs, ours = sc.shim_state(folder)
        if same:
            if not args.check and not (folder / "LICENSE_SDK").exists():
                sc.write_shim(folder)
            print(f"{folder / sc.SHIM} is the SDK's shim (version {ours}).", file=out)
            return 0
        was = "has no shim copy" if theirs is None else f"has shim {theirs}, the SDK's is {ours}" + (
            "" if theirs != ours else " but the file differs")
        if args.check:
            print(f"{folder} {was}: `kakapo plugins shim {folder}` copies the SDK's in.", file=out)
            return 1
        sc.write_shim(folder)
    except (sc.Refused, OSError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"{folder} {was}; wrote the SDK's shim (version {ours}) to {folder / sc.SHIM}.", file=out)
    return 0


def cmd_search(args, out=None, get=None) -> int:
    """Speech models on Hugging Face (kakapo/hub), one per line: whether it runs here, and why not."""
    from kakapo import hub

    out = out or sys.stdout
    try:
        reg = rg.load(workspace=args.workspace)
        rows = hub.search(" ".join(args.words), limit=args.limit, get=get, installed={p.id for p in reg.plugins()}, registry=reg)
    except hub.HubError as e:
        print(str(e), file=sys.stderr)
        return 1
    if not rows:
        print("Nothing on Hugging Face matches that.", file=out)
        return 0
    for r in rows:
        state = "added" if r["added"] else "runs here" if r["runs"] else "does not run here"
        print(f"{r['repo']}  ({r['downloads']} downloads, {r['licence'] or 'no licence stated'}): {state}"
              + (f", as {r['family']}" if r["family"] and r["runs"] else ""), file=out)
        for n in ([r["why"]] if not r["runs"] and r["why"] else r["notes"]):
            print(f"    {n['en']}", file=out)
    print(f"`kakapo plugins get <repo>` adds one that runs here; its runtime is {hub.labels(reg)}.", file=out)
    return 0


def cmd_get(args, out=None, run=None, fetch=None, get=None) -> int:
    """Add a model from Hugging Face as a plugin (kakapo/hub), then set it up with --setup."""
    from kakapo import hub

    out = out or sys.stdout
    try:
        m, f = hub.add(args.repo, args.workspace, get=get, replace=args.replace)
    except AlreadyInstalled as e:
        print(f"{e.manifest.id} is already added; add --replace to write it again.", file=sys.stderr)
        return 1
    except (hub.HubError, AddRefused) as e:
        print(str(e), file=sys.stderr)
        return 1
    _summary(m, out)
    for n in f["notes"]:
        print(n["en"], file=out)
    if f.get("bundled"):
        print(f"{m.id} is already in Models.", file=out)
    else:
        print(f"Added {m.id}, from {f['repo']} at {f['revision'][:12] or 'its latest commit'}.", file=out)
    if not args.setup:
        p = rg.load(workspace=args.workspace).get(m.id)
        if p is not None and su.state(p, args.workspace).get("ready"):
            print("It is still set up: its environment and weights did not change.", file=out)
        else:
            print(f"`kakapo plugins setup {m.id}` makes its environment and downloads its weights ({f['size_mb']} MB).", file=out)
        return 0
    args.id = m.id
    return cmd_setup(args, out=out, run=run, fetch=fetch)


def main(argv=None, run=None, fetch=None) -> int:
    """run, fetch: the command runner and the downloader setup uses (runtime/setup.py's by default)."""
    ap = argparse.ArgumentParser(prog="kakapo plugins", description="List, check, add, set up and remove plugins.")
    ap.add_argument("--workspace", default=None, help="the workspace (default: KAKAPO_WORKSPACE, as for every command)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every plugin, bundled and installed, and its state")
    p = sub.add_parser("check", help="check a plugin folder's plugin.toml without installing it or running anything; "
                                     "with --run, also run the conformance kit, which runs the plugin's worker on this computer")
    p.add_argument("folder", help="a plugin folder, or an installed plugin's id (then --run uses its environment and weights)")
    p.add_argument("--run", action="store_true", help="run the conformance kit: this runs the plugin's worker on this computer")
    p.add_argument("--python", default=None, help="with --run: the Python the kit starts the worker with (default: the "
                                                  "environment of the installed plugin of that id, else this one; it says which)")
    p.add_argument("--variant", default=None, help="with --run: the [[variant]] to start (default: the one for this computer)")
    p.add_argument("--weights", action="append", default=[], metavar="NAME=FOLDER",
                   help="with --run: a folder holding the weights of that name (repeatable; default: the installed "
                        "plugin's downloaded weights, else an empty folder)")
    p.add_argument("--no-kit", action="store_true", help="check the manifest only (what check does without --run)")
    p.add_argument("--strict", action="store_true", help="kept for older scripts: check --run exits with 1 when the "
                                                         "conformance kit finds problems, with or without it")
    p = sub.add_parser("lock", help="write a plugin's lock files (every package pinned with hashes) from its requirements, with uv")
    p.add_argument("folder")
    p.add_argument("--variant", default=None, help="lock this variant only")
    p.add_argument("--no-baseline", action="store_true", help="do not hold the packages the studio's own models install "
                                                             "to the studio's versions")
    p = sub.add_parser("add", help="check a plugin folder and copy it into <workspace>/work/plugins/<id>/ (with --link: use "
                                   "it where it is)")
    p.add_argument("folder")
    p.add_argument("--link", action="store_true", help="install the folder in place: the studio reads its files from it, so "
                                                       "an edit needs no second add (for a plugin you are writing)")
    p.add_argument("--replace", action="store_true", help="install over an installed copy or link of the same id")
    p.add_argument("--setup", action="store_true", help="then set it up (environment and weights)")
    p.add_argument("--accept-licence", action="store_true", help=argparse.SUPPRESS)  # older scripts: the studio asks for no acceptance
    p = sub.add_parser("search", help="find speech models on Hugging Face, and whether they run on this computer")
    p.add_argument("words", nargs="+", help="words to look for, or a model's owner/name")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("get", help="add a speech model from Hugging Face as a plugin (owner/name, or its page's address)")
    p.add_argument("repo")
    p.add_argument("--replace", action="store_true", help="write it again over the one added before")
    p.add_argument("--setup", action="store_true", help="then set it up (environment and weights)")
    p.add_argument("--accept-licence", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("setup", help="make a plugin's environment and download its weights")
    p.add_argument("id")
    p.add_argument("--accept-licence", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("remove", help="delete an installed plugin, with its environment and weights")
    p.add_argument("id")
    p = sub.add_parser("disk", help="what the environments really take on disk, and what they could share")
    p.add_argument("--share", action="store_true", help="make identical files in the environments share their disk space")
    p = sub.add_parser("new", help="make a plugin folder for an operation that passes the conformance kit as it is")
    p.add_argument("id", nargs="?", help="the plugin's id, publisher.name, like me.mymodel")
    p.add_argument("--op", action="append", default=[], metavar="CONTRACT",
                   help="an operation it does, like score_quality/1 (repeatable: one plugin doing them all)")
    p.add_argument("--backend", action="append", default=[], choices=("cpu", "mlx", "cuda"),
                   help="a backend it runs on (repeatable; default cpu): one [[variant]] each")
    p.add_argument("--voice", default=None, choices=("clone", "preset"),
                   help="speak/1 only: clone (default: in the voice of the item's clips) or preset (in its own voices)")
    p.add_argument("--dir", default=None, help="the folder to make (default: ./<id>); it must not exist or be empty")
    p.add_argument("--list", action="store_true", help="list the operations, one line each on what they are for")
    p = sub.add_parser("shim", help="copy the SDK's worker shim (_vs_worker.py) into a plugin folder, over an older copy")
    p.add_argument("folder")
    p.add_argument("--check", action="store_true", help="only say whether the folder's copy is the SDK's; exit 1 when not")
    from kakapo.runtime import plugin_try, verify

    plugin_try.add_parser(sub)
    verify.add_parser(sub)
    args, rest = ap.parse_known_args(argv)
    # Older argparse versions stop collecting FILEs at the first option after PLUGIN.
    if rest:
        if args.cmd != "try" or any(x.startswith("-") for x in rest):
            ap.error("unrecognized arguments: " + " ".join(rest))
        args.files.extend(rest)
    if args.cmd == "try":
        return plugin_try.cmd_try(args)
    if args.cmd == "verify":
        return verify.cmd_verify(args)
    if args.cmd in ("add", "setup", "get"):
        return {"add": cmd_add, "setup": cmd_setup, "get": cmd_get}[args.cmd](args, run=run, fetch=fetch)
    if args.cmd == "lock":
        return cmd_lock(args, run=run)
    return {"list": cmd_list, "check": cmd_check, "remove": cmd_remove, "disk": cmd_disk, "new": cmd_new,
            "shim": cmd_shim, "search": cmd_search}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
