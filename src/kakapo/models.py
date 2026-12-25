"""The models the studio can download, and the Python environments they run in.

The catalogue describes the available models and their weights. A named environment is shared by every bundled
worker that uses it. Its packages are defined once per backend under runtime/locks, independently of which model
is installed first. The runtime setup service creates it on demand and then downloads the requested weights.

There are two builds of the speech and editing models (config.backend): "mlx" on a Mac with Apple silicon (the MLX ports)
and "cuda" elsewhere (the makers' own PyTorch code and weights, for NVIDIA GPUs). An entry with a "backend" belongs to that
build only; the catalogue shows the entries of the backend in use, under the same ids, so `install voxcpm2` means the
build that runs here. The listening models are the same on both; their environments differ only in their pinned lists.

    python -m kakapo.models                     list the models and whether they are installed
    python -m kakapo.models install voxcpm2
    python -m kakapo.models choose              compare the narrators for this computer and pick one
    python -m kakapo.models env voxcpm           only create an environment

The studio's Models sheet does the same through the plugins API (studio/plugins_api.py, /api/plugins).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from functools import partial
from pathlib import Path

from kakapo import config, portable, storage
from kakapo.runtime import manifest_rules, text_modules

REPO = config.PACKAGE_PARENT.parent  # the source folder (src/..): requirements/ lives there
LOCKS = Path(__file__).parent / "runtime" / "locks"
PACKAGES = tomllib.loads((LOCKS / "packages.toml").read_text(encoding="utf-8"))
ENV_HOMES = {
    backend: {"main": config.pipeline_python, "speech": partial(config.worker_python, "speech", backend),
              "voxcpm": partial(config.worker_python, "voxcpm", backend), "edit": config.dots_mlx_python if backend == "mlx" else config.dots_python,
              "separate": partial(config.worker_python, "separate", backend)}
    for backend in ("mlx", "cuda")
}
ENV_HOMES["cuda"]["pipeline"] = config.listening_python  # the director, Paraformer, emotion and quality models
MAIN_PYTHON = config.STUDIO_PYTHON
MAIN_LISTS = {"mlx": REPO / "requirements" / "pipeline-py313.txt", "cuda": LOCKS / "pipeline-cuda.txt"}
_REGISTRIES = {}  # (backend, the bundled plugins' folder) -> (Registry, its catalogue entries)


def _bundled(backend=None) -> tuple:
    """The bundled plugins as `backend` picks them, and their catalogue entries (read once per backend)."""
    from kakapo.runtime import registry as rg

    b = backend or config.backend()
    # Every system is offered what a manifest lists for it. A backend that was asked for by name is still read in full,
    # as registry.load does.
    here = manifest_rules.current_platform() if backend is None and not os.environ.get("KAKAPO_BACKEND") else None
    key = (b, here, rg.previews(), str(rg.BUNDLED), tuple(name for name in PACKAGES if worker_package(name) and package_available(name)))
    if key not in _REGISTRIES:
        reg = rg.Registry(backend=b, platform=here, installed=False)
        entries = reg.catalogue_entries(b)
        if here:  # catalogue_entries does not look at platforms
            entries = [m for m in entries if reg.get(m["plugin"]).variant is not None]
        _REGISTRIES[key] = (reg, entries)
    return _REGISTRIES[key]


def env_table(backend=None) -> dict:
    """Python, executable, lock and extra packages of each runtime on a backend."""
    b = backend or config.backend()
    return {name: (MAIN_PYTHON, python, MAIN_LISTS[b] if name == "main" else LOCKS / f"{name}-{b}.txt",
                   PACKAGES.get(name, {}).get(b, {}).get("no_deps", []))
            for name, python in ENV_HOMES[b].items() if package_available(name)}


def envs() -> dict:
    """The environments of the backend in use (config.backend)."""
    return env_table()


def __getattr__(name):
    """What used to be written out here and is now read from the bundled plugins' manifests (src/kakapo/plugins/):
    CATALOGUE (every model's entry, both backends), ENVS_BY_BACKEND and ENVS (the environments), LICENCES."""
    if name == "SEPARATOR_MODEL":
        return next(m["weights"][1] for m in entries() if m["weights"][0] == "separator")
    if name == "CATALOGUE":
        return [*entries("mlx"), *entries("cuda")]
    if name == "ENVS_BY_BACKEND":
        return {b: env_table(b) for b in ENV_HOMES}
    if name == "ENVS":
        return env_table("mlx")  # kept for callers that predate the cuda backend
    if name == "LICENCES":
        return {m["licence"]: (m["licence_name"], m["licence_url"]) for m in [*entries("mlx"), *entries("cuda")]}
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DONE_MARK = ".kakapo-complete"


def entries(backend=None) -> list:
    """The models of a backend (default: the one in use), one entry per bundled plugin with a [catalogue] table, in the
    order of the Models sheet. An entry is what the plugin's manifest says, shaped for the code that asks by the short id
    (runtime/registry.catalogue_entry): id, name, task, mb, memory_gb, about, licence, env, backend, weights, ...
    weights: ("dir", HF repo, folder function) is a repo downloaded into a folder of its own; ("cache", [repos]) are
    repos the libraries read from the Hugging Face cache (config.hub_dir()); ("separator", file) is a file
    audio-separator downloads into config.separator_dir(); ("files", files, folder function) are files
    fetched by their web address and checked by their sha256 into a folder a library reads (runtime/files.py; PyTorch's
    hub cache). Everything is kept under config.models_dir()."""
    return _bundled(backend)[1]


class _ById(dict):
    """BY_ID[model id] -> the entry of the backend in use (looked up on every access, so KAKAPO_BACKEND is honoured)."""

    def _now(self):
        return {m["id"]: m for m in entries()}

    def __getitem__(self, key):
        return self._now()[key]

    def get(self, key, default=None):
        return self._now().get(key, default)

    def __contains__(self, key):
        return key in self._now()

    def __iter__(self):
        return iter(self._now())

    def __len__(self):
        return len(self._now())

    def keys(self):
        return self._now().keys()

    def values(self):
        return self._now().values()

    def items(self):
        return self._now().items()


BY_ID = _ById()


# ---------------- where things are
def uv() -> str:
    """The uv executable (KAKAPO_UV, the PATH, or where uv's installer puts it), or ""."""
    own = Path(sys.executable).with_name("uv.exe" if portable.WINDOWS else "uv")  # the desktop app brings one beside its Python
    for c in (os.environ.get("KAKAPO_UV"), str(own), shutil.which("uv"), "~/.local/bin/uv", "~/.local/bin/uv.exe", "~/.cargo/bin/uv", "/opt/homebrew/bin/uv"):
        if c and os.path.exists(os.path.expanduser(c)):
            return os.path.expanduser(c)
    return ""


def env_python(env) -> str:
    return ENV_HOMES[config.backend()][env]()


def env_ready(env) -> bool:
    return env_complete(env, env_python(env))


def env_complete(env, python) -> bool:
    """Whether a named environment can be used: its Python is there, and in the listening models' own runtime their
    packages too, so one whose set-up was cut off is set up again."""
    if not os.path.exists(python):
        return False
    if env != "pipeline" or python != config.listening_runtime():
        return True
    site = portable.site_packages(Path(python).parents[1], MAIN_PYTHON)
    return all((site / name).is_dir() for name in config.LISTENING)


def package_folder(name):
    """Only a package explicitly selected by the operator can supply executable worker code."""
    root = os.environ.get("KAKAPO_PACKAGES", "")
    if not root or not Path(root).is_absolute():
        raise RuntimeError(f"To enable {name}, set KAKAPO_PACKAGES to its trusted, absolute parent directory.")
    return Path(root) / name


def package_available(env):
    """Probe for the optional worker without importing or executing anything from it."""
    name = worker_package(env)
    if not name:
        return True
    try:
        folder = package_folder(name)
    except RuntimeError:
        return False
    return (folder / "pyproject.toml").is_file() and (folder / "src" / PACKAGES[env]["worker"]).is_file()


def package_ready(env, backend=None) -> bool:
    """Inspect the worker environment without importing its dependencies in Studio."""
    backend = backend or config.backend()
    name = worker_package(env)
    text = backend == "mlx" and env in text_modules.SOURCES
    if not name and not text:
        return True
    site = portable.site_packages(Path(ENV_HOMES[backend][env]()).parents[1], MAIN_PYTHON)
    if name:
        # An old editable installation can leave dist-info pointing into a deleted release.
        if not package_available(env) or not (site / PACKAGES[env]["worker"]).is_file():
            return False
        if not any(site.glob(f"{name.replace('-', '_')}-*.dist-info")):
            return False
    return not text or text_modules.ready(site, env)


def directories(model):
    """Model directory first, then any sibling data shared across versions."""
    folder = Path(model["weights"][2]())
    shared = model.get("shared")
    return [folder, folder.with_name(shared)] if shared else [folder]


def hf_cache() -> Path:
    """The Hugging Face cache the studio downloads into: config.hub_dir() (in the models folder, unless HF_HUB_CACHE says otherwise)."""
    return config.hub_dir()


def shared_hf_cache() -> Path:
    """The Hugging Face cache every program shares (HF_HOME/hub, by default ~/.cache/huggingface/hub), where the studio's
    models were kept before they had a folder of their own."""
    home = os.environ.get("HF_HOME") or os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "huggingface")
    return Path(os.path.join(home, "hub")).expanduser()


# the earlier places in the workspace -> their folder in config.models_dir(), and the setting that kept them elsewhere
LEGACY = (("work/speech_mlx", "speech_mlx", "KAKAPO_SPEECH_WEIGHTS"), ("work/speech_cuda", "speech_cuda", "KAKAPO_CUDA_WEIGHTS"),
          ("work/sep_models", "separator", None), ("work/llm", "chat", None))


def _take_over(src, dst) -> str:
    """Have what is at `src` (a file or folder of a shared cache) at `dst` too, leaving `src` as it is: on a Mac a copy
    that shares its disk space (APFS clone), elsewhere a link to it. Returns how, as the log says it: "cloned, no extra
    disk, from" or "linked to". Nothing is downloaded either way."""
    from kakapo.runtime import external

    external.guard(src, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and subprocess.run(["cp", "-cR", str(src), str(dst)], capture_output=True).returncode == 0:
        return "cloned, no extra disk, from"
    if os.path.lexists(dst):  # what a failed copy left
        shutil.rmtree(dst, ignore_errors=True) if dst.is_dir() and not dst.is_symlink() else dst.unlink()
    os.symlink(src, dst)
    return "linked to"


def _mend_blobs(src, dst) -> int:
    """After a repo folder of the shared Hugging Face cache was copied to `dst`: huggingface_hub may keep a repo's large
    files in a store beside the repos (hub/blobs/..), as links out of the repo's own blobs folder, and those links lead
    nowhere from the copy. Each is replaced by the file itself (a copy that shares its disk space, on a Mac). Returns how many."""
    mended = 0
    blobs = dst / "blobs"
    if portable.is_link(dst) or portable.is_link(blobs) or not blobs.is_dir() or not _unregistered(src, dst):
        return 0
    for link in blobs.iterdir():
        real = (src / "blobs" / link.name).resolve()
        if link.is_symlink() and not link.exists() and real.is_file():
            link.unlink()
            if sys.platform != "darwin" or subprocess.run(["cp", "-c", str(real), str(link)], capture_output=True).returncode != 0:
                shutil.copyfile(real, link)
            mended += 1
    return mended


def centralize(log=print) -> list:
    """Bring the models kept in the earlier places into the one models folder (config.models_dir()); returns what was
    brought in. Run whenever a command enters the workspace: it costs a few file checks once everything is there.

    - The workspace's own folders (LEGACY) are moved (a rename on the same disk); one the user placed elsewhere with its
      setting, or a link, is left alone.
    - A model that the libraries had downloaded into a shared cache of the home folder (Hugging Face's, PyTorch's hub) is
      taken over without downloading it again and without touching that cache (_take_over)."""
    root, w, got = config.models_dir(), config.workspace(), []
    for old, name, setting in LEGACY:
        src, dst = w / old, root / name
        if (setting and os.environ.get(setting)) or not src.is_dir() or not _inside(src, w) or not _inside(dst, root) or not _unregistered(src, dst):
            continue
        dst.mkdir(parents=True, exist_ok=True)
        for child in sorted(src.iterdir()):
            if not os.path.lexists(dst / child.name):
                os.rename(child, dst / child.name)
                got.append(f"{old}/{child.name}")
        try:
            src.rmdir()  # empty now, unless something of the same name was already in the models folder
        except OSError:
            pass
    # Respect explicit removals even when another application still has a copy.
    excluded = set(_record().get("removed", []))
    hub, shared = config.hub_dir(), shared_hf_cache()
    if _managed_hub() and shared.is_dir():
        repos = {r for b in ENV_HOMES for m in entries(b) if m["weights"][0] == "cache" for r in m["weights"][1]}
        for p in _bundled()[0].plugins():
            override = p.manifest.catalogue.get("repo_env")
            if override and "/" in os.environ.get(override, ""):
                repos.add(os.environ[override])
        for repo in sorted(repos - excluded):
            name = "models--" + repo.replace("/", "--")
            src, dst = shared / name, hub / name
            if not (src / "snapshots").is_dir() or any((src / "blobs").glob("*.incomplete")):
                continue
            if os.path.lexists(dst):
                if not _managed_path(dst):
                    continue
                _mend_blobs(src, dst)  # a copy made before the large files' own store was known of
                continue
            try:
                got.append(f"{repo} ({_take_over(src, dst)} the shared Hugging Face cache)")
            except OSError as ex:  # e.g. Windows without the right to make links: the studio still starts
                log(f"models: {repo} is in the shared Hugging Face cache but cannot be linked from here ({ex.strerror or ex})")
                continue
            _mend_blobs(src, dst)
    torch_home, shared_torch = config.torch_dir(), Path(os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "torch")).expanduser()
    if torch_home != shared_torch and _inside(torch_home, root):
        for rel in sorted({"hub/" + f.path for m in entries() if m["weights"][0] == "files" for f in m["weights"][1]}):
            if (rel not in excluded and (shared_torch / rel).exists() and not os.path.lexists(torch_home / rel)
                    and _inside(torch_home / rel, root) and _unregistered(shared_torch / rel, torch_home / rel)):
                got.append(f"{rel.split('/')[-1]} ({_take_over(shared_torch / rel, torch_home / rel)} PyTorch's shared cache)")
    if got:  # models already on this computer, taken over without a download
        log(f"models: already on this computer, brought into {root}: " + ", ".join(got))
    return got


def cache_folder(repo) -> Path:
    return hf_cache() / ("models--" + repo.replace("/", "--"))


def _cached(repo) -> bool:
    """A repo is in the cache when a snapshot exists, nothing of it is half-written, and a download started here finished.
    Caches the libraries filled themselves (before the studio could download) count when they hold a real weights file."""
    f = cache_folder(repo)
    snaps = list((f / "snapshots").glob("*/*")) if (f / "snapshots").is_dir() else []
    if not snaps or any((f / "blobs").glob("*.incomplete")):
        return False
    rec = _record()
    if repo in rec.get("done", []):
        return True
    return repo not in rec.get("started", []) and any(s.is_file() and s.stat().st_size > 1_000_000 for s in snaps)


def _record_path() -> Path:
    return config.workspace() / "studio/custom/models.json"


def _record() -> dict:
    try:
        with open(_record_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_record(r):
    # A completed download is the only point where we can record a new cache inventory.
    # Never claim a legacy repo merely because an unrelated record was saved.
    previous = _record()
    for repo in set(r.get("started", [])) - set(previous.get("started", [])):
        if os.path.lexists(cache_folder(repo)):
            # Downloading into a pre-existing repo does not give Kakapo ownership
            # of whatever another tool already stored there.
            r.setdefault("cache_receipts", {}).setdefault(repo, "pre-existing")
    for repo in set(r.get("done", [])) - set(previous.get("done", [])):
        stamp = _cache_stamp(cache_folder(repo))
        if stamp:
            r.setdefault("cache_receipts", {}).setdefault(repo, stamp)
    storage.write_json(_record_path(), r)


def weights_ready(model) -> bool:
    kind = model["weights"][0]
    if kind == "dir":
        d = Path(model["weights"][2]())
        if (d / DONE_MARK).exists():
            return True
        if model.get("downloader"):
            return False  # a plugin can have several steps after the initial download
        # Local conversions write a manifest last and have no download folder inside.
        return ((d / "manifest.json").exists() or (d / "config.json").exists()) and not (d / ".cache/huggingface").exists()
    if kind == "cache":
        return all(_cached(r) for r in model["weights"][1])
    if kind == "files":  # each file there and checked against its sha256 when it was kept
        from kakapo.runtime import files

        return files.ready(model["weights"][2](), model["weights"][1])
    return (config.separator_dir() / model["weights"][1]).exists()


# ---------------- how much memory there is for the models
def memory_gb() -> float:
    """This computer's memory (RAM; on a Mac also the GPU's)."""
    return round(portable.memory_bytes() / 2 ** 30, 1)


def llm_room() -> dict:
    """How much memory the studio's models can share here: on a Mac 70% of the unified memory (macOS lets the GPU use about
    three quarters, and the rest of the system needs some); with an NVIDIA GPU its VRAM less 1 GB; else (CPU only) half
    the RAM. where: mac, gpu or cpu."""
    if config.backend() == "cuda":
        gpus = config.nvidia_gpus()
        if gpus:
            return {"where": "gpu", "name": gpus[0]["name"], "total_gb": gpus[0]["vram_gb"], "room_gb": round(gpus[0]["vram_gb"] - 1, 1)}
        return {"where": "cpu", "name": "", "total_gb": memory_gb(), "room_gb": round(memory_gb() * 0.5, 1)}
    return {"where": "mac", "name": "", "total_gb": memory_gb(), "room_gb": round(memory_gb() * 0.7, 1)}


def default_speech() -> str:
    """Prefer earlier narrators that fit in memory, falling back to the catalogue default."""
    narrators = [m for m in entries() if m.get("speech")]
    if not narrators:  # none runs here (native Windows): the studio still needs a name for the narrator it is without
        narrators = [m for m in entries(config.backend()) if m.get("speech")]
    return next(m["id"] for m in narrators if m.get("default") or fit(m["memory_gb"], llm_room()["room_gb"]) == "fits")


def fit(need_gb, room_gb) -> str:
    """fits (in memory with room to spare), tight (up to a quarter over: it runs, partly on the CPU or with the system
    swapping, so slowly) or too_large."""
    if need_gb <= room_gb:
        return "fits"
    return "tight" if need_gb <= room_gb * 1.25 else "too_large"


def _bytes_on_disk(model) -> int:
    kind = model["weights"][0]
    if kind == "files":  # only the model's own files: the folder is shared with what the library keeps there
        from kakapo.runtime import files

        return files.on_disk(model["weights"][2](), model["weights"][1])
    if kind == "dir":
        folders = directories(model)
    elif kind == "cache":
        folders = [cache_folder(r) / "blobs" for r in model["weights"][1]]
    else:
        folders = [config.separator_dir()]
    total = 0
    for folder in folders:
        for root, _, filenames in os.walk(folder):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    return total


def status(model) -> dict:
    name, url = model["licence_name"], model["licence_url"]
    ready, installed = env_state(model)
    weights = weights_ready(model)
    return {k: model[k] for k in ("id", "name", "task", "about", "mb", "memory_gb")} | {
        "backend": config.backend(), "measured": bool(model.get("measured")),
        "default": model["id"] == default_speech() if model["task"] == "speech" else bool(model.get("default")), "licence": name, "licence_url": url,
        "env": model["env"], "env_ready": installed, "weights_ready": weights,
        "package_ready": ready, "installed": installed and ready and weights,
        "source": _source(model)} | (llm_status(model) if model["task"] == "llm" else {})


def env_state(model) -> tuple:
    """(package ready, environment ready) of a model: its named environment's, or, for a variant whose environment is
    made from a lock (one run by a runtime), as set-up finds the plugin's."""
    if model["env"]:
        return package_ready(model["env"]), env_ready(model["env"])
    from kakapo.runtime import setup

    plugin = _bundled(model["backend"])[0].get(model["plugin"])
    return True, plugin is not None and setup.env_ready(plugin)


def _source(model) -> str:
    """Where a model's weights come from, in a few words: its Hugging Face repos, the hosts of its files, or audio-separator."""
    kind, what = model["weights"][0], model["weights"][1]
    if kind == "cache":
        return ", ".join(what)
    if kind == "dir":
        return what
    if kind == "files":
        from urllib.parse import urlparse

        return ", ".join(dict.fromkeys(urlparse(f.url).netloc for f in model["weights"][1]))
    return "audio-separator"


def llm_status(model) -> dict:
    """A chat model's folder, and whether it is the chat model the studio uses now."""
    folder, now = Path(model["weights"][2]()), config.llm_path()
    folder = folder.parent.resolve() / folder.name  # as config.llm_folders() names it (the folder itself may be a link)
    return {"folder": str(folder), "in_use": weights_ready(model) and now is not None and now.resolve() == folder.resolve()}


def catalogue() -> list:
    return [status(m) for m in entries()]


# ---------------- installing
def env_commands(env) -> list:
    """Create the named runtime independently of the model requesting it."""
    if not package_available(env):
        raise RuntimeError(f"Enable the optional {worker_package(env)} package with KAKAPO_PACKAGES first.")
    version, python, req, extra = envs()[env]
    tool = uv()
    if not tool:
        raise RuntimeError("uv is needed to set up environments: run scripts/install.sh, or see https://docs.astral.sh/uv/")
    if not req.exists():
        raise RuntimeError(f"{req} is missing: environments are set up from the kakapo source folder")
    venv = str(Path(python()).parents[1])
    lines = [x for x in req.read_text().splitlines() if x.strip() and not x.startswith(("#", "-e "))]  # editable lines come from `extra`
    pins = config.workspace() / "work" / f"pins-{env}.txt"
    cmds = [[tool, "venv", "--allow-existing", "--python", version, venv],
            ["write", str(pins), "\n".join(lines) + "\n"],
            [tool, "pip", "install", "--python", python(), "-r", str(pins)]]
    if extra:
        cmds.append([tool, "pip", "install", "--python", python(), "--no-deps", *extra])
    if env == "main":
        cmds.append([tool, "pip", "install", "--python", python(), "-e", f"{REPO}[pipeline,studio,books,llm]"])
    cmds.extend(package_commands(env))
    return cmds


def package_commands(env):
    """Also used to upgrade a pre-existing environment without rebuilding it."""
    cmds = []
    if config.backend() == "mlx" and env in text_modules.SOURCES:
        cmds.append([env_python(env), "-I", text_modules.__file__, env])
    if name := worker_package(env):
        cmds.append(package_command(env, name))
    return cmds


def worker_package(env):
    return PACKAGES.get(env, {}).get("package")


def package_command(env, name) -> list:
    """Install the runtime code. Its lock already supplies the dependencies."""
    tool, folder = uv(), package_folder(name)
    if not tool:
        raise RuntimeError("uv is needed to set up environments: run scripts/install.sh.")
    if not package_available(env):
        raise RuntimeError(f"Missing or incomplete optional worker package at {folder}. Check KAKAPO_PACKAGES.")
    return [tool, "pip", "install", "--python", env_python(env), "--no-deps", "--reinstall", str(folder)]


def download_command(model) -> list:
    """The command that downloads a model's weights (resumes a stopped download)."""
    kind = model["weights"][0]
    if module := model.get("downloader"):
        return [env_python(model["env"]), "-m", module, model["weights"][1], *map(str, directories(model))]
    if kind == "dir":  # ("dir", repo, folder function[, patterns of the files not downloaded[, of the only ones downloaded]])
        skip = list(model["weights"][3]) if len(model["weights"]) > 3 else []
        only = list(model["weights"][4]) if len(model["weights"]) > 4 else []
        if only or model.get("revision"):
            opts = {"ignore_patterns": skip or None}
            if only:
                opts["allow_patterns"] = only
            if model.get("revision"):
                opts["revision"] = model["revision"]
            code = ("import json, sys; from huggingface_hub import snapshot_download as s; s(sys.argv[1], local_dir=sys.argv[2], **json.loads(sys.argv[3]));"
                    f" open(sys.argv[2] + '/{DONE_MARK}', 'w').close()")
            return [env_python("main"), "-c", code, model["weights"][1], str(model["weights"][2]()), json.dumps(opts)]
        code = ("import sys; from huggingface_hub import snapshot_download as s; s(sys.argv[1], local_dir=sys.argv[2],"
                f" ignore_patterns=sys.argv[3:] or None); open(sys.argv[2] + '/{DONE_MARK}', 'w').close()")
        return [env_python("main"), "-c", code, model["weights"][1], str(model["weights"][2]()), *skip]
    if kind == "cache":
        code = "import sys; from huggingface_hub import snapshot_download as s; [s(r) for r in sys.argv[1:]]"
        return [env_python("main"), "-c", code, *model["weights"][1]]
    if kind == "files":
        from kakapo.runtime import files

        return files.command(model["weights"][2](), model["weights"][1])
    code = ("import sys; from audio_separator.separator import Separator;"
            " Separator(model_file_dir=sys.argv[1], output_dir=sys.argv[1]).download_model_files(sys.argv[2])")
    return [env_python("separate"), "-c", code, str(config.separator_dir()), model["weights"][1]]


def _forget(sources):
    record = _record()
    record["removed"] = sorted(set(record.get("removed", [])) | set(sources))
    for key in ("started", "done"):
        record[key] = [r for r in record.get(key, []) if r not in sources]
    for source in sources:
        record.get("cache_receipts", {}).pop(source, None)
    _save_record(record)


def _inside(path, root):
    """Require lexical containment as well as a real path with no redirected parent."""
    path, root = Path(path).absolute(), Path(root).absolute()
    if path == root or not path.is_relative_to(root) or ".." in path.parts:
        return False
    # The workspace may be reached through a system alias such as /tmp on macOS.
    # From the workspace (or the configured external root) down, reject even
    # links pointing back into the same tree, including Windows junctions.
    base = config.workspace()
    if not root.is_relative_to(base):
        base = root
    while path != base:
        if portable.is_link(path):
            return False
        path = path.parent
    return not portable.is_link(base)


def _managed_hub():
    hub = hf_cache().absolute()
    return (hub == config.models_dir().absolute() / "hub" and _inside(hub, config.models_dir())
            and hub.resolve() != shared_hf_cache().resolve())


def _cache_stamp(folder):
    """Bind an install receipt to this repository and its exact entries, without re-reading weights."""
    if not _managed_hub() or folder.absolute().parent != hf_cache().absolute() or portable.is_link(folder) or not folder.is_dir():
        return None
    digest = hashlib.sha256(os.fsencode(folder.resolve()))
    try:
        pending = [folder]
        while pending:
            directory = pending.pop()
            for path in sorted(directory.iterdir()):
                st = path.lstat()
                relative = path.relative_to(folder)
                linked = portable.is_link(path)
                if not linked and path.is_dir():
                    pending.append(path)
                    # HF adds negative lookups and updates refs while reading an installed model.
                    # Keep every payload directory in the receipt, ignoring directory timestamps.
                    if relative.parts[0] in (".no_exist", "refs"):
                        continue
                    identity = (st.st_dev, st.st_ino)
                else:
                    if not linked and path.is_file():
                        if path.name == ".DS_Store" or (relative.parts[0] == ".no_exist" and not st.st_size):
                            continue
                        if relative.as_posix() == "refs/main" and st.st_size <= 42 and re.fullmatch(rb"[0-9a-f]{40}", path.read_bytes().strip()):
                            continue
                    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
                digest.update(repr((str(relative), *identity)).encode("utf-8", "surrogatepass"))
    except OSError:
        return None
    return digest.hexdigest()


def _unregistered(*paths):
    from kakapo.runtime import external

    try:
        external.guard(*paths)
    except OSError:
        return False
    return True


def _adopted_link(path):
    """Only the link created under our own Hub cache is removable, never its shared target."""
    path = Path(path).absolute()
    return (path.is_symlink() and path.parent == hf_cache().absolute() and path.name.startswith("models--")
            and _managed_hub() and path.resolve() == (shared_hf_cache() / path.name).resolve())


def _managed_path(path):
    """One ownership policy for the storage inventory and destructive operations."""
    path, hub = Path(path).absolute(), hf_cache().absolute()
    if _adopted_link(path):
        return True
    if not _inside(path, config.models_dir()):
        return False
    if not path.is_relative_to(hub):
        return True
    if not _managed_hub() or path == hub:
        return False
    if path.parent != hub or not path.name.startswith("models--"):
        return True
    if any(portable.is_link(path / name) for name in ("blobs", "snapshots")):
        return False
    from kakapo import llm_providers

    # Chat choices use plain paths. A role can point into a cached snapshot
    # even when the enclosing repository is listed as an old, unused cache.
    if any(choice and choice.resolve().is_relative_to(path.resolve()) for choice in (config.llm_chosen(), config.reviewer_chosen(), llm_providers.folder())):
        return False
    repo = path.name.removeprefix("models--").replace("--", "/")
    receipt = _record().get("cache_receipts", {}).get(repo)
    if receipt:
        return receipt == _cache_stamp(path)
    if (path / "snapshots").is_dir() and len(list((path / "snapshots").iterdir())) > 1:
        return False  # never discard other revisions as a side effect of plugin uninstall
    if path.is_dir() and any(p.name not in {"blobs", "snapshots", "refs", ".no_exist", ".DS_Store"} for p in path.iterdir()):
        return False
    # Older versions had no per-file receipt. Only the workspace's own default
    # cache has the legacy uninstall contract, never a custom/shared model root.
    return config.models_dir().absolute() == config.workspace() / "work/models"


def removal_check():
    """Snapshot protected files once per inventory. Deletion always checks the live registry again."""
    from kakapo.runtime import external

    try:
        protected = external.protected()
    except OSError:
        return lambda path: False

    def available(path):
        try:
            if not _managed_path(path):
                return False
            if not protected:
                return True
            real = Path(path).resolve()
            return not any(external.within(real, p) or external.within(p, real) for p in protected)
        except OSError:
            return False

    return available


def require_removable(paths):
    from kakapo.runtime import external

    present = [p for p in paths if os.path.lexists(p)]
    if present:
        external.guard(*present)
        if not all(map(_managed_path, present)):
            raise OSError("These model files are shared, external or changed. Remove them in their original location.")


def _check_workspace_files(paths, *, workspace=None):
    """Some older bundled installers keep their own files elsewhere in this workspace."""
    from kakapo.runtime import external

    paths = [Path(p) for p in paths if os.path.lexists(p)]
    if not paths:
        return
    external.guard(*paths)
    for path in paths:
        if path.absolute().is_relative_to(config.models_dir().absolute()) or path.absolute().is_relative_to(hf_cache().absolute()):
            if not _managed_path(path):
                raise OSError("Cannot remove shared, external or changed model files.")
        elif workspace is not None and workspace != config.workspace():
            # A CLI action may target a different workspace. Only its own plugin weights are eligible.
            if not path.is_relative_to(workspace / "work/models/plugins") or not _inside(path, workspace):
                raise OSError("Cannot remove files outside the selected workspace’s plugin weights.")
        elif not _inside(path, config.workspace()):
            raise OSError("Cannot remove files outside Kakapo storage or inside linked folders.")


def remove_folder(folder, *, workspace=None):
    """Check again at the filesystem boundary. No operation follows a linked parent."""
    from kakapo.runtime import external

    folder = Path(folder)
    if folder.is_symlink():
        if not _adopted_link(folder):
            _check_workspace_files([folder.parent], workspace=workspace)
        external.guard(folder)
        folder.unlink()
    elif folder.exists():
        _check_workspace_files([folder], workspace=workspace)
        shutil.rmtree(folder)


def _shared_store():
    """The pipeline pins Hub 2.4. Older releases without a shared store need no collection."""
    try:
        from huggingface_hub.utils import _shared_blobs
    except ImportError:
        return None
    return _shared_blobs


def unused_blobs(can_remove=None):
    """Require both a readable, unreferenced Hub manifest and no live repo link, even with a stale manifest."""
    hub = hf_cache()
    store = _shared_store()
    # Only the default workspace cache is ours to sweep for unclaimed files.
    if config.models_dir().absolute() != config.workspace() / "work/models" or not _managed_hub() or portable.is_link(hub / "blobs"):
        return {}
    if not store or not store.is_shared_blobs_dir(hub / "blobs"):
        return {}
    unused = store.unreferenced_shared_blobs(hub)
    if unused:
        for link in hub.glob("*--*/blobs/*"):
            if link.is_symlink():
                unused.pop(link.resolve(), None)
    can_remove = can_remove or removal_check()
    return {path: data for path, data in unused.items() if can_remove(path) and not portable.is_link(path.with_suffix(".refs"))}


def collect_blobs(paths):
    """Recheck the inventory, then let Hub validate references under the per-blob lock."""
    paths = list(paths)
    require_removable(paths)
    store = _shared_store()
    available = unused_blobs()
    for path in paths:
        if path in available:
            store.sweep_shared_blob(path, cache_dir=hf_cache())
            if path.exists() and path in unused_blobs():
                raise OSError(f"Could not delete {path}")


def _cache_targets(repo):
    """Preflight both the repo directory and the shared objects it may release."""
    folder = cache_folder(repo)
    if folder.parent != hf_cache():
        raise OSError("Invalid repository folder.")
    require_removable([folder])
    if _adopted_link(folder):
        return set()
    targets = set()
    if folder.is_dir() and (folder.parent / "blobs/.huggingface-shared-blobs").exists():
        if portable.is_link(folder.parent / "blobs"):
            raise OSError("Cannot collect shared weights in a linked store.")
        store = _shared_store()
        if not store or not store.is_shared_blobs_dir(folder.parent / "blobs"):
            raise OSError("Cannot verify shared weights. Check the Hugging Face cache and library version.")
        for link in (folder / "blobs").glob("*"):
            if target := store.shared_blob_target(link, folder.parent):
                targets.add(target)
    require_removable(targets)
    return targets


def remove_cache(repo):
    """Only collect store files referenced by this repo before its removal."""
    targets = _cache_targets(repo)
    remove_folder(cache_folder(repo))
    _forget([repo])
    if targets:
        collect_blobs(targets)


def remove(model):
    """Delete a model's downloaded weights (not its environment, which other models may share)."""
    kind = model["weights"][0]
    if kind == "dir":
        folder, *shared = directories(model)
        if folder.exists() and not folder.absolute().is_relative_to(config.models_dir().absolute()):
            # Custom bundled installers may provide their own workspace location.
            # User overrides are never proof that a model belongs to this install.
            overrides = ("KAKAPO_SPEECH_WEIGHTS", "KAKAPO_CUDA_WEIGHTS")
            if any(os.getenv(k) and folder.is_relative_to(Path(os.environ[k]).expanduser()) for k in overrides) or not (folder / DONE_MARK).is_file():
                raise OSError("Cannot remove weights from a user-supplied model directory.")
        paths = [folder]
        for path in shared:
            users = (directories(m) for m in entries() if m.get("shared"))
            if not any(path in others and other != folder and other.exists() for other, *others in users):
                paths.append(path)
        _check_workspace_files(paths)
        for path in paths:
            remove_folder(path)
    elif kind == "cache":
        if len(model["weights"][1]) > 1:
            for repo in model["weights"][1]:
                _cache_targets(repo)
        for r in model["weights"][1]:
            remove_cache(r)
    elif kind == "files":  # its own files only, never the rest of the folder (PyTorch's hub cache keeps others' too)
        from kakapo.runtime import files

        hub = model["weights"][2]()
        paths = files.targets(hub, model["weights"][1])
        _check_workspace_files(paths)
        if paths and not Path(hub).is_relative_to(config.models_dir()) and not all(files._noted(hub, f) for f in model["weights"][1]):
            raise OSError("Cannot remove unverified files from a shared PyTorch cache.")
        for p in paths:
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        _forget(["hub/" + f.path for f in model["weights"][1]])
    else:
        matches = list(config.separator_dir().glob(Path(model["weights"][1]).stem + ".*"))
        require_removable(matches)
        for f in matches:
            f.unlink()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo models", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    from kakapo import narrators  # here: it imports this module
    from kakapo.services import speak

    i = sub.add_parser("install", help="set up and download one or more models")
    known = ([m["id"] for b in ENV_HOMES for m in entries(b)] + [speak.model_id(p) for p in speak.narrators(_bundled()[0])]
             + [p.manifest.catalogue["id"] for p in _bundled()[0].plugins() if p.manifest.catalogue.get("id")])  # one with no build here is told why
    i.add_argument("ids", nargs="+", choices=list(dict.fromkeys(known)))
    i.add_argument("--narrate", action="store_true", help="the first narrator among them is the one to start with, unless one was chosen before")
    i.add_argument("--accept", action="store_true", help=argparse.SUPPRESS)  # no longer needed: kept so older scripts still run
    e = sub.add_parser("env", help="only create an environment")
    e.add_argument("names", nargs="+", choices=list(envs()))
    c = sub.add_parser("choose", help="compare the narrators for this computer and pick one")
    c.add_argument("--if-needed", action="store_true", help="ask only when no narrator is ready")
    a = ap.parse_args(argv)
    config.enter_workspace()
    from kakapo.runtime import registry as rg
    from kakapo.runtime import setup as su

    if a.cmd == "env":
        for name in a.names:
            if name == "main" and portable.WINDOWS:  # made by the desktop app, or by scripts/install.sh elsewhere
                raise SystemExit("main is Kakapo's own environment. On Windows it comes with the desktop app; the others can be set up here.")
            if env_ready(name) and package_ready(name):
                print(f"{name}: ready ({env_python(name)})")
                continue
            for cmd in env_commands(name):
                print("+", " ".join(cmd[:2] if cmd[0] == "write" else cmd), flush=True)
                try:
                    su.run_command(cmd, log=lambda line: print(line, flush=True))
                except RuntimeError:
                    raise SystemExit(f"setting up {name} failed") from None
        return
    if a.cmd == "choose":
        narrators.choose(rg.load(), config.workspace(), if_needed=a.if_needed)
        return
    if a.cmd == "install":
        reg = rg.load()
        by_id = {m["id"]: m for m in entries()}
        for mid in a.ids:
            p = reg.get(by_id[mid]["plugin"]) if mid in by_id else speak.find(reg, mid)
            narrates = p is not None and speak.narrates(p)
            if mid not in by_id and not (narrates and p.variant.network != "loopback"):
                candidate = next((p for p in reg.plugins() if p.source == "bundled" and p.manifest.catalogue.get("id") == mid), None)
                if candidate and candidate.variant and candidate.variant.network == "loopback":
                    raise SystemExit(f"{candidate.name} uses a server on this computer. In Models, choose {candidate.name} → Connect local server.")
                if candidate and candidate.variant is None:
                    raise SystemExit(su.state(candidate)["next"]["en"])
                raise SystemExit(f"No installable build for {mid}. Run `kakapo models` to see available downloads.")
            m = by_id.get(mid) or {"name": p.name, "task": "speech", "licence_name": p.manifest.licence.weights, "licence_url": p.manifest.licence.url}
            print(f"{m['name']} is under the {m['licence_name']} ({m['licence_url']}).", flush=True)  # said, never asked
            try:
                su.set_up(p, progress=narrators.progress_printer(mid))
            except su.SetupError as ex:
                raise SystemExit(f"{mid} failed:\n{ex}") from None
            if a.narrate and narrates:  # the first one named, and never over an earlier choice
                a.narrate = False
                narrators.remember(config.workspace(), speak.model_id(p), replace=False)
            print(f"{mid}: installed. " + {"speech": "Choose it under Models in the studio (a running studio sees it at once).",
                                            "llm": "It is the chat model when no other is chosen; else choose it under Models in the studio.",
                                            "designing": "Design a voice under Speakers (Design a Voice), or let a book's casting design the voices no recorded one fits."}
                  .get(m["task"], "The studio uses it when a step needs it."))
        return
    gpus = config.nvidia_gpus()
    where = {"mlx": "the Apple GPU (MLX builds)", "cuda": f"{gpus[0]['name']}, {gpus[0]['vram_gb']:g} GB (CUDA builds)" if gpus
             else "no NVIDIA GPU found: the CUDA builds would run on the CPU, very slowly"}[config.backend()]
    print(f"Models for {where}; memory is {'VRAM' if config.backend() == 'cuda' else 'GPU memory'}, ~ = estimate\n")
    for s in catalogue():
        mark = ("in use" if s.get("in_use") else "installed") if s["installed"] else ("environment ready" if s["env_ready"] else "not installed")
        mem = f"{'' if s['measured'] else '~'}{s['memory_gb']} GB"
        print(f"{s['id']:19} {s['mb'] / 1000:5.1f} GB  {mem:>6} memory  {mark:24} {s['licence']}")
    path = config.llm_path()
    print(f"\nChat model: {config.llm_label(path)}  ({path})" if path else
          f"\nChat model: none yet. Download one (kakapo models install director-0.8b), or put a model's folder in {config.llm_dir()}")
    for other in config.llm_folders():
        if other != path:
            print(f"            {config.llm_label(other)}  ({other}): choose it under Models in the studio")
    print("Download a model:  kakapo models install <id>   (or in the studio: Models -> Manage Models...)")


if __name__ == "__main__":
    main(sys.argv[1:])
