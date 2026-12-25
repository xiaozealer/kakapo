"""The server owns the workspace, even without launch.sh or a fixed port."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from kakapo.studio import server
from kakapo.studio.workspace_lock import WorkspaceBusy, hold_workspace


def test_all_modes_acquire_before_mutating_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    work = tmp_path / "work"
    with hold_workspace(work, mode="desktop"), patch.object(server.config, "enter_workspace") as enter:
        with pytest.raises(SystemExit) as refuse:
            server.main(["--port", "18877"])
        assert refuse.value.code == 73
        enter.assert_not_called()
        assert (work / "studio.pid").read_text().strip() == str(os.getpid())

    def while_running(root, args):
        assert root == tmp_path
        with pytest.raises(WorkspaceBusy), server.locked_workspace(mode="desktop"):
            pytest.fail("desktop entered a workspace held by the server")
        raise ValueError("startup failed")

    with (patch.object(server.config, "enter_workspace"), patch.object(server.config, "ensure_ffmpeg"),
          patch.object(server, "_serve", side_effect=while_running), pytest.raises(ValueError, match="startup failed")):
        server.main([])
    assert not (work / "studio.pid").exists()
    with hold_workspace(work, mode="desktop"):
        assert (work / "studio.pid").is_file()


def test_legacy_launchers_and_untrusted_pid_files(tmp_path):
    pid = tmp_path / "studio.pid"
    for raw in (str(os.getpid()), "-1", "0", "bad", "2" * 65):
        pid.write_text(raw)
        with pytest.raises(WorkspaceBusy), hold_workspace(tmp_path, mode="desktop"):
            pytest.fail("unsafe pid accepted")
        assert pid.read_text() == raw


def test_aliases_contend_across_processes_and_recover_after_crash(tmp_path):
    shared = tmp_path / "shared work"
    shared.mkdir()
    alias = tmp_path / "other release"
    try:
        alias.symlink_to(shared, target_is_directory=True)
    except OSError:
        if os.name == "nt":
            alias = shared  # symlinks require developer mode
        else:
            raise
    child = """from kakapo.studio.workspace_lock import hold_workspace
import sys
with hold_workspace(sys.argv[1], mode='desktop'):
    print('ready', flush=True)
    input()
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    with subprocess.Popen([sys.executable, "-c", child, str(shared)], cwd=tmp_path, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as owner:
        try:
            assert owner.stdout.readline().strip() == b"ready"
            identity = (shared / "studio.lock").stat()
            with pytest.raises(WorkspaceBusy), hold_workspace(alias, mode="server"):
                pytest.fail("the same directory was opened twice")
            assert int((shared / "studio.pid").read_text()) == owner.pid
        finally:
            owner.kill()
            owner.wait(timeout=10)
    with hold_workspace(alias, mode="server"):
        assert int((shared / "studio.pid").read_text()) == os.getpid()
        assert os.path.samestat(identity, (shared / "studio.lock").stat())
    assert not (shared / "studio.pid").exists()


@pytest.mark.skipif(os.name == "nt", reason="legacy Swift and POSIX fork only")
def test_forked_worker_does_not_prolong_lock(tmp_path):
    # Keep fork out of the multithreaded test runner.
    script = """from kakapo.studio.workspace_lock import hold_workspace
import os
ready, notify = os.pipe()
finish, done = os.pipe()
with hold_workspace(".", mode="server"):
    pid = os.fork()
    if pid == 0:
        os.close(done)
        os.write(notify, b"1")
        os.read(finish, 1)
        os._exit(0)
    os.close(notify)
    assert os.read(ready, 1) == b"1"
try:
    with hold_workspace(".", mode="desktop"):
        assert os.waitpid(pid, os.WNOHANG) == (0, 0)
finally:
    os.close(done)
    os.waitpid(pid, 0)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path, timeout=10, check=True)


@pytest.mark.skipif(os.name == "nt", reason="legacy Swift and POSIX symlink checks")
def test_legacy_session_still_starting_and_symlinked_records(tmp_path):
    import fcntl

    pid = tmp_path / "studio.pid"
    with pid.open("wb") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        with pytest.raises(WorkspaceBusy), hold_workspace(tmp_path, mode="desktop"):
            pytest.fail("legacy app has already locked this PID file")
    for name in ("studio.pid", "studio.lock"):
        path = tmp_path / name
        path.unlink()
        target = tmp_path / "user-file"
        target.write_text("private")
        path.symlink_to(target)
        with pytest.raises(WorkspaceBusy), hold_workspace(tmp_path, mode="desktop"):
            pytest.fail("followed a symlinked lock record")
        assert target.read_text() == "private"
        path.unlink()


def test_server_uses_the_socket_it_bound(tmp_path):
    import socket
    from types import SimpleNamespace

    args = SimpleNamespace(host="127.0.0.1", port=0, launch_id=None, sample_ep=None)
    sockets = []

    def serve(app, args, key, where, listener):
        assert args.port > 0
        assert listener.getsockname() == ("127.0.0.1", args.port)
        listener.listen()
        with socket.socket() as other, pytest.raises(OSError):
            other.bind(listener.getsockname())
        sockets.append(listener)

    with (patch.object(server, "phone_key", return_value=None), patch.object(server, "configured_app"),
          patch.object(server, "_run_server", side_effect=serve)):
        server._serve(tmp_path, args)
    assert sockets[0].fileno() == -1
