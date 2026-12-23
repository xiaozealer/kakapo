"""The prefilled system turn of a chat model, kept on disk so the first request after a load does not compute it again.

Every native function request starts with the same system turn: Studio's instructions and the function definitions,
about 9k tokens for the agent. Prefilling them is most of a cold request (8 of 12 s for MiniCPM5 on an M3 Max). Within
one load the in-memory prefix cache (llm_functions) already reuses them. This keeps them across loads, the way
mlx-lm's `cache_prompt` and `--prompt-cache-file` do (and mlx-vlm's automatic prefix caching on its SSD tier):

- Only the system turn is kept: no user message, history, project context or model output. A later request reuses the
  longest common token prefix, so a different request's words or functions only cost their own tokens.
- Entries are exact: the token ids are stored beside the KV state and compared in full, never by hash alone.
- Each model has a namespace: its folder's file signatures, the runtime and the library versions. Any change misses.
- Restored state goes into the model's own cache objects (model.make_cache()), and only when every layer's class
  matches what was saved. A cache that cannot be trimmed is never saved: it could not serve a shorter prefix.
- Bounded: ENTRIES per model, BYTES in all, oldest removed first. A broken entry is removed and recomputed.

Nothing here can change an answer's permissions or tools: those are decided before the prompt is rendered."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
from contextlib import suppress
from importlib import metadata
from pathlib import Path

ENTRIES = 2  # per model: a workspace's system turn, and the one before it changed
BYTES = 1 << 30  # in all, every model's entries together
MIN_TOKENS = 512  # shorter prefixes prefill in well under a second
SERVES = 0.9  # a saved prefix that still serves this share of its tokens is kept as it is
FOLDER = ("work", "cache", "chat-prefixes")


def enabled() -> bool:
    return os.environ.get("KAKAPO_SAVED_PREFIXES", "1") != "0"


def namespace(folder, runtime: str) -> str:
    """The model's namespace: what its weights are, what runs them, and how its KV state is laid out."""
    from kakapo import director_profile

    identity = director_profile.identity(folder)
    if identity is None:
        raise ValueError("The model folder is incomplete.")
    versions = {}
    for package in ("mlx", "mlx-lm", "mlx-vlm"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    text = json.dumps([identity, runtime, versions], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def root() -> Path:
    from kakapo import config

    return config.workspace().joinpath(*FOLDER)


def attach(model, folder, runtime: str, where=None):
    """Keep `model`'s system turn across loads in `where` (default: the workspace's folder). Off with
    KAKAPO_SAVED_PREFIXES=0; any problem leaves the model without one, as before."""
    from kakapo import llm_functions

    shelf = None
    if enabled():
        try:
            shelf = Shelf(where or root(), namespace(folder, runtime))
        except Exception:  # noqa: BLE001 - the model works without it
            shelf = None
    llm_functions.keep_prefixes(model, shelf)
    return shelf


def _common(a, b) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _name(tokens):
    return hashlib.sha256(json.dumps(tokens).encode()).hexdigest()[:20]


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Shelf:
    """The saved system turns of one loaded model."""

    def __init__(self, root, space: str):
        self.root = Path(root)
        self.folder = self.root / space
        if self.root.is_symlink() or self.folder.is_symlink():
            raise ValueError("Expected a local cache directory.")
        self.entries = {}  # name -> token ids
        self.digests = {}
        try:
            for index in self.folder.glob("*.json"):
                name = index.stem
                if not re.fullmatch("[0-9a-f]{20}", name) or index.is_symlink():
                    continue
                try:
                    data = json.loads(index.read_text())
                    tokens = data["tokens"]
                    if (not isinstance(tokens, list) or len(tokens) < MIN_TOKENS or not all(type(t) is int for t in tokens)
                            or _name(tokens) != name or not index.with_suffix(".safetensors").is_file()):
                        raise ValueError("Invalid prefix index.")
                    self.digests[name] = data["sha256"]
                    self.entries[name] = tokens
                except (OSError, ValueError, KeyError, TypeError, RecursionError):
                    self._remove(name)
        except OSError:
            self.entries = {}

    def _best(self, tokens):
        found = max(((_common(saved, tokens), name) for name, saved in self.entries.items()), default=(0, None))
        return found if found[0] >= MIN_TOKENS else (0, None)

    def restore(self, model, tokens):
        """(saved token ids, KV cache) of the saved prefix sharing the most tokens with `tokens`, or None."""
        import mlx.core as mx
        from mlx_lm.models.cache import make_prompt_cache

        _, name = self._best(tokens)
        if name is None:
            return None
        try:
            path = self.folder / f"{name}.safetensors"
            if path.is_symlink() or path.stat().st_size > BYTES or _digest(path) != self.digests[name]:
                raise ValueError("The saved state no longer matches the index.")
            arrays, info = mx.load(str(path), return_metadata=True)
            layout = json.loads(info["layout"])
            cache = make_prompt_cache(model)
            if layout["classes"] != [type(c).__name__ for c in cache] or len(layout["leaves"]) != len(cache):
                raise ValueError("The model's cache layout changed.")
            saved = self.entries[name]
            for i, (layer, leaves) in enumerate(zip(cache, layout["leaves"])):
                layer.state = tuple(arrays[f"{i}.{j}"] if leaf == "array" else leaf for j, leaf in enumerate(leaves))
                if layer.size() != len(saved):
                    raise ValueError("The saved prefix has the wrong length.")
            os.utime(self.folder / f"{name}.json")
        except Exception:  # an unreadable entry is computed again
            self._remove(name)
            return None
        return saved, cache

    def serves(self, tokens) -> bool:
        """Whether a saved prefix already serves `tokens`: SERVES of it or more is their prefix. Nothing to save then,
        and checked before the system turn is measured. A conversation's system turn grows as it is offered more
        functions; rewriting the entry for each of those would cost more than the few tokens it saves."""
        return any(_common(saved, tokens) >= SERVES * len(saved) for saved in self.entries.values())

    def keep(self, cache, tokens, head: int):
        """Save the first `head` tokens of `cache` (holding `tokens` and possibly more), unless a saved prefix serves
        them. A saved prefix that shares at least half of itself with them shrinks to what they share, so the part that
        differs between requests is dropped. Else they are saved as a new entry and the oldest beyond ENTRIES goes."""
        prefix = list(tokens[:head])
        if len(prefix) < MIN_TOKENS or self.serves(prefix):
            return
        shared, name = self._best(prefix)
        if name is not None and 2 * shared >= len(self.entries[name]):
            prefix = prefix[:shared]
        state = _prefix_state(cache, len(prefix))
        if state is None or sum(a.nbytes for a in state[0].values()) > BYTES:
            return
        if name is not None and prefix == self.entries[name][:len(prefix)]:
            self._remove(name)
        self._write(prefix, *state)
        for old in self._oldest()[ENTRIES:]:
            self._remove(old)
        _limit(self.root, keep=self.folder)
        for gone in [name for name in self.entries if not (self.folder / f"{name}.json").is_file()]:
            self.entries.pop(gone)
            self.digests.pop(gone)

    def _write(self, prefix, arrays, layout):
        import mlx.core as mx

        name = _name(prefix)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Readers and eviction only inspect published files, never another worker's staging files.
        with tempfile.TemporaryDirectory(dir=self.folder) as temp:
            part = Path(temp) / "state.safetensors"
            index = Path(temp) / "index.json"
            mx.save_safetensors(str(part), arrays, {"layout": json.dumps(layout)})
            digest = _digest(part)
            index.write_text(json.dumps({"tokens": prefix, "sha256": digest}))
            os.replace(part, self.folder / f"{name}.safetensors")
            os.replace(index, self.folder / f"{name}.json")  # the index last: an entry without one is ignored
        self.digests[name] = digest
        self.entries[name] = prefix

    def _oldest(self):
        def used(name):
            try:
                return (self.folder / f"{name}.json").stat().st_mtime
            except OSError:
                return 0.0

        return sorted(self.entries, key=used, reverse=True)

    def _remove(self, name):
        self.entries.pop(name, None)
        self.digests.pop(name, None)
        for suffix in (".json", ".safetensors"):
            with suppress(OSError):
                (self.folder / f"{name}{suffix}").unlink(missing_ok=True)


def _prefix_state(cache, n):
    """(arrays, layout) holding the first n tokens of a trimmable cache, without changing it; None when its state is
    not plain keys and values. Arrays are cut to n positions: a runtime that keeps a larger buffer (mlx-lm) would
    otherwise write the tokens after the system turn too."""
    import mlx.core as mx
    from mlx_lm.models.cache import can_trim_prompt_cache

    if not cache or not can_trim_prompt_cache(cache):
        return None
    arrays, layout = {}, dict(classes=[type(layer).__name__ for layer in cache], leaves=[])
    for i, layer in enumerate(cache):
        size = layer.size()
        if size < n:
            return None
        view = copy.copy(layer)  # shares the arrays; only the view's length changes
        if view.trim(size - n) != size - n or view.size() != n:
            return None
        state = view.state
        if not isinstance(state, (tuple, list)) or not state:
            return None
        leaves = []
        for j, leaf in enumerate(state):
            if isinstance(leaf, mx.array) and leaf.ndim == 4 and leaf.shape[2] >= n:
                arrays[f"{i}.{j}"] = leaf[..., :n, :]
                leaves.append("array")
            elif type(leaf) is int and leaf == n:
                leaves.append(n)
            else:
                return None
        layout["leaves"].append(leaves)
    return arrays, layout


def _limit(root: Path, keep: Path):
    """Remove the least recently used entries of every model until they fit in BYTES, then empty namespaces."""
    try:
        files = [p for space in root.iterdir() if re.fullmatch("[0-9a-f]{24}", space.name) and not space.is_symlink() and space.is_dir()
                 for p in space.glob("*.safetensors") if re.fullmatch("[0-9a-f]{20}", p.stem)
                 and not p.is_symlink() and p.is_file()]

        def used(p):
            try:
                return p.with_suffix(".json").stat().st_mtime
            except OSError:
                return 0.0

        sizes = {p: p.stat().st_size for p in files}
        total = sum(sizes.values())
        for p in sorted(files, key=used):  # the entry just saved is the newest, and fits on its own
            if total <= BYTES:
                break
            p.with_suffix(".json").unlink(missing_ok=True)
            p.unlink(missing_ok=True)
            total -= sizes[p]
            if p.parent != keep:
                with suppress(OSError):
                    p.parent.rmdir()  # never remove unrelated files or a concurrent writer's staging directory
    except OSError:
        pass
