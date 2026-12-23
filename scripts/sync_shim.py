"""The worker shim is written in one file, sdk/kakapo_plugin/_vs_worker.py; every plugin folder carries a copy
of it, so that a folder is a plugin on its own (it is copied, added and started without the studio's source). This
script makes the copies from that file, and tests/test_shim_copies.py runs it to check that none differs.

    python scripts/sync_shim.py            # write every copy that differs
    python scripts/sync_shim.py --check    # list the copies that differ; exit 1 when one does
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "sdk" / "kakapo_plugin" / "_vs_worker.py"
# where copies live: the bundled plugins, the template and the examples
PLACES = ("src/kakapo/plugins/*/_vs_worker.py", "sdk/template/_vs_worker.py", "sdk/examples/*/_vs_worker.py")


def copies() -> list:
    return sorted(p for g in PLACES for p in ROOT.glob(g) if p != SOURCE)


def stale() -> list:
    want = SOURCE.read_bytes()
    return [p for p in copies() if p.read_bytes() != want]


def sync() -> list:
    want = SOURCE.read_bytes()
    out = stale()
    for p in out:
        p.write_bytes(want)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--check" in argv:
        bad = stale()
        for p in bad:
            print(f"differs from {SOURCE.relative_to(ROOT)}: {p.relative_to(ROOT)}")
        raise SystemExit(1 if bad else 0)
    for p in sync():
        print(f"wrote {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
