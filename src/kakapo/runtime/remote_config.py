"""Where a model running in a separate service is reached: `<workspace>/work/remote.json`.

A bundled loopback-only variant accepts a single port. Only the port is passed to its worker, even if this
file has been edited outside the studio. Remote plugins may use the address and credentials below.

    {"plugins": {"generic.http-speech": {"base_url": "http://127.0.0.1:8880/v1",
                                         "key_env": "MY_SPEECH_KEY",
                                         "options": {"model": "tts-1", "voice": "alloy"}}}}

Per plugin id: the base URL of the service, the NAME of an environment variable that holds the key (never the key
itself; empty for a service without one), and options for the plugin. The key stays in the user's environment; the
pool hands it to the plugin's worker as KEY_ENV in the worker's own environment, and nowhere else: not in a project,
an artifact record, a log line, a job status or an error sentence.

    remote_config.set(ws, "generic.http-speech", "https://speech.example/v1", key_env="MY_SPEECH_KEY")
    remote_config.get(ws, "generic.http-speech")      # Remote(base_url, key_env, options) or None
    remote_config.status(ws, plugin)                  # {"set_up", "host", "en", "zh"}
    remote_config.load_params(ws, plugin, base)       # load params with the address and options in params.options
    remote_config.worker_env(ws, plugin)              # {KEY_ENV: <the key>} or {}
    remote_config.key_envs(ws)                        # every key_env named: kept out of every other worker
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

KEY_ENV = "VS_REMOTE_KEY"  # the variable the worker reads its key from
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
# option names that would hold a secret: refused, so a key is never written into the file by mistake
SECRET_WORDS = ("key", "token", "secret", "password", "passwd", "authorization", "bearer", "credential")


class RemoteConfigError(ValueError):
    """A remote setting that cannot be used; the message is one plain sentence a user can read."""


@dataclass(frozen=True)
class Remote:
    base_url: str
    key_env: str = ""
    options: dict = field(default_factory=dict)

    @property
    def host(self) -> str:
        return host_of(self.base_url)


def path(workspace=None) -> Path:
    if workspace is None:
        from kakapo import config

        workspace = config.workspace()
    return Path(workspace) / "work" / "remote.json"


def host_of(url: str) -> str:
    """The host (and port, when one is given) of a URL: what the user is told the audio and text are sent to."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        return ""


def _check_url(url) -> str:
    if not isinstance(url, str) or not url.strip():
        raise RemoteConfigError("Give the address of the service, starting with http:// or https://.")
    url = url.strip()
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a port that is not a number
    except ValueError:
        raise RemoteConfigError("The address of the service is not a usable URL.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RemoteConfigError("The address of the service must start with http:// or https:// and name a host.")
    if parts.username or parts.password:
        raise RemoteConfigError("The address of the service must not hold a name or password; name the variable that holds the key instead.")
    if parts.query or parts.fragment:
        raise RemoteConfigError("The address of the service must not have a query or fragment; give its base, like https://host/v1.")
    return url.rstrip("/")


def _check_key_env(name) -> str:
    if name in (None, ""):
        return ""
    if not isinstance(name, str) or not ENV_NAME.match(name):
        raise RemoteConfigError("Give the name of the environment variable that holds the key (letters, digits and _), never the key itself.")
    return name


def _check_options(options) -> dict:
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise RemoteConfigError("A remote plugin's options are a JSON object.")
    for k in options:
        low = str(k).lower()
        if any(w in low for w in SECRET_WORDS):
            raise RemoteConfigError(f"The option {k} looks like a secret; keep the key in an environment variable and name it with key_env.")
    return dict(options)


def _entry(d) -> Remote | None:
    if not isinstance(d, dict):
        return None
    try:
        return Remote(_check_url(d.get("base_url")), _check_key_env(d.get("key_env")), _check_options(d.get("options")))
    except RemoteConfigError:
        return None


def read(workspace=None) -> dict:
    """{plugin id: Remote} of every usable entry (an entry that cannot be used is left out, as if not set up)."""
    try:
        with open(path(workspace), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return {}
    out = {}
    for pid, d in plugins.items():
        e = _entry(d)
        if e is not None:
            out[pid] = e
    return out


def get(workspace, plugin_id) -> Remote | None:
    return read(workspace).get(plugin_id)


def _raw(workspace) -> dict:
    try:
        with open(path(workspace), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set(workspace, plugin_id, base_url, key_env="", options=None) -> Remote:  # noqa: A001 - the module's verb
    """Set (or replace) a plugin's address, the name of its key's variable and its options."""
    e = Remote(_check_url(base_url), _check_key_env(key_env), _check_options(options))
    data = _raw(workspace)
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    plugins[plugin_id] = {"base_url": e.base_url, "key_env": e.key_env, "options": e.options}
    data["plugins"] = plugins
    from kakapo.storage import write_json

    path(workspace).parent.mkdir(parents=True, exist_ok=True)
    write_json(path(workspace), data)
    return e


def remove(workspace, plugin_id) -> bool:
    data = _raw(workspace)
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    if plugin_id not in plugins:
        return False
    del plugins[plugin_id]
    data["plugins"] = plugins
    from kakapo.storage import write_json

    write_json(path(workspace), data)
    return True


def _local_base(port: int) -> str:
    if type(port) is not int or not 1024 <= port <= 65535:
        raise RemoteConfigError("Choose a local server port from 1024 to 65535.")
    return f"http://127.0.0.1:{port}/v1"


def check_local(port: int) -> None:
    """Explicit connection or selection only. Send no audio or credentials and never use a proxy or follow redirects."""
    _local_base(port)
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/health")
        with conn.getresponse() as response:
            if response.status != 200:
                raise RemoteConfigError(f"The local server on port {port} returned HTTP {response.status} for /health.")
    except (OSError, HTTPException):
        raise RemoteConfigError(f"Start the local server and wait for /health on port {port} to respond.") from None
    finally:
        conn.close()


def set_local(workspace, plugin_id, port: int) -> Remote:
    return set(workspace, plugin_id, _local_base(port))


def check_selected(workspace, plugin) -> None:
    """Recheck a saved port on a switch. Never overwrite a newer setting with a stale browser value."""
    if is_local_server(plugin):
        port = _local_port(get(workspace, plugin.id))
        if port is None:
            raise RemoteConfigError("Connect the local server under Models first.")
        check_local(port)


def _local_port(e: Remote | None) -> int | None:
    """Recheck persisted settings. A hand-edited entry must never turn a local project into a remote call."""
    if not e or e.key_env or e.options:
        return None
    port = urlsplit(e.base_url).port
    if port and port >= 1024 and e.base_url == _local_base(port):
        return port
    return None


def hosts(workspace=None) -> dict:
    """{plugin id: host} of every plugin that is set up, for the reasons the studio gives when it chooses one."""
    return {pid: e.host for pid, e in read(workspace).items()}


def is_remote(plugin) -> bool:
    v = getattr(plugin, "variant", None)
    return v is not None and v.backend == "remote"


def is_local_server(plugin) -> bool:
    return getattr(getattr(plugin, "variant", None), "network", None) == "loopback"


def is_service(plugin) -> bool:
    return is_remote(plugin) or is_local_server(plugin)


def status(workspace, plugin) -> dict:
    """Whether a remote plugin is set up, in a sentence: {"set_up": bool, "host": str, "en": …, "zh": …}."""
    name = getattr(plugin, "name", str(plugin))
    pid = getattr(plugin, "id", str(plugin))
    e = get(workspace, pid)
    if is_local_server(plugin):
        if not _local_port(e):
            return {"set_up": False, "host": "",
                    "en": f"Start {name} with {plugin.variant.name} on this computer, then connect the local server under Models.",
                    "zh": f"在本机通过 {plugin.variant.name} 启动 {name}，然后在模型中连接本地服务。"}
        return {"set_up": True, "host": e.host, "en": f"{name} uses the local server at {e.host}.",
                "zh": f"{name} 使用本地服务 {e.host}。"}
    if e is None:
        return {"set_up": False, "host": "",
                "en": f"{name} is not set up: give the address of its service (and the name of the variable holding its key) in work/remote.json.",
                "zh": f"{name} 还没有设置：请在 work/remote.json 里填写它的服务地址（以及保存密钥的环境变量名）。"}
    if e.key_env and not os.environ.get(e.key_env):
        return {"set_up": False, "host": e.host,
                "en": f"{name} is set up for {e.host}, but the variable {e.key_env} that should hold its key is empty.",
                "zh": f"{name} 已设置为 {e.host}，但应保存密钥的环境变量 {e.key_env} 是空的。"}
    return {"set_up": True, "host": e.host,
            "en": f"{name} sends the text and audio of each step it makes to {e.host}.",
            "zh": f"{name} 会把它处理的每一步的文字和音频发送到 {e.host}。"}


def defaults(plugin) -> dict:
    """The defaults of the options a plugin's manifest declares ([op.options] <name> = {default = …})."""
    out = {}
    for o in getattr(plugin.manifest, "ops", ()):
        for k, spec in (o.options or {}).items():
            if isinstance(spec, dict) and "default" in spec:
                out.setdefault(k, spec["default"])
    return out


def load_params(workspace, plugin, base: dict) -> dict:
    """`base` load params with the plugin's address and options in params.options: the manifest's defaults, then
    remote.json's options, then base_url. The key is not among them."""
    e = get(workspace, plugin.id)
    params = dict(base or {})
    if is_local_server(plugin):
        port = _local_port(e)
        if not port:
            raise RemoteConfigError(f"Connect {plugin.name} to a local server under Models.")
        return {**params, "options": {"port": port}}
    opts = {**defaults(plugin), **dict(params.get("options") or {})}
    if e is not None:
        opts.update(e.options)
        opts["base_url"] = e.base_url
    params["options"] = opts
    return params


def worker_env(workspace, plugin, environ=None) -> dict:
    """What the plugin's worker gets in its environment: {KEY_ENV: the key} when the plugin names a variable that holds
    one, else {}."""
    if is_local_server(plugin):
        return {}
    environ = os.environ if environ is None else environ
    e = get(workspace, plugin.id)
    if e is None or not e.key_env:
        return {}
    value = environ.get(e.key_env) or ""
    return {KEY_ENV: value} if value else {}


def key_envs(workspace=None) -> set:
    """The names of every variable remote.json names as holding a key (entries that cannot be used included), so the
    pool can keep each key out of every worker but the one it is for."""
    plugins = _raw(workspace).get("plugins")
    names = (d.get("key_env") for d in (plugins.values() if isinstance(plugins, dict) else ()) if isinstance(d, dict))
    return {n for n in names if isinstance(n, str) and n}  # (not set(): this module's set is the verb)
