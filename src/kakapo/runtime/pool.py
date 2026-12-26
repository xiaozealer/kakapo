"""The workers of protocol 1 plugins, one per plugin variant, started on first use (docs/ARCHITECTURE.md, The speech engine and its memory).

    pool = Pool(env_python)                    # env_python(plugin) -> the python of the plugin's environment
    r = pool.run(plugin, "separate/1", items)  # started, loaded and run under the one GPU lane
    pool.settings(plugin)                      # what the worker reported when it loaded (remembered across restarts)
    pool.stop_all()

Each worker is a WorkerClient (runtime/worker.py) registered with kakapo.memory as the resident named by the
plugin's id. Its need is the manifest's memory_gb, corrected upward by the highest peak the worker has reported on this
machine; before a worker starts, memory.make_room is asked for that need. One run at a time across the pool: the GPU
lane (`gpu`, a lock that may be shared with the studio's other models: the speech engine's own lock in the studio).
held names residents whose lock is that lane, so making room under the lane may unload them; the studio's speech model
is a plugin worker with a lock of its own (free while another run holds the lane), so the studio passes none.

Every run has an id (run_id, given by the caller or made here): cancel(plugin, run_id) stops that run only, waiting
for the lane or being made, and runs(plugin) says which runs are asked of a worker now, so two callers sharing one
worker (two steps of one plugin, services/steps.py) never stop each other's run or unload the worker under it.

A worker is kept with what it was started from (the plugin's version, its command line, its load params, the names,
sizes and times of its folder's code files (registry.files_stamp) and, for a remote variant, where it is pointed and the
name of its key's variable). When that changes (the plugin was replaced, its code edited in place, or remote.json was
edited) the old worker is stopped and a new one started on the next use; the settings a worker reports are remembered
under the key it was started with, never under another's.

No worker sees a remote key that is not its own: every variable remote.json names with key_env, and VS_REMOTE_KEY, is
taken out of every worker's environment; a remote worker then gets its own key as VS_REMOTE_KEY. Every worker is told
who it is (identity_env: VS_PLUGIN, VS_VARIANT, VS_OPS), so its code need not repeat its plugin.toml.

The python a plugin runs with comes from the env_python function given; default_env_python() is the studio's: the
existing environment a variant names with `env` (models.env_python), or, for a variant with a `lock` and no environment
yet, EnvironmentMissing with one plain sentence.

A remote variant (backend = "remote", a model that runs somewhere else) is different: its worker is a small local process
that speaks protocol 1 and makes the calls. It runs with the studio's own interpreter (nothing to set up), gets its
address and options from <workspace>/work/remote.json in load's params and its key in its own environment
(runtime/remote_config.py), is not a memory resident and does not take the GPU lane. It is not started until it is set
up there (EnvironmentMissing with the sentence that says how).

A bundled loopback client also uses the studio interpreter. It gets just a port, never a credential, and still
shares the GPU lane with other local jobs. The user manages the local server's memory and lifetime."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from kakapo import budgets
from kakapo.runtime import external, model_options, protocol, remote_config, runtime_plugins, voice_levels
from kakapo.runtime.timings import Timings


def identity_env(plugin) -> dict:
    """What a plugin's worker is told it is: the variables the worker shim reads when the worker's class does not say."""
    v = plugin.variant
    return {"VS_PLUGIN": f"{plugin.id}@{plugin.manifest.version}", "VS_OPS": ",".join(plugin.ops),
            **({"VS_VARIANT": v.name} if v is not None else {})}


class EnvironmentMissing(RuntimeError):
    """A plugin's environment is not set up; the message is one plain sentence a user can read."""


def default_env_python(plugin) -> str:
    """The named environment, selected runtime or workspace environment of this variant."""
    v = plugin.variant
    if v is None:
        raise EnvironmentMissing(f"{plugin.name} has no build that runs on this computer.")
    if remote_config.is_service(plugin):
        return remote_python(plugin)
    if v.env:
        from kakapo import models

        try:
            py = models.env_python(v.env)
        except KeyError:
            raise EnvironmentMissing(f"The environment of {plugin.name} is not set up yet.") from None
        if not os.path.exists(py):
            raise EnvironmentMissing(f"The environment of {plugin.name} is not set up yet.")
        return py
    from kakapo.runtime import setup

    py = setup.env_python(plugin)
    if not py or not os.path.exists(py):
        raise EnvironmentMissing(f"The environment of {plugin.name} is not set up yet.")
    return py


def remote_python(plugin, workspace=None) -> str:
    """The python a remote variant's worker runs with: the studio's own. EnvironmentMissing, with the sentence that says
    what to do, while the plugin is not set up in <workspace>/work/remote.json (or its key's variable is empty)."""
    st = remote_config.status(workspace, plugin) if workspace is not None else remote_config.status(None, plugin)
    if not st["set_up"]:
        raise EnvironmentMissing(st["en"])
    return sys.executable


def weights_identity(variant) -> str:
    """What names a variant's weights exactly, for request keys and records: "repo@revision" (or the weights' name) of
    each, with a digest of any file selection, joined with commas."""
    if variant is None:
        return ""
    names = []
    for w in variant.weights:
        name = external.SOURCE if w.source == external.SOURCE else w.repo or w.name  # in place: named by its content alone
        if w.revision:
            name += "@" + w.revision
        if w.only or w.skip:
            import hashlib

            filters = json.dumps([sorted(w.only), sorted(w.skip)], separators=(",", ":"))
            name += "#" + hashlib.sha256(filters.encode()).hexdigest()[:16]
        names.append(name)
    return ",".join(names)


@contextmanager
def _acquire(lock, should_stop):
    """Wait for a shared lane or worker without interrupting its current owner."""
    if lock is not None:
        while not lock.acquire(timeout=0.1):
            if should_stop and should_stop():
                raise protocol.Cancelled("stopped")
    try:
        if should_stop and should_stop():
            raise protocol.Cancelled("stopped")
        yield
    finally:
        if lock is not None:
            lock.release()


def slot_of(plugin) -> str:
    """The pool's key of a plugin variant: "<plugin id>/<variant name>"."""
    return f"{plugin.id}/{plugin.variant.name if plugin.variant else ''}"


class Pool:
    def __init__(self, env_python=default_env_python, *, workspace=None, load_params=None, gpu_lock=None, log_path=None,
                 settings_file=None, make_room=True, env=None, idle_unload_s=0.0, held=()):
        """env_python(plugin) -> path of the python to start its worker with (EnvironmentMissing when there is none).
        load_params(plugin) -> the params of load (default: weights under <models>/plugins/<id>/<name>, and cache and
        tmp folders under <workspace>/work/plugin_cache/<id>). gpu_lock: the one GPU lane (default a lock of its own).
        settings_file: where the settings each worker reported are remembered (default
        <workspace>/work/plugin_settings.json). env: the workers' environment (default config.child_env()).
        held: memory residents whose lock the GPU lane is (("speech",) when gpu_lock is the speech engine's lock), so
        making room for a worker may unload them while the lane is held."""
        if workspace is None:
            from kakapo import config

            workspace = config.workspace()
        self.workspace = Path(workspace)
        self.timings = Timings(self.workspace)
        self.env_python = env_python
        self.load_params = load_params or self._default_load_params
        self.gpu = gpu_lock or threading.Lock()
        self.log_path = log_path or str(self.workspace / "work" / "plugins.log")
        self.settings_file = Path(settings_file) if settings_file else self.workspace / "work" / "plugin_settings.json"
        self.make_room = make_room
        self.env = env
        self.idle_unload_s = idle_unload_s
        self.held = tuple(held)
        self.clients = {}      # slot -> WorkerClient
        self.plugins = {}      # slot -> Plugin
        self.peak_gb = {}      # plugin id -> highest peak reported here, in GB
        self._runs = {}        # run id -> slot: every run asked and not ended (waiting for the lane, or being made)
        self._on_worker = {}   # slot -> the run id being made on its worker now
        self._cancelled = set()  # run ids cancel() was asked for
        self._slot_locks = {}  # slot -> one run at a time on a worker, so the run being made is known (a remote one too)
        self._ids = 0
        self._lock = threading.RLock()
        self._settings = self._read_settings()

    # ---------------- settings remembered across restarts
    def _read_settings(self) -> dict:
        try:
            with open(self.settings_file, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _settings_key(self, plugin, python=None) -> str:
        k = f"{plugin.id}@{plugin.manifest.version}/{plugin.variant.name if plugin.variant else ''}"
        if remote_config.is_local_server(plugin):
            k += "#" + remote_config.status(self.workspace, plugin)["host"]
        elif remote_config.is_remote(plugin):  # a remote worker's settings follow where it is pointed: one entry per address
            import hashlib

            opts = remote_config.load_params(self.workspace, plugin, {}).get("options") or {}
            k += "#" + hashlib.sha256(json.dumps(opts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        elif startup := model_options.resolve(self.workspace, plugin, "load/1"):
            k += "#" + json.dumps(startup, sort_keys=True, separators=(",", ":"))
        if self.env_python is default_env_python and runtime_plugins.runtime_id(plugin):
            # A different library build can change the exposed model options.
            from kakapo.runtime import setup

            k += "#" + str(python or setup.env_python(plugin))
        return k

    def _remember(self, k, settings):
        """Remember `settings` under the settings key `k`: the one the worker that reported them was started with."""
        with self._lock:
            if self._settings.get(k) == settings:
                return
            self._settings[k] = settings
            from kakapo.storage import write_json

            write_json(self.settings_file, self._settings)

    def known_settings(self, plugin):
        """The settings the worker of this plugin version and variant reported when it last loaded, or None."""
        return self._settings.get(self._settings_key(plugin))

    def settings(self, plugin, *, should_stop=None) -> dict:
        """The worker's reported settings; when never seen, the worker is started and loaded to learn them."""
        if external.is_external(plugin):
            external.require(plugin, self.workspace)  # before a caller looks up a cached take: the key cannot know of a file changed since
        s = self.known_settings(plugin)
        if s is not None:
            return s
        c = self.client(plugin)
        lane = None if remote_config.is_remote(plugin) else self.gpu
        with _acquire(lane, should_stop), _acquire(c.lock, should_stop):
            try:
                if not c.loaded:
                    c.start()
                elif c.settings is None:
                    c.load()
            except (protocol.WorkerError, RuntimeError, OSError) as ex:
                if external.is_external(plugin):
                    raise self._private(ex, external.get(plugin.id, self.workspace)) from None
                raise
            s = dict(c.settings or {})
        self._remember(c.settings_key, s)
        return s

    # ---------------- workers
    def _default_load_params(self, plugin) -> dict:
        from kakapo.runtime import setup

        # where set-up puts them, and for today's catalogue models where the Models sheet keeps them (runtime/setup.py)
        weights = setup.weights_paths(plugin, self.workspace)
        base = self.workspace / "work" / "plugin_cache" / plugin.id
        (base / "cache").mkdir(parents=True, exist_ok=True)
        (base / "tmp").mkdir(parents=True, exist_ok=True)
        startup = model_options.resolve(self.workspace, plugin, "load/1")
        return {"weights": weights, "cache": str(base / "cache"), "tmp": str(base / "tmp"), "options": startup}

    def need_gb(self, plugin) -> float:
        """The memory a plugin's worker needs: the manifest's memory_gb, or the highest peak it has reported here (none
        for a remote variant: the model runs somewhere else)."""
        if remote_config.is_remote(plugin):
            return 0.0
        stated = float(plugin.variant.memory_gb) if plugin.variant else 0.0
        return max(stated, self.peak_gb.get(plugin.id, 0.0))

    def client(self, plugin):
        """The WorkerClient of a plugin variant, made (not started) on first use and made again when what it is started
        from has changed; EnvironmentMissing when its environment is not set up."""
        from kakapo.runtime.worker import WorkerClient

        if plugin.variant is None:
            raise EnvironmentMissing(f"{plugin.name} has no build that runs on this computer.")
        if plugin.manifest.protocol != 1:
            raise EnvironmentMissing(f"{plugin.name} is run by the studio's own engines, not as a plugin worker.")
        slot = slot_of(plugin)
        service = remote_config.is_service(plugin)
        with self._lock:
            python = remote_python(plugin, self.workspace) if service else self.env_python(plugin)
            command = plugin.command(python)
            origin = self._origin(plugin, command)
            c = self.clients.get(slot)
            if c is not None:
                if getattr(c, "origin", None) == origin:
                    return c
                self._retire(slot)  # the plugin was replaced or pointed elsewhere: a new worker, never the old one
            env = self.env
            if env is None:
                from kakapo import config

                env = config.child_env
            if service:
                # the studio's own python, no memory resident, its address and options in load's params, its key in
                # its own environment only
                ws = self.workspace
                c = WorkerClient(command, protocol=1, name=plugin.name, log_path=self.log_path,
                                 env=self._environment(env, plugin, remote=remote_config.is_remote(plugin)), resident=None, make_room=False,
                                 idle_unload_s=self.idle_unload_s, watch_idle=self.idle_unload_s > 0,
                                 load_params=lambda: remote_config.load_params(ws, plugin, self.load_params(plugin)))
            else:
                c = WorkerClient(command, protocol=1, name=plugin.name, log_path=self.log_path, env=self._environment(env, plugin),
                                 resident=plugin.id, need_gb=lambda: self.need_gb(plugin), make_room=self.make_room,
                                 held=self.held, load_params=lambda: self.load_params(plugin),
                                 idle_unload_s=self.idle_unload_s, watch_idle=True)  # its idle time may be set later (services/speak.py)
            c.origin, c.settings_key = origin, self._settings_key(plugin, python)
            if not service:
                c.timings = self.timings
            if not service and runtime_plugins.runtime_id(plugin):
                runtime_plugins.track(c, python)
            self.clients[slot], self.plugins[slot] = c, plugin
            return c

    def _origin(self, plugin, command) -> str:
        """What a worker is started from: the plugin's version, its command line, its load params, its code files
        (registry.files_stamp: an edit without a new version still gets a new worker) and (remote) where it is pointed
        and the name of its key's variable. A worker whose origin has changed is replaced."""
        from kakapo.runtime.registry import plugin_stamp

        params = self.load_params(plugin)
        extra = {"files": plugin_stamp(plugin)}
        if external.is_external(plugin):
            extra["external"] = external.require(plugin, self.workspace)
        if remote_config.is_service(plugin):
            params = remote_config.load_params(self.workspace, plugin, params)
            e = remote_config.get(self.workspace, plugin.id)
            extra["key_env"] = e.key_env if e is not None else ""
        return json.dumps({"version": plugin.manifest.version, "command": list(command), "load": params, **extra},
                          sort_keys=True, default=str)

    def _environment(self, env, plugin=None, remote=False):
        """The workers' environment `env` (a dict or a function returning one) without any remote key: no variable that
        remote.json names with key_env, no KEY_ENV; with `plugin`'s identity (identity_env). A `remote` plugin then gets
        its own key as KEY_ENV."""
        ws = self.workspace

        def environment():
            base = env() if callable(env) else dict(env)
            for name in remote_config.key_envs(ws):
                base.pop(name, None)
            base.pop(remote_config.KEY_ENV, None)
            if plugin is not None:
                base.update(identity_env(plugin))
                if external.is_external(plugin):
                    external.isolate(base, plugin, ws)
            if remote and plugin is not None:
                base.update(remote_config.worker_env(ws, plugin))
            return base

        return environment

    def _retire(self, slot):
        """Stop the worker of `slot` (once the run it is making ends) and take it off the memory scheduler."""
        c = self.clients.pop(slot, None)
        self.plugins.pop(slot, None)
        if c is not None:
            with c.lock:
                c.close()
            c.unregister()

    def run(self, plugin, op, items, options=None, job=None, should_stop=None, expected=None, run_id=None, listener=None):
        """One run of `op` over `items` on the plugin's worker (started and loaded when needed), in the GPU lane. Returns
        the run's result; raises the typed protocol errors (protocol.Cancelled after cancel(plugin) or
        cancel(plugin, run_id)). should_stop() -> True while waiting for the lane: the run is not made (protocol.Cancelled).
        expected: the seconds the run should take (or a function asked once the worker is ready), for its progress.
        run_id: this run's id, for cancel(plugin, run_id) (default: one made here). listener: what the worker reports as
        the run is made (WorkerClient.run)."""
        # Direct operations use workspace defaults. Executors and speech services
        # pass a resolved snapshot (including an empty one) for their cache key.
        if options is None:
            options = model_options.resolve(self.workspace, plugin, op) or None
        # The assistant's budgets (kakapo/budgets.py): nothing happens here outside an assistant scope.
        if budgets.current() is not None:
            budgets.require_memory(self.need_gb(plugin))
        budgets.require("render_s", expected if isinstance(expected, (int, float)) else 0.0)
        slot = slot_of(plugin)
        with self._lock:
            if run_id is None:
                self._ids += 1
                run_id = f"run-{self._ids}"
            if run_id in self._runs:
                raise ValueError("A run with this ID is already in progress")
            self._runs[run_id] = slot
            one = self._slot_locks.setdefault(slot, threading.Lock())

        def stopped():
            return run_id in self._cancelled or bool(should_stop and should_stop())

        # Unapproved assistant work stops when the conversation's render time runs out.
        left = budgets.remaining("render_s")
        out_of_time = threading.Event()

        def expire():
            out_of_time.set()
            self.cancel(plugin, run_id)

        timer = threading.Timer(left, expire) if left is not None else None
        if timer is not None:
            timer.daemon = True
        began = None  # Render time counts from the worker taking the run, not the wait for the lane.
        try:
            c = self.client(plugin)
            lane = None if remote_config.is_remote(plugin) else self.gpu  # a remote model uses no GPU here
            with _acquire(lane, stopped), _acquire(one, stopped):
                with self._lock:
                    self._on_worker[slot] = run_id
                try:
                    if stopped():
                        raise protocol.Cancelled("stopped")
                    c = self.client(plugin)  # it may have been replaced while this run waited for the lane
                    began = time.monotonic()
                    if timer is not None:
                        timer.start()
                    with voice_levels.inputs(op, items) as prepared:
                        if stopped():
                            raise protocol.Cancelled("stopped")
                        r = self._run(c, plugin, op, prepared, options=options, job=job, expected=expected,
                                      **({"listener": listener} if listener is not None else {}))
                        if op == "convert_voice/1" and not stopped():
                            # Match the original performance, before any private boost for inference.
                            voice_levels.match_outputs(items, r.get("items") or [])
                finally:
                    with self._lock:
                        del self._on_worker[slot]
            if run_id in self._cancelled:  # cancelled as the worker took it up: what it made is not wanted
                raise protocol.Cancelled("cancelled")
        except protocol.Cancelled:
            if out_of_time.is_set():
                raise budgets.out_of("render_s", time.monotonic() - began) from None
            raise
        finally:
            if timer is not None:
                timer.cancel()
            if began is not None:
                budgets.charge("render_s", time.monotonic() - began)
            with self._lock:
                self._runs.pop(run_id, None)
                self._cancelled.discard(run_id)
        peak = (r.get("memory") or {}).get("peak_mb") or c.stats.get("peak_mb")
        if peak and lane is not None:
            self.peak_gb[plugin.id] = max(self.peak_gb.get(plugin.id, 0.0), float(peak) / 1024.0)
        if c.settings is not None:
            self._remember(c.settings_key, dict(c.settings))
        if (options or getattr(c, "loaded_option_names", ())) and not plugin.remote:
            if any(isinstance(x, dict) and x.get("ok") is True for x in r.get("items", ())):
                model_options.observe(self.workspace, plugin, c, op, options)
        return r

    @staticmethod
    def _private(ex, record):
        """The same kind of error, its words without the folder of a model used in place."""
        if record is None:
            return ex
        if isinstance(ex, protocol.WorkerError):
            ex.message = external.private(ex.message, record)
            ex.args = (ex.message,)
            return ex
        said = external.private(ex, record)
        return ex if said == str(ex) else RuntimeError(said)

    def _run(self, c, plugin, op, items, **kw):
        """c.run(). For a model used in place, what was made counts only if the files are still the ones the worker was
        started for, and no message carries the folder's path (it may be kept with a project)."""
        if not external.is_external(plugin):
            return c.run(op, items, **kw)
        record = external.get(plugin.id, self.workspace)
        if record is None:
            raise external.Unavailable(external.MISSING)
        started = json.loads(c.origin)["external"]
        try:
            r = c.run(op, items, **kw)
        except (protocol.WorkerError, RuntimeError, OSError) as ex:
            raise self._private(ex, record) from None
        if external.require(plugin, self.workspace) != started:
            raise external.Unavailable(external.CHANGED)
        for x in r.get("items") or []:
            if isinstance(x, dict) and isinstance(x.get("error"), dict) and x["error"].get("message"):
                x["error"]["message"] = external.private(x["error"]["message"], record)
        return r

    def runs(self, plugin) -> list:
        """The ids of the runs asked of the plugin's worker now (waiting for the lane or being made)."""
        slot = slot_of(plugin)
        with self._lock:
            return [k for k, s in self._runs.items() if s == slot]

    def progress(self, plugin):
        """The run being made on the plugin's worker: {frac, stage, ...}, or None."""
        c = self.clients.get(slot_of(plugin))
        state = c.progress if c is not None else None
        return dict(state) if state is not None else None

    def cancel(self, plugin, run_id=None) -> bool:
        """Stop the run being made on the plugin's worker; with run_id, that run only, whether it is being made or still
        waiting for its turn (another run on the same worker goes on). False when there is no such run."""
        slot = slot_of(plugin)
        with self._lock:
            c = self.clients.get(slot)
            if run_id is None:
                return bool(c is not None and c.cancel())
            if self._runs.get(run_id) != slot:
                return False
            self._cancelled.add(run_id)
            # Keep the handoff to the next caller out of the check-to-signal gap.
            if self._on_worker.get(slot) == run_id and c is not None:
                c.cancel()
            return True

    def stats(self, plugin):
        c = self.clients.get(slot_of(plugin))
        return c.status() if c is not None else None

    def stop(self, plugin):
        """Stop a plugin's worker and take it off the memory scheduler."""
        with self._lock:
            slot = slot_of(plugin)
            c = self.clients.pop(slot, None)
            self.plugins.pop(slot, None)
        if c is not None:
            c.close()
            c.unregister()

    def stop_all(self):
        """Stop every worker (the studio is shutting down)."""
        with self._lock:
            clients, self.clients, self.plugins = list(self.clients.values()), {}, {}
        for c in clients:
            c.close()
            c.unregister()
