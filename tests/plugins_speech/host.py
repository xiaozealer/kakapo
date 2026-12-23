"""The bundled speech plugins as the studio's audiobook path finds them, with their models replaced by stand-ins
(standin.py), for tests of services/speak.py: no model is loaded or run.

    reg = registry(folder)          # openbmb.voxcpm2, fishaudio.drama3 and indexteam.indextts2: their own plugin.toml and
                                    # an adapter.py, the plugin's adapter with the stand-in model, run by the mlx-audio
                                    # runtime (VoxCPM2 also a worker.py, its NVIDIA worker with the stand-in model;
                                    # IndexTTS 2.0: a worker.py)
    service = attach(engine, folder, log=path)   # the engine's speech service on those, with a pool of its own

Each adapter.py is the plugin's own adapter with load_model and speak replaced (voxcpm2_adapter.py, drama3_adapter.py):
the lowering, guards and the protocol are the plugin's own, and the takes the runtime's. VoxCPM2's worker.py starts
tests/plugins_speech/standin.py, which loads its NVIDIA worker by path and replaces only load_model, speak and release. IndexTTS
2.0's runs indextts2_entry.py (its worker is vs_indextts.speak_worker when opted into the external worker tests), its manifest's
entry pointed at that file.
"""
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
SPEECH = {"openbmb.voxcpm2": ("VoxCPM2", 48000)}  # their NVIDIA worker.py, with the stand-in model
ADAPTED = {"openbmb.voxcpm2": "voxcpm2_adapter", "fishaudio.drama3": "drama3_adapter"}  # run by the runtime, with its adapter
RUNTIME = "kakapo.mlx-audio"
INDEXTTS = "indexteam.indextts2"


def registry(folder, backend="mlx"):
    """A registry of the three speech plugins, each started as its stand-in."""
    from kakapo.runtime import registry as rg

    folder = Path(folder)
    for pid, (cls, rate) in SPEECH.items():
        d = folder / pid
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(PLUGINS / pid / "plugin.toml", d / "plugin.toml")
        (d / "worker.py").write_text(
            "import sys\n"
            f"sys.path[:0] = [{str(HERE)!r}, {str(ROOT / 'src')!r}]\n"
            "from standin import serve\n"
            f"serve({pid!r}, {cls!r}, {rate})\n")
    shutil.copytree(PLUGINS / RUNTIME, folder / RUNTIME, ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
    for pid, module in ADAPTED.items():
        d = folder / pid
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(PLUGINS / pid / "plugin.toml", d / "plugin.toml")
        (d / "adapter.py").write_text(
            "import sys\n"
            f"sys.path[:0] = [{str(HERE)!r}]\n"
            f"from {module} import *  # noqa: F403\n")
    d = folder / INDEXTTS
    d.mkdir(parents=True, exist_ok=True)
    text = (PLUGINS / INDEXTTS / "plugin.toml").read_text()
    text, n = re.subn(r'(?m)^entry = \["-m", "vs_indextts.speak_worker"\]', 'entry = "worker.py"', text)
    assert n == 2, n
    package = Path(os.environ.get("KAKAPO_PACKAGES", "")) / "kakapo-indextts/src/vs_indextts"
    entry = "indextts2_entry.py" if package.is_absolute() and (package / "speak_lowering.py").is_file() else "tone_entry.py"
    if entry == "tone_entry.py":
        text = text.replace('env = "speech"', 'env = "voxcpm"')
    (d / "plugin.toml").write_text(text)
    (d / "worker.py").write_text(
        "import runpy, sys\n"
        f"sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'src')!r}]\n"
        f"runpy.run_path({str(HERE / entry)!r}, run_name='__main__')\n")
    return rg.load(backend=backend, bundled=folder, installed=False)


def attach(engine, folder, log=None, **env):
    """Give `engine` a speech service on the stand-in plugins in `folder`, with its own pool (GPU lane: the engine's
    lock, as the studio's). env: the workers' extra environment (VS_STANDIN_DELAY, VS_STANDIN_OOM, ...); read at each
    start, so a test may change it in os.environ too."""
    from kakapo.runtime.pool import Pool
    from kakapo.services.speak import SpeakService

    def environment():
        e = dict(os.environ, **env)
        if log:
            e["VS_STANDIN_LOG"] = str(log)
        return e

    pool = Pool(env_python=lambda plugin: sys.executable, workspace=engine.root, gpu_lock=engine.lock, make_room=False,
                env=environment, log_path=os.path.join(str(folder), "plugins.log"))
    engine._speech = SpeakService(engine, registry=registry(folder), pool=pool)
    engine._pinned = False
    return engine._speech
