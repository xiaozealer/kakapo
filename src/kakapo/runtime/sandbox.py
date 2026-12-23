"""Confine a model-written program: an OS sandbox, a stripped environment and resource limits.

macOS uses Seatbelt (``sandbox-exec``) with a deny-by-default profile. Linux uses bubblewrap when it is
installed. Anything else is refused: there is no fallback that runs model-written code unconfined.

What a confined program may do (macOS):
- run the one Python interpreter it was started with; no other program, no fork;
- read the interpreter, its standard library and its site-packages, the system libraries the
  interpreter links against, and its own scratch folder;
- write only inside its scratch folder (and /dev/null); read, never write, any input folders the host fills;
- read file metadata (whether a path exists, its size); never the contents of a file elsewhere;
- nothing on the network, including localhost and Unix sockets.

Limits: wall time, memory and the scratch folder's total size are enforced by the host, which kills the process
group; CPU time, file size, open files, core dumps (and on Linux processes) by setrlimit in the child. macOS does not enforce RLIMIT_AS, so memory there is
the host's watchdog on the process's physical footprint, polled every 50 ms.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

# Only these reach the program. Nothing from the user's own environment (keys, tokens, proxies).
ENV_ALLOW = ("LANG", "LC_ALL", "LC_CTYPE")


@dataclass(frozen=True)
class Limits:
    wall_s: float = 60.0
    cpu_s: int = 45
    memory_bytes: int = 2 * 1024 ** 3
    file_bytes: int = 512 * 1024 ** 2
    open_files: int = 256
    disk_bytes: int = 1024 ** 3
    processes: int = 64  # Linux only: RLIMIT_NPROC. macOS denies fork in the profile.


def available():
    """(True, "") when this platform can confine a program, else (False, a sentence saying why)."""
    if sys.platform == "darwin":
        if shutil.which("sandbox-exec") or Path("/usr/bin/sandbox-exec").exists():
            return True, ""
        return False, "The macOS sandbox (sandbox-exec) is not available on this Mac."
    if sys.platform.startswith("linux"):
        if shutil.which("bwrap"):
            return True, ""
        return False, "Install bubblewrap (bwrap) to let the assistant run code on Linux."
    return False, "Running model-written code is not supported on this platform yet."


def interpreter():
    """The Python that runs programs: KAKAPO_CODE_PYTHON, else Studio's own.

    A bare name is looked up on PATH. Anything that does not resolve to an absolute, executable file is refused
    (RuntimeError): the sandbox's read roots come from this path, so a relative one must never widen them.
    """
    chosen = os.environ.get("KAKAPO_CODE_PYTHON")
    if not chosen:
        return sys.executable
    path = chosen if os.path.isabs(chosen) else shutil.which(chosen)
    if not path or not os.path.isabs(path) or not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise RuntimeError("KAKAPO_CODE_PYTHON does not name an installed Python interpreter.")
    return path


def _roots(python):
    """Folders the interpreter needs to read: its prefixes, resolved."""
    if not os.path.isabs(python):
        raise RuntimeError("The program's interpreter must be an absolute path.")
    probe = Path(python)
    roots = {Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()}
    if Path(python).resolve() != Path(sys.executable).resolve():
        # Another interpreter: its venv (bin/..) and the folder of its real binary (bin/..).
        roots = {probe.absolute().parent.parent, probe.resolve().parent.parent}
    return sorted({str(r) for r in roots})


def _quote(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def seatbelt(scratch, python, readonly=()):
    """A deny-by-default Seatbelt profile for one program. readonly: folders it may read but never write."""
    scratch = os.path.realpath(scratch)
    inputs = " ".join(f"(subpath {_quote(os.path.realpath(r))})" for r in readonly)
    execs = sorted({str(Path(python).absolute()), os.path.realpath(python)})
    reads = " ".join(f"(subpath {_quote(r)})" for r in _roots(python))
    system = " ".join(f"(subpath {_quote(p)})" for p in (
        "/usr/lib", "/usr/share/icu", "/System/Library", "/System/Cryptexes", "/Library/Apple/usr/lib",
        "/private/var/db/dyld", "/private/var/db/timezone", "/usr/share/zoneinfo"))
    return f"""(version 1)
(deny default)
(allow process-exec {" ".join(f"(literal {_quote(p)})" for p in execs)})
(allow file-read-metadata)
(allow file-read* (literal "/"))
(allow file-read* {reads} {system})
(allow file-map-executable {reads} {system})
(allow file-read* (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random") (literal "/dev/zero")
       (literal "/private/etc/localtime") (literal "/dev/dtracehelper"))
(allow file-write-data (literal "/dev/null") (literal "/dev/dtracehelper"))
(allow file-read* file-write* (subpath {_quote(scratch)}))
{f"(allow file-read* {inputs})" if inputs else ""}
(allow sysctl-read)
(allow signal (target self))
(allow process-info* (target self))
"""


def command(scratch, argv, readonly=()):
    """The full command that runs argv confined to scratch. Raises RuntimeError when it cannot be confined.

    readonly: folders the program may read but not write, such as the inputs the host writes for it.
    """
    ok, reason = available()
    if not ok:
        raise RuntimeError(reason)
    python = argv[0]
    if sys.platform == "darwin":
        return [shutil.which("sandbox-exec") or "/usr/bin/sandbox-exec", "-p", seatbelt(scratch, python, readonly), *argv]
    scratch = os.path.realpath(scratch)
    args = [shutil.which("bwrap"), "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/usr", "/lib", "/lib64", "/bin", "/etc/ld.so.cache", "/etc/localtime"):
        if os.path.exists(path):
            args += ["--ro-bind", path, path]
    for root in _roots(python):
        args += ["--ro-bind", root, root]
    for folder in readonly:
        folder = os.path.realpath(folder)
        args += ["--ro-bind", folder, folder]
    args += ["--bind", scratch, scratch, "--chdir", scratch]
    for key, value in environment(scratch).items():
        args += ["--setenv", key, value]
    return [*args, *argv]


def environment(scratch):
    """The program's whole environment: no secrets, home and temp in scratch, small thread pools."""
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    tmp = os.path.join(os.path.realpath(scratch), "tmp")
    env.update(HOME=os.path.realpath(scratch), TMPDIR=tmp, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2", VECLIB_MAXIMUM_THREADS="2", MKL_NUM_THREADS="2")
    return env


def rlimits(limits):
    """Resource limits the worker sets on itself, soft and hard, before the program starts.

    Set inside the worker rather than in a pre-exec hook, which is unsafe in Studio's threaded process. The
    program runs after them and cannot raise a hard limit.
    """
    out = {"RLIMIT_CPU": limits.cpu_s, "RLIMIT_FSIZE": limits.file_bytes, "RLIMIT_NOFILE": limits.open_files,
           "RLIMIT_CORE": 0}
    if sys.platform.startswith("linux"):
        out["RLIMIT_AS"] = limits.memory_bytes
        out["RLIMIT_NPROC"] = limits.processes
    return out


def usage(folder, cap):
    """Bytes stored under folder, symlinks not followed. Stops counting once past cap."""
    total, stack = 0, [folder]
    while stack and total <= cap:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += info.st_blocks * 512 if hasattr(info, "st_blocks") else info.st_size
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    return total


class _RusageV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("user_time", ctypes.c_uint64), ("system_time", ctypes.c_uint64),
                ("pkg_idle_wkups", ctypes.c_uint64), ("interrupt_wkups", ctypes.c_uint64),
                ("pageins", ctypes.c_uint64), ("wired_size", ctypes.c_uint64), ("resident_size", ctypes.c_uint64),
                ("phys_footprint", ctypes.c_uint64), ("start", ctypes.c_uint64), ("exit", ctypes.c_uint64)]


_libproc = None


def memory(pid):
    """Bytes of memory a running process uses, or None when it cannot be read."""
    global _libproc
    try:
        if sys.platform == "darwin":
            if _libproc is None:
                _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            info = _RusageV0()
            if _libproc.proc_pid_rusage(int(pid), 0, ctypes.byref(info)) != 0:
                return None
            return int(info.phys_footprint)
        # Linux: bubblewrap's child runs the program, so count the whole process tree under pid.
        total, seen, stack = 0, set(), [int(pid)]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            try:
                with open(f"/proc/{current}/statm") as f:
                    total += int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
                for task in os.listdir(f"/proc/{current}/task"):
                    with open(f"/proc/{current}/task/{task}/children") as f:
                        stack.extend(int(child) for child in f.read().split())
            except (OSError, ValueError):
                continue
        return total or None
    except (OSError, ValueError, AttributeError):
        return None
