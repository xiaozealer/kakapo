"""One lock file for several systems. `kakapo plugins lock` writes a variant's packages once for every platform it names
(`uv pip compile --universal`), with what only one system needs marked so ("; sys_platform == 'win32'"), and uv installs
from that file as it is. here() gives the lines that count on one platform, their markers taken off: the lock as it
would be if it had been written for that platform alone, which is what an environment is told apart by."""
from __future__ import annotations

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


def here(text, platform=None, python="") -> str:
    """The lines of a lock (or a list of requirements) that count on `platform`, without their markers. A package that
    is not for it goes with the hashes and comments under it."""
    out, kept = [], True
    for line in text.splitlines():
        bare = line.strip()
        if bare and not line[0].isspace() and not bare.startswith(("#", "-")):
            req, semicolon, marker = line.partition(" ;")
            kept = True
            if semicolon:
                marker, more = marker.partition(" #")[0].rstrip(), ""
                if marker.endswith("\\"):
                    marker, more = marker[:-1], " \\"
                kept = applies(marker.strip(), platform, python)
                line = req.rstrip() + more
        elif bare and not line[0].isspace():
            kept = True
        if kept:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")
