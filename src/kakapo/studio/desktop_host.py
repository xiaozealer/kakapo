"""Private Studio backend for Electron. The owner speaks versioned JSON lines on inherited pipes.

Run with python -I -B -m kakapo.studio.desktop_host in the selected workspace.
No credentials are passed in the command line, environment, page or ready record.
"""
import datetime as dt
import ipaddress
import json
import os
import platform
import re
import secrets
import socket
import sys
import tempfile
import threading
import time

from kakapo import __version__

PROTOCOL = 1
LOOPBACK = "127.0.0.1"
HEARTBEAT_TIMEOUT = 30
HEADER = b"x-kakapo-desktop"


def _message(stream):
    line = stream.readline(1025)
    if len(line) > 1024 or not line.endswith(b"\n"):
        raise ValueError("invalid control frame")
    return json.loads(line.decode("utf-8"))


class Owner:
    """One blocking pipe reader also works with Windows pipes. The server checks the deadline independently."""

    def __init__(self):
        self.received = threading.Event()
        self.stopped = threading.Event()
        self.token = None
        self.last_ping = time.monotonic()

    def read(self, stream):
        try:
            with stream:
                start = _message(stream)
                if not isinstance(start, dict) or start.get("type") != "start":
                    return
                if type(start.get("protocol")) is not int or start["protocol"] != PROTOCOL:
                    return
                token = start.get("token")
                if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
                    return
                self.token = token.encode("ascii")
                self.last_ping = time.monotonic()
                self.received.set()
                while _message(stream) == {"type": "ping"}:
                    if self.expired():  # a delayed packet after resume cannot revive an expired launch
                        return
                    self.last_ping = time.monotonic()
                # A stop command or any unexpected message ends this launch.
        except (OSError, ValueError, RecursionError):  # EOF, lost WSL pipe or malformed input
            pass
        finally:
            self.stopped.set()
            self.received.set()

    def expired(self):
        return self.stopped.is_set() or time.monotonic() - self.last_ping >= HEARTBEAT_TIMEOUT


def private_app(app, token, port):
    """Authenticate before any routing, including assets and streams. Keep the token out of application code."""
    from starlette.responses import Response

    host = f"{LOOPBACK}:{port}".encode("ascii")
    origin = b"https://" + host

    async def dispatch(scope, receive, send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] == "http":
            headers = scope["headers"]
            credentials = [value for name, value in headers if name == HEADER]
            if len(credentials) != 1 or not secrets.compare_digest(credentials[0], token):
                return await Response(status_code=401)(scope, receive, send)
            if ([v for k, v in headers if k == b"host"] != [host]
                    or [v for k, v in headers if k == b"origin"] not in ([], [origin])
                    or scope["scheme"] != "https" or not scope.get("client") or scope["client"][0] != LOOPBACK):
                return await Response(status_code=403)(scope, receive, send)
            scope = {**scope, "headers": [(k, v) for k, v in headers if k != HEADER]}
        await app(scope, receive, send)

    return dispatch


def _tls_config(app, port):
    """Load a fresh self-signed leaf, removing even the encrypted temporary PEM before listening."""
    import uvicorn
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, LOOPBACK)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(LOOPBACK))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    # SSLContext.load_cert_chain takes a filename. Encrypt the key in case of a crash before unlink.
    password = secrets.token_hex(32)
    with tempfile.NamedTemporaryFile(delete_on_close=False) as pem:
        pem.write(cert.public_bytes(serialization.Encoding.PEM))
        pem.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(password.encode())))
        pem.close()
        config = uvicorn.Config(app, host=LOOPBACK, port=port, proxy_headers=False, access_log=False,
                                log_level="warning", ws="none", lifespan="on", timeout_graceful_shutdown=10,
                                ssl_certfile=pem.name, ssl_keyfile_password=password)
        config.load()
        config.ssl_keyfile_password = None
    return config, cert.fingerprint(hashes.SHA256()).hex()


def _serve(owner, send):
    import uvicorn

    from kakapo import config

    config.use_models_dir()  # Match CLI import order before model libraries read the cache paths.
    from kakapo.studio import desktop_state, server

    if owner.expired():
        return
    with server.locked_workspace(mode="desktop") as root, socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((LOOPBACK, 0))
        port = listener.getsockname()[1]
        app = server.configured_app(root, key=None)  # never switch to LAN mode because a phone key exists
        desktop_state.mount(app, root)
        config, fingerprint = _tls_config(private_app(app, owner.token, port), port)

        class DesktopServer(uvicorn.Server):
            async def main_loop(self):
                # Uvicorn has completed ASGI startup and is accepting requests on our original socket.
                if not owner.expired() and send(type="ready", protocol=PROTOCOL, port=port, fingerprint=fingerprint, workspace=str(root), version=__version__):
                    await super().main_loop()

            async def on_tick(self, counter):
                # Returning true follows uvicorn's normal draining and lifespan shutdown, including worker cleanup.
                return owner.expired() or await super().on_tick(counter)

        backend = DesktopServer(config)
        backend.run(sockets=[listener])
        if not backend.started:
            raise RuntimeError("Studio did not start")


def _supported_guest():
    # WSL 1 uses the Windows kernel and cannot be treated as the Linux runtime.
    return (sys.platform == "linux" and os.geteuid() != 0
            and bool(re.search("microsoft-standard|wsl2", platform.release(), re.I)))


def main():
    # Reserve private, non-inheritable copies. Ordinary prints, native libraries and workers cannot
    # corrupt the JSON stream or consume the owner's commands.
    commands = os.fdopen(os.dup(0), "rb")
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), 0)
    with os.fdopen(os.dup(1), "wb", buffering=0) as replies:
        os.dup2(2, 1)

        def send(**fields):
            try:
                replies.write(json.dumps(fields).encode("utf-8") + b"\n")
                return True
            except OSError:  # owner already gone
                return False

        owner = Owner()
        threading.Thread(target=owner.read, args=(commands,), daemon=True).start()
        if not owner.received.wait(HEARTBEAT_TIMEOUT) or owner.token is None:
            send(type="error", message="Invalid or missing Kakapo desktop handshake. Check the installed version.")
            return 1
        if owner.expired():
            return 0
        if "--require-wsl2" in sys.argv and not _supported_guest():
            send(type="error", message="Select a WSL2 distribution and a non-root user.")
            return 1
        # The Swift file bridge is a different mode. Never enable it for a desktop page.
        os.environ.pop("KAKAPO_FILES_TOKEN", None)
        # This entry point bypasses cli.main. Keep native workers on UTF-8 and
        # never search a project folder for an executable.
        if sys.platform == "win32":
            os.environ["PYTHONUTF8"] = "1"
            os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
            os.environ.pop("KAKAPO_BACKEND", None)
        os.environ.setdefault("KAKAPO_PIPELINE_PYTHON", sys.executable)
        try:
            from kakapo.studio.workspace_lock import WorkspaceBusy

            try:
                _serve(owner, send)
            except WorkspaceBusy as ex:
                send(type="error", message=str(ex))
                return 1
        except (Exception, SystemExit) as ex:
            # Exception text can include secrets or workspace contents. Do not echo raw command data.
            print(f"Studio desktop backend failed ({type(ex).__name__}).", file=sys.stderr)
            send(type="error", message="Studio could not start. Check the workspace and repair the desktop runtime.")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
