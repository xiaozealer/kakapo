#!/usr/bin/env python3
"""Write the plugin baseline: the versions of the large packages the studio's own environments install, as constraint
files a plugin author locks against (docs/PLUGINS.md, "Sharing disk space with the other models").

    python scripts/make_baseline.py            # writes sdk/conformance/vs_conformance/baseline/*.txt
    python scripts/make_baseline.py --check    # exit 1 when a file there is not what this would write

A plugin whose lock agrees with the baseline installs the same files as the studio's own models, and files that are
the same cost disk once (runtime/share.py). The versions are read from runtime/locks/*.txt, never written by hand: a
test keeps the files and those lists in step. PyTorch's packages come from one list together, and so do MLX's, because
their versions only work in pairs.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "sdk" / "conformance" / "vs_conformance" / "baseline"
PYTHON = (REPO / ".python-version").read_text().strip()
# backend -> the studio's own requirement lists for that Python, the first that pins a package (or a family) wins
SOURCES = {"mlx": ["voxcpm-mlx.txt", "separate-mlx.txt"], "cuda": ["voxcpm-cuda.txt", "separate-cuda.txt"]}
FAMILIES = [("torch", "torchaudio", "torchvision"), ("mlx", "mlx-metal")]  # taken from one list together
SINGLES = ["numpy", "scipy", "transformers", "tokenizers", "safetensors", "huggingface-hub", "llvmlite", "numba", "sympy", "pandas",
           "scikit-learn", "onnxruntime"]
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def pins(file: Path) -> dict:
    out = {}
    for line in file.read_text(encoding="utf-8").splitlines():
        m = PIN.match(line.strip())
        if m:
            out[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return out


def baseline(backend: str) -> str:
    lists = [(name, pins(REPO / "src/kakapo/runtime/locks" / name)) for name in SOURCES[backend]]
    rows = []
    for family in FAMILIES:
        src = next(((n, p) for n, p in lists if family[0] in p), None)
        if src:
            rows += [(pkg, src[1][pkg], src[0]) for pkg in family if pkg in src[1]]
    for pkg in SINGLES:
        src = next(((n, p) for n, p in lists if pkg in p), None)
        if src:
            rows.append((pkg, src[1][pkg], src[0]))
    head = [f"# The Kakapo plugin baseline for the {backend} backend, Python {PYTHON}.",
            "# The versions the studio's own environments install of the packages that take the most disk.",
            "# Lock your plugin against it and the files it shares with the other models cost disk once:",
            f"#     uv pip compile requirements.in --python-version {PYTHON} -c {backend}-py{PYTHON.replace('.', '')}.txt -o locks/...",
            "# Written by scripts/make_baseline.py from runtime/locks/*.txt; do not edit by hand."]
    width = max(len(f"{p}=={v}") for p, v, _ in rows)
    return "\n".join(head + [f"{f'{p}=={v}'.ljust(width)}  # {src}" for p, v, src in rows]) + "\n"


def main(argv=None) -> int:
    check = "--check" in (argv if argv is not None else sys.argv[1:])
    bad = 0
    for backend in SOURCES:
        file = OUT / f"{backend}-py{PYTHON.replace('.', '')}.txt"
        text = baseline(backend)
        if check:
            if not file.is_file() or file.read_text(encoding="utf-8") != text:
                print(f"{file} is not what scripts/make_baseline.py writes: run it again.", file=sys.stderr)
                bad = 1
        else:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
            print(f"wrote {file.relative_to(REPO)}")
    return bad


if __name__ == "__main__":
    sys.exit(main())
