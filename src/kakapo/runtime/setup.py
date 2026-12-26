"""Setting up a plugin so it can run: its environment and its weights. Its licence is shown (licence_view), never asked
to be accepted: as with other local model tools, the only agreement is a gated repo's own, on Hugging Face, which set-up
checks before downloading (gated_repos, hf_access) and says where to make.

    state(plugin, workspace)          what is there and what is still needed, with one sentence in English and Chinese
    set_up(plugin, workspace, ...)    makes the environment, fetches the weights, then starts the worker and asks describe
    remove(plugin, workspace)         deletes what set_up made (the environment and the weights folders), nothing else
    weights_paths(plugin, workspace)  {weights name: absolute folder}: what the worker is given at load

Where things are kept:
- the environment of a variant with a `lock`: <workspace>/work/envs/<plugin id>-<variant name>/ (runtime/pool.py looks
  for its bin/python there). It is made with uv from the lock file with the Python the variant names, by the same commands
  models.py uses for the studio's own environments, run by models.Job's runner (stoppable). A file named
  models.DONE_MARK is written in it last: an environment without it is half-made and is made again.
- plugins whose locks pin the same packages for the same Python use one environment: it is made once at
  <workspace>/work/envs/lock-<key>/ (lock_key) and each plugin's <plugin id>-<variant name> is a link to it. A lock that
  names files of its own (-r, -e, a path) cannot be shared and gets its folder as before; so does every lock where the
  disk has no links. remove() deletes the shared folder when the last plugin using it goes.
- after an environment is made its files are shared with the other environments' (runtime/share.py): a file another
  environment already has costs no more disk. Only the new environment's files are touched.
- a variant that names one of the studio's own environments (`env = "voxcpm"`) runs in it, where the studio keeps it
  (models.ENV_HOMES: the code that still calls those models directly finds them there). It is ready when it exists.
  Bundled workers make it on demand from the named runtime's lock. Installed plugins cannot create it. One that was already there is used as it is and never removed.
  A remote variant needs none.
- weights: <models>/plugins/<plugin id>/<weights name>/, fetched with models.py's downloader (download_command: a
  Hugging Face snapshot, marked complete with models.DONE_MARK). A stopped download is kept and resumes next time.
- a bundled plugin's weights entry with a `store` is kept where the studio's own code reads it (a folder of its own in
  the models folder, the Hugging Face cache, the separator's folder): set_up downloads it there and remove deletes it
  there. That is where the Models sheet always put them, so a model installed before the models were plugins is found.
- weights published as plain files (source = "url", [[variant.weights.files]]): fetched by runtime/files.py into the
  entry's folder (its own, or PyTorch's hub cache for store = "torch_hub"), each checked against its sha256 and noted
  beside it; ready when every file is there as it was checked. remove deletes those files only.
- a model of a runtime whose [model] names a converter (a family's original repository, published in a layout its
  runtime does not load): once its weights entry "main" is downloaded, the runtime's convert program runs in the
  model's own environment, `<python> <runtime folder>/<convert> <converter> <weights folder>`, and leaves in that
  folder what the runtime loads. Its completion mark then names the converter (weights.CONVERTED); until it does the
  model is not ready, and a folder converted is never taken for a copy of the repo by another plugin.
- a licence read from the weights' repo ([licence] files): <workspace>/work/plugin_licences/<plugin id>.txt.

Nothing here is a test switch: the command runner (`run`) and the downloader (`fetch`) are arguments, and the tests pass
stand-ins for them.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from kakapo import config, models, portable
from kakapo.runtime import external, lockfiles, runtime_plugins
from kakapo.storage import atomic_write

DONE = models.DONE_MARK
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class SetupError(RuntimeError):
    """Setting up cannot go on; the message is one plain sentence a user can read."""


class Stopped(SetupError):
    """The set-up was stopped by the user."""


# ---------------- where things are
def _ws(workspace) -> Path:
    return Path(workspace).resolve() if workspace else config.workspace()


def _models_dir(ws: Path) -> Path:
    """The models folder: config.models_dir() for the workspace in use; for another workspace its own work/models
    (unless KAKAPO_MODELS names one)."""
    if ws == config.workspace() or os.environ.get("KAKAPO_MODELS"):
        return Path(config.models_dir())
    return ws / "work" / "models"


def env_dir(plugin, workspace=None) -> Path | None:
    """The environment folder set_up makes for the picked variant (None for a variant that needs none of its own). It is
    a link to shared_env_dir() when the variant's lock can be shared."""
    v = plugin.variant
    if v is None or v.env or v.backend == "remote":
        return None
    return _ws(workspace) / "work" / "envs" / f"{plugin.id}-{v.name}"


LOCK_ENV = "lock-"  # the folder name of an environment that plugins with the same lock share starts with this
PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._, -]*\])?\s*==\s*[^\s;@]+(\s*;[^\\]*)?\s*\\?$")
# a package pinned by its address, as uv writes it with the hashes under it: as fixed as name==version
PIN_AT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]* @ https://\S+\s*\\?$")
_making = {}  # environment folder -> the lock held while it is made
_making_guard = threading.Lock()
_links = {}  # folder -> whether links can be made in it


def lock_key(plugin) -> str | None:
    """What makes two variants' environments the same: the Python they name, the packages their locks pin and the ones
    they add without dependencies (`no_deps`), whatever the order and the comments. None when the lock has a line that
    is not a plain pin (name==version, or name @ https://..., with its hashes), such as -r, -e or a path: that environment is the plugin's own.
    A lock written for several systems counts as this computer's part of it."""
    v = plugin.variant
    if v is None or not v.lock:
        return None
    lock = Path(plugin.code_folder) / v.lock
    try:
        info = lock.stat()
    except OSError:
        return None
    # Runtime discovery checks shared locks on every worker lookup. Never
    # cache a binding or a file's presence, only the unchanged lock's digest.
    return _lock_key(lock, info.st_ino, info.st_mtime_ns, info.st_size, v.python.strip(), tuple(v.no_deps))


@lru_cache(maxsize=128)
def _lock_key(lock, inode, mtime, size, python, no_deps):
    lines = [" ".join(x.split()) for x in lockfiles.here("\n".join(_requirements(lock)), python=python).splitlines()]
    if not all(PIN.match(x) or PIN_AT.match(x) or x.rstrip("\\ ").startswith("--hash=") for x in lines):
        return None
    pins = sorted(x.rstrip("\\ ") for x in lines)
    if no_deps:  # installed after the lock: another environment than the lock alone makes (a key without them is as it was)
        pins += ["--no-deps", *sorted(x.strip() for x in no_deps)]
    digest = hashlib.sha256("\n".join([python, *pins]).encode()).hexdigest()
    return f"py{python.replace('.', '')}-{digest[:16]}"


def _links_ok(folder: Path) -> bool:
    """Whether a link to a folder can be made in `folder` (not on every disk, nor on Windows without the right)."""
    key = str(folder)
    if key not in _links:
        probe = folder / f".link-{os.getpid()}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.symlink(".", probe, target_is_directory=True)
            probe.unlink()
            _links[key] = True
        except OSError:
            _links[key] = False
    return _links[key]


def shared_env_dir(plugin, workspace=None) -> Path | None:
    """Where the environment of the picked variant's lock is made when it can be shared: <workspace>/work/envs/lock-<key>;
    None when it cannot (lock_key), so it is made at env_dir() itself."""
    if env_dir(plugin, workspace) is None:
        return None
    key = lock_key(plugin)
    envs = _ws(workspace) / "work" / "envs"
    return envs / f"{LOCK_ENV}{key}" if key and _links_ok(envs) else None


def making_lock(folder) -> threading.Lock:
    with _making_guard:
        return _making.setdefault(str(folder), threading.Lock())


def _unlink_env(d: Path):
    """Take away what is at a plugin's environment path: a link (the folder it led to stays), or a folder."""
    if d.is_symlink():
        d.unlink()
    elif d.exists():
        shutil.rmtree(d)


def env_users(folder, workspace=None) -> list:
    """The names in <workspace>/work/envs that are links to this shared environment folder."""
    envs = _ws(workspace) / "work" / "envs"
    folder = Path(folder)
    try:
        return sorted(d.name for d in envs.iterdir() if d.is_symlink() and (envs / os.readlink(d)).resolve() == folder.resolve())
    except OSError:
        return []


def env_python(plugin, workspace=None) -> str | None:
    """The python the picked variant's worker is started with: its own environment's, an existing environment's, the
    studio's own for a remote variant; None when no variant runs here."""
    v = plugin.variant
    if v is None:
        return None
    if v.env:
        try:
            return str(models.ENV_HOMES[v.backend][v.env]())
        except KeyError:
            return None
    if v.backend == "remote":
        return sys.executable
    return runtime_plugins.managed_python(plugin) or str(portable.env_python(env_dir(plugin, workspace)))


def env_root(plugin, workspace=None) -> Path | None:
    """The folder of the environment the picked variant runs in, links followed: its own or its lock's (once made), or
    the existing one it names. None for a remote variant, and while there is none."""
    v = plugin.variant
    if v is None or (v.backend == "remote" and not v.env):
        return None
    if d := env_dir(plugin, workspace):
        if py := runtime_plugins.managed_python(plugin):
            return Path(py).parents[1].resolve()
        return d.resolve() if d.exists() else None
    py = env_python(plugin, workspace)
    try:
        return Path(py).parents[1].resolve() if py and os.path.exists(py) else None
    except IndexError:
        return None


def env_ready(plugin, workspace=None) -> bool:
    return _env_ready(plugin, workspace, env_python(plugin, workspace))


def _env_ready(plugin, workspace, py):
    v = plugin.variant
    if v is None:
        return False
    if v.backend == "remote" and not v.env:
        return True
    if py is None or not models.env_complete(v.env, py):
        return False
    d = env_dir(plugin, workspace)
    # Manager bindings already require a verified installation. Only the old
    # workspace environments carry a plugin-specific DONE marker.
    if d is None or Path(py).parents[1] != d:
        return True
    return (d / DONE).exists() and not env_stale(plugin, workspace)


def lock_stamp(plugin) -> str:
    """What an environment of the plugin's own is made from, as a digest: the Python, the lock file's bytes and the
    packages added without dependencies. Written in its DONE mark, so an edited lock is seen (env_stale)."""
    v = plugin.variant
    try:
        lock = (Path(plugin.code_folder) / v.lock).read_bytes() if v.lock else b""
    except OSError:
        lock = b""
    return hashlib.sha256(b"\n".join([v.python.strip().encode(), lock, *sorted(x.strip().encode() for x in v.no_deps)])).hexdigest()[:16]


def env_stale(plugin, workspace=None) -> bool:
    """Whether the environment at env_dir() was made from another lock than the plugin's now (its lock was edited, or
    another copy of the plugin was installed over it): a link to the environment of another lock, or a DONE mark that
    names another lock_stamp. A mark with nothing in it (an environment made before marks named their lock) is taken
    as it is."""
    d = env_dir(plugin, workspace)
    if d is None:
        return False
    if d.is_symlink():
        key = lock_key(plugin)
        return key is None or Path(os.readlink(d)).name != f"{LOCK_ENV}{key}"
    try:
        made = (d / DONE).read_text().strip()
    except OSError:
        return False
    return bool(made) and made != lock_stamp(plugin)


def _catalogued(plugin) -> bool:
    """Whether the plugin is one of the studio's own models: bundled, with a [catalogue] table and weights the studio's
    code reads from a place of its own (`store`)."""
    v = plugin.variant
    return plugin.source == "bundled" and bool(plugin.manifest.catalogue) and v is not None and any(w.store for w in v.weights)


def makes_env(plugin) -> bool:
    """Whether set_up may make the environment the picked variant names (`env`): only bundled code can create a named runtime."""
    v = plugin.variant
    return v is not None and bool(v.env) and plugin.source == "bundled" and v.env in models.ENV_HOMES.get(v.backend, {}) and v.env != "main"


def package_ready(plugin) -> bool:
    """Check the runtime package even if a different model originally created this environment."""
    v = plugin.variant
    return not (v and v.env and plugin.source == "bundled") or models.package_ready(v.env, v.backend)


def _snapshot(repo) -> Path:
    """A Hugging Face repo in the studio's cache as a loadable folder: the snapshot refs/main names, else any, else the
    repo's cache folder."""
    f = models.cache_folder(repo)
    try:
        rev = (f / "refs" / "main").read_text().strip()
        if rev and (f / "snapshots" / rev).is_dir():
            return f / "snapshots" / rev
    except OSError:
        pass
    snaps = sorted((f / "snapshots").glob("*")) if (f / "snapshots").is_dir() else []
    return snaps[-1] if snaps else f


def _kept_path(w) -> Path:
    """Where models.py keeps a weights entry with a `store` (registry._weights_entry knows the same places)."""
    from kakapo.runtime.registry import ConfigFolder

    if w.store == "dir":
        return Path(ConfigFolder(*w.folder)())
    if w.store == "cache":
        return _snapshot(w.repo)
    if w.store == "torch_hub":
        from kakapo.runtime import files

        return files.hub_dir()
    return Path(config.separator_dir()) / w.file


def _own_path(plugin, w, ws) -> Path:
    if not NAME.match(w.name) or w.name in (".", ".."):
        raise SetupError(f"{plugin.name} names a weights entry {w.name!r}, which cannot be a folder name.")
    return _models_dir(ws) / "plugins" / (w.owner or plugin.id) / w.name  # a runtime's own entry (its program) is kept once, in its folder


def weights_paths(plugin, workspace=None) -> dict:
    """{weights name: absolute folder} of the picked variant: what `load` is given as its "weights". Weights the host
    keeps for today's catalogue (`store`) are where models.py keeps them; every other entry is
    <models>/plugins/<plugin id>/<weights name>. A model used in place is read from the user's folder and nowhere else
    (external.Unavailable when none is registered). Only for reading: what may be written or deleted is owned_paths
    and kept_paths."""
    v = plugin.variant
    if v is None:
        return {}
    ws = _ws(workspace)
    paths = {w.name: external.folder_of(plugin, ws) if w.source == external.SOURCE else
             str(_kept_path(w) if w.store else _own_path(plugin, w, ws)) for w in v.weights}
    if any(w.shared for w in v.weights) and _catalogued(plugin):
        shared = models.directories(_entry(plugin))[1]
        for w in v.weights:
            if _with_kept(plugin, w):
                paths[w.name] = str(shared)
    return paths


def _entry(plugin) -> dict | None:
    """The models.CATALOGUE-shaped entry of a catalogued plugin's variant, or None."""
    from kakapo.runtime import manifest as mf
    from kakapo.runtime import registry as rg

    try:
        return rg.catalogue_entry(plugin.manifest, plugin.variant)
    except (mf.ManifestError, KeyError, TypeError):
        return None


def kept_paths(plugin) -> list:
    """Where the studio keeps the weights of one of its own models (the picked variant's entries with a `store`): the
    folders and files remove() deletes."""
    e = _entry(plugin) if _catalogued(plugin) else None
    if e is None:
        return []
    kind = e["weights"][0]
    if kind == "dir":
        return [str(path) for path in models.directories(e)]
    if kind == "cache":
        return [str(models.cache_folder(r)) for r in e["weights"][1]]
    if kind == "files":
        from kakapo.runtime import files

        return files.targets(e["weights"][2](), e["weights"][1])
    return [str(f) for f in sorted(Path(config.separator_dir()).glob(Path(e["weights"][1]).stem + ".*"))]


def _with_kept(plugin, w) -> bool:
    """A weights entry of one of the studio's own models that the download of its kept entries brings along (the helper
    files fetched by the same downloader): it has no folder of its own and is there when they are."""
    return not w.store and w.source == "script" and _catalogued(plugin)


def _converts(plugin, w) -> str:
    """The converter one of the plugin's weights entries goes through at set-up: its [model] convert, for its own entry
    "main"; "" for every other entry and every other plugin."""
    m = plugin.manifest.model
    return m.convert if m is not None and m.convert and w.name == "main" and not w.store and not w.owner else ""


def _converted(plugin, w, ws) -> bool | None:
    """Whether an entry that is converted at set-up was (its folder's mark names its converter); None for an entry that
    is not converted."""
    from kakapo.runtime import weights as wt

    name = _converts(plugin, w)
    if not name:
        return None
    return (wt.marked(_own_path(plugin, w, ws)) or {}).get(wt.CONVERTED) == name


def convert_command(plugin, w, workspace=None) -> list:
    """The command that converts a weights entry of a model of a runtime: the runtime's convert program, run with the
    model's own environment's python, given the converter's name and the entry's folder."""
    m, ws = plugin.manifest.model, _ws(workspace)
    return [env_python(plugin, ws), str(Path(plugin.code_folder) / m.program), m.convert, str(_own_path(plugin, w, ws))]


def _present(plugin, w, ws) -> bool:
    if w.source == external.SOURCE:
        return external.state(plugin, ws)[0] == "ready"
    if _with_kept(plugin, w):
        return all(_present(plugin, k, ws) for k in plugin.variant.weights if k.store)
    if w.store:
        e = _entry(plugin)
        if e is not None:
            return models.weights_ready(e)
        return _kept_path(w).exists()
    if w.files:  # every file there, as it was when it was checked against its sha256
        from kakapo.runtime import files

        return files.ready(_own_path(plugin, w, ws), w.files)
    if w.source != "huggingface" and not w.size_mb:
        return True  # nothing to fetch (the worker finds its own, or needs none)
    folder = _own_path(plugin, w, ws)
    if w.source == "huggingface":
        from kakapo.runtime import weights as wt

        note = wt.marked(folder)
        return wt.matches(folder, note, wt.identity(w.repo, w.revision, w.only, w.skip)) and (not note.get(wt.CONVERTED) or note[wt.CONVERTED] == _converts(plugin, w))
    return (folder / DONE).exists()


def weights_ready(plugin, workspace=None) -> bool:
    """Can a candidate runtime load this model without a download or conversion?"""
    ws = _ws(workspace)
    return plugin.variant is not None and all(
        _present(plugin, w, ws) and _converted(plugin, w, ws) is not False for w in plugin.variant.weights
    )


# ---------------- the licence
def licence_file(plugin) -> Path:
    return Path(plugin.folder) / (plugin.manifest.licence.text or "MODEL_LICENSE")


def licence_text(plugin, workspace=None) -> str:
    """The licence text the user reads: the plugin folder's MODEL_LICENSE; or, when the folder has none and the
    manifest names [licence] files, those files of the weights' repo as fetch_licence() kept them in this workspace.
    "" when there is neither, or when the file named is not inside the plugin folder (a symlink that leaves it
    included): nothing outside it is ever read."""
    from kakapo.runtime.manifest import within

    path = within(plugin.folder, plugin.manifest.licence.text or "MODEL_LICENSE")
    if (path is None or not path.is_file()) and plugin.manifest.licence.files and not plugin.manifest.licence.text:
        path = _repo_licence_path(plugin, _ws(workspace))
    if path is None or not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


# ---------------- weights a Hugging Face account must agree to first, and licences read from the weights' repo
HF_URL = "https://huggingface.co/"
_ACCESS_CODE = """import sys
from huggingface_hub import auth_check, whoami
from huggingface_hub.utils import GatedRepoError, RepositoryNotFoundError
try:
    auth_check(sys.argv[1]); print("yes")
except (GatedRepoError, RepositoryNotFoundError):
    try:
        whoami(); print("agree")
    except Exception:
        print("login")
except Exception:
    print("unknown")
"""


def licence_repo(plugin) -> str:
    """The Hugging Face repo the licence files and the gated weights come from: the picked variant's first such entry."""
    vs = [plugin.variant] if plugin.variant else list(plugin.manifest.variants)
    return next((w.repo for v in vs for w in v.weights if w.source == "huggingface" and w.repo), "")


def gated_repos(plugin, workspace=None) -> list:
    """The repos of the picked variant's gated weights that are not here yet (an agreement on Hugging Face is needed)."""
    v, ws = plugin.variant, _ws(workspace)
    return [] if v is None else list(dict.fromkeys(w.repo for w in v.weights if w.gated and not _present(plugin, w, ws)))


def hf_access(repo, timeout=30) -> str:
    """Whether this computer's Hugging Face sign-in may read `repo`: "yes", "agree" (signed in, the terms not agreed to
    on the repo's page), "login" (not signed in) or "unknown" (no answer: offline, no huggingface_hub). Asked in the
    studio's main environment, whose Hugging Face sign-in the downloads use."""
    try:
        p = subprocess.run([models.env_python("main"), "-c", _ACCESS_CODE, repo], capture_output=True, text=True,
                           timeout=timeout, env=config.child_env())
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    out = (p.stdout or "").strip().splitlines()
    return out[-1] if out and out[-1] in ("yes", "agree", "login", "unknown") else "unknown"


def access_said(plugin, repo, access) -> dict | None:
    """What the user must do on Hugging Face before `repo` can be read ({en, zh, url}); None when nothing."""
    url = HF_URL + repo
    if access == "agree":
        return {"en": f"{plugin.name}'s makers ask you to agree to their terms first: open {url}, agree there, then try again.",
                "zh": f"{plugin.name} 的作者要求先同意其条款：打开 {url}，在那里同意后再试。", "url": url}
    if access == "login":
        return {"en": f"{plugin.name}'s weights are gated: sign in to Hugging Face on this computer (`hf auth login`), agree to the terms at {url}, then try again.",
                "zh": f"{plugin.name} 的权重需要授权：先在这台电脑上登录 Hugging Face（`hf auth login`），在 {url} 同意条款后再试。", "url": url}
    return None


def _repo_licence_path(plugin, ws) -> Path:
    return ws / "work" / "plugin_licences" / f"{plugin.id}.txt"


_FETCH_LICENCE = """import sys
from huggingface_hub import hf_hub_download
parts = []
for name in sys.argv[3:]:
    with open(hf_hub_download(sys.argv[1], name, local_dir=sys.argv[2]), encoding="utf-8") as f:
        parts.append(f.read().strip())
sys.stdout.write("\\n\\n\\n".join(parts))
"""


def fetch_licence(plugin, workspace=None, timeout=120) -> str:
    """Read the [licence] files from the weights' repo (in the order named, one after another) and keep them in this
    workspace, where licence_text() finds them. Returns the text; raises SetupError with a sentence when it cannot."""
    ws, files, repo = _ws(workspace), plugin.manifest.licence.files, licence_repo(plugin)
    if not files or not repo:
        raise SetupError(f"{plugin.name} names no licence files in a Hugging Face repo.")
    path = _repo_licence_path(plugin, ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".fetch-", dir=path.parent))  # the files land here, not in a shared cache
    try:
        p = subprocess.run([models.env_python("main"), "-c", _FETCH_LICENCE, repo, str(scratch), *files], capture_output=True,
                           text=True, timeout=timeout, env=config.child_env())
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise SetupError(f"The licence of {plugin.name} could not be read from Hugging Face: {_short(ex)}") from None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if p.returncode != 0 or not p.stdout.strip():
        last = ((p.stderr or "").strip().splitlines() or ["no answer"])[-1]
        raise SetupError(f"The licence of {plugin.name} could not be read from Hugging Face: {last[:200]}")
    atomic_write(path, p.stdout.encode("utf-8"))
    return p.stdout


def licence_view(plugin, workspace=None, access=None, fetch=None) -> dict:
    """The licence sheet's facts: the text to read, and for a licence read from a gated repo, what Hugging Face says
    first. Fetches the text when it is not kept yet and the repo can be read. access(repo) and fetch(plugin, ws) default
    to hf_access and fetch_licence (the tests pass stand-ins)."""
    ws = _ws(workspace)
    access, fetch = access or hf_access, fetch or fetch_licence
    text, need, problem = licence_text(plugin, ws), None, None
    repo = licence_repo(plugin)
    if not text.strip() and plugin.manifest.licence.files and repo:
        a = access(repo)
        need = access_said(plugin, repo, a)
        if need is None:
            try:
                text = fetch(plugin, ws)
            except SetupError as ex:
                problem = str(ex)
    else:
        gated = gated_repos(plugin, ws)
        if gated:  # its text is in its folder; the weights still need an agreement on Hugging Face
            need = access_said(plugin, gated[0], access(gated[0]))
    return {"text": text, "hf": need, "problem": problem, "repo_url": HF_URL + repo if repo else None}




# ---------------- state
def _size(mb) -> tuple:
    if mb >= 1000:
        return f"{mb / 1000:.1f} GB", f"{mb / 1000:.1f} GB"
    return f"{mb:g} MB", f"{mb:g} MB"


def state(plugin, workspace=None, *, discover=True, env_check=env_ready) -> dict:
    """What the picked variant has and needs: environment, each weights entry (`gated`: Hugging Face asks for its terms to
    be agreed to on the repo's page first), the download still missing, whether it is ready, and `next`: one sentence in
    English and Chinese saying what is needed next (or that it is ready). For selection, skip searching other
    installations with discover=False. A pool managing its own environment may supply its own env_check."""
    ws = _ws(workspace)
    v = plugin.variant
    out = {"plugin": plugin.id, "variant": v.name if v else None, "runs_here": v is not None}
    if getattr(plugin.manifest, "book_workflow", None):
        out.update(environment=None, weights=[], missing_mb=0, ready=True, runs_here=True,
                   next={"en": "Ready in Books.", "zh": "可在书籍中使用。"})
        return out
    if v is None:
        from kakapo.runtime.manifest import unavailable

        out.update(environment=None, weights=[], missing_mb=0, ready=False,
                   next=unavailable(plugin.name, plugin.manifest.variants))
        return out
    kind = "existing" if v.env else "remote" if v.backend == "remote" else "own"
    py = env_python(plugin, ws)
    path = str(Path(py).parents[1]) if kind == "own" else py if kind == "existing" else None
    ready = _env_ready(plugin, ws, py) if env_check is env_ready else env_check(plugin, ws)
    out["environment"] = {"kind": kind, "name": v.env or None, "python": v.python or (models.MAIN_PYTHON if v.env else None),
                          "path": path,
                          "ready": ready and package_ready(plugin),
                          "makes": kind == "own" or makes_env(plugin)}  # set-up makes it when it is missing
    # where a model used in place is stays between the user and this computer: this answer goes further
    paths = {w.name: None for w in v.weights} if external.is_external(plugin) else weights_paths(plugin, ws)
    ws_list = [{"name": w.name, "source": w.source, "repo": w.repo or None, "size_mb": w.size_mb, "path": paths[w.name],
                "kept_by": "user" if w.source == external.SOURCE else "models" if w.store and _catalogued(plugin) else "plugin", "present": _present(plugin, w, ws),
                "converted": _converted(plugin, w, ws), "gated": w.gated} for w in v.weights]
    for w, row in zip(v.weights, ws_list):  # not here yet: a copy of its repo on this computer ("whole": a finished download; "found": not known to be whole)
        row["on_computer"] = None if not discover or row["present"] or w.store not in ("", "dir") else _on_computer(plugin, w, ws)
        if w.files and not row["present"]:  # files at their paths that are not the ones named: why, in one sentence
            from kakapo.runtime import files

            row["problem"] = files.problem(_kept_path(w) if w.store else _own_path(plugin, w, ws), w.files)
    out["weights"] = ws_list
    missing = round(sum(w["size_mb"] for w in ws_list if not w["present"]), 1)
    if external.is_external(plugin):
        missing = 0.0  # never a download
    out["missing_mb"] = missing
    out["download_mb"] = round(sum(w["size_mb"] for w in ws_list if not w["present"] and w["on_computer"] != "whole"), 1)  # at most: what a found copy has is not fetched again
    env_ok = out["environment"]["ready"]
    convert = any(w["converted"] is False for w in ws_list)  # downloaded or not, still to be converted
    weights_ok = all(w["present"] for w in ws_list) and not convert
    out["installed"] = out["ready"] = env_ok and weights_ok
    lacking = [w for w in ws_list if not w["present"]]
    out["next"] = _next(plugin, kind, env_ok or out["environment"]["makes"], env_ok, weights_ok, out["download_mb"],
                        checked=any(w["on_computer"] == "found" for w in lacking),
                        whole=bool(lacking) and all(w["on_computer"] == "whole" for w in lacking), convert=convert, fetched=not lacking)
    if external.is_external(plugin):
        out["download_mb"] = 0.0
        if problem := external.state(plugin, ws)[1]:
            out["next"] = dict(problem)
    out["catalogue"] = plugin.manifest.catalogue.get("id") if _catalogued(plugin) else None  # its row in the Models sheet
    if kind == "remote" or v.network == "loopback":
        from kakapo.runtime import remote_config

        r = remote_config.status(ws, plugin)
        out["remote" if kind == "remote" else "local_server"] = {"set_up": r["set_up"], "host": r["host"]}
        if v.network == "loopback":
            out["installed"] = out["ready"] = r["set_up"] and env_ok
            out["next"] = {"en": r["en"], "zh": r["zh"]}
        if out["ready"] and not r["set_up"]:
            out["ready"], out["next"] = False, {"en": r["en"], "zh": r["zh"]}
    return out


def _on_computer(plugin, w, ws) -> str | None:
    """Whether set-up would find the entry's repo on this computer (runtime/weights.places): "whole", "found" or None."""
    from kakapo.runtime import weights as wt

    if w.source != "huggingface" or not w.repo:
        return None
    try:
        found = wt.places(w.repo, w.revision, _models_dir(ws), skip=_kept_path(w) if w.store else _own_path(plugin, w, ws), only=w.only, ignore=w.skip)
    except (OSError, SetupError):
        return None
    return ("whole" if found[0]["complete"] else "found") if found else None


def _next(plugin, kind, can_env, env_ok, weights_ok, missing, checked=False, whole=False, convert=False, fetched=False) -> dict:
    v, n = plugin.variant, plugin.name
    if env_ok and weights_ok:
        return {"en": f"{n} is ready to use.", "zh": f"{n} 可以使用了。"}
    if kind == "existing" and not can_env:  # a plugin that is not the studio's own never makes the studio's environment
        return {"en": f"{n} runs in the studio's {v.env} environment, which is not set up: run `kakapo models env {v.env}`.",
                "zh": f"{n} 使用工作室的 {v.env} 环境，它还没有安装：请运行 `kakapo models env {v.env}`。"}
    if convert and fetched:  # downloaded in the layout it was published in: converted, nothing fetched
        en_env, zh_env = ("", "") if env_ok else ("its environment is made and ", "创建它的环境，并")
        return {"en": f"Set {n} up: {en_env}its weights are converted to the layout its runtime loads (nothing to download).",
                "zh": f"安装 {n}：{zh_env}把它的权重转换成运行库能加载的格式（无需下载）。"}
    said = _next(plugin, kind, can_env, env_ok, weights_ok, missing, checked, whole) if convert else None
    if said:  # what is downloaded is then converted, once
        return {"en": said["en"] + " Its weights are then converted to the layout its runtime loads.",
                "zh": said["zh"] + "之后会把它的权重转换成运行库能加载的格式。"}
    en_mb, zh_mb = _size(missing)
    if not env_ok and weights_ok:
        return {"en": f"Set {n} up: its environment is made (nothing to download).", "zh": f"安装 {n}：创建它的环境（无需下载）。"}
    en_env, zh_env = ("", "") if env_ok else ("its environment is made", "创建它的环境")
    if whole:  # every weights entry is a finished download somewhere on this computer
        en = f"{en_env}; its weights are already on this computer" if en_env else "its weights are already on this computer"
        zh = f"{zh_env}；它的权重已在这台电脑上" if zh_env else "它的权重已在这台电脑上"
        return {"en": f"Set {n} up: {en} (nothing to download).", "zh": f"安装 {n}：{zh}（无需下载）。"}
    if checked:  # a copy not known to be whole: it is checked, and only what it lacks is downloaded
        en = f"{en_env} and at most {en_mb} is downloaded" if en_env else f"at most {en_mb} is downloaded"
        zh = f"{zh_env}，并最多下载 {zh_mb}" if zh_env else f"最多下载 {zh_mb}"
        return {"en": f"Set {n} up: {en} (a copy found on this computer is checked first).", "zh": f"安装 {n}：{zh}（会先检查这台电脑上已有的副本）。"}
    if not env_ok:
        return {"en": f"Set {n} up: its environment is made and {en_mb} is downloaded.", "zh": f"安装 {n}：创建它的环境并下载 {zh_mb}。"}
    return {"en": f"Set {n} up: {en_mb} is downloaded.", "zh": f"安装 {n}：下载 {zh_mb}。"}


# ---------------- running commands
def run_command(cmd, should_stop=None, log=None, env=None, unset=()):
    """Run one install command: in the environment the studio gives its child processes (with env's variables on top,
    and without the variables named in `unset`), the workspace as the current folder. ["write", path, text] writes a
    file instead. log(line): told each line it prints. Stopped when should_stop() turns true (Stopped); a command that
    fails raises RuntimeError with the last lines it printed."""
    if cmd[0] == "write":
        Path(cmd[1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[1]).write_text(cmd[2])
        return
    variables = {k: v for k, v in {**config.child_env(), **(env or {})}.items() if k not in unset}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=variables, cwd=config.workspace())
    done, stopped = threading.Event(), threading.Event()

    def watch():
        while not done.wait(0.2):
            if should_stop():
                stopped.set()
                if proc.poll() is None:
                    proc.terminate()
                return

    if should_stop:
        threading.Thread(target=watch, daemon=True).start()
    tail = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if line:
                tail = (tail + [line])[-20:]
                if log:
                    log(line[-200:])
        proc.stdout.close()
        code = proc.wait()
    finally:
        done.set()
        if proc.poll() is None:
            proc.terminate()
    if stopped.is_set() or (code != 0 and should_stop and should_stop()):
        raise Stopped("The set-up was stopped.")
    if code != 0:
        why = "\n".join(tail[-6:]) or f"{cmd[0]} failed"
        if any(f"'{c}'" in why or f"{c}: not found" in why or f"{c}: command not found" in why for c in ("c++", "cc", "gcc", "g++")):
            why += ("\nA package needs a C compiler. On Ubuntu run sudo apt-get install build-essential. "
                    "On Fedora run sudo dnf install gcc gcc-c++ make. Then try again.")
        raise RuntimeError(why)


def _requirements(lock: Path) -> list:
    try:
        lines = lock.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [x for x in lines if x.strip() and not x.lstrip().startswith("#")]


def env_commands(plugin, venv, tool=None) -> list:
    """The commands that make the picked variant's environment at `venv` from its lock file, as models.env_commands makes
    the studio's: `uv venv --python <version>` and `uv pip install -r <lock>` (skipped when the lock pins nothing), then
    `uv pip install --no-deps <the variant's no_deps>` for packages that must come without their dependencies.
    models.env_commands takes an environment name from its own table, so it cannot be called for a plugin's lock; with
    (version, venv, requirements) as parameters it could, and this function would call it."""
    v = plugin.variant
    tool = tool or models.uv() or "uv"
    lock = Path(plugin.code_folder) / v.lock
    py = portable.env_python(venv)
    cmds = [[tool, "venv", "--allow-existing", "--python", v.python, str(venv)]]
    if _requirements(lock):
        cmds.append([tool, "pip", "install", "--python", str(py), *(["--no-deps"] if lockfiles.overrides(lock) else []), "-r", str(lock)])
    if v.no_deps:  # after the lock, so nothing they declare is fetched or overwrites what the lock pinned
        cmds.append([tool, "pip", "install", "--python", str(py), "--no-deps", *v.no_deps])
    return cmds


def fetch_weights(w, folder, should_stop=None, run=run_command):
    """Download one weights entry into `folder` with models.py's downloader (download_command of a "dir" entry: a Hugging
    Face snapshot, resumed when it was stopped, marked complete with models.DONE_MARK; of a "files" entry: each file by
    its address, checked against its sha256, runtime/files.py)."""
    if w.files:
        run(models.download_command({"weights": ("files", w.files, lambda: Path(folder))}), should_stop)
        return
    if w.source != "huggingface":
        raise SetupError(f"Kakapo cannot fetch weights from {w.source} yet: put them in {folder} and create an empty file named {DONE} there.")
    folder = Path(folder)
    run(models.download_command({"weights": ("dir", w.repo, lambda: folder, w.skip, w.only), "revision": w.revision}), should_stop)


@contextmanager
def _download_folder(folder, w, stop, *, seed_legacy):
    """Resume a partial install in place. Replace a different finished snapshot only after its replacement downloads."""
    if w.source != "huggingface" or not (folder / DONE).exists():
        folder.mkdir(parents=True, exist_ok=True)
        yield folder
        return
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".install-") as temp:
        new, old = Path(temp) / "new", Path(temp) / "old"
        new.mkdir()
        from kakapo.runtime import weights as wt

        # Custom fetchers can validate staged bytes. The Hub downloader can treat a nonempty
        # directory as a finished download while offline, so never seed it with unverified files.
        if seed_legacy:
            note = wt.marked(folder) or {}
            if "only" not in note and not note.get(wt.CONVERTED) and (not note or (note.get("repo"), note.get("revision")) == (w.repo, w.revision)):
                wt.seed(folder, new, stop, only=w.only, ignore=w.skip)
        yield new
        folder.rename(old)
        try:
            new.rename(folder)
        except BaseException:
            old.rename(folder)
            raise


def _bytes(folder) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


class Meter:
    """Measured bytes of one download: what is on disk now, against the size its entry declares (dropped once the disk
    holds more than that: the size was wrong, so it is unknown). The rate is over the last RATE_WINDOW seconds of
    samples and is told only once a second of them is there; the time left only with a rate and a total."""
    RATE_WINDOW = 10.0

    def __init__(self, total=None, clock=time.monotonic):
        self.clock, self.total = clock, (int(total) if total and total > 0 else None)
        self.start = clock()
        self.samples = deque()

    def snap(self, stage, completed):
        from kakapo.runtime.progress import snapshot

        now, completed = self.clock(), max(int(completed), 0)
        self.samples.append((now, completed))
        while len(self.samples) > 2 and now - self.samples[1][0] >= self.RATE_WINDOW:
            self.samples.popleft()
        t0, b0 = self.samples[0]
        rate = (completed - b0) / (now - t0) if now - t0 >= 1.0 and completed >= b0 else None
        total = self.total if self.total is not None and completed <= self.total else None
        eta = (total - completed) / rate if total is not None and rate else None
        return snapshot(stage, completed=completed, total=total, unit="bytes", elapsed_seconds=round(now - self.start, 1),
                        estimated_remaining_seconds=None if eta is None else round(eta, 1),
                        bytes_per_second=None if rate is None else round(rate, 1))


# progress.stage for each stage set_up tells: a key the studio words in each language (the English text stays in `stage`)
STEPS = {"making its environment": "environment", "installing its packages": "packages", "installing its package": "packages",
         "installing its runtime": "runtime", "checking its runtime": "runtime_check", "environment ready": "environment_ready",
         "weights ready": "weights_ready", "converting its weights": "convert", "starting the worker": "worker",
         "sharing its files with the other environments": "share", "ready": "ready"}


def _short(ex) -> str:
    text = str(ex).strip().splitlines()
    return (text[-1] if text else type(ex).__name__)[:300]


# ---------------- set up
def set_up(plugin, workspace=None, progress=None, should_stop=None, run=None, fetch=None, verify=True, share=None, adopt=None,
           access=None, report=None, local_folder=None) -> dict:
    """Make the picked variant runnable: its environment (from its lock, with the Python it names), its weights, then a
    check that the worker starts and answers describe (protocol 1). Returns {"describe": answer or None, "said": {en, zh},
    "state": state(...)}. This is how every model is installed: the studio's own (the bundled plugins of the Models
    sheet, whose environments and weights are kept where the studio's code reads them) and the plugins a user adds.

    progress(frac, stage): told as it goes; frac is a rough share of the whole set-up, kept for older callers.
    report(snapshot): told alongside, with runtime/progress.snapshot's dict: measured bytes (and their rate and time left,
    where known) while weights download, else the stage alone with source "unknown". should_stop() -> True stops it (Stopped). run(cmd, should_stop): runs one
    command (default run_command). fetch(weights, folder, should_stop): downloads one weights entry of the plugin's own
    (default fetch_weights, models.py's downloader). An environment made here is deleted when the set-up fails or is
    stopped; a stopped download is kept and resumes next time. Raises SetupError (one sentence) when it cannot go on.
    share(folder, workspace): called with an environment made here once the worker answered, to share its files with
    the other environments' (default share_new; False for none). What it raises is not the set-up's failure.
    adopt(weights, folder, models_dir, should_stop): fills a weights folder from a copy of its repo already on this
    computer (default runtime/weights.adopt; False for none); when that copy was a finished download nothing is
    fetched, else fetch still runs on the folder. The result's "weights" says where each entry came from.
    access(repo): whether a gated repo can be read (default hf_access), asked before anything is made: a Hugging Face
    agreement still missing is said with its link, not found after the environment was built."""
    ws = _ws(workspace)
    told = [0.0]

    def say(frac, stage, measured=None, step=None):  # never backwards, whatever thread tells it
        told[0] = max(told[0], frac)
        if progress:
            progress(told[0], stage)
        if report:
            from kakapo.runtime.progress import snapshot

            report(measured or snapshot(step or STEPS.get(stage, stage)))

    stop = should_stop or (lambda: False)
    default_run = run is None
    custom_fetch = fetch is not None
    check_existing = not custom_fetch and adopt is None
    run = run or run_command
    fetch = fetch or (lambda w, folder, s: fetch_weights(w, folder, s, run=run))
    v = plugin.variant
    name = plugin.name

    def check():
        if stop():
            raise Stopped("The set-up was stopped.")

    if v is None:
        raise SetupError(f"{name} has no build that runs on this computer.")
    if v.network == "loopback":
        raise SetupError(f"{name} uses an existing local server. Connect it under Models.")
    if external.is_external(plugin):  # only its runtime is installed: its files are there, or there is nothing to set up
        if local_folder is not None:
            raise SetupError("This model already uses a folder on this computer.")
        if problem := external.state(plugin, ws)[1]:
            raise SetupError(problem["en"])
    if local_folder is not None:
        from kakapo.runtime import local_weights

        if local_weights.offline():
            raise SetupError("Offline mode is on. New audio folders need one online file check. Existing models remain available.")
    approved = set()
    for repo in gated_repos(plugin, ws):
        status = (access or hf_access)(repo)
        if status == "yes":
            approved.add(repo)
        need = access_said(plugin, repo, status)  # "unknown" (offline): the download says why
        if need:
            raise SetupError(need["en"])
    if local_folder is not None:
        check()
        say(0.01, "checking the existing model files", step="verify_weights")
        local_weights.install(plugin, ws, local_folder, stop)
    st = state(plugin, ws)
    check()

    def run_all(cmds, what, first, rest, lo, hi):
        for i, cmd in enumerate(cmds):
            check()
            say(lo + (hi - lo) * i / len(cmds), first if i == 0 else rest)
            try:
                run(cmd, stop)
            except (Stopped, SetupError):
                raise
            except Exception as ex:
                raise SetupError(f"{what} of {name} failed: {_short(ex)}") from None

    # the environment
    made = linked = None
    runtime_to_share = None
    if v.env and not env_ready(plugin, ws):
        # one of the studio's own environments, where the studio keeps it: made from the shared runtime lock when it is missing
        if not makes_env(plugin):
            raise SetupError(st["next"]["en"])
        if v.backend != config.backend():
            raise SetupError(f"{name} ({v.name}) is not a build for this computer.")
        if default_run and not models.uv():
            raise SetupError("uv is needed to set up environments: run scripts/install.sh, or see https://docs.astral.sh/uv/.")
        home = Path(env_python(plugin, ws)).parents[1]
        with making_lock(home):
            if not env_ready(plugin, ws):  # else another plugin of the same environment made it meanwhile
                was_there = home.exists()
                try:
                    run_all(models.env_commands(v.env), "Making the environment", "making its environment", "installing its packages", 0.02, 0.28)
                    check()
                    if default_run and not env_ready(plugin, ws):
                        raise SetupError(f"Making the environment of {name} failed: it has no Python.")
                    if home.resolve().is_relative_to(ws):
                        runtime_to_share = home
                except BaseException:
                    if not was_there:  # half-made here: never left to look ready (an environment is ready when its Python is there)
                        shutil.rmtree(home, ignore_errors=True)
                    raise
    if v.env and not package_ready(plugin):  # an environment made before the plugin's package was split off
        say(0.28, "installing its package")
        run_all(models.package_commands(v.env), "Installing the package", "installing its package", "installing its package", 0.28, 0.3)
    if default_run and not st["environment"]["ready"] and (runtime := runtime_plugins.runtime_id(plugin)):
        from kakapo.runtime import runtime_manager

        # A first model setup uses the same verified build as Settings. Leave
        # existing installs alone and serialize simultaneous first setups.
        with making_lock(config.runtimes_dir() / runtime):
            if not env_ready(plugin, ws):
                try:
                    manager = runtime_manager.Manager()
                    say(0.02, "installing its runtime")
                    vid = manager.install(runtime, "stable", stopped=stop)
                    check()
                    if not runtime_plugins.managed_python(plugin):
                        say(0.28, "checking its runtime")
                        manager.activate(runtime, vid, stopped=stop)
                except (runtime_manager.Stopped, Stopped):
                    raise Stopped("The set-up was stopped.") from None
                except Exception as ex:
                    raise SetupError(f"Setting up the runtime of {name} failed: {_short(ex)}") from None
                if not env_ready(plugin, ws):
                    raise SetupError(f"The runtime for {name} is unavailable.")
    elif not v.env and not st["environment"]["ready"]:
        link = env_dir(plugin, ws)
        lock = Path(plugin.code_folder) / v.lock
        if v.lock and not lock.is_file():  # no lock: an environment of its Python alone (a plugin with no packages)
            raise SetupError(f"{name} names a lock file {v.lock}, which is not in its folder.")
        tool = models.uv()
        if default_run and not tool:
            raise SetupError("uv is needed to set up environments: run scripts/install.sh, or see https://docs.astral.sh/uv/.")
        link.parent.mkdir(parents=True, exist_ok=True)
        shared = shared_env_dir(plugin, ws)  # None: its lock cannot be shared, the environment is made at `link` itself
        _unlink_env(link)  # half-made by an earlier set-up, or a link to an environment that has gone
        venv = shared or link
        with making_lock(venv):
            if shared is None or not (venv / DONE).exists():  # else another plugin with the same lock made it: it is used as it is
                if venv.exists():
                    shutil.rmtree(venv)  # half-made by an earlier set-up
                made = venv
                try:
                    run_all(env_commands(plugin, venv, tool), "Making the environment", "making its environment", "installing its packages", 0.02, 0.3)
                    check()
                    if not portable.env_python(venv).exists():
                        raise SetupError(f"Making the environment of {name} failed: it has no Python.")
                    (venv / DONE).write_text("" if shared is not None else lock_stamp(plugin))  # a shared one is named by its lock
                except BaseException:
                    shutil.rmtree(venv, ignore_errors=True)
                    raise
            if shared is not None:
                os.symlink(shared.name, link, target_is_directory=True)
                linked = link
    say(0.3, "environment ready")

    # the weights: a copy of the repo already on this computer is used; what is not here is downloaded
    from kakapo.runtime import weights as wt

    if adopt is None:
        adopt = wt.adopt
    came = {}  # weights name -> where its files came from (None: downloaded)
    kept = [w for w in v.weights if w.store]
    if kept and not all(_present(plugin, w, ws) for w in kept):
        _fetch_kept(plugin, kept, ws, say, check, stop, run, adopt, came)
    todo = [w for w in v.weights if not w.store and not _with_kept(plugin, w) and not _present(plugin, w, ws)]
    total = sum(max(w.size_mb, 0.001) for w in todo) or 1
    done_mb = 0.0
    for w in todo:
        check()
        existing = _own_path(plugin, w, ws)
        if check_existing and (not w.gated or w.repo in approved) and not _converts(plugin, w) and (existing / DONE).is_file():
            say(0.3 + 0.6 * done_mb / total, f"checking the existing {w.name} files", step="verify_weights")
            verified = wt.verified_legacy_copy(existing, w, stop)
            check()
            if verified:
                wt.mark(existing, w, verified["source"], verified_revision=verified["revision"])
                done_mb += max(w.size_mb, 0.001)
                came[w.name] = verified
                continue
        with _download_folder(existing, w, stop, seed_legacy=custom_fetch) as folder:
            base = 0.3 + 0.6 * done_mb / total
            span = 0.6 * max(w.size_mb, 0.001) / total
            found = None
            if adopt:
                say(base, f"looking for {w.name} on this computer", step="find_weights")
                try:
                    found = adopt(w, folder, _models_dir(ws), stop)
                except OSError:
                    found = None  # what came over stays; the download completes the folder
                check()
            came[w.name] = found
            if not (found and found["complete"]):
                label = f"checking {w.name} and downloading what is missing" if found else f"downloading {w.name}"
                ticking = threading.Event()
                meter = Meter(w.size_mb * 1e6 if w.size_mb > 0 else None)
                say(base, label, meter.snap("download", _bytes(folder)))

                def tick(folder=folder, w=w, base=base, span=span, label=label, meter=meter):
                    while not ticking.wait(0.5):
                        got = _bytes(folder)
                        say(round(base + span * min(0.99, got / 1e6 / max(w.size_mb, 0.001)), 3), label, meter.snap("download", got))

                threading.Thread(target=tick, daemon=True).start()
                try:
                    fetch(w, folder, stop)
                except (Stopped, SetupError):
                    raise
                except Exception as ex:
                    raise SetupError(f"Downloading the weights of {name} ({w.name}) failed: {_short(ex)}") from None
                finally:
                    ticking.set()
                check()
            if w.only and not _converts(plugin, w):
                missing = wt.missing_files(folder, w.only, w.skip)
                if missing:
                    (folder / DONE).unlink(missing_ok=True)
                    raise SetupError(f"The download of {name} is missing {missing[0]}.")
            wt.mark(folder, w, found["from"] if found else None)
        done_mb += max(w.size_mb, 0.001)
    for w in v.weights:  # entries with nothing to fetch still get their folder
        if not w.store and not _with_kept(plugin, w):
            _own_path(plugin, w, ws).mkdir(parents=True, exist_ok=True)
    for w in v.weights:  # published in a layout its runtime does not load: converted once, before it is ready
        if _converts(plugin, w) and not _converted(plugin, w, ws):
            check()
            _convert(plugin, w, ws, say, stop, run)
    if default_run and not custom_fetch and v.backend == "mlx" and _catalogued(plugin):
        entry = _entry(plugin)
        if entry and entry["task"] == "llm":
            from kakapo.runtime import chat_runtimes

            folder = Path(entry["weights"][2]())
            runtime = chat_runtimes.label(folder)
            if runtime and not chat_runtimes.executable(runtime, folder):
                say(0.89, f"setting up {runtime}", step="chat_runtime")
                try:
                    chat_runtimes.prepare(runtime, stop)
                except ValueError as exc:
                    raise SetupError(str(exc)) from exc
    say(0.9, "weights ready")

    # the check: the worker starts and answers describe (an environment made here goes when it does not)
    answer = None
    if verify and plugin.manifest.protocol == 1:
        check()
        say(0.92, "starting the worker")
        try:
            answer = describe(plugin, ws)
        except BaseException:
            if linked is not None:
                linked.unlink(missing_ok=True)
            if made is not None:
                shutil.rmtree(made, ignore_errors=True)
            raise
        try:
            from kakapo.runtime import discovery

            discovery.record_worker(plugin, ws, answer)
        except Exception:
            pass  # Discovery records are optional. A successful setup remains usable on a read-only cache.
    folder_to_share = made or runtime_to_share
    if folder_to_share is not None and share is not False:
        say(0.97, "sharing its files with the other environments")
        try:
            (share or share_new)(folder_to_share, ws)
        except Exception:  # sharing saves disk and nothing else: the plugin is set up either way
            pass
    said = _said(plugin, answer)
    say(1.0, "ready")
    return {"describe": answer, "said": said, "state": state(plugin, ws),
            "weights": {k: ({"from": f["from"], "where": f["where"], "complete": f["complete"], "bytes": f["bytes"], "cloned": f["cloned"], "files": f["files"]} if f else None)
                        for k, f in came.items()}}


def _convert(plugin, w, ws, say, stop, run):
    """Convert a downloaded weights entry with its runtime's converter, in the model's environment (convert_command),
    and name the converter in the folder's completion mark. A converter that fails takes the mark away as well: what
    it may have changed is not taken for the repo's files, and the next set-up's download puts back what it lacks."""
    from kakapo.runtime import weights as wt

    folder = _own_path(plugin, w, ws)
    say(0.9, "converting its weights")
    try:
        run(convert_command(plugin, w, ws), stop)
    except Stopped:
        raise
    except Exception as ex:
        Path(folder, DONE).unlink(missing_ok=True)
        raise SetupError(f"Converting the weights of {plugin.name} failed: {_short(ex)}") from None
    note = wt.marked(folder) or {}
    Path(folder, DONE).write_text(json.dumps({**note, wt.CONVERTED: plugin.manifest.model.convert}))


def _fetch_kept(plugin, kept, ws, say, check, stop, run, adopt, came):
    """Download the weights the studio keeps in places of its own (`store`), as the Models sheet always did: one
    download for the whole model (models.download_command), resumed when it was stopped. A repo kept in a folder of its
    own ("dir") is first filled from a copy on this computer, when there is one (runtime/weights.adopt)."""
    from kakapo.runtime import weights as wt

    name = plugin.name
    e = _entry(plugin) if _catalogued(plugin) else None
    if e is None:
        raise SetupError(f"{name} keeps its weights where the studio's own models are kept, which only a model bundled with the studio can.")
    kind = e["weights"][0]
    if kind == "dir" and not e.get("downloader") and adopt:
        w, folder = kept[0], Path(e["weights"][2]())
        # a folder with a model's files and no download folder counts as weights converted here (models.weights_ready): the
        # download folder is made first, so that one half filled is never taken for a finished one
        (folder / ".cache" / "huggingface").mkdir(parents=True, exist_ok=True)
        say(0.3, f"looking for {w.name} on this computer", step="find_weights")
        try:
            found = adopt(w, folder, _models_dir(ws), stop)
        except OSError:
            found = None
        check()
        came[w.name] = found
        if found and found["complete"]:
            wt.mark(folder, w, found["from"])
            return
    else:
        came.update({w.name: None for w in kept})
    label = "downloading"
    had = models._bytes_on_disk(e)
    need = max(e["mb"] * 1e6 - had, 1e6)
    ticking = threading.Event()
    meter = Meter(e["mb"] * 1e6 if e.get("mb") else None)

    def tick():
        while not ticking.wait(0.5):
            now = models._bytes_on_disk(e)
            got = max(now - had, 0)
            say(round(0.3 + 0.6 * min(0.99, got / need), 3), label, meter.snap("download", now))

    say(0.3, label, meter.snap("download", had))
    threading.Thread(target=tick, daemon=True).start()
    try:
        if kind == "cache":  # a download started here counts only once it finished (models._cached)
            r = models._record()
            r["started"] = sorted(set(r.get("started", [])) | set(e["weights"][1]))
            models._save_record(r)
        try:
            run(models.download_command(e), stop)
            if e.get("downloader"):
                check()
                (models.directories(e)[0] / models.DONE_MARK).touch()
        except (Stopped, SetupError):
            raise
        except Exception as ex:
            raise SetupError(f"Downloading the weights of {name} failed: {_short(ex)}") from None
        if kind == "cache":
            r = models._record()
            r["done"] = sorted(set(r.get("done", [])) | set(e["weights"][1]))
            models._save_record(r)
    finally:
        ticking.set()
    check()


def share_new(folder, workspace=None) -> dict:
    """Share the files of an environment just made with the other environments of the workspace (runtime/share.py):
    only files in `folder` are replaced."""
    from kakapo.runtime import share

    ws = _ws(workspace)
    return share.share(share.folders(ws), only=folder)


def describe(plugin, workspace=None, env=None) -> dict:
    """Start the worker of the picked variant (protocol 1) without loading the model, ask describe, stop it; its answer.
    SetupError when it does not start or its answer does not match the manifest."""
    from kakapo.runtime.worker import WorkerClient

    ws = _ws(workspace)
    py = env_python(plugin, ws)
    if py is None or not os.path.exists(py):
        raise SetupError(f"The environment of {plugin.name} is not set up yet.")
    log = ws / "work" / "plugins.log"
    from kakapo.runtime.pool import identity_env

    told = {**(config.child_env() if env is None else env() if callable(env) else dict(env)), **identity_env(plugin)}
    if external.is_external(plugin):
        external.isolate(told, plugin, ws)
    c = WorkerClient(plugin.command(py), protocol=1, name=plugin.name, log_path=str(log), env=told, watch_idle=False)
    if runtime_plugins.runtime_id(plugin):
        runtime_plugins.track(c, py)
    try:
        answer = c.describe()
    except Exception:
        raise SetupError(f"The worker of {plugin.name} did not start; see {log}.") from None
    finally:
        c.close()
    want = f"{plugin.id}@{plugin.manifest.version}"
    if answer.get("plugin") != want:
        raise SetupError(f"The worker of {plugin.name} says it is {answer.get('plugin')!r}, not {want!r}, as its plugin.toml says.")
    missing = [o for o in plugin.ops if o not in (answer.get("ops") or [])]
    if missing:
        raise SetupError(f"The worker of {plugin.name} does not serve {', '.join(missing)}, which its plugin.toml promises.")
    return answer


def _said(plugin, answer) -> dict:
    if answer is None:
        return {"en": f"{plugin.name} is set up.", "zh": f"{plugin.name} 已安装。"}
    ops = ", ".join(answer.get("ops") or [])
    return {"en": f"{plugin.name} is set up: its worker started and answered as {answer.get('plugin')}, variant {answer.get('variant')}, serving {ops}.",
            "zh": f"{plugin.name} 已安装：它的进程已启动，回答为 {answer.get('plugin')}（{answer.get('variant')}），提供 {ops}。"}


# ---------------- remove
def owned_paths(plugin, workspace=None):
    """The plugin's own weights across variants. Programs owned by a runtime stay with that runtime."""
    root = _models_dir(_ws(workspace)) / "plugins" / plugin.id
    return sorted({root / w.name for v in plugin.manifest.variants for w in v.weights
                   if not w.store and not w.owner and w.source != external.SOURCE and NAME.match(w.name) and w.name not in (".", "..")})


def remove(plugin, workspace=None, *, weights_only=False) -> list:
    """Delete what set_up made for the plugin: its own environments (every variant's), its weights folders under
    <models>/plugins/<id>/, and, for one of the studio's own models, the weights the studio keeps for it (kept_paths).
    Never one of the studio's own environments (other models and the studio's own steps run in them), nor the plugin's
    folder. An environment several plugins share by their lock goes with the last of them. Returns the paths deleted.
    Raises OSError, with nothing deleted, when a model used in place needs any of the weights (external.guard)."""
    ws = _ws(workspace)
    gone = []
    if weights := [p for p in [*kept_paths(plugin), *owned_paths(plugin, ws)] if os.path.lexists(p)]:
        external.guard(*weights)
    if _catalogued(plugin):
        e = _entry(plugin)
        if e is not None:
            previous = [x for x in kept_paths(plugin) if os.path.lexists(x)]
            models.remove(e)
            gone += [x for x in previous if not os.path.lexists(x)]
    root = _models_dir(ws) / "plugins" / plugin.id
    for d in owned_paths(plugin, ws):
        if d.is_dir() or d.is_symlink():
            if portable.is_link(root) or portable.is_link(root.parent):
                raise OSError("Cannot remove weights inside a linked plugin folder.")
            models.remove_folder(d, workspace=ws)
            gone.append(str(d))
    try:
        root.rmdir()  # only when nothing else is in it
    except OSError:
        pass
    if weights_only:
        return gone
    envs = ws / "work" / "envs"
    for v in plugin.manifest.variants:
        if v.env or v.backend == "remote":
            continue
        d = envs / f"{plugin.id}-{v.name}"
        if d.parent == envs and (d.is_dir() or d.is_symlink()):
            shared = (envs / os.readlink(d)) if d.is_symlink() else None
            shutil.rmtree(d) if not d.is_symlink() else d.unlink()
            gone.append(str(d))
            # the environment of its lock, when no other plugin uses it any more
            if shared is not None and shared.parent == envs and shared.name.startswith(LOCK_ENV) and shared.is_dir() \
                    and not shared.is_symlink() and not env_users(shared, ws) and str(shared) not in gone \
                    and not runtime_plugins.retained(shared, plugin.id):
                shutil.rmtree(shared)
                gone.append(str(shared))
    return gone
