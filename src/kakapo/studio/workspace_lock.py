"""A Studio owns its actual work/ directory until the backend exits.

Never replace or unlink studio.lock. The transient studio.pid is also kept for
older launchers, but neither a PID nor the metadata alone conveys ownership.
"""
import errno
import json
import os
import stat
from contextlib import contextmanager, suppress
from pathlib import Path


class WorkspaceBusy(RuntimeError):
    def __init__(self):
        super().__init__("Another Studio is using this workspace. Close it first or choose another workspace.")


# O_CLOEXEC (Python's default) covers exec, but not workers created with fork().
_handles = set()


def _after_fork():
    for handle in tuple(_handles):
        handle.close()
    _handles.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


@contextmanager
def _record(path, *, create=True):
    if path.is_symlink():
        raise WorkspaceBusy()
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, path.lstat()):
            raise WorkspaceBusy()
        _handles.add(handle)
        try:
            yield handle
        finally:
            _handles.discard(handle)


def _acquire(handle):
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
            raise WorkspaceBusy() from None
        raise


def _legacy_live(raw):
    if not raw:
        return False
    if not raw.isdigit() or len(raw) > 10 or not 1 < int(raw) < 2**31:
        raise WorkspaceBusy()
    return process_alive(int(raw))


def process_alive(pid):
    if os.name == "nt":
        # os.kill(pid, 0) can terminate a process on Windows.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        process = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not process:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: PID doesn't exist
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(process), 0) != 0
        finally:
            kernel.CloseHandle(wintypes.HANDLE(process))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def launch_workspace(home):
    """Resolve a relative workspace as launch.sh does, before changing directories."""
    return (home / Path(os.environ.get("KAKAPO_WORKSPACE") or ".").expanduser()).resolve()


@contextmanager
def hold_workspace(work, *, mode, port=None, launch_id=None):
    """Nonblocking, across processes and installation aliases. Close releases both locks."""
    work = Path(work).resolve()
    work.mkdir(exist_ok=True)
    pid = work / "studio.pid"
    current = str(os.getpid()).encode()
    with _record(work / "studio.lock") as lock:
        _acquire(lock)
        with _record(pid) as record:
            if os.name != "nt":
                _acquire(record)  # pre-lock Swift launchers also flock the PID file
            if os.fstat(record.fileno()).st_size > 64 or _legacy_live(record.read(65).strip()):
                raise WorkspaceBusy()
            if not os.path.samestat(os.fstat(record.fileno()), pid.lstat()):
                raise WorkspaceBusy()
            record.seek(0)
            record.write(current + b"\n")
            record.truncate()
            try:
                if os.name != "nt":
                    # launch.sh only. Never write desktop credentials to disk.
                    owner = dict(pid=os.getpid(), mode=mode, port=port, launch_id=launch_id)
                    if launch_id:
                        owner["install"] = str(Path.cwd())
                        owner["workspace"] = str(launch_workspace(Path.cwd()))
                    lock.write(json.dumps(owner).encode())
                    lock.truncate()
                yield
            finally:
                # Windows requires closing the PID handle before deleting its file.
                if not record.closed:
                    info = os.fstat(record.fileno())
                    record.seek(0)
                    ours = record.read(65).strip() == current
                    record.close()
                    with suppress(FileNotFoundError):
                        if ours and os.path.samestat(info, pid.lstat()):
                            pid.unlink()


def running_owner(work):
    """POSIX launcher metadata, only while a process holds the stable lock."""
    try:
        with _record(work / "studio.lock", create=False) as lock:
            try:
                _acquire(lock)
            except WorkspaceBusy:
                owner = json.loads(lock.read(16384))
                if isinstance(owner, dict):
                    return owner
                raise WorkspaceBusy() from None
    except FileNotFoundError:
        pass
    except ValueError:
        raise WorkspaceBusy() from None
    return None


def clear_dead_pid(work, pid):
    """For forced exits. A new owner may have started since the old one exited."""
    path = work / "studio.pid"
    with suppress(FileNotFoundError, WorkspaceBusy), _record(work / "studio.lock", create=False) as lock:
        _acquire(lock)
        with _record(path, create=False) as record:
            _acquire(record)
            if record.read(65).strip() == str(pid).encode() and os.path.samestat(os.fstat(record.fileno()), path.lstat()):
                path.unlink()
