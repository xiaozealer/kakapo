"""Optional, locally evaluated tasks for a chat folder.

These capabilities belong to a specific set of weights, tokenizer and prompt template.
A rename is harmless. Replacing files invalidates the profile and restores the regular
planner. A profile never grants permission to run a model in a project.
"""
import hashlib
import json
import stat
from functools import lru_cache
from pathlib import Path

PROFILE = ".kakapo-director.json"
MUSIC = "scene-v1.bin"


@lru_cache(maxsize=128)
def _digest(path, signature):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _signatures(folder, *, selection=False):
    required = {"config.json", "tokenizer.json"}
    optional = {"tokenizer_config.json", "chat_template.jinja", "model.safetensors.index.json"}
    if selection:
        optional.add(".voice-source.json")  # runtime choice affects reuse, not profile verification
    files = {p.name: p for p in folder.iterdir()
             if p.name in required | optional or p.suffix == ".safetensors"}
    if not required <= files.keys() or not any(p.suffix == ".safetensors" for p in files.values()):
        raise ValueError("Incomplete Director folder")
    # The audio encoder can change independently of the language model.
    for name in ("audio/model.safetensors", "audio/config.json"):
        if (folder / name).is_file():
            files[name] = folder / name
    signatures = []
    for name, path in sorted(files.items()):
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a model file")
        signatures.append((name, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)))
    return tuple(signatures)


def identity(folder):
    """Cheap snapshot for local reuse. Never use it to grant profile capabilities."""
    if not folder:
        return None
    try:
        root = Path(folder).resolve(strict=True)
        return str(root), _signatures(root, selection=True)
    except (OSError, RuntimeError, ValueError):
        return None


def fingerprint(folder):
    root = Path(folder).resolve(strict=True)
    return {name: _digest(root / name, signature) for name, signature in _signatures(root)}


def _tasks(folder):
    if not folder:
        return {}
    folder = Path(folder)
    try:
        with (folder / PROFILE).open("rb") as stream:
            data = json.loads(stream.read(65537))
        if (isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("tasks"), dict)
                and data.get("files") == fingerprint(folder)):
            return data["tasks"]
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def supports(folder, task):
    return _tasks(folder).get(task) is True


def music(folder):
    """Return verified parameters for this Director or use normal prompted direction."""
    expected = _tasks(folder).get("music")
    if not isinstance(expected, str):
        return None
    try:
        with (Path(folder) / MUSIC).open("rb") as stream:
            data = stream.read(1_048_577)
    except OSError:
        return None
    if len(data) <= 1_048_576 and hashlib.sha256(data).hexdigest() == expected:
        return data
    return None
