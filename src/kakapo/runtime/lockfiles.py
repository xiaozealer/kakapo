"""One lock file for several systems. `kakapo plugins lock` writes a variant's packages once for every platform it names
(`uv pip compile --universal`), with what only one system needs marked so ("; sys_platform == 'win32'"), and uv installs
from that file as it is. here() gives the lines that count on one platform, their markers taken off: the lock as it
would be if it had been written for that platform alone, which is what an environment is told apart by."""
from __future__ import annotations

from pathlib import Path

from . import manifest_rules

# a manifest's platform in a marker's words: sys_platform, platform_system, os_name, platform_machine
SYSTEMS = {"darwin": ("darwin", "Darwin", "posix"), "linux": ("linux", "Linux", "posix"), "windows": ("win32", "Windows", "nt")}
# The systems uv resolves a shared lock for. Windows is named without its processor: Python tells the chip's own name
# there, so on Windows on ARM, which runs the x86-64 packages, a marker with AMD64 would leave every one of them out.
ENVIRONMENTS = {"darwin-arm64": "sys_platform == 'darwin' and platform_machine == 'arm64'",
                "darwin-x86_64": "sys_platform == 'darwin' and platform_machine == 'x86_64'",
                "linux-x86_64": "sys_platform == 'linux' and platform_machine == 'x86_64'",
                "linux-aarch64": "sys_platform == 'linux' and platform_machine == 'aarch64'",
                "windows-x86_64": "sys_platform == 'win32'"}


def applies(marker, platform=None, python="") -> bool:
    """Whether what `marker` (the text after a requirement's ;) guards is installed on `platform` (default: this
    computer) with Python `python` ("3.13"; default: the one running)."""
    from packaging.markers import Marker

    system, _, machine = (platform or manifest_rules.current_platform()).partition("-")
    sys_platform, name, os_name = SYSTEMS.get(system, (system, system, "posix"))
    env = {"sys_platform": sys_platform, "platform_system": name, "os_name": os_name,
           "platform_machine": "AMD64" if (system, machine) == ("windows", "x86_64") else machine}
    if python:
        env |= {"python_version": python, "python_full_version": python if python.count(".") > 1 else f"{python}.0"}
    return Marker(marker).evaluate(env)


def _each(text):
    """The lines of a requirements file: (the line, its requirement, its marker, what ends it), the last three None for a
    line that is no requirement (a hash, a comment, an option)."""
    for line in text.splitlines():
        if not line.strip() or line[0].isspace() or line.startswith(("#", "-")):
            yield line, None, None, None
            continue
        req, _, marker = line.partition(" ;")
        end = " \\" if line.rstrip().endswith("\\") else ""
        marker = marker.partition(" #")[0].strip().removesuffix("\\").strip()
        yield line, req.rstrip().removesuffix("\\").rstrip(), marker, end


def here(text, platform=None, python="") -> str:
    """The lines of a lock that count on `platform`, without their markers. A package that is not for it goes with the
    hashes and comments under it."""
    out, kept = [], True
    for line, req, marker, end in _each(text):
        if req is not None:
            kept = not marker or applies(marker, platform, python)
            line = f"{req}{end}" if marker else line
        elif not line[:1].isspace():
            kept = True
        if kept:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def tidy(text, platforms, python="") -> str:
    """A lock as uv wrote it for `platforms`, its markers in fewest words: none on a package every one of them takes, else
    the systems that do. uv repeats the whole list of platforms and Pythons on every line."""
    out = []
    for line, req, marker, end in _each(text):
        if marker:
            on = [p for p in platforms if applies(marker, p, python)]
            systems = list(dict.fromkeys(p.partition("-")[0] for p in on))
            if len(on) == len(platforms):
                line = f"{req}{end}"
            elif on == [p for p in platforms if p.partition("-")[0] in systems]:
                line = f"{req} ; {' or '.join(f"sys_platform == '{SYSTEMS[x][0]}'" for x in systems)}{end}"
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def overrides(lock):
    """locks/<name>.override beside a lock: requirements that stand in for what the packages in it ask for, such as
    PyTorch's own wheel for one system. None when there is no such file. A lock written with one is complete but does not
    satisfy those packages' own lists, so it is installed as it is (`--no-deps`)."""
    found = Path(lock).with_suffix(".override")
    return found if found.is_file() else None


def project(platforms, python="") -> str:
    """The pyproject.toml that has uv resolve for `platforms` and for `python` alone: uv takes that from nowhere else."""
    import json

    only = ""
    if python:
        major, minor = python.split(".")[:2]
        only = f"python_full_version < '{major}.{int(minor) + 1}' and "
    return f"[tool.uv]\nenvironments = {json.dumps([only + ENVIRONMENTS[p] for p in platforms])}\n"
