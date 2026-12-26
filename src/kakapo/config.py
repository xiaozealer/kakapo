"""Settings shared by every command.

All data lives in one *workspace* folder (default: the current directory); every relative path used by this package
(`work/`, `outputs/`, `clone/`, `studio/`, `deliverables/`) is relative to it. Commands change into the workspace when
they start, so they can be run from anywhere.

Environment variables (all optional):
  KAKAPO_WORKSPACE        the data folder
  KAKAPO_BACKEND          mlx | cuda: which builds of the speech and editing models run (default: mlx on a Mac with Apple
                               silicon, else cuda: PyTorch on the NVIDIA GPU, or on the CPU when there is none)
  KAKAPO_DEVICE           mps | cuda | cpu for the audiobook steps' PyTorch libraries (default: the best one available)
  KAKAPO_MODELS           the one folder every downloaded model is kept in (default <workspace>/work/models): the speech
                               weights (speech_mlx, speech_cuda), the chat models (chat), music removal (separator) and the
                               models libraries fetch from Hugging Face by name (hub: HF_HUB_CACHE is set to it)
  KAKAPO_LLM_PATH         folder of the chat model, which the studio runs itself (kakapo.llm_builtin: mlx-lm on Apple
                               silicon, PyTorch on an NVIDIA GPU or the CPU), in Hugging Face format (or MLX, on a Mac)
                               (default: the last by name of the model folders in <models>/chat)
  KAKAPO_ASSISTANT        what holds AI Kakapo's conversation and calls its tools: a model folder, plugin:<id>
                               or endpoint:<address of a model server on this computer>#<model> (kakapo.llm_providers)
                               (default: the chat model; the chat model keeps every other text step)
  KAKAPO_SPEECH_PYTHON    override the speech worker interpreter
  KAKAPO_SPEECH           the speech model to start with: a speak/1 plugin's [catalogue] speech id (drama3, voxcpm2,
                               2.0) or plugin id (default: the model last chosen under Models, else the first set up)
  KAKAPO_SPEECH_WEIGHTS   where the converted (MLX) speech weights are kept (default <models>/speech_mlx)
  KAKAPO_CUDA_WEIGHTS     where the official IndexTTS checkpoints for the CUDA worker are kept (default <models>/speech_cuda)
  KAKAPO_PIPELINE_PYTHON  python of the pipeline environment, for building uploaded voices (default <workspace>/.venv/bin/python)
  KAKAPO_LISTENING_PYTHON  python of the PyTorch environment of the director, Paraformer, emotion and quality models, where the
                       pipeline environment has no PyTorch (default: the one Kakapo sets up in work/runtimes)
  KAKAPO_SEPARATE_PYTHON  override the music-removal worker interpreter
  KAKAPO_DIARIZE_PYTHON   python of the speaker-diarization environment (default: the VoxCPM2 environment, voxcpm_python)
  KAKAPO_PIPELINE_BACKEND mlx (default with the mlx backend) or pytorch: run the networks of the audiobook steps in MLX
  KAKAPO_BANK             the voice bank to use (default: the one last chosen in the studio, else the audiobook's; tts/banks.py)
  KAKAPO_REVIEW_CALIBRATION absolute path to an optional local Reviewer calibration JSON, read once at startup
  KAKAPO_FEEDBACK         off: keep no record of the takes made and kept (default on; studio/feedback/takes.jsonl, kakapo/feedback.py;
                               on this computer only)
  KAKAPO_IDLE_UNLOAD_S    unload the speech model after this many idle seconds (default 1800; 0 = never; Unload when idle under Models)
  KAKAPO_REF_CLIPS        clips of a voice a speech model that hears several is given, the line's own first, 1-5 (default
                               3; Voice clips under Models)
  KAKAPO_BATCH            lines of a chapter a speech model with a batch option makes at once, one of its choices
                               (default: the model's own; Batch under Models)
  KAKAPO_DIRECTION        how strongly every line's direction is applied, 0-1 (default 0.8; the studio's Strength under Models sets it; tts/degree.py)
  KAKAPO_WORKER_MAX_GROWTH restart the speech worker when its live GPU memory passes this multiple of its level after the first line (default 1.5; 0 = never)
  KAKAPO_PAD_FRAMES       pad the decoder and vocoder inputs to multiples of this many frames so compiled functions are reused (default 128; 0 = off)
  KAKAPO_DECODER_STEPS    flow-matching decoder steps (default 16; the model's own default is 25)
  KAKAPO_DOTS_PYTHON      python of the dots.tts.edit environment, for editing recordings (default <workspace>/work/runtimes/edit-cuda-py313/bin/python)
  KAKAPO_DOTS_MLX_PYTHON  python of the MLX editing environment (default <workspace>/work/runtimes/edit-mlx-py313/bin/python); its weights are
                               KAKAPO_SPEECH_WEIGHTS/dots_edit (plugins/dots.tts-edit/dots_mlx/convert.py)
  KAKAPO_DOTS_MLX_DTYPE   float32 (default; matches the PyTorch worker) or bfloat16 for the MLX editor's compute
"""
import functools
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from kakapo import portable

PACKAGE_PARENT = Path(__file__).resolve().parents[1]  # the folder that holds the `kakapo` package (for child processes)


def _env(name, default):
    return os.environ.get(name) or default


def workspace() -> Path:
    return Path(_env("KAKAPO_WORKSPACE", os.getcwd())).expanduser().resolve()


def enter_workspace() -> Path:
    """Make the workspace the current directory (the package uses workspace-relative paths) and return it. The models
    folder is made this process's (use_models_dir), and models kept in the earlier places are brought into it."""
    w = workspace()
    if not w.is_dir():
        raise SystemExit(f"workspace folder not found: {w} (set KAKAPO_WORKSPACE or run from the workspace)")
    os.chdir(w)
    use_models_dir()
    from kakapo import models  # here: models imports this module

    models.centralize()
    return w


def models_dir() -> Path:
    """The one folder every model the studio downloads is kept in (KAKAPO_MODELS; default <workspace>/work/models):
      speech_mlx/   the MLX speech and editing weights: Drama 3, IndexTTS, dots.tts.edit
      speech_cuda/  the official IndexTTS checkpoints and their helper models, for an NVIDIA GPU
      chat/         the chat models, one folder each
      separator/    the music-removal model
      hub/          the models libraries fetch from Hugging Face by name (VoxCPM2, FunASR, Whisper, MERaLiON-SER, Nemotron 3 Diarization)
      torch/        what PyTorch's hub fetches (the quality scorer, UTMOS)"""
    return Path(_env("KAKAPO_MODELS", str(workspace() / "work/models"))).expanduser()


def runtimes_dir() -> Path:
    """Where managed runtime libraries are installed (runtime/runtime_manager.py), outside the repository and every
    workspace, so their code is never part of either and every workspace shares them: KAKAPO_RUNTIMES, else
    ~/Library/Application Support/Kakapo/runtimes on a Mac, %LOCALAPPDATA%/Kakapo/runtimes on Windows and $XDG_DATA_HOME/kakapo/runtimes elsewhere."""
    if explicit := os.environ.get("KAKAPO_RUNTIMES"):
        return Path(explicit).expanduser()
    if portable.WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or "~/AppData/Local").expanduser() / "Kakapo" / "runtimes"
    if sys.platform == "darwin":
        return Path("~/Library/Application Support/Kakapo/runtimes").expanduser()
    return Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "kakapo" / "runtimes"


def hub_dir() -> Path:
    """The Hugging Face cache the studio's models are downloaded into: HF_HUB_CACHE when the user set one, else
    models_dir()/hub."""
    return Path(_env("HF_HUB_CACHE", str(models_dir() / "hub"))).expanduser()


def torch_dir() -> Path:
    """PyTorch's cache for the studio (its hub: the quality scorer): TORCH_HOME when the user set one, else models_dir()/torch."""
    return Path(_env("TORCH_HOME", str(models_dir() / "torch"))).expanduser()


def separator_dir() -> Path:
    """Where the music-removal model is kept (models_dir()/separator)."""
    return models_dir() / "separator"


def use_models_dir():
    """Make the models folder this process's, and so that of the processes it starts: the libraries then download into
    it (HF_HUB_CACHE, TORCH_HOME) instead of the shared caches in the home folder, and a step run in another workspace
    (building a bank) finds the same models (KAKAPO_MODELS). What the user set is kept. Called before the libraries
    are imported."""
    os.environ.setdefault("KAKAPO_MODELS", str(models_dir()))
    os.environ.setdefault("HF_HUB_CACHE", str(models_dir() / "hub"))
    os.environ.setdefault("TORCH_HOME", str(models_dir() / "torch"))


BACKENDS = ("mlx", "cuda")


def apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


@functools.lru_cache(maxsize=1)
def nvidia_gpus() -> tuple:
    """The NVIDIA GPUs nvidia-smi lists, as ({"name", "vram_gb", "driver"}, ...); () when there is no driver or GPU.
    Asked once per process; PyTorch is not needed."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return ()
    try:
        out = subprocess.run([smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    gpus = []
    for line in out.strip().splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) == 3:
            try:
                gpus.append({"name": parts[0], "vram_gb": round(float(parts[1]) / 1024, 1), "driver": parts[2]})
            except ValueError:
                pass
    return tuple(gpus)


def host_backends() -> tuple[str, ...]:
    """Usable local compute backends in preference order. Plugin manifests specify the builds for each."""
    forced = os.environ.get("KAKAPO_BACKEND", "").strip().lower()
    if forced in BACKENDS:
        return forced, "cpu"
    if forced == "cpu":
        return ("cpu",)
    if apple_silicon():
        return "mlx", "cpu"
    return ("cuda", "cpu") if nvidia_gpus() else ("cpu",)


def backend() -> str:
    """Which builds of the speech and editing models run here (KAKAPO_BACKEND): "mlx" on a Mac with Apple silicon
    (the MLX ports: tts/mlx_backend, mlx-audio, dots-tts-mlx), "cuda" everywhere else (the makers' own PyTorch code: IndexTTS,
    OpenBMB's voxcpm, dots.tts; on the NVIDIA GPU, or on the CPU, very slowly, when there is none). The Models sheet offers
    the builds of this backend and the speech engine starts their workers."""
    # The PyTorch distribution also contains the CPU fallback for the legacy speech workers.
    b = (os.environ.get("KAKAPO_BACKEND") or host_backends()[0]).strip().lower()
    if b == "cpu":
        b = "cuda"
    if b not in BACKENDS:
        raise SystemExit(f"KAKAPO_BACKEND must be one of {', '.join(BACKENDS)}, not {b!r}")
    return b


def device() -> str:
    """The compute device for the audiobook steps' PyTorch libraries (FunASR, the quality scorer):
    KAKAPO_DEVICE, else forced CPU, else Apple GPU, CUDA or CPU. The speech model does not use PyTorch."""
    forced = os.environ.get("KAKAPO_DEVICE")
    if forced:
        return forced
    if os.environ.get("KAKAPO_BACKEND", "").strip().lower() == "cpu":
        return "cpu"
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def llm_dir() -> Path:
    """Where chat models are kept and looked for when no folder is set: models_dir()/chat, one folder per model."""
    return models_dir() / "chat"


LLM_FOLDERS = {"director-0.8b": "kakapo-director-0.8b", "director-2b": "kakapo-director-2b"}  # catalogue id -> its folder in llm_dir()


def _snapshot_repo(path: Path) -> str:
    """Recognize Hub snapshot paths without treating every sibling revision as a new chat model."""
    repo = path.parent.parent.name
    if path.parent.name == "snapshots" and re.fullmatch(r"models--[\w.-]+", repo):
        return repo[8:].replace("--", "/")
    return ""


def llm_label(folder) -> str:
    """Display name only. Keep the original path for selection, loading and model provenance."""
    if repo := _snapshot_repo(Path(folder)):
        return f"{repo} · {Path(folder).name[:8]}"
    name = Path(folder).name
    match = re.fullmatch(r"moss(?:[ _-]audio)?[ _-]?(4|12)b", name, re.IGNORECASE)
    return f"Director {match[1]}B" if match else name


def llm_download_dir(model_id) -> Path:
    """Where a chat model of the Models catalogue is downloaded: a folder of its own in llm_dir(), so llm_folders() finds it."""
    return llm_dir() / LLM_FOLDERS[model_id]


def is_llm_folder(path) -> bool:
    """True for a folder holding a chat model the studio can load itself: config.json, a tokenizer and safetensors weights
    (Hugging Face format as a fine-tune is saved, or an MLX conversion)."""
    p = Path(path)
    return (p / "config.json").is_file() and (p / "tokenizer.json").is_file() and any(p.glob("*.safetensors"))


def llm_folders() -> list:
    """The chat model folders the studio can choose between: those in llm_dir(), and the one set (KAKAPO_LLM_PATH)
    with the folders beside it, so a newer checkpoint put next to the one in use can be chosen. By name."""
    from kakapo import llm_providers

    parents = [llm_dir()]
    found = {}
    for folder in (llm_chosen(), llm_providers.folder(), reviewer_chosen()):
        if not folder:
            continue
        if not _snapshot_repo(folder):
            parents.append(folder.parent)
        elif is_llm_folder(folder):
            found[str(folder.resolve())] = folder
    for parent in parents:
        try:
            for p in sorted(parent.iterdir()):
                if is_llm_folder(p):  # by its place here: a folder may be a link to a model kept elsewhere
                    found.setdefault(str(p.resolve()), parent.resolve() / p.name)
        except OSError:
            continue
    return sorted(found.values(), key=lambda p: (p.name, str(p)))


def _chosen(variable, setting):
    """A choice named by an environment variable, else by the studio's settings; "" when none was made."""
    text = os.environ.get(variable)
    if not text:
        from kakapo.settings import WorkspaceSettings

        try:
            text = WorkspaceSettings(workspace()).read().get(setting)
        except (OSError, ValueError):
            text = None
    return str(text or "").strip()


def llm_chosen():
    """The chat model folder the user chose: KAKAPO_LLM_PATH, else the one chosen in the studio (kept in
    studio/custom/settings.json, so the command-line steps use the same model as the studio); None when none was chosen.
    By its place, not where a link leads."""
    path = _chosen("KAKAPO_LLM_PATH", "llm_path")
    if not path:
        return None
    p = Path(path).expanduser()
    return p.parent.resolve() / p.name


def reviewer_chosen():
    """An independent local reviewer, or None to follow the Director."""
    path = _chosen("KAKAPO_REVIEWER_PATH", "reviewer_path")
    return Path(path).expanduser().absolute() if path else None


def reviewer_path():
    return reviewer_chosen() or llm_path()


def local_translation():
    """Whether a compatible installed local language model (the Director's folder) may draft translations through the
    studio's own local chat runtime: off unless chosen (KAKAPO_LOCAL_TRANSLATION, else the studio's setting
    "local_translation"). A dedicated translate/1 model chosen for the step, or asked for, still comes first."""
    return _chosen("KAKAPO_LOCAL_TRANSLATION", "local_translation").lower() in ("1", "true", "on", "yes")


def assistant_choice():
    """What the user chose to hold AI Kakapo's conversation, as written: KAKAPO_ASSISTANT, else the
    studio's setting (kakapo.llm_providers reads it). "" while the assistant uses the chat model, which keeps every
    other text step either way."""
    return _chosen("KAKAPO_ASSISTANT", "assistant")


def llm_path():
    """The chat model's folder: the one chosen (llm_chosen), else the last by name of the model folders in llm_dir();
    None when there is none."""
    if chosen := llm_chosen():
        return chosen
    have = [p for p in llm_folders() if p.parent == llm_dir().resolve()]
    return have[-1] if have else None


STUDIO_PYTHON = "3.13"


def worker_python(name, backend_name=None, *, override=None) -> str:
    """Keep dependency sets isolated. A Python upgrade leaves existing installations untouched."""
    tag = STUDIO_PYTHON.replace(".", "")
    folder = workspace() / "work" / "runtimes" / f"{name}-{backend_name or backend()}-py{tag}"
    return os.path.expanduser(_env(override or f"KAKAPO_{name.upper()}_PYTHON", str(portable.env_python(folder))))


def pipeline_python() -> str:
    """Python of the pipeline environment (FunASR, torch), used by the studio to build an uploaded voice in a child process
    (KAKAPO_PIPELINE_PYTHON; default <workspace>/.venv/bin/python when it exists, else the running python)."""
    default = portable.env_python(workspace() / ".venv")
    return os.path.expanduser(_env("KAKAPO_PIPELINE_PYTHON", str(default) if default.exists() else sys.executable))


def listening_python() -> str:
    """Python of the director, Paraformer, emotion and quality models with PyTorch: the pipeline environment, unless that is
    the running Python and it lacks their packages. So it is with the desktop app, whose own Python is the editor's: they
    get a runtime of their own there."""
    own = pipeline_python()
    if os.path.abspath(own) != os.path.abspath(sys.executable) or has_packages(LISTENING):
        return own
    return listening_runtime()


LISTENING = ("torch", "transformers", "xgrammar", "funasr")  # what those models import


def has_packages(names) -> bool:
    """Whether the running Python has all of these packages. None is imported."""
    return all(importlib.util.find_spec(name) is not None for name in names)


def listening_runtime() -> str:
    """Python of the environment Kakapo sets up for those models."""
    return worker_python("pipeline", "cuda", override="KAKAPO_LISTENING_PYTHON")


def building_python() -> str:
    """Python that builds a voice from recordings (pipeline/addvoice.py, buildbank.py). It measures them with PyTorch, so
    with the desktop app that is the listening models' runtime too. A child it starts is told so in KAKAPO_PIPELINE_PYTHON."""
    return pipeline_python() if backend() == "mlx" else listening_python()


def separate_python() -> str:
    return worker_python("separate")


def diarize_python() -> str:
    """Python the studio runs `kakapo speakers` with (studio/server.py, an upload of several speakers):
    KAKAPO_DIARIZE_PYTHON, default voxcpm_python(), the VoxCPM2 environment of the backend in use. Nemotron 3
    Diarization itself runs in its plugin's worker (diarizer.py), whatever this python is."""
    return os.path.expanduser(_env("KAKAPO_DIARIZE_PYTHON", voxcpm_python()))


def same_disk(a, b) -> bool:
    """Whether two paths are on one disk (volume), so files can be shared between them without copying. A path that is
    not there yet counts as where its nearest existing parent folder is."""
    def dev(p):
        p = Path(p).expanduser().absolute()
        while not p.exists() and p.parent != p:
            p = p.parent
        return os.stat(p).st_dev

    try:
        return dev(a) == dev(b)
    except OSError:
        return False


def uv_cache_dir() -> Path | None:
    """Where uv keeps its cache when the studio makes an environment, or None for uv's own choice.

    uv installs a package into an environment by sharing its files with the cache (copy-on-write), which costs no disk
    and no time; from a cache on another disk it has to copy every file, and says nothing. So: uv's own cache while it
    is on the workspace's disk (what you have downloaded before is used), else <workspace>/work/uv-cache.
    KAKAPO_UV_CACHE names another folder; a UV_CACHE_DIR you set yourself is left alone."""
    if os.environ.get("UV_CACHE_DIR"):
        return None
    own = os.environ.get("KAKAPO_UV_CACHE")
    if own:
        return Path(own).expanduser()
    return None if same_disk(_uv_default_cache(), workspace()) else workspace() / "work" / "uv-cache"


def _uv_default_cache() -> Path:
    """Where uv keeps its cache when nothing says otherwise (uv's documented default)."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or "~").expanduser() / "uv" / "cache"
    return Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "uv"


def uv_cache_in_use() -> Path:
    """The cache folder uv uses when the studio makes an environment, whoever chose it."""
    return Path(os.environ["UV_CACHE_DIR"]).expanduser() if os.environ.get("UV_CACHE_DIR") else uv_cache_dir() or _uv_default_cache()


def child_env() -> dict:
    """Environment for a child python process that must be able to import this package (it may run in another environment)."""
    env = dict(os.environ)
    cache = uv_cache_dir()
    if cache is not None:
        env["UV_CACHE_DIR"] = str(cache)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(PACKAGE_PARENT), env.get("PYTHONPATH", "")) if p)
    env.setdefault("KAKAPO_WORKSPACE", str(workspace()))
    env.setdefault("KAKAPO_MODELS", str(models_dir()))  # the same models, whatever workspace the child works in
    env.setdefault("HF_HUB_CACHE", str(hub_dir()))
    env.setdefault("TORCH_HOME", str(torch_dir()))
    env.setdefault("KAKAPO_PAD_FRAMES", str(pad_frames()))
    env.setdefault("KAKAPO_DECODER_STEPS", str(decoder_steps()))
    env.setdefault("KAKAPO_GPT_BATCH", str(gpt_batch()))
    return env


DIRECTION = 0.8  # the user found the direction at its full strength "a bit too strong" on 2026-11-30 and asked for 80% of it


def direction() -> float:
    """How strongly every line's direction is applied, 0-1: a share of what the line asks for (KAKAPO_DIRECTION;
    tts/degree.py says what that is for each speech model)."""
    try:
        return min(1.0, max(0.0, float(_env("KAKAPO_DIRECTION", str(DIRECTION)))))
    except ValueError:
        return DIRECTION


REF_CLIPS = 3  # 2026-12-02: three clips (about 26 s) were nearer the voice than one, by CAM++ and by ear (docs/VERIFIED.md)
REF_CLIPS_MAX = 5


def ref_clips() -> int:
    """How many clips of a voice a speech model that hears several ([op.voice] refs max above 1) is given for a line, the
    line's own clip first (KAKAPO_REF_CLIPS, 1-5; the studio's Voice clips under Models)."""
    try:
        return min(REF_CLIPS_MAX, max(1, int(_env("KAKAPO_REF_CLIPS", str(REF_CLIPS)))))
    except ValueError:
        return REF_CLIPS


IDLE_UNLOAD_S = 1800


def idle_unload_s() -> float:
    """Seconds without a generation after which the speech model is unloaded (KAKAPO_IDLE_UNLOAD_S; 0 = never)."""
    try:
        return max(0.0, float(_env("KAKAPO_IDLE_UNLOAD_S", str(IDLE_UNLOAD_S))))
    except ValueError:
        return float(IDLE_UNLOAD_S)


def worker_max_growth() -> float:
    """The speech model's worker is restarted when its GPU memory exceeds this multiple of its level after the first line
    (KAKAPO_WORKER_MAX_GROWTH; 0 = never). A guard against slow memory growth over a long session."""
    return float(_env("KAKAPO_WORKER_MAX_GROWTH", "1.5"))


def require(inputs: dict):
    """Stop with a clear message when a step's input files are missing. inputs: {workspace-relative path: the command that writes it}."""
    missing = [f"  {path}   (written by: {made_by})" for path, made_by in inputs.items() if not os.path.exists(path)]
    if missing:
        raise SystemExit(f"missing input in workspace {os.getcwd()}:\n" + "\n".join(missing))


def batch() -> int | None:
    """How many lines of a chapter a speech model with a batch option ([op.options] batch) makes at once
    (KAKAPO_BATCH; the studio's Batch under Models, one of that option's choices). None: the model's own default."""
    try:
        n = int(_env("KAKAPO_BATCH", "0"))
    except ValueError:
        return None
    return n if n >= 1 else None


def pad_frames() -> int:
    """Pad the speech model's variable-length stages (flow-matching decoder, vocoder) to multiples of this many mel
    frames (KAKAPO_PAD_FRAMES; 0 = off). The vocoder's compiled functions are kept per input length, so without
    padding every new line length adds a set; with it a handful of lengths are reused. The audio differs from the
    unpadded run by 25-55 dB below the signal and in the last ~100 ms of a line. Blind test: no difference heard (4 of 4)."""
    return int(_env("KAKAPO_PAD_FRAMES", "128"))


def gpt_batch() -> int:
    """How many text segments share the steps of the speech model's token loop when several lines are generated in one
    request (KAKAPO_GPT_BATCH; 1 = one at a time). A step reads the GPT's 1.9 GB of weights whether it advances one
    sequence or sixteen, so lines that share steps share that cost. The speech codes are the ones each line gets alone
    (checked on 17 segments, 4,217 codes), so the audio is the same; on 15 lines the token stage took 29.7 s one by one and
    7.4 s with 8 slots, the lines 64.5 s and 43.3 s."""
    return max(1, int(_env("KAKAPO_GPT_BATCH", "8")))


def decoder_steps() -> int:
    """Steps of the flow-matching decoder (KAKAPO_DECODER_STEPS; the model's own default is 25).
    16 is 8% faster overall; blind test: no difference heard (4 of 4), same error rate and voice match."""
    return int(_env("KAKAPO_DECODER_STEPS", "16"))


PIPELINE_BACKENDS = ("mlx", "pytorch")


def pipeline_backend() -> str:
    """What runs the networks of the audiobook steps (KAKAPO_PIPELINE_BACKEND): mlx (default with the mlx backend) or
    pytorch (default with cuda). The recognition plugin's worker reads it (plugins/funasr.paraformer-zh/funasr_models.py:
    Paraformer and CAM++ in MLX, or FunASR's PyTorch networks on the device); here it decides only where ingest's own
    PyTorch work runs (mlx_models.funasr_device)."""
    b = _env("KAKAPO_PIPELINE_BACKEND", "mlx" if backend() == "mlx" else "pytorch").lower()
    if b not in PIPELINE_BACKENDS:
        raise SystemExit(f"KAKAPO_PIPELINE_BACKEND must be one of {', '.join(PIPELINE_BACKENDS)}, not {b!r}")
    return b


def speech_weights_root() -> Path:
    """The folder of the MLX speech and editing weights (KAKAPO_SPEECH_WEIGHTS; default models_dir()/speech_mlx)."""
    return Path(_env("KAKAPO_SPEECH_WEIGHTS", str(models_dir() / "speech_mlx"))).expanduser()


def speech_weights_dir(version) -> Path:
    """Where the converted (MLX) weights of an IndexTTS version are kept (the indexteam.indextts2 plugin's folder) (KAKAPO_SPEECH_WEIGHTS/<version>; default
    models_dir()/speech_mlx/<version>). Written by `kakapo convert`, read by the speech worker."""
    return speech_weights_root() / version


def cuda_weights_dir(version) -> Path:
    """Versioned checkpoints shared by CUDA speech workers."""
    return Path(_env("KAKAPO_CUDA_WEIGHTS", str(models_dir() / "speech_cuda"))).expanduser() / version


def speech_model() -> str:
    """The speech model the studio starts with (KAKAPO_SPEECH, which the studio sets from the model last chosen under
    Models): the id of a speak/1 plugin that can narrate here (services/speak.model_id: its [catalogue] speech id, such as
    "drama3", "voxcpm2" or "2.0", else its plugin id). Unset, or naming none of them: the first narrator that is set up,
    in [catalogue] order; with none set up, the one this computer should start with (models.default_speech). A model on
    the user's own local server is only ever used when chosen: connecting one must not change the narrator at the next
    start. Read from the plugins' manifests and set-up state, never from a list of names here."""
    from kakapo.runtime import registry, remote_config, setup
    from kakapo.services import speak  # here: both import this module

    reg = registry.load()
    v = os.environ.get("KAKAPO_SPEECH")
    if v:
        p = speak.find(reg, v)
        if p is not None and speak.narrates(p) and (
            not remote_config.is_local_server(p) or remote_config.status(workspace(), p)["set_up"]
        ):
            return v
    for p in speak.narrators(reg):
        if remote_config.is_local_server(p) or p.source == "external":  # the user's own folder: only when chosen, too
            continue
        try:
            if setup.state(p)["ready"]:
                return speak.model_id(p)
        except Exception:  # a plugin whose state cannot be read is not the one to start with
            continue
    from kakapo import models  # here: models imports this module

    return models.default_speech()


def drama3_weights_dir() -> Path:
    """The converted Drama 3 weights (KAKAPO_SPEECH_WEIGHTS/drama3; mlx-audio's checkpoint: model shards, codec,
    tokenizer, config.json)."""
    return speech_weights_root() / "drama3"


BREEZE = "breeze-tts-2"  # BreezeBlue's Breeze TTS 2 (MLX, bf16): designs voices from a description (casting/design.py); Mac only


def breeze_weights_dir() -> Path:
    """The MLX Breeze TTS 2 weights (KAKAPO_SPEECH_WEIGHTS/breeze-tts-2; mlx-community/Breeze-TTS-2-mlx: model
    shards, the Qwen3-TTS codec in audio_tokenizer/, tokenizer, config.json)."""
    return speech_weights_root() / BREEZE


def voxcpm_python() -> str:
    return worker_python("voxcpm")


def dots_python() -> str:
    return worker_python("edit", "cuda", override="KAKAPO_DOTS_PYTHON")


def dots_mlx_python() -> str:
    return worker_python("edit", "mlx", override="KAKAPO_DOTS_MLX_PYTHON")


def dots_mlx_weights() -> Path:
    """The converted dots.tts.edit weights the MLX editor loads (KAKAPO_SPEECH_WEIGHTS/dots_edit)."""
    return speech_weights_root() / "dots_edit"


def _windows_ffmpeg(exe) -> Path:
    """The folder of an ffmpeg.exe with exactly the bytes of the package's own (which has another name). It is kept in
    the user's private application data, not the workspace, whose files can come from anywhere, and its contents are
    compared each time: a changed file is replaced and never run."""
    import hashlib
    import shutil
    import tempfile

    def digest(path):
        with portable.open_regular(path) as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    wanted = digest(exe)
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Kakapo" / "tools" / f"ffmpeg-{wanted[:16]}"
    folder.mkdir(parents=True, exist_ok=True)
    if portable.is_link(folder):
        raise OSError(f"{folder} is a link")
    tool = folder / "ffmpeg.exe"
    try:
        if digest(tool) == wanted:
            return folder
    except OSError:
        pass  # not there yet, or not a plain file: replaced below
    fd, staged = tempfile.mkstemp(dir=folder, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out, portable.open_regular(exe) as src:
            shutil.copyfileobj(src, out)
        portable.replace(staged, tool)
    finally:
        Path(staged).unlink(missing_ok=True)
    if digest(tool) != wanted:
        raise OSError(f"{tool} could not be verified")
    return folder


def ensure_ffmpeg():
    """Put an ffmpeg on the PATH when the system has none: the one the imageio-ffmpeg package ships (studio extra),
    linked as work/bin/ffmpeg, or a verified copy for this user on Windows, where a link needs a right most accounts
    lack. Child processes inherit the PATH."""
    import shutil

    if portable.WINDOWS:  # a program in the current folder, the workspace, is not one of the system's
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    # A relative Windows PATH entry can still resolve to the project folder even
    # with NoDefaultCurrentDirectoryInExePath. It cannot satisfy this check.
    found = shutil.which("ffmpeg")
    if found and (not portable.WINDOWS or os.path.isabs(found)):
        return
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if portable.WINDOWS:
            folder = _windows_ffmpeg(exe)
    except Exception:
        return
    if not portable.WINDOWS:
        folder = workspace() / "work/bin"
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / "ffmpeg"
        if not link.exists():
            link.symlink_to(exe)
    previous = os.environ.get("PATH")
    os.environ["PATH"] = f"{folder}{os.pathsep}{previous}" if previous else str(folder)
