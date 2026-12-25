"""The few operating-system differences the editor meets on native Windows, in one place. Standard library only.

    env_python(folder)       the interpreter of a virtual environment
    site_packages(folder)    its installed packages
    is_link(path)            a symbolic link, or a Windows junction (which is_symlink does not report)
    open_regular(path)       a regular file for reading, never through a link and never waiting on a pipe
    replace(src, dst)        os.replace, patient with a reader that still has the destination open
    remove(path)             the same for deleting a file
    stop_tree(process)       stop a child started in its own session, with what it started
    memory_bytes()           this computer's RAM

Nothing here weakens a check: where Windows has no equivalent, the caller refuses.
"""
from __future__ import annotations

import errno
import os
import signal
import stat
import subprocess
import time
from pathlib import Path, PureWindowsPath

WINDOWS = os.name == "nt"
PATIENCE_S = 2.0  # how long a file another program holds open is waited for


def windows_tool_path():
    """Keep tool lookups independent of the project selected as the working directory."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    # Windows PATH can explicitly include the current directory via an empty
    # component, "." or a drive-relative directory, even with the flag above.
    entries = os.environ.get("PATH", "").split(";")
    os.environ["PATH"] = ";".join(p for p in entries if PureWindowsPath(p.strip('"')).is_absolute())


def windows_certificates():
    """Have Windows itself check the certificates of the sites urllib opens. Python reads only the root certificates a PC
    has stored so far, and Windows fetches a missing one when it is first needed: on a new PC, Hugging Face's is not there.
    Only outgoing requests: ssl itself is left alone, as the Studio's own server uses it."""
    import ssl
    import urllib.request

    try:
        import truststore
    except ImportError:  # an environment without the editor's packages keeps Python's own check
        return
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=context)))


def env_python(folder) -> Path:
    return Path(folder) / ("Scripts/python.exe" if WINDOWS else "bin/python")


def site_packages(folder, version) -> Path:
    return Path(folder) / ("Lib/site-packages" if WINDOWS else f"lib/python{version}/site-packages")


def is_link(path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def open_regular(path):
    """A binary file object on the regular file at `path`; OSError for a link, a folder, a pipe or a device.

    Windows has no O_NOFOLLOW. There the opened file is compared with what the name itself is (lstat), so a link,
    or a name pointed elsewhere while it was being opened, is refused as well."""
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY", "O_NOINHERIT"):  # those this system has
        flags |= getattr(os, name, 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        if not hasattr(os, "O_NOFOLLOW"):
            named = os.lstat(path)
            if not stat.S_ISREG(named.st_mode) or not os.path.samestat(opened, named):
                raise OSError(errno.ELOOP, "a link, or changed while it was opened", str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _patiently(action):
    """Windows refuses to replace or delete a file that any program has open (a player, a virus scanner, an indexer).
    Most let go within moments. The last refusal is raised as it came, with nothing changed."""
    deadline = time.monotonic() + PATIENCE_S
    while True:
        try:
            return action()
        except PermissionError:
            if not WINDOWS or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def replace(src, dst):
    _patiently(lambda: os.replace(src, dst))


def remove(path, missing_ok=False):
    _patiently(lambda: Path(path).unlink(missing_ok=missing_ok))


def stop_tree(process):
    """Ask a child started with start_new_session=True, and everything it started, to stop. Windows has no process
    groups to signal, so its own taskkill ends the tree at once. Falls back to the child alone."""
    if process.poll() is not None:
        return
    try:
        if WINDOWS:
            tool = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([tool, "/PID", str(process.pid), "/T", "/F"], check=True, capture_output=True, timeout=15)
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        process.terminate()


def memory_bytes() -> int:
    """This computer's RAM in bytes, 0 when the system does not say."""
    if WINDOWS:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        *((name, ctypes.c_uint64) for name in ("total", "free", "page_total", "page_free",
                                                                "virtual_total", "virtual_free", "extended"))]

        status = Status(length=ctypes.sizeof(Status))
        return int(status.total) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 0
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0
