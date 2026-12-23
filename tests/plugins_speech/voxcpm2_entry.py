"""openbmb.voxcpm2 with a stand-in model, started by the tests as the studio starts it on a Mac: the mlx-audio runtime's
worker with `--model` (VoxCPM2's folder), `--family` and `--adapter` (its adapter with the stand-in model:
voxcpm2_adapter.py). VoxCPM2's NVIDIA build (worker.py) is started with its stand-in by standin.serve."""
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
RUNTIME = PLUGINS / "kakapo.mlx-audio"

if __name__ == "__main__":
    sys.path[:0] = [str(RUNTIME), str(ROOT / "src")]  # the runtime's own files, as when its worker.py is started by path
    sys.argv = [str(RUNTIME / "worker.py"), "--model", str(PLUGINS / "openbmb.voxcpm2"), "--family", "voxcpm2",
                "--adapter", str(HERE / "voxcpm2_adapter.py")]
    runpy.run_path(str(RUNTIME / "worker.py"), run_name="__main__")
