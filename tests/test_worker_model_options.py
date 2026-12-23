"""Exercise the bundled worker adapters up to their model calls, without downloading weights."""
import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import soundfile as sf

from kakapo.runtime import registry
from tests.test_enhance_plugin import model_folder, real, tone
from tests.test_enhance_plugin import worker as worker
from tests.test_made_audio_plugins import ACE, MOSS, PLUGINS, SA3, item


def module(monkeypatch, plugin):
    folder = PLUGINS / plugin
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.delitem(sys.modules, "_vs_worker", raising=False)
    spec = importlib.util.spec_from_file_location("worker_under_test", folder / "worker.py")
    model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(model)
    return model


def progress(*_):
    pass


def test_ace_supplies_music_controls_to_generation_params_and_restores_defaults(monkeypatch, tmp_path):
    calls = []

    def generate(dit, lm, params, config, **kw):
        calls.append(params)
        return SimpleNamespace(success=True, extra_outputs={}, audios=[dict(tensor=np.zeros((2, 100)), sample_rate=100)])

    # The real adapter builds both components and the generation request.
    ok = lambda **kw: ("", True)  # noqa: E731
    monkeypatch.setenv("ACESTEP_CHECKPOINTS_DIR", str(tmp_path))
    for name, fake in {
        "torch": SimpleNamespace(Tensor=type("Tensor", (), {})),
        "acestep.handler": SimpleNamespace(AceStepHandler=lambda: SimpleNamespace(initialize_service=ok, device="cpu")),
        "acestep.llm_inference": SimpleNamespace(LLMHandler=lambda: SimpleNamespace(initialize=ok)),
        "acestep.inference": SimpleNamespace(GenerationParams=dict, GenerationConfig=dict, generate_music=generate),
    }.items():
        monkeypatch.setitem(sys.modules, name, fake)
    model = module(monkeypatch, ACE).AceStep()
    model.make, _ = model.build(str(tmp_path), progress)
    options = dict(bpm=85, keyscale="A minor", timesignature="6/8", vocal_language="zh", thinking=False,
                   lm_temperature=0.6, lm_top_p=0.8, lm_top_k=12, lm_cfg_scale=1.5, steps=5, shift=2.0,
                   use_cot_caption=False, use_cot_metas=False, use_cot_language=True)
    spec = registry.load(backend="mlx", platform="darwin-arm64", installed=False).get(ACE).op("music/1")
    assert options.keys() == spec.options.keys()
    song = item(tmp_path, "one", dur_s=12, lyrics="La la la")
    result = model.run_item("music/1", song, dict(options, src_audio="/unused", seed=42), progress)
    actual = calls[0]
    for key in options.keys() - {"steps", "timesignature", "use_cot_language"}:
        assert actual[key] == options[key]
    assert actual["inference_steps"] == 5 and actual["timesignature"] == "6"
    assert actual["use_cot_language"] is False and actual["vocal_language"] == "zh"
    assert actual["seed"] == song["seed"] and "src_audio" not in actual
    assert result["lowering"]["native"]["steps"] == 5
    model.run_item("music/1", song, {}, progress)
    assert calls[1]["inference_steps"] == 8 and calls[1]["shift"] == 3.0
    assert calls[1]["thinking"] is True and calls[1]["vocal_language"] == "en" and "bpm" not in calls[1]
    model.run_item("music/1", item(tmp_path, "two"), options, progress)
    assert calls[2]["instrumental"] and calls[2]["vocal_language"] == "unknown"


@pytest.mark.parametrize("plugin, default_steps", [(MOSS, 100), (SA3, 8)])
def test_sound_effect_model_and_report_agree_on_run_options(monkeypatch, tmp_path, plugin, default_steps):
    native = MagicMock()
    module_ = module(monkeypatch, plugin)
    if plugin == MOSS:
        native.return_value = np.zeros((1, 1, 480))
        native.sample_rate = 48000
        monkeypatch.setitem(sys.modules, "mlx", SimpleNamespace(core=MagicMock()))
        monkeypatch.setitem(sys.modules, "mlx.core", MagicMock())
        monkeypatch.setitem(sys.modules, "moss_sfx_mlx.pipeline_mlx",
                            SimpleNamespace(MossSoundEffectPipeline=SimpleNamespace(from_pretrained=lambda folder: native)))
        model = module_.MossSoundEffect()
        model.make = model.build(str(tmp_path))
        call, steps, guidance = native, "num_inference_steps", 2.5
    else:
        native.generate.return_value[0].float().cpu().numpy.return_value = np.zeros((2, 480))
        fake_torch = MagicMock()
        fake_torch.cuda.is_available.return_value = False
        monkeypatch.setitem(sys.modules, "torch", fake_torch)
        monkeypatch.setitem(sys.modules, "stable_audio_3.loading_utils",
                            SimpleNamespace(load_diffusion_cond=lambda *a, **kw: SimpleNamespace(sample_rate=44100)))
        monkeypatch.setitem(sys.modules, "stable_audio_3.model", SimpleNamespace(StableAudioModel=lambda *args: native))
        (tmp_path / "model_config.json").write_text('{"type":"t5gemma","config":{}}')
        model = module_.StableAudioSfx()
        model.make, model.sample_rate, model.device = model.build(str(tmp_path))
        call, steps, guidance = native.generate, "steps", 1.0

    sound = item(tmp_path, "sound")
    result = model.run_item("sfx/1", sound, dict(steps=4, cfg_scale=2.5), progress)
    args = call.call_args.kwargs
    actual = result["lowering"]["native"]
    assert actual["steps"] == args[steps] == 4
    assert actual["cfg_scale"] == args["cfg_scale"] == guidance
    model.run_item("sfx/1", sound, {}, progress)
    assert call.call_args.kwargs[steps] == default_steps


def test_enhancement_attenuation_is_per_run_even_with_a_warm_model(worker, tmp_path):
    pytest.importorskip("torch")
    plugin = real(worker, tmp_path, weights={"main": model_folder(tmp_path / "model")}, options={"atten_lim_db": 6.0})
    src = tone(tmp_path / "tone.wav", 0.1)
    x, _ = sf.read(src)
    for n, (options, gain) in enumerate([({}, 10 ** -0.3), ({"atten_lim_db": 0.0}, 0.25), ({}, 10 ** -0.3)]):
        plugin.options = options
        out = tmp_path / f"{n}.wav"
        [result] = plugin.results([dict(key=str(n), audio=src, out=str(out))])
        assert result["ok"]
        y, _ = sf.read(out)
        np.testing.assert_allclose(y, x * gain, atol=1e-3)


def test_index_tts_run_defaults_preserve_individual_direction_in_a_batch():
    from tests.test_indextts_plugin import PLUGIN, WorkerTest

    case = WorkerTest()
    case.setUp()
    try:
        client = case.client()
        items = case.items({}, {"x": {PLUGIN: {"speed": 2.0}}})
        result = client.run("speak/1", items, options={"speed": 1.25})["items"]
        assert [r["lowering"]["native"]["duration_factor"] for r in result] == [0.8, 0.5]
        [batch] = [r["many"] for r in case.asked() if "many" in r]
        assert [r["duration_factor"] for r in batch] == [0.8, 0.5]
    finally:
        case.doCleanups()
        case.tearDown()


def test_breeze_direction_overrides_run_settings(monkeypatch, tmp_path):
    plugin = "breezeblue.breeze-tts2"  # its adapter, as the mlx-audio runtime's worker runs it
    monkeypatch.syspath_prepend(str(PLUGINS / "kakapo.mlx-audio"))
    monkeypatch.syspath_prepend(str(PLUGINS / plugin))
    spec = importlib.util.spec_from_file_location("breeze_adapter_under_test", PLUGINS / plugin / "adapter.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    model = SimpleNamespace(sample_rate=24000, generate=MagicMock(return_value=[SimpleNamespace(audio=np.ones(24000) * 0.25)]))
    take = dict(text="Hello there.", description="Friendly", out=str(tmp_path / "take.wav"),
                direction={"x": {plugin: {"temperature": 0.7}}})
    adapter.OPS["design_voice/1"](model, take, dict(temperature=1.1, cfg=2.0, top_k=33), take["out"], progress)
    kw = model.generate.call_args.kwargs
    assert kw["cfg_scale"] == 2.0 and kw["temperature"] == 0.7 and kw["top_k"] == 33


def test_diarization_threshold_reaches_model(monkeypatch, tmp_path):
    mod = module(monkeypatch, "nvidia.nemotron3-diarization")
    model = mod.Nemotron3Diarization()
    model.tmp = str(tmp_path)
    model.model = object.__new__(mod.nm.Diarizer)
    model.model.backend = "mlx"
    model.model.model = MagicMock()
    model.model.model.generate.return_value.segments = []
    recording = tone(tmp_path / "voice.wav", 0.25, sr=16000)
    model.run_item("diarize/1", {"audio": recording}, {"threshold": 0.7}, progress)
    assert model.model.model.generate.call_args.kwargs["threshold"] == 0.7


def test_zero_context_translation_does_not_include_previous_lines(monkeypatch):
    model = module(monkeypatch, "qwen.qwen3.5-translate").Qwen35Translate()
    model.engine = MagicMock()
    model.engine.chat.return_value = "你好", 10, 2
    lines = {"to": "zh", "segments": [dict(id=str(i), text=f"Sentence {i}") for i in range(4)]}
    model.run_item("translate/1", lines, dict(context_before=0, context_after=0), progress)
    chats = [call.args[0] for call in model.engine.chat.call_args_list]
    assert all(len(c) == 2 for c in chats)
    assert "Sentence 1" not in str(chats[0])
