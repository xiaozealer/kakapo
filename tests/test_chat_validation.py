"""Chat checkpoints whose config.json writes a whole number where the installed Transformers' schema asks for a decimal:
fitted losslessly at every load (an overlay; the download is never changed) and checked at install, in the runtime's
own Python, before the weights are fetched."""
import dataclasses
import json
import subprocess
import sys
import types
import typing
from pathlib import Path

import pytest

from kakapo import llm_builtin
from kakapo.runtime import chat_validation
from kakapo.runtime import config_preflight as pre

# --- declared types ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tp, want", [
    (float, {"float"}),
    (float | None, {"float", "none"}),
    (typing.Optional[float], {"float", "none"}),
    ("float | None", {"float", "none"}),
    ("Optional[float]", {"float", "none"}),
    ("typing.Union[float, None]", {"float", "none"}),
    (float | int, {"float", "int"}),
    ("str | torch.dtype | None", {"str", "other", "none"}),
    ("list[float] | None", {("list", frozenset({"float"})), "none"}),
    (tuple[float, ...], {("list", frozenset({"float"}))}),
    (typing.Any, {"any"}),
    ("dict[str, typing.Any] | None", {"other", "none"}),
    ("not valid python (", {"other"}),
])
def test_declared_types_are_read_without_evaluating_them(tp, want):
    assert pre.kinds(tp) == frozenset(want)


@pytest.mark.parametrize("value, tp, want", [
    (20, float | None, 20.0),
    (0, "float", 0.0),
    (-3, "Optional[float]", -3.0),
    (2 ** 53, float, float(2 ** 53)),
    ([1, 2.5, None], "list[float] | None", [1.0, 2.5, None]),
])
def test_whole_numbers_become_the_decimals_the_schema_asks_for(value, tp, want):
    got = pre.fit(value, pre.kinds(tp))
    assert got == want and type(got) is type(want)
    if isinstance(got, list):
        assert [type(v) for v in got] == [type(v) for v in want]


@pytest.mark.parametrize("value, tp", [
    (True, float),                      # a boolean is not a number to fit
    (2 ** 53 + 1, float),               # would not be exact
    (20, float | int),                  # an integer is accepted as it is
    (20, int),
    (20, typing.Any),
    (20, "float | SomeClass"),          # something unknown might take the integer
    (20.5, float),                      # already a decimal
    ("20", float),                      # a string is the library's to judge
    ([1, "a"], list[float]),
    ([1, 2], list[float | int]),
    ([1, 2], list[float] | typing.Any),
    ([1.0, 2.0], list[float]),          # nothing to change
])
def test_anything_else_is_left_for_the_library_to_judge(value, tp):
    assert pre.fit(value, pre.kinds(tp)) is NotImplemented


# --- a schema like Transformers' (dataclass configs with sub_configs) --------------------------------------------------

@dataclasses.dataclass
class TextConfig:
    model_type: str = "toy_text"
    final_logit_softcapping: float | None = None
    rms_norm_eps: float = 1e-6
    vocab_size: int = 10
    dropout: "float | int" = 0.0


@dataclasses.dataclass
class VisionConfig:
    model_type: str = "toy_vision"
    layer_norm_eps: "float" = 1e-6


class AutoConfig:  # stands for Transformers' AutoConfig: the nested model_type decides
    pass


@dataclasses.dataclass
class ToyConfig:
    model_type: str = "toy"
    initializer_range: float | None = None
    text_config: dict | None = None
    vision_config: dict | None = None
    sub_configs: typing.ClassVar = {"text_config": TextConfig, "vision_config": AutoConfig}


MAPPING = {"toy": ToyConfig, "toy_text": TextConfig, "toy_vision": VisionConfig}


def test_nested_sub_configs_are_fitted_by_their_own_classes():
    cfg = {"model_type": "toy", "initializer_range": 0, "custom_key": 3,
           "text_config": {"final_logit_softcapping": 20, "rms_norm_eps": 1, "vocab_size": 7, "dropout": 0, "unknown": 1},
           "vision_config": {"model_type": "toy_vision", "layer_norm_eps": 1},
           "rope_parameters": {"factor": 8}}
    before = json.dumps(cfg)
    fitted, changes = pre.normalize(cfg, MAPPING)
    assert json.dumps(cfg) == before  # the caller's dict is untouched
    assert {c["path"]: (c["from"], c["to"]) for c in changes} == {
        "initializer_range": (0, 0.0), "text_config.final_logit_softcapping": (20, 20.0),
        "text_config.rms_norm_eps": (1, 1.0), "vision_config.layer_norm_eps": (1, 1.0)}
    assert type(fitted["text_config"]["final_logit_softcapping"]) is float
    # undeclared keys, an int|float field, an int field and a plain dict keep their values and types
    assert fitted["custom_key"] == 3 and fitted["text_config"]["unknown"] == 1
    assert type(fitted["text_config"]["vocab_size"]) is int and type(fitted["text_config"]["dropout"]) is int
    assert fitted["rope_parameters"] == {"factor": 8}


def test_a_model_type_the_library_does_not_know_is_left_as_it_is():
    cfg = {"model_type": "brand_new", "x": 1}
    assert pre.normalize(cfg, MAPPING) == (cfg, [])
    assert pre.normalize({"model_type": "../../etc", "x": 1}, MAPPING)[1] == []
    assert pre.validate(cfg, MAPPING) is None  # cannot judge: no class for it


def test_an_auto_sub_config_without_a_model_type_is_not_guessed():
    fitted, changes = pre.normalize({"model_type": "toy", "vision_config": {"layer_norm_eps": 1}}, MAPPING)
    assert changes == [] and fitted["vision_config"]["layer_norm_eps"] == 1


# --- the installed Transformers --------------------------------------------------------------------------------------

def _strict():
    found = pre.library()
    if found is None:
        pytest.skip("Transformers is not installed here")
    cfg = {"model_type": "gemma3", "text_config": {"model_type": "gemma3_text", "final_logit_softcapping": 20}}
    if pre.config_class(found[1], "gemma3") is None or not pre.validate(cfg, found[1]):
        pytest.skip("this Transformers does not check field types")
    return found, cfg


def test_the_installed_library_refuses_the_whole_number_and_accepts_the_fitted_config():
    (version, mapping), cfg = _strict()
    assert "final_logit_softcapping" in pre.validate(cfg, mapping)
    fitted, changes = pre.normalize(cfg)
    assert [c["path"] for c in changes] == ["text_config.final_logit_softcapping"]
    assert pre.validate(fitted) == ""


# --- loading through an overlay ----------------------------------------------------------------------------------------

def _checkpoint(folder, cfg):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps(cfg))
    (folder / "tokenizer.json").write_text("{}")
    (folder / "model.safetensors").write_bytes(b"weights")
    return folder


def test_the_overlay_reads_as_the_checkpoint_with_its_config_fitted(tmp_path):
    root = _checkpoint(tmp_path / "m", {"model_type": "toy", "initializer_range": 0})
    original = (root / "config.json").read_bytes()
    fitted, _ = pre.normalize(json.loads(original), MAPPING)
    overlay = pre.Overlay(root, fitted)
    assert json.loads((overlay.path / "config.json").read_text()) == {"model_type": "toy", "initializer_range": 0.0}
    assert (overlay.path / "model.safetensors").is_symlink()
    assert (overlay.path / "model.safetensors").read_bytes() == b"weights"
    overlay.cleanup()
    assert not overlay.path.exists()
    assert (root / "config.json").read_bytes() == original and (root / "model.safetensors").read_bytes() == b"weights"


class FakeXgrammar(types.ModuleType):
    def __init__(self):
        super().__init__("xgrammar")
        self.TokenizerInfo = types.SimpleNamespace(from_huggingface=lambda *a, **k: "info")
        self.GrammarCompiler = lambda info, cache_enabled: "compiler"


def test_a_load_reads_the_fitted_config_and_unload_removes_the_overlay(tmp_path, monkeypatch):
    root = _checkpoint(tmp_path / "m", {"model_type": "toy", "initializer_range": 0})
    original = (root / "config.json").read_bytes()
    monkeypatch.setattr(pre, "library", lambda: ("9.9", MAPPING))
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setitem(sys.modules, "xgrammar", FakeXgrammar())
    seen = {}

    def load_mlx(folder, loader):
        seen["folder"] = Path(folder)
        seen["config"] = json.loads((Path(folder) / "config.json").read_text())
        return "model", "tok", "hf", [1], None, "1.0 GB"

    monkeypatch.setattr(llm_builtin, "_load_mlx", load_mlx)
    state, note = llm_builtin._read_model(root, mlx_loader=object())
    assert seen["config"]["initializer_range"] == 0.0 and type(seen["config"]["initializer_range"]) is float
    assert seen["folder"] != root and state["overlay"].path == seen["folder"]
    assert "initializer_range" in note
    assert (root / "config.json").read_bytes() == original
    monkeypatch.setitem(llm_builtin._STATE, "model", "model")
    monkeypatch.setitem(llm_builtin._STATE, "engine", "fake")
    monkeypatch.setitem(llm_builtin._STATE, "overlay", state["overlay"])
    llm_builtin._unload()
    assert not seen["folder"].exists() and llm_builtin._STATE["overlay"] is None
    assert (root / "config.json").read_bytes() == original


def test_a_config_that_needs_nothing_loads_from_the_checkpoint_itself(tmp_path, monkeypatch):
    root = _checkpoint(tmp_path / "m", {"model_type": "toy", "initializer_range": 0.02})
    monkeypatch.setattr(pre, "library", lambda: ("9.9", MAPPING))
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setitem(sys.modules, "xgrammar", FakeXgrammar())
    seen = []
    monkeypatch.setattr(llm_builtin, "_load_mlx", lambda folder, loader: seen.append(folder) or ("m", "t", "h", [1], None, "n"))
    state, note = llm_builtin._read_model(root, mlx_loader=object())
    assert seen == [root] and state["overlay"] is None and note == "n"


def test_a_failed_load_removes_its_overlay(tmp_path, monkeypatch):
    root = _checkpoint(tmp_path / "m", {"model_type": "toy", "initializer_range": 0})
    monkeypatch.setattr(pre, "library", lambda: ("9.9", MAPPING))
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setitem(sys.modules, "xgrammar", FakeXgrammar())
    seen = []

    def fail(folder, loader):
        seen.append(Path(folder))
        raise RuntimeError("no memory")

    monkeypatch.setattr(llm_builtin, "_load_mlx", fail)
    with pytest.raises(RuntimeError):
        llm_builtin._read_model(root, mlx_loader=object())
    assert seen and seen[0] != root and not seen[0].exists()


# --- the install check -------------------------------------------------------------------------------------------------

def _staged(folder, cfg, template=True):
    from tokenizers import Tokenizer, models, pre_tokenizers

    folder.mkdir(parents=True)
    vocab = {w: i for i, w in enumerate(["<pad>", "<eos>", "hello", "world"])}
    tok = Tokenizer(models.WordLevel(vocab, unk_token="<pad>"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.save(str(folder / "tokenizer.json"))
    extra = {"chat_template": "{% for m in messages %}{{ m['content'] }}{% endfor %}"} if template else {}
    (folder / "tokenizer_config.json").write_text(json.dumps(
        {"tokenizer_class": "PreTrainedTokenizerFast", "eos_token": "<eos>", "pad_token": "<pad>", **extra}))
    (folder / "config.json").write_text(json.dumps(cfg))
    return folder


@pytest.mark.parametrize("runtime", ["torch", "mlx-lm"])
def test_install_check_runs_in_the_runtimes_python_and_reports_the_fits(tmp_path, runtime):
    _, cfg = _strict()
    if runtime == "mlx-lm":
        pytest.importorskip("mlx_lm", exc_type=ModuleNotFoundError)
    stage = _staged(tmp_path / "stage", {**cfg, "eos_token_id": 1})
    before = {p.name: p.read_bytes() for p in stage.iterdir()}
    report = chat_validation.check(stage, runtime, python=sys.executable)
    assert report["status"] == "ok" and report["library"].startswith("transformers ")
    assert report["config"] == {"checked": True, "changes": [
        {"path": "text_config.final_logit_softcapping", "from": 20, "to": 20.0}]}
    assert report["parser"] in ("verified", "not_applicable")
    assert {p.name: p.read_bytes() for p in stage.iterdir()} == before  # nothing written, no weights needed


def test_install_check_refuses_what_the_library_still_rejects(tmp_path):
    _strict()
    stage = _staged(tmp_path / "stage", {"model_type": "gemma3_text", "vocab_size": "many"})
    with pytest.raises(ValueError, match="cannot read this model's configuration") as got:
        chat_validation.check(stage, "mlx-lm", python=sys.executable)
    assert str(tmp_path) not in str(got.value)


def test_install_check_refuses_a_tokenizer_that_does_not_load(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "config.json").write_text(json.dumps({"model_type": "toy", "initializer_range": 0}))
    monkeypatch.setattr(pre, "library", lambda: ("9.9", MAPPING))
    monkeypatch.setattr(pre, "validate", lambda cfg, mapping=None: "")

    def broken(folder, cfg, eng):
        raise OSError(f"{folder}/tokenizer.json is missing")

    monkeypatch.setattr(llm_builtin, "_tokenizer", broken)
    with pytest.raises(ValueError, match="The tokenizer does not load") as got:
        chat_validation.inspect(stage, "mlx-lm")
    assert str(stage) not in str(got.value)


def test_install_check_loads_the_tokenizer_from_the_fitted_config(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "config.json").write_text(json.dumps({"model_type": "toy", "initializer_range": 0}))
    monkeypatch.setattr(pre, "library", lambda: ("9.9", MAPPING))
    monkeypatch.setattr(pre, "validate", lambda cfg, mapping=None: "")
    seen = {}

    def tokenizer(folder, cfg, eng):
        seen.update(config=json.loads((Path(folder) / "config.json").read_text()), eng=eng, cfg=cfg, folder=Path(folder))
        return "tokenizer"

    monkeypatch.setattr(llm_builtin, "_tokenizer", tokenizer)
    monkeypatch.setattr("kakapo.response_parser.validate", lambda t: t == "tokenizer")
    report = chat_validation.inspect(stage, "mlx-vlm")
    assert report["parser"] == "verified" and seen["eng"] == "mlx"
    assert seen["config"]["initializer_range"] == 0.0 and seen["cfg"]["initializer_range"] == 0.0
    assert not seen["folder"].exists()  # the overlay is gone after the check
    assert json.loads((stage / "config.json").read_text())["initializer_range"] == 0


@pytest.mark.parametrize("validate, want", [(lambda t: True, "verified"), (lambda t: False, "not_applicable")])
def test_the_response_parser_decides_verified_or_not_applicable(validate, want, monkeypatch):
    monkeypatch.setattr("kakapo.response_parser.validate", validate)
    assert chat_validation._parser("tok") == want


def test_a_parser_refusal_fails_the_check(monkeypatch):
    def validate(tokenizer):
        raise ValueError("Inconsistent assistant prefix")

    monkeypatch.setattr("kakapo.response_parser.validate", validate)
    with pytest.raises(ValueError, match="replies cannot be read: Inconsistent assistant prefix"):
        chat_validation._parser("tok")


def test_custom_model_code_is_refused_before_anything_loads(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "config.json").write_text(json.dumps({"model_type": "toy", "model_file": "evil.py"}))
    monkeypatch.setattr(llm_builtin, "_tokenizer", lambda *a: pytest.fail("loaded a tokenizer"))
    with pytest.raises(ValueError, match="Custom model code is disabled"):
        chat_validation.inspect(stage, "mlx-lm")


def test_check_uses_the_runtime_binding_and_reports_a_missing_runtime(tmp_path, monkeypatch):
    from kakapo.runtime import chat_runtimes

    def needs(runtime, folder):
        raise chat_runtimes.NeedsSetup(chat_runtimes.setup_message(runtime))

    monkeypatch.setattr(chat_runtimes, "worker_python", needs)
    with pytest.raises(ValueError, match="Set up MLX-VLM"):
        chat_validation.check(tmp_path, "mlx-vlm")
    seen = {}

    def run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"], input=json.loads(kw["input"]))
        return subprocess.CompletedProcess(cmd, 0, "noise\n" + chat_validation.NOTE + json.dumps(
            {"ok": True, "library": None, "config": {"checked": False, "changes": []}, "parser": "unchecked"}) + "\n", "")

    monkeypatch.setattr(chat_runtimes, "worker_python", lambda runtime, folder: "/envs/chat/bin/python")
    monkeypatch.setattr(subprocess, "run", run)
    assert chat_validation.check(tmp_path, "mlx-vlm")["config"] == {"checked": False, "changes": []}
    assert seen["cmd"][:2] == ["/envs/chat/bin/python", "-P"] and seen["input"]["runtime"] == "mlx-vlm"
    assert seen["env"]["HF_HUB_OFFLINE"] == "1" and seen["env"]["TRANSFORMERS_OFFLINE"] == "1"


@pytest.mark.parametrize("outcome, match", [
    (subprocess.CompletedProcess([], 1, "Traceback /secret/path", ""), "could not check this model"),
    (subprocess.CompletedProcess([], 0, chat_validation.NOTE + "{not json", ""), "could not check this model"),
    (subprocess.TimeoutExpired([], 1), "took too long"),
    (OSError("no such file"), "Cannot start mlx-lm"),
])
def test_a_check_that_cannot_run_fails_safely(outcome, match, tmp_path, monkeypatch):
    def run(cmd, **kw):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match=match) as got:
        chat_validation.check(tmp_path, "mlx-lm", python="/x/python")
    assert "/secret/path" not in str(got.value)


# --- native function chat ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tokenizer, want", [
    (types.SimpleNamespace(has_tool_calling=True), True),
    (types.SimpleNamespace(has_tool_calling=False, response_template={"fields": {"content": {}, "tool_calls": {}}}), True),
    (types.SimpleNamespace(has_tool_calling=False, response_template={"fields": {"content": {}}}), False),
    (types.SimpleNamespace(has_tool_calling=False, response_template={"fields": None}), False),
    (types.SimpleNamespace(has_tool_calling=False), False),
])
def test_mlx_function_chat_follows_mlx_lm_or_a_declared_response_template(tokenizer, want, monkeypatch):
    from kakapo import llm_functions

    calls = []
    monkeypatch.setitem(sys.modules, "mlx", types.SimpleNamespace(core=types.SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "mlx.core", sys.modules["mlx"].core)
    monkeypatch.setattr(llm_builtin, "_release_buffers", lambda mx: None)
    monkeypatch.setattr(llm_builtin, "_sampler", lambda: None)
    monkeypatch.setattr(llm_functions, "chat", lambda *a, **k: calls.append(a) or {"role": "assistant"})
    for key, value in dict(engine="mlx", model="model", tokenizer=tokenizer).items():
        monkeypatch.setitem(llm_builtin._STATE, key, value)
    got = llm_builtin._complete_loaded("hi", None, 10, 1e12, [{"type": "function"}], False)
    assert (got == {"role": "assistant"}) is want and (got is NotImplemented) is (not want)
    assert bool(calls) is want
