"""Whether the bundled plugins' manifests still say what they said at a commit: each plugin.toml under
src/kakapo/plugins/ is read at that commit and in the working tree, both with the working tree's rules
(runtime/manifest.py, defaults and [variant_defaults] filled in), and every plugin whose two readings differ is printed
with the first thing that differs. A manifest shortened by the defaults must print nothing. A plugin added since the commit
has nothing to be compared with and is passed over, and so is an operation a plugin gained after the ones it had (VoxCPM2's
design_voice/1); one gone from the working tree is printed.

    python scripts/manifest_equal.py 9683d96       # exit 1 when one differs
"""
from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = "src/kakapo/plugins"
sys.path[:0] = [str(ROOT / "src")]

from kakapo import models  # noqa: E402
from kakapo.runtime import manifest as mf  # noqa: E402


def at_commit(commit: str) -> dict:
    """{path: text} of every bundled plugin.toml at `commit`."""
    names = subprocess.run(["git", "ls-tree", "-r", "--name-only", commit, BUNDLED], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.split()
    return {n: subprocess.run(["git", "show", f"{commit}:{n}"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
            for n in names if n.endswith("/plugin.toml")}


def read(text: str, path: str):
    """The manifest `text` says, read as if it were the file at `path` (so a default lock is looked for in its folder)."""
    try:
        return mf.parse(mf.tomllib.loads(text), ROOT / path, envs=models.ENV_HOMES)
    except (mf.ManifestError, ValueError) as e:
        return f"refused: {e}"


def first_difference(a, b, where="") -> str:
    if dataclasses.is_dataclass(a) and type(a) is type(b):
        for f in dataclasses.fields(a):
            d = first_difference(getattr(a, f.name), getattr(b, f.name), f"{where}.{f.name}")
            if d:
                return d
        return ""
    if where == ".ops" and isinstance(a, tuple) and isinstance(b, tuple) and len(b) > len(a):
        b = b[:len(a)]  # an operation added after the others since then says nothing else about them
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)) and len(a) == len(b):
        return next((d for i, (x, y) in enumerate(zip(a, b)) if (d := first_difference(x, y, f"{where}[{i}]"))), "")
    return "" if a == b else f"{where or 'manifest'}: {a!r} then, {b!r} now"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    then = at_commit(argv[0])
    now = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in sorted((ROOT / BUNDLED).glob("*/plugin.toml"))}
    differ = 0
    for path in sorted(then):  # a plugin added since the commit has no earlier reading
        if path not in now:
            print(f"{path}: gone from the working tree")
            differ += 1
            continue
        d = first_difference(read(then[path], path), read(now[path], path))
        if d:
            print(f"{Path(path).parent.name}: {d}")
            differ += 1
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
