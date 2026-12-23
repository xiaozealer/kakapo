"""fishaudio.drama3 with a stand-in model, started by the tests as the studio starts it: the mlx-audio runtime's worker
with `--model` (Drama 3's folder), `--family` and `--adapter` (its adapter with the stand-in model: drama3_adapter.py)."""
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
RUNTIME = PLUGINS / "kakapo.mlx-audio"

if __name__ == "__main__":
    sys.path[:0] = [str(RUNTIME), str(ROOT / "src")]  # the runtime's own files, as when its worker.py is started by path
    sys.argv = [str(RUNTIME / "worker.py"), "--model", str(PLUGINS / "fishaudio.drama3"), "--family", "fish_drama3",
                "--adapter", str(HERE / "drama3_adapter.py")]
    runpy.run_path(str(RUNTIME / "worker.py"), run_name="__main__")
