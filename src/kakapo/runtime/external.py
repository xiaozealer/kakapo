"""Models used where the user keeps them. Kakapo remembers the folder and never owns, writes to or deletes what is in it.

    add(workspace, record, describe)   remember a model that was inspected and hashed (runtime/local_inspect.py)
    get(plugin_id, workspace)          its record, or None
    descriptors(workspace)             the data-only plugin folders of the models here, for the registry
    status(record)                     ("ready" | "missing" | "changed", {en, zh} or None), from the files' stat only
    require(plugin, workspace)         raises Unavailable unless its files are still the ones that were added
    forget(plugin_id, workspace)       forgets it. The user's folder is left exactly as it is
    guard(*paths)                      raises InUse when deleting any of the paths would touch one of these models

What is kept, in a folder of this computer's own (root(), never in a workspace, a project or a repository):
    sources.json          {schema, workspaces: {<workspace>: {<plugin id>: record}}}
    models/<plugin id>/   the plugin.toml and model.json the registry reads. No path is ever written in them.
A record has the folder's path, the files the model is loaded from with their SHA-256 and stat, and one digest of them
all (content_digest), which is what takes and caches are keyed by. A workspace copied to another computer brings none of
it along, so nothing in a workspace can point Kakapo at a path nobody chose here.

The digest never changes for an id. Files that no longer match what was added make the model "changed", which is not
usable: there is no other copy it falls back to. The stat is a hint that says when to hash again, not a proof.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

from kakapo import config, portable
from kakapo.storage import locked_update, read_json, write_json

SCHEMA = 1
SOURCE = "external"  # a [[variant.weights]] entry's source, and the source of the plugin itself
ID = re.compile(r"^local\.[a-z0-9-]+$")
# every file at the top of a model folder that transformers may read besides its weights. One that appears after the
# model was added is a change as much as one that was edited.
SIDECARS = frozenset((
    "config.json", "generation_config.json", "preprocessor_config.json", "processor_config.json", "tokenizer_config.json",
    "tokenizer.json", "tokenizer.model", "vocab.json", "vocab.txt", "merges.txt", "normalizer.json", "added_tokens.json",
    "special_tokens_map.json", "chat_template.json", "chat_template.jinja", "adapter_config.json",
    "model.safetensors.index.json",
))
VERSIONED = re.compile(r"(config|tokenizer)\.\d+(\.\d+)*\.json")  # transformers prefers one of these for its own version
SNAPSHOT = re.compile(r"models--(.+)")


class InUse(OSError):
    """Something about to be deleted belongs to a model used in place. The message is one plain sentence."""


class Unavailable(RuntimeError):
    """A model used in place cannot run now. The message is one plain sentence without the folder's path."""

    def __init__(self, problem):
        super().__init__(problem["en"])
        self.problem = problem


# ---------------- where it is kept
def root() -> Path:
    """This computer's private folder for local models (KAKAPO_LOCAL_MODELS), beside the managed runtimes'."""
    if explicit := os.environ.get("KAKAPO_LOCAL_MODELS"):
        return Path(explicit).expanduser()
    if portable.WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or "~/AppData/Local") / "Kakapo"
    elif sys.platform == "darwin":
        base = Path("~/Library/Application Support/Kakapo")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share") / "kakapo"
    return base.expanduser() / "local-models"


def _file() -> Path:
    return root() / "sources.json"


def _ws(workspace=None) -> str:
    return str(Path(workspace if workspace is not None else config.workspace()).expanduser().resolve())


def _read() -> dict:
    """The whole document. No file means no models. A damaged one raises InUse: it must never read as "nothing to protect"."""
    try:
        doc = read_json(_file(), {})
        spaces = doc.get("workspaces", {})
        if doc and doc.get("schema") != SCHEMA:
            raise ValueError
        for models in spaces.values():
            for pid, record in models.items():
                if not ID.match(pid) or not isinstance(record["folder"], str) or not isinstance(record["files"], dict):
                    raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise InUse(f"The list of local models could not be read. Repair or move {_file()} first.") from None
    return {"schema": SCHEMA, "workspaces": spaces}


def records(workspace=None) -> dict:
    """{plugin id: record} of the workspace."""
    return dict(_read()["workspaces"].get(_ws(workspace), {}))


def get(plugin_id, workspace=None) -> dict | None:
    return records(workspace).get(plugin_id) if ID.match(plugin_id or "") else None


def descriptor(plugin_id) -> Path:
    if not ID.match(plugin_id):
        raise ValueError("Not a local model.")
    return root() / "models" / plugin_id


def descriptors(workspace=None) -> list:
    """The plugin folders of the workspace's models. One nobody registered here is never among them."""
    return [folder for pid in sorted(records(workspace)) if (folder := descriptor(pid)).is_dir()]


# ---------------- writing it
def add(workspace, record, describe) -> str:
    """Remember a model. describe(folder) writes its descriptor. Returns its id: the one it already has when the same
    files are registered from the same folder. The descriptor is complete before the record names it."""
    ws, pid = _ws(workspace), record["id"]
    final = descriptor(pid)
    final.parent.mkdir(parents=True, exist_ok=True)
    with locked_update(_file()):
        doc = _read()
        mine = doc["workspaces"].setdefault(ws, {})
        for other, was in mine.items():
            if was["digest"] == record["digest"] and same(was["real"], record["real"]):
                return other
        if pid in mine or final.exists():
            raise ValueError("This local model is already registered.")
        tmp = final.parent / f".adding-{pid}"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            describe(tmp)
            os.replace(tmp, final)
            mine[pid] = record
            write_json(_file(), doc)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(final, ignore_errors=True)
            raise
    return pid


def update(plugin_id, workspace=None, **changes) -> dict:
    """Change a record: where its files are, their stat, its last test. Never its digest."""
    if changes.keys() & {"id", "digest"}:
        raise ValueError("A local model's content never changes. Add it again instead.")
    with locked_update(_file()):
        doc = _read()
        mine = doc["workspaces"].get(_ws(workspace), {})
        if plugin_id not in mine:
            raise KeyError(plugin_id)
        mine[plugin_id] = {**mine[plugin_id], **changes}
        write_json(_file(), doc)
        return mine[plugin_id]


def forget(plugin_id, workspace=None) -> dict | None:
    """Forget a model and delete its descriptor. Returns the record, None when there was none."""
    from kakapo.settings import WorkspaceSettings

    saved = WorkspaceSettings(_ws(workspace)).read()
    if saved.get("speech") == plugin_id or plugin_id in (saved.get("steps") or {}).values():
        raise InUse("This model is selected in the workspace. Choose another model first.")
    with locked_update(_file()):
        doc = _read()
        record = doc["workspaces"].get(_ws(workspace), {}).pop(plugin_id, None)
        if record is None:
            return None
        write_json(_file(), doc)
    shutil.rmtree(descriptor(plugin_id), ignore_errors=True)
    return record


# ---------------- the files
def content_digest(files) -> str:
    """One name for the bytes a model is loaded from, wherever they are: {name: {sha256, size}} in a fixed form."""
    rows = [[name, files[name]["sha256"], files[name]["size"]] for name in sorted(files)]
    return hashlib.sha256(json.dumps(["kakapo-content/1", rows], separators=(",", ":")).encode()).hexdigest()


def watched(name) -> bool:
    return name in SIDECARS or name == "model.safetensors" or bool(VERSIONED.fullmatch(name))


def repo_of(folder) -> tuple | None:
    """(owner/name, revision, cache folder) when `folder` is a snapshot of a Hugging Face cache, from its place alone."""
    folder = Path(folder)
    m = SNAPSHOT.fullmatch(folder.parent.parent.name) if folder.parent.name == "snapshots" else None
    return (m[1].replace("--", "/"), folder.name, folder.parents[2]) if m else None


def allowed_roots(real) -> list:
    """Where a file of the model may really be: its folder, and for a cache snapshot the cache's own blob stores."""
    real = Path(real)
    out = [real]
    if repo := repo_of(real):
        out += [real.parents[1] / "blobs", repo[2] / "blobs"]
    return out


def target(real, name) -> Path:
    """The regular file `name` of a model folder is. ValueError when it leads outside (allowed_roots) or is no file;
    FileNotFoundError when it is not there."""
    path = Path(real) / name
    if Path(name).name != name or name in ("", ".", ".."):
        raise ValueError(f"{name!r} is not a file name.")
    final = Path(os.path.realpath(path, strict=True))
    # Only exact resolved ancestors authorize reads. The conservative comparisons
    # used to prevent deletion can conflate distinct names on case-sensitive volumes.
    parents = {str(parent) for parent in final.parents}
    if not any(str(root) in parents for root in allowed_roots(real)):
        raise ValueError(f"{name} is a link to a file outside the model folder.")
    if not final.is_file():
        raise ValueError(f"{name} is not a file.")
    return final


def stat_of(path) -> dict:
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns}


MISSING = {"en": "Its files are not there now. Connect the drive or locate the folder.",
           "zh": "现在找不到它的文件。请连接磁盘，或重新定位文件夹。"}
CHANGED = {"en": "Its files changed after it was added. Check them again, or add the folder as a new model.",
           "zh": "添加之后，它的文件有变化。请重新检查，或把文件夹作为新模型添加。"}


def status(record) -> tuple:
    """("ready", None), or "missing" / "changed" with a sentence. Reads names and stat, never the contents."""
    folder = Path(record["folder"])
    try:
        names = set(os.listdir(folder))
    except OSError:
        return "missing", MISSING
    files = record["files"]
    if not files.keys() <= names:
        return "missing", MISSING
    if {n for n in names if watched(n)} - files.keys():
        return "changed", CHANGED
    try:
        real = os.path.realpath(folder)
        for name, was in files.items():
            now = stat_of(target(real, name))
            if any(now[k] != was[k] for k in now):
                return "changed", CHANGED
    except FileNotFoundError:  # a link whose blob was cleaned up
        return "missing", MISSING
    except ValueError:
        return "changed", CHANGED
    except OSError:
        return "missing", MISSING
    return "ready", None


def fingerprint(record) -> list:
    """Which files a worker is loaded from, exactly: compared before a load and after each result. Not kept anywhere,
    since a drive's number changes when it is plugged in again."""
    out = []
    for name in sorted(record["files"]):
        st = os.stat(Path(record["folder"]) / name)
        out.append([name, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns])
    return out


# ---------------- what the rest of the runtime asks
def is_external(plugin) -> bool:
    v = getattr(plugin, "variant", None)
    return getattr(plugin, "source", "") == SOURCE or any(getattr(w, "source", "") == SOURCE for w in getattr(v, "weights", ()))


def state(plugin, workspace=None) -> tuple:
    """status() of a plugin's model. A descriptor whose record is gone or is of other content is missing."""
    record = get(plugin.id, workspace)
    if record is None or not _agrees(plugin, record):
        return "missing", MISSING
    return status(record)


def _agrees(plugin, record) -> bool:
    mine = [w for w in plugin.variant.weights if w.source == SOURCE] if plugin.variant is not None else []
    return len(mine) == 1 and mine[0].revision == f"sha256:{record['digest']}"


def folder_of(plugin, workspace=None) -> str:
    """The folder a worker is given. Raises Unavailable when there is none registered: never another place to look."""
    record = get(plugin.id, workspace)
    if record is None or not _agrees(plugin, record):
        raise Unavailable(MISSING)
    return record["folder"]


def require(plugin, workspace=None) -> list:
    """The files' fingerprint when they are the ones that were added, else Unavailable."""
    record = get(plugin.id, workspace)
    if record is None or not _agrees(plugin, record):
        raise Unavailable(MISSING)
    st, problem = status(record)
    if st != "ready":
        raise Unavailable(problem)
    try:
        return fingerprint(record)
    except OSError:
        raise Unavailable(MISSING) from None


def isolate(env, plugin, workspace=None) -> dict:
    """Change a worker's environment so that it can only load the folder it is given: its libraries are offline, their
    caches are empty folders of its own, and it holds no account. The worker itself refuses connections and writes into
    the folder (KAKAPO_IN_PLACE)."""
    home = Path(_ws(workspace)) / "work" / "plugin_cache" / plugin.id / "hf"
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_ENDPOINT", "TRANSFORMERS_CACHE", "HF_MODULES_CACHE"):
        env.pop(name, None)
    env.update(KAKAPO_IN_PLACE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               HF_HOME=str(home), HF_HUB_CACHE=str(home / "hub"))
    return env


def private(text, record) -> str:
    """`text` without the model's folder, for a message that may leave this computer with a project."""
    for path in sorted({record["folder"], record["real"]}, key=len, reverse=True):
        text = str(text).replace(json.dumps(path)[1:-1], "the model folder").replace(path, "the model folder")
    return text


# ---------------- protecting them from deletion
def _norm(path) -> str:
    text = unicodedata.normalize("NFC", os.path.normcase(str(path)))
    return text.casefold() if portable.WINDOWS or sys.platform == "darwin" else text


def _forms(path) -> set:
    """A path as it is named (its parents' links followed) and what it leads to."""
    path = Path(os.path.abspath(os.path.expanduser(path)))
    return {str(Path(os.path.realpath(path.parent)) / path.name), os.path.realpath(path)}


def within(path, folder) -> bool:
    a, b = _norm(path), _norm(folder)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def same(a, b) -> bool:
    """Check identity on the actual volume, including case-sensitive external disks."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return str(a) == str(b)


def overlaps(a, b) -> bool:
    """Whether one of the paths is the other or is inside it, by any name either has."""
    return any(within(x, y) or within(y, x) for x in _forms(a) for y in _forms(b))


def _uses(record) -> set:
    """Every path a model depends on: its folder by each name, each file, each link on the way and where it ended when
    the model was added (a drive that is not connected cannot be asked)."""
    out = _forms(record["folder"]) | {record["real"]}
    for name, was in record["files"].items():
        path = Path(record["folder"]) / name
        out |= _forms(path)
        if was.get("target"):
            out.add(was["target"])
        for _ in range(8):  # snapshot -> repository blob -> shared blob
            try:
                path = path.parent / os.readlink(path)
            except OSError:
                break
            out |= _forms(path)
    return out


def _everything() -> list:
    return [(r, _uses(r)) for models in _read()["workspaces"].values() for r in models.values()]


def protected() -> frozenset:
    """Every path a registered model depends on, in any workspace of this computer."""
    return frozenset(Path(p) for _, used in _everything() for p in used)


def guard(*paths) -> None:
    """Call before the first deletion or move, with every path. Raises InUse when one of them is, contains or is inside
    something a registered model uses. Links and junctions are followed. A list that cannot be read raises too."""
    every = _everything()
    if not every:
        return
    for path in paths:
        forms = _forms(path)
        for record, used in every:
            if any(within(u, f) or within(f, u) for f in forms for u in used):
                raise InUse(f"{record['name']} uses these files in place. Remove that model from Kakapo first.")
