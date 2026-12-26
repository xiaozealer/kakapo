"""A downloaded chat model in the desktop app, whose own Python is the editor's: no PyTorch, Transformers or xgrammar.
The Director and the models that share its environment are set up beside it, and chat runs there."""
import json
import os
import sys
from pathlib import Path

import pytest

from kakapo import config, llm_builtin, memory, models, portable
from kakapo.runtime import chat_client, chat_runtimes, manifest_rules, registry, setup

SHARED = ("kakapo.director-0.8b", "kakapo.director-2b", "funasr.paraformer-zh", "astar.meralion-ser", "sarulab.utmos22-strong")


@pytest.fixture(params=["linux-x86_64", "windows-x86_64"])
def desktop(request, tmp_path, monkeypatch):
    """What studio/desktop_host.py sets, on a computer without a GPU, in an empty workspace."""
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_PIPELINE_PYTHON", sys.executable)
    for name in ("KAKAPO_BACKEND", "KAKAPO_LISTENING_PYTHON", "KAKAPO_PREVIEW_BUILDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "apple_silicon", lambda: False)
    monkeypatch.setattr(config, "nvidia_gpus", lambda: ())
    monkeypatch.setattr(config, "has_packages", lambda names: False)
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: request.param)
    monkeypatch.setattr("kakapo.runtime.manifest.current_platform", lambda: request.param)
    return tmp_path


def make_env(python, packages=config.LISTENING):
    python = Path(python)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.touch()
    for name in packages:
        (portable.site_packages(python.parents[1], models.MAIN_PYTHON) / name).mkdir(parents=True, exist_ok=True)


def chat_model(workspace):
    folder = workspace / "work/models/chat/mine"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"model_type": "qwen3", "architectures": ["Qwen3ForCausalLM"]}))
    for name in ("tokenizer.json", "model.safetensors"):
        (folder / name).write_text("{}")
    return folder


def test_the_editors_python_is_not_taken_for_the_models_environment(desktop):
    reg = registry.load(platform=manifest_rules.current_platform(), installed=False)
    plugins = [reg.get(x) for x in SHARED]
    assert config.pipeline_python() == sys.executable  # the editor's own steps
    assert {setup.env_python(p) for p in plugins} == {config.listening_runtime()}
    assert not any(setup.env_ready(p) for p in plugins) and all(setup.makes_env(p) for p in plugins)
    make_env(config.listening_runtime(), ("torch",))  # an install that was cut off
    assert not any(setup.env_ready(p) for p in plugins)
    make_env(config.listening_runtime())
    assert all(setup.env_ready(p) for p in plugins)


def test_a_python_that_came_with_a_workspace_is_not_run(desktop):
    make_env(portable.env_python(desktop / ".venv"))
    assert config.listening_python() == config.listening_runtime()
    assert chat_runtimes.executable("torch") is None


def test_a_source_install_keeps_the_environment_it_has(desktop, monkeypatch):
    monkeypatch.setattr(config, "has_packages", lambda names: True)
    assert config.listening_python() == sys.executable and not chat_runtimes.isolated("torch")
    monkeypatch.setattr(config, "has_packages", lambda names: False)
    own = portable.env_python(desktop / "elsewhere")
    make_env(own, ())
    monkeypatch.setenv("KAKAPO_PIPELINE_PYTHON", str(own))
    assert config.listening_python() == str(own) and models.env_ready("pipeline")


def test_a_downloaded_model_is_chosen_and_answers_from_that_environment(desktop, monkeypatch):
    folder = chat_model(desktop)
    assert "Set up Kakapo Director" in llm_builtin.problem(folder)
    with pytest.raises(chat_runtimes.NeedsSetup):
        chat_runtimes.worker_python("torch", folder)
    make_env(config.listening_runtime())
    assert llm_builtin.problem(folder) == ""

    class Client:
        settings = {"runtime": "torch", "memory": "PyTorch on cpu"}

    started = []
    monkeypatch.setattr(chat_client, "start", lambda runtime, path, python=None: started.append((runtime, path, str(python))) or Client())
    state, note = llm_builtin._read_model(folder)
    assert (state["engine"], note) == ("worker", "torch, PyTorch on cpu")
    assert started == [("torch", folder, config.listening_runtime())]


def test_what_the_editor_cannot_check_is_still_refused_when_it_is_no_chat_model(desktop):
    for cfg in ({"model_type": "whisper", "architectures": ["WhisperForConditionalGeneration"]},
                {"model_type": "qwen3", "architectures": ["Qwen3ForCausalLM"], "quantization": {"bits": 4}},
                {"model_type": "bert", "architectures": ["BertModel"]}):
        with pytest.raises(ValueError):
            chat_runtimes.options(cfg, "torch")
    assert chat_runtimes.options({"model_type": "qwen3_5", "architectures": ["Qwen3_5ForConditionalGeneration"], "text_config": {}}, "torch") == ["torch"]


def test_custom_code_is_refused_before_suggesting_setup(desktop):
    folder = chat_model(desktop)
    (folder / "config.json").write_text(json.dumps({"model_type": "qwen3", "model_file": "custom.py"}))
    assert "Custom model code is disabled" in llm_builtin.problem(folder)


@pytest.mark.parametrize("force_cpu", [False, True])
def test_set_up_makes_it_once_and_leaves_nothing_half_made(desktop, monkeypatch, force_cpu):
    if force_cpu:
        monkeypatch.setenv("KAKAPO_BACKEND", "cpu")
        monkeypatch.delenv("KAKAPO_DEVICE", raising=False)
        monkeypatch.setattr(config, "nvidia_gpus", lambda: ({"name": "GPU"},))
        assert config.host_backends() == ("cpu",)
        assert config.device() == "cpu"
    home = Path(config.listening_runtime()).parents[1]
    monkeypatch.setattr(models, "uv", lambda: "uv")
    ran = []

    def fails(cmd, stop=None):
        ran.append(cmd)
        make_env(config.listening_runtime(), ())
        raise RuntimeError("no network")

    monkeypatch.setattr(setup, "run_command", fails)
    with pytest.raises(ValueError, match="Could not set up PyTorch"):
        chat_runtimes.prepare("torch", lambda: False)
    assert len(ran) == 1 and not home.exists()
    with pytest.raises(setup.Stopped):
        chat_runtimes.prepare("torch", lambda: True)
    monkeypatch.setattr(setup, "run_command", lambda cmd, stop=None: ran.append(cmd) or make_env(config.listening_runtime()))
    chat_runtimes.prepare("torch", lambda: False)
    made = len(ran)
    assert str(chat_runtimes.executable("torch")) == config.listening_runtime()
    chat_runtimes.prepare("torch", lambda: False)
    assert len(ran) == made and os.path.isdir(home)


@pytest.mark.parametrize("device, operation", [("cuda", "torch_native"), ("cpu", "cpu")])
def test_an_answer_is_held_to_its_schema_without_triton(monkeypatch, device, operation):
    """Triton has no Windows build, and xgrammar picks it by itself on an NVIDIA GPU."""
    from types import SimpleNamespace

    import numpy as np

    took, applied = [], []
    matcher = SimpleNamespace(is_terminated=lambda: took[-1:] == [9], accept_token=took.append, fill_next_token_bitmask=lambda bitmask: None)
    monkeypatch.setitem(sys.modules, "xgrammar", SimpleNamespace(
        GrammarMatcher=lambda grammar: matcher, allocate_token_bitmask=lambda n, vocab: SimpleNamespace(to=lambda d: (n, vocab)),
        apply_token_bitmask_inplace=lambda scores, bitmask, backend: applied.append((bitmask, backend))))
    mask = llm_builtin._TorchMask(SimpleNamespace(tokenizer_info=SimpleNamespace(vocab_size=64)), 3)
    scores = SimpleNamespace(device=SimpleNamespace(type=device))
    for ids in ([1, 2, 3], [1, 2, 3, 7], [1, 2, 3, 7, 9]):
        assert mask(np.array([ids]), scores) is scores
    assert took == [7, 9]  # the answer's tokens, each once, and none of the prompt's
    assert applied == [((1, 64), operation)] * 2  # nothing is ruled out once the answer is complete


@pytest.fixture
def studio(desktop):
    """The Studio's own requests, with the voice builder it would really start."""
    import unittest

    import numpy as np
    import soundfile as sf
    from fastapi.testclient import TestClient

    from kakapo.studio import server
    from tests.helpers import speech_engine

    case = unittest.TestCase()
    recording = desktop / "rec.wav"
    sf.write(recording, 0.1 * np.sin(np.arange(16000) * 0.06), 16000)
    with TestClient(server.create_app(speech_engine(case))) as client:
        yield lambda: client.post("/api/voices/upload", data={"name": "Mina"}, files=[("files", ("a.wav", recording.read_bytes(), "audio/wav"))]), client
    case.doCleanups()


def test_a_voice_is_built_in_the_environment_that_can_measure_it(studio, monkeypatch):
    import time

    from kakapo.studio import voice_jobs

    upload, client = studio
    refused = upload()
    assert refused.status_code == 400 and "Set it up in Models" in refused.json()["detail"]

    make_env(config.listening_runtime())
    ran, idle = [], ["a chat model"]
    monkeypatch.setattr(memory, "budget_gb", lambda: 9.0)
    monkeypatch.setitem(memory._RESIDENTS, "idle", memory.Resident("idle", lambda: bool(idle), lambda: 4.0, idle.clear))

    def follow(self, cmd, st, env, key=None, own_group=False):
        assert not idle  # it made way for the recognizer the builder loads
        ran.append((cmd[0], cmd[2], env["KAKAPO_PIPELINE_PYTHON"]))
        st["result"] = {"clips": 1}
        return 0

    monkeypatch.setattr(voice_jobs.VoiceJobs, "follow", follow)
    job = upload().json()["job"]
    for _ in range(200):
        if client.get(f"/api/voices/upload/{job}").json()["state"] != "running":
            break
        time.sleep(0.02)
    python = config.listening_runtime()
    assert ran == [(python, "kakapo.pipeline.addvoice", python)]

@pytest.mark.parametrize("gpu", [False, True])
def test_chat_settings_follow_the_selected_loader_on_desktop(desktop, monkeypatch, gpu):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.runtime import chat_discovery
    from kakapo.studio import model_options_api

    monkeypatch.setattr(config, "nvidia_gpus", lambda: ({"name": "Test GPU"},) if gpu else ())
    folder = chat_model(desktop)
    (folder / "chat_template.jinja").write_text("{% if enable_thinking %}think{% endif %}")
    monkeypatch.setitem(llm_builtin._STATE, "path", folder)
    monkeypatch.setitem(llm_builtin._STATE, "used_options", [])
    assert chat_runtimes.resolve(folder, llm_builtin.engine()) == "torch"
    assert not llm_builtin.capabilities().native_tools
    report = chat_discovery.inspect(folder)
    assert report["subject"]["backend"] == ("cuda" if gpu else "cpu")
    assert "reasoning_effort" not in report["tasks"][0]["capabilities"]
    assert llm_builtin._torch_sampling() == {"do_sample": False}
    app = FastAPI()
    model_options_api.mount(app, desktop)
    url = "/api/model-options"
    with TestClient(app) as client:
        row = next(r for r in client.get(url).json()["profiles"] if r["model"] == str(folder))
        assert set(row["schema"]["properties"]) == {"top_k", "top_p", "min_p", "temperature"}
        def save(**values):
            return client.post(url, json=dict(model=str(folder), op="chat/1", scope="defaults", values=values))
        assert save(reasoning_effort="high").status_code == 422
        assert save(temperature=0.7, top_k=5, top_p=0.75, min_p=0.02).is_success
        assert llm_builtin._torch_sampling() == dict(do_sample=True, temperature=0.7, top_k=5, top_p=0.75, min_p=0.02)
        assert llm_builtin._torch_sampling({"type": "object"}) == {"do_sample": False}
        assert not llm_builtin._STATE["used_options"]
        assert save(temperature=0.2).is_success
        assert llm_builtin._torch_sampling() == dict(do_sample=True, temperature=0.2, top_k=0, top_p=1.0, min_p=None)
        assert llm_builtin._STATE["used_options"] == ["temperature"]
        assert save(temperature=2, top_p=1, min_p=1, top_k=5).is_success
        settings = llm_builtin._torch_sampling()
        assert all(isinstance(settings[k], float) for k in ("temperature", "top_p", "min_p"))
        assert isinstance(settings["top_k"], int)
        assert save(temperature=0, top_k=2).is_success
        assert llm_builtin._torch_sampling() == {"do_sample": False}
        assert not llm_builtin._STATE["used_options"]
