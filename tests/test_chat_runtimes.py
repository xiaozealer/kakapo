"""Offline tests for managed language workers and selection of local runtimes."""
import json
import sys
from types import SimpleNamespace

import pytest

from kakapo import cancellation, director_profile, llm_builtin, llm_functions
from kakapo.runtime import chat_client, chat_runtimes, setup

MINI = dict(model_type="minicpm5_moe", vocab_size=128, hidden_size=128, num_hidden_layers=2,
            intermediate_size=256, num_attention_heads=4, num_key_value_heads=2, head_dim=32,
            rope_theta=5000000, rms_norm_eps=1e-6, first_k_dense_replace=1, moe_intermediate_size=128,
            n_shared_experts=1, n_routed_experts=4, num_experts_per_tok=2, routed_scaling_factor=3.66,
            hidden_act="silu", tie_word_embeddings=False, use_gated_attention=True,
            quantization=dict(bits=4, group_size=128, mode="affine"))


def native(monkeypatch, types):
    def lookup(cfg):
        if cfg["model_type"] not in types:
            raise ValueError("unsupported")
        return object, object
    monkeypatch.setitem(sys.modules, "mlx_lm", SimpleNamespace(utils=SimpleNamespace(_get_classes=lookup)))


def test_inspection_and_loading_select_same_engine(tmp_path, monkeypatch):
    native(monkeypatch, ["qwen3"])
    assert chat_runtimes.options({"model_type": "qwen3"}, "mlx") == ["mlx-lm"]
    assert chat_runtimes.options(MINI, "mlx") == ["mlx-vlm"]
    for name in ("tokenizer.json", "model.safetensors"):
        (tmp_path / name).write_bytes(b"{}")
    (tmp_path / "config.json").write_text(json.dumps(MINI))
    sidecar = tmp_path / ".voice-source.json"
    sidecar.write_text('{"runtime":"mlx"}')
    assert chat_runtimes.resolve(tmp_path, "mlx") == "mlx-vlm"
    initial, fingerprint = director_profile.identity(tmp_path), director_profile.fingerprint(tmp_path)
    from kakapo.runtime import runtime_manager
    monkeypatch.setattr(runtime_manager, "supported_by_active", lambda cfg: {"mlx-lm": True})
    assert chat_runtimes.options(MINI, "mlx") == ["mlx-lm", "mlx-vlm"]
    assert chat_runtimes.resolve(tmp_path, "mlx") == "mlx-lm"
    sidecar.write_text('{"runtime":"mlx-vlm"}')
    assert chat_runtimes.resolve(tmp_path, "mlx") == "mlx-vlm"
    assert director_profile.identity(tmp_path) != initial
    assert director_profile.fingerprint(tmp_path) == fingerprint


def test_data_only_new_family_and_rejections(monkeypatch):
    native(monkeypatch, [])
    monkeypatch.setitem(chat_runtimes.FAMILIES, "mlx-vlm", [{"model_type": "new_text"}])
    assert chat_runtimes.options({"model_type": "new_text"}, "mlx") == ["mlx-vlm"]
    for cfg in (dict(MINI, model_file="untrusted.py"), {"model_type": "../invalid"}, {"model_type": "unknown"}):
        with pytest.raises(ValueError):
            chat_runtimes.options(cfg, "mlx")
    with pytest.raises(ValueError):
        chat_runtimes.environment("../../malicious")


def test_setup_uses_only_bundled_lock_and_reuses_ready_environment(tmp_path, monkeypatch):
    from kakapo.runtime import runtime_manager

    monkeypatch.setenv("KAKAPO_RUNTIMES", str(tmp_path / "runtimes"))
    monkeypatch.setattr(chat_runtimes.config, "workspace", lambda: tmp_path)
    # Exercise the MLX lock and reuse path with a stand-in installer on every host.
    monkeypatch.setattr("kakapo.runtime.manifest_rules.current_platform", lambda: "darwin-arm64")
    monkeypatch.setattr(runtime_manager, "_uv", lambda: "/test/uv")
    calls, installed = [], []

    def run(cmd, stopped, say):
        calls.append(cmd)
        if "venv" in cmd:
            root = chat_runtimes.Path(cmd[-1])
            (root / "bin").mkdir(parents=True)
            (root / "bin/python").touch()
        if "install" in cmd:
            installed.append(chat_runtimes.Path(cmd[-1]).read_text())

    def probe(python, request):
        return {"version": "0.8.5", "commit": None, "imports": {n: True for n in request["requires"]}, "packages": []}

    manager = runtime_manager.Manager(run=run, probe=probe, models=lambda: [])
    with pytest.raises(setup.Stopped):
        chat_runtimes.prepare("mlx-vlm", lambda: True, manager)
    assert not calls and not chat_runtimes.executable("mlx-vlm")
    for _ in range(2):
        chat_runtimes.prepare("mlx-vlm", lambda: False, manager)
    assert len(calls) == 2 and installed == [chat_runtimes._lock("mlx-vlm").read_text()]
    python = chat_runtimes.executable("mlx-vlm")
    assert python.is_file() and (tmp_path / "runtimes") in python.parents
    assert not (tmp_path / "work").exists()  # nothing is installed inside the workspace any more


def test_worker_returns_structured_and_native_results_and_preserves_errors():
    message = {"role": "assistant", "content": "ok", "tool_calls": []}
    responses = iter([dict(ok=True, text="{}", usage={}), dict(ok=True, message=message),
                      dict(ok=True, unsupported=True), dict(ok=False, error=dict(data=dict(type="Unfinished")))])
    client = SimpleNamespace(name="test", run=lambda *args, **kwargs: {"items": [next(responses)]})

    def ask(tools):
        return chat_client.complete(client, "prompt", None, 20, float("inf"), tools, False)
    assert ask(None) == ("{}", {})
    assert ask([]) == message
    assert ask([]) is NotImplemented
    with pytest.raises(llm_functions.Unfinished):
        ask([])


def test_worker_cancellation_and_unload(monkeypatch):
    import threading

    stop = threading.Event()
    interrupted = threading.Event()

    def run(*args, **kwargs):
        stop.set()
        assert interrupted.wait(2)
        return {"items": [{"ok": True, "text": "discard", "usage": {}}]}

    worker = SimpleNamespace(name="test", loaded=True, run=run, stop=interrupted.clear,
                             cancel=lambda: interrupted.set() or True)
    with pytest.raises(cancellation.Stopped), cancellation.using(stop):
        chat_client.complete(worker, "prompt", None, 20, float("inf"), None, False)
    monkeypatch.setattr(llm_builtin, "_STATE", dict(engine="worker", model=worker))
    llm_builtin._unload()
    assert not interrupted.is_set() and not llm_builtin.loaded()


def test_managed_folder_requires_its_own_environment_before_role_selection(tmp_path, monkeypatch):
    native(monkeypatch, [])
    monkeypatch.setattr(chat_runtimes.config, "backend", lambda: "mlx")
    monkeypatch.setattr(chat_runtimes, "executable", lambda runtime, folder=None: None)
    for name in ("tokenizer.json", "model.safetensors"):
        (tmp_path / name).write_bytes(b"{}")
    (tmp_path / "config.json").write_text(json.dumps(MINI))
    message = llm_builtin.problem(tmp_path)
    assert "MLX-VLM" in message and "Settings → Runtimes" in message
    with pytest.raises(chat_runtimes.NeedsSetup) as error:
        chat_runtimes.worker_python("mlx-vlm", tmp_path)
    assert str(error.value) == message
    monkeypatch.setattr(chat_runtimes, "executable", lambda runtime, folder=None: sys.executable)
    assert llm_builtin.problem(tmp_path) == ""


@pytest.mark.parametrize("supported", [True, False])
def test_local_import_probes_uncatalogued_architecture_only_on_first_load(tmp_path, monkeypatch, supported):
    from kakapo.runtime import runtime_manager

    cfg = {"model_type": "new_native_arch"}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    verdicts = {"mlx-lm": None}
    calls = []

    def check(self, runtime, config):
        calls.append((runtime, config))
        verdicts[runtime] = supported
        return supported

    monkeypatch.setattr(chat_runtimes, "_pinned", lambda folder: None)
    monkeypatch.setattr(runtime_manager, "supported_by_active", lambda config: verdicts)
    monkeypatch.setattr(runtime_manager.Manager, "check_config", check)
    with pytest.raises(ValueError, match="unavailable"):
        chat_runtimes.resolve(tmp_path, "mlx")
    assert not calls
    for _ in range(2):
        if supported:
            assert chat_runtimes.resolve(tmp_path, "mlx", for_load=True) == "mlx-lm"
        else:
            with pytest.raises(ValueError, match="unavailable"):
                chat_runtimes.resolve(tmp_path, "mlx", for_load=True)
    assert calls == [("mlx-lm", cfg)]

@pytest.mark.parametrize("backend,engine,library,loaders", [
    ("mlx", "mlx", "mlx", ("mlx-lm", "mlx-vlm")),
    ("cpu", "torch", "transformers", ("torch",)),
    ("cuda", "torch", "transformers", ("torch",)),
])
def test_chat_engine_selection_is_explicit(monkeypatch, backend, engine, library, loaders):
    monkeypatch.setattr(chat_runtimes.config, "backend", lambda: backend)
    assert llm_builtin.engine() == engine
    spec = llm_builtin.capabilities()
    assert spec.library == library and spec.loaders == loaders
    assert all(chat_runtimes.for_loader(loader) == engine for loader in loaders)


def test_unregistered_engines_and_loaders_are_not_guessed(monkeypatch):
    monkeypatch.setattr(chat_runtimes.config, "backend", lambda: "unrecognized")
    with pytest.raises(ValueError, match="No local chat engine"):
        llm_builtin.engine()
    with pytest.raises(ValueError, match="Unknown chat engine"):
        chat_runtimes.options(MINI, "unrecognized")
    with pytest.raises(ValueError, match="Unknown chat loader"):
        chat_runtimes.for_loader("unrecognized")


def test_worker_uses_the_selected_loader_even_when_the_host_default_differs(tmp_path, monkeypatch):
    from kakapo.runtime import chat_worker

    assert set(chat_worker.LOADERS) == {loader for spec in chat_runtimes.ENGINES.values() for loader in spec.loaders}
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setattr(llm_builtin, "_load_torch", lambda path: ("model", "tokenizer", "hf", [1], 5, "cpu"))
    monkeypatch.setattr(llm_builtin, "_fitted", lambda path: (path, None, None))
    info = SimpleNamespace(from_huggingface=lambda *args, **kw: object())
    monkeypatch.setitem(sys.modules, "xgrammar", SimpleNamespace(TokenizerInfo=info, GrammarCompiler=lambda *args, **kw: object()))
    result, _ = llm_builtin._read_model(tmp_path, worker_runtime="torch")
    assert result["engine"] == "torch" and result["model"] == "model"


def test_runtime_ready_distinguishes_in_process_from_missing_worker(tmp_path, monkeypatch):
    from kakapo.runtime import local_inspect

    found = local_inspect.Found(str(tmp_path), str(tmp_path), "test", task="chat", runtime="torch")
    monkeypatch.setattr(chat_runtimes, "executable", lambda *a: None)
    monkeypatch.setattr(chat_runtimes, "isolated", lambda *a: False)
    assert local_inspect.runtime_ready(found)
    monkeypatch.setattr(chat_runtimes, "isolated", lambda *a: True)
    assert not local_inspect.runtime_ready(found)
    monkeypatch.setattr(chat_runtimes, "executable", lambda *a: sys.executable)
    assert local_inspect.runtime_ready(found)
