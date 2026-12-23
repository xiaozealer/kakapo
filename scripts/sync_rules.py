"""The manifest's rules are written in one file, src/kakapo/runtime/manifest_rules.py; the conformance kit carries a
copy of it, so that the kit judges a manifest as the studio does and still runs without the studio installed. This
script makes the copy from that file, and tests/test_manifest_rules.py runs it to check that it does not differ.

    python scripts/sync_rules.py            # write the copy when it differs
    python scripts/sync_rules.py --check    # say so when it differs; exit 1 then
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "kakapo" / "runtime" / "manifest_rules.py"
COPIES = (ROOT / "sdk" / "conformance" / "vs_conformance" / "manifest_rules.py",)


def stale() -> list:
    want = SOURCE.read_bytes()
    return [p for p in COPIES if not p.is_file() or p.read_bytes() != want]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    bad = stale()
    if "--check" in argv:
        for p in bad:
            print(f"differs from {SOURCE.relative_to(ROOT)}: {p.relative_to(ROOT)}")
        raise SystemExit(1 if bad else 0)
    for p in bad:
        p.write_bytes(SOURCE.read_bytes())
        print(f"wrote {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
