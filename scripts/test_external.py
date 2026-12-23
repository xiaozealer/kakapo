"""Check release archives for accidental inclusion of separately licensed workers."""
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


def check(archive):
    if archive.suffix == ".whl":
        with zipfile.ZipFile(archive) as wheel:
            names = wheel.namelist()
    else:
        with tarfile.open(archive) as source:
            names = source.getnames()
    if not any(name.endswith("kakapo/plugins/indexteam.indextts2/plugin.toml") for name in names):
        raise SystemExit(f"{archive}: missing optional worker descriptor")
    for name in names:
        parts = PurePosixPath(name).parts
        if {"vs_indextts", "kakapo-indextts", "LICENSE_INDEXTTS", "indextts"} & set(parts):
            raise SystemExit(f"{archive}: external worker leaked into {name}")
    print(f"{archive.name}: host descriptor present, worker excluded")


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
    for pattern in ("*.whl", "*.tar.gz"):
        archives = list(folder.glob(pattern))
        if not archives:
            raise SystemExit(f"No {pattern} in {folder}")
        for archive in archives:
            check(archive)
