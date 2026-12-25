"""Runtime selection at the worker boundary, with disposable model folders and no network."""
import sys
from pathlib import Path

import pytest

from kakapo import config, hub
from kakapo.runtime import manifest_rules, pool, registry, runtime_plugins, setup
from kakapo.runtime import runtime_manager as rm
from tests.test_hub import CLONER, KOKORO, MAC, Hub
from tests.test_runtimes import W2V


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("KAKAPO_RUNTIMES", str(tmp_path / "runtimes"))
    monkeypatch.setenv("KAKAPO_BACKEND", "mlx")
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: MAC)
    return config.workspace()


def add(repo, task="speech"):
    info = hub.inspect(repo["id"], get=Hub(repo), platform=MAC, task=task, registry=registry.load(installed=False))
    hub.make(info, registry.installed_dir() / info["id"])
    return info["id"]


def test_only_workers_of_the_matching_build_use_the_selection(ws, monkeypatch):
    speech, special, listen = add(CLONER), add(KOKORO), add(W2V, "listening")
    mac = registry.load(platform=MAC)
    assert runtime_plugins.runtime_id(mac.get(speech)) == "mlx-audio"
    assert runtime_plugins.runtime_id(mac.get(special)) is None
    assert runtime_plugins.runtime_id(mac.get("kakapo.mlx-audio")) is None
    assert runtime_plugins.runtime_id(mac.get("openbmb.voxcpm2")) == "mlx-audio"
    cpu = mac.get(listen)
    assert cpu.variant.lock == "locks/cpu.txt"
    assert runtime_plugins.runtime_id(cpu) == "transformers"
    assert {m["folder"] for m in runtime_plugins.models("transformers")} == {cpu.folder}
    cuda = registry.load(backend="cuda", platform="linux-x86_64").get(listen)
    assert cuda.variant.lock == "locks/cuda.txt"
    assert runtime_plugins.runtime_id(cuda) is None
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "linux-x86_64")
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    assert runtime_plugins.runtime_id(cpu) is None
    assert runtime_plugins.runtime_id(mac.get(speech)) is None
    assert runtime_plugins.runtime_id(cuda) == "transformers"
    assert runtime_plugins.runtime_id(registry.load().get("openbmb.voxcpm2")) is None


@pytest.mark.parametrize("runtime", ["mlx-audio", "transformers"])
def test_worker_checks_do_not_need_weights_or_change_selection(ws, runtime):
    assert runtime_plugins.validate(runtime, sys.executable, None, lambda: False)["inference"] == "worker checked"
    with pytest.raises(rm.Stopped):
        runtime_plugins.validate(runtime, sys.executable, None, lambda: True)
    with pytest.raises(ValueError):
        runtime_plugins.validate(runtime, sys.executable, str(ws), lambda: False)
    assert not rm.load_state()["active"]


def test_binding_restarts_worker_and_protects_running_environment(ws, monkeypatch):
    pid = add(CLONER)
    plugin = registry.load().get(pid)
    selection = {}
    monkeypatch.setattr(rm, "binding", lambda runtime, folder: selection.get((runtime, folder)))
    assert not setup.env_ready(plugin)
    with pytest.raises(pool.EnvironmentMissing):
        pool.default_env_python(plugin)

    def select(version):
        root = config.runtimes_dir() / "envs" / version
        (root / "bin").mkdir(parents=True)
        py = root / "bin/python"
        py.symlink_to(sys.executable)
        selection["mlx-audio", plugin.folder] = {"version": version, "python": py}
        return root

    first = select("stable")
    assert setup.env_ready(plugin)
    assert Path(setup.state(plugin, discover=False)["environment"]["path"]) == first
    assert setup.env_root(plugin) == first
    workers = pool.Pool()
    try:
        client = workers.client(plugin)
        assert client.command[0] == str(first / "bin/python")
        client.describe()
        assert runtime_plugins.in_use(first)
        workers._remember(client.settings_key, {"loaded": True})
        assert workers.known_settings(plugin)
        second = select("new")
        assert workers.known_settings(plugin) is None
        replaced = workers.client(plugin)
        assert replaced is not client and not runtime_plugins.in_use(first)
        assert replaced.command[0] == str(second / "bin/python")
        assert not setup.env_dir(plugin).exists()
    finally:
        workers.stop_all()
    setup.remove(plugin)
    assert first.exists() and second.exists()


def test_first_model_setup_shares_stable_with_other_models(ws, monkeypatch):
    pid = add(CLONER)
    plugin = registry.load().get(pid)
    calls = []
    selection = {}
    py = config.runtimes_dir() / "envs" / "shared" / "bin/python"

    def install(self, runtime, channel, **kw):
        calls.append((runtime, channel))
        py.parent.mkdir(parents=True)
        py.symlink_to(sys.executable)
        return "stable-1"

    def activate(self, runtime, vid, **kw):
        calls.append((runtime, vid))
        selection[runtime] = {"version": vid, "python": py}

    monkeypatch.setattr(rm.Manager, "install", install)
    monkeypatch.setattr(rm.Manager, "activate", activate)
    monkeypatch.setattr(rm, "binding", lambda runtime, folder: selection.get(runtime))

    def fetch(w, folder, stop):
        (folder / "model.safetensors").write_bytes(b"test")

    for _ in range(2):
        assert setup.set_up(plugin, fetch=fetch, adopt=False)["state"]["ready"]
    assert calls == [("mlx-audio", "stable"), ("mlx-audio", "stable-1")]
    assert not setup.env_dir(plugin).exists()
    assert setup.env_python(registry.load().get("openbmb.voxcpm2")) == str(py)
    assert next(m for m in runtime_plugins.models("mlx-audio") if m["folder"] == plugin.folder)["ready"]


def test_removing_last_legacy_link_keeps_a_shared_environment_used_by_a_new_model(ws):
    from kakapo.runtime import weights

    old = registry.load().get("fishaudio.drama3")
    shared = setup.shared_env_dir(old)
    (shared / "bin").mkdir(parents=True)
    (shared / "bin/python").symlink_to(sys.executable)
    (shared / setup.DONE).touch()
    setup.env_dir(old).symlink_to(shared.name)
    pid = add(CLONER)
    new = registry.load().get(pid)
    w, = new.variant.weights
    folder = Path(setup.weights_paths(new)[w.name])
    folder.mkdir(parents=True)
    weights.mark(folder, w)
    assert not setup.env_dir(new).exists()
    assert setup.env_root(new) == shared.resolve()
    assert setup.state(new, discover=False)["ready"]
    setup.remove(old)
    assert not setup.env_dir(old).is_symlink()
    assert setup.env_ready(new)


def test_cuda_validation_catches_silent_cpu_fallback(ws, monkeypatch):
    from kakapo.runtime import weights, worker

    pid = add(W2V, "listening")
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "linux-x86_64")
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    p = registry.load().get(pid)
    w, = p.variant.weights
    folder = Path(setup.weights_paths(p)[w.name])
    folder.mkdir(parents=True)
    weights.mark(folder, w)

    def start(client, load):
        assert load
        client.description = {"plugin": f"{p.id}@{p.manifest.version}", "ops": p.ops}
        client.settings = {"device": "cpu"}

    monkeypatch.setattr(worker.WorkerClient, "start", start)
    with pytest.raises(ValueError, match="CUDA worker loaded the model on cpu"):
        runtime_plugins.validate("transformers", sys.executable, p.folder, lambda: False)


def test_same_lock_cannot_reuse_a_different_build():
    cpu = {"backend": "cpu", "variant": "cpu"}
    cuda = {"backend": "cuda", "variant": "cuda"}
    assert rm.env_key("identical pins", cpu) != rm.env_key("identical pins", cuda)


def test_scan_failure_never_counts_as_no_models(ws, monkeypatch):
    def broken_scan(runtime):
        raise OSError("Cannot read model folders")

    manager = rm.Manager(plugin_models=broken_scan)
    monkeypatch.setattr(manager, "_verify", lambda *args: None)
    monkeypatch.setattr(rm, "installs", lambda *args: {"v": {"env": str(ws)}})
    with pytest.raises(OSError, match="Cannot read model folders"):
        manager.activate("mlx-audio", "v")
    assert not rm.load_state()["active"]


def test_uninstall_adopted_runtime_removes_environment_but_keeps_model(ws):
    model = registry.load().get("openbmb.voxcpm2")
    shared = setup.shared_env_dir(model)
    (shared / "bin").mkdir(parents=True)
    (shared / "bin/python").symlink_to(sys.executable)
    (shared / setup.DONE).touch()
    setup.env_dir(model).symlink_to(shared.name)
    weights = ws / "models" / "test.safetensors"
    weights.parent.mkdir(exist_ok=True)
    weights.write_bytes(b"weights")
    assert rm.installs("mlx-audio")
    rm.Manager().uninstall("mlx-audio", list(rm.installs("mlx-audio")))
    assert not setup.env_dir(model).is_symlink()
    assert not shared.exists() and not rm.installs("mlx-audio")
    assert weights.read_bytes() == b"weights"


@pytest.mark.parametrize("key", ["speech", "voxcpm", "edit", "separate"])
def test_named_workers_install_remove_and_reinstall_without_touching_weights(ws, monkeypatch, key, optional_speech_catalogue):
    from kakapo import models
    from kakapo.runtime import worker_envs

    worker = worker_envs.environments()["worker." + key]
    weights = ws / "sample.safetensors"
    weights.write_bytes(b"test")
    monkeypatch.setattr(models, "package_ready", lambda env: True)
    monkeypatch.setattr(models, "env_commands", lambda env: [["venv", env]])

    def run(cmd, **kwargs):
        assert cmd == ["venv", key]
        (worker.folder / "bin").mkdir(parents=True)
        (worker.folder / "bin/python").symlink_to(sys.executable)
        (worker.folder / "pyvenv.cfg").touch()

    monkeypatch.setattr(setup, "run_command", run)
    for _ in range(2):
        worker.install(lambda: False, print, print)
        assert worker.installed()
        worker.remove()
        assert not worker.folder.exists() and weights.exists()
    worker.folder.symlink_to(ws)
    assert "worker." + key not in worker_envs.environments()
    with pytest.raises(ValueError):
        worker.remove()
    assert weights.exists()


def test_a_worker_no_model_here_runs_in_is_listed_only_while_its_files_remain(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kakapo.runtime import worker_envs
    from kakapo.studio import runtimes_api

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_PREVIEW_BUILDS", "")
    reg = registry.load(backend="cuda", platform="windows-x86_64", installed=False)
    monkeypatch.setattr(runtimes_api.registry, "load", lambda **k: reg)
    key = next(iter(worker_envs.NAMES))
    worker = SimpleNamespace(key=key, version="Python 3.13", folder=tmp_path / "env", installed=lambda: False)
    monkeypatch.setattr(worker_envs, "environments", lambda: {"worker." + key: worker})
    listed = lambda: [p["id"] for p in runtimes_api._programs() if p.get("worker")]  # noqa: E731
    assert listed() == []
    worker.folder.mkdir()
    assert listed() == ["worker." + key]  # it can still be removed


def test_a_build_still_being_tested_is_set_up_with_its_model(tmp_path, monkeypatch):
    """The version manager keeps tested builds only: a model on another one is set up from the provider's own lock."""
    from types import SimpleNamespace

    from kakapo.runtime import manifest_rules, runtime_plugins

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "linux-x86_64")
    provider = registry.BUNDLED / "kakapo.transformers"
    builds = {v.name: v for v in registry.mf.load(provider).variants}
    for backends, name, managed in ((("cuda", "cpu"), "cuda", "transformers"), (("cpu",), "cpu", None)):
        monkeypatch.setattr(runtime_plugins.manager, "host_backends", lambda backends=backends: backends)
        model = SimpleNamespace(variant=builds[name], code=str(provider), code_folder=str(provider),
                                manifest=SimpleNamespace(model=SimpleNamespace(runtime="kakapo.transformers")))
        assert runtime_plugins.runtime_id(model) == managed
        assert runtime_plugins.manager.available("transformers") == bool(managed)
        assert runtime_plugins.manager.set_up_with_models("transformers") != bool(managed)
