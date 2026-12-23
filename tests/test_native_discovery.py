"""Native discovery (runtime/native_discovery.py, runtime/native_probe.py): what an installed MLX Audio or Transformers
version says it supports, read in that version's own environment by a real isolated subprocess (`python -I -B`), kept
per identity and used by the Hub before the curated families files. The environments here are throwaway venvs holding
stand-in packages whose __init__ refuses to be imported, so the probe is shown to read only registries and source."""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kakapo import config, hub
from kakapo.runtime import discovery, manifest_rules, registry
from kakapo.runtime import native_discovery as nd
from kakapo.runtime import runtime_manager as rm

MAC = "darwin-arm64"
ROOT = Path(__file__).resolve().parents[1]
REFUSE = 'raise RuntimeError("the package itself was imported")\n'

REGISTRY = '''
from pathlib import Path
_ROOT = Path(__file__).resolve().parent
_AMBIGUOUS_FAMILIES = frozenset({"llama", "dense"})

def model_type_from_config(config):
    model_type = config.get("model_type") or config.get("architecture")
    if model_type in {None, "parakeet"} and isinstance(config.get("fluid_speech"), dict):
        return "fluid_speech"
    return model_type

def _families(kind):
    d = _ROOT / kind / "models"
    return frozenset(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("__")) if d.is_dir() else frozenset()

def _remapping(kind):
    return {"kokoro-v1": "kokoro"} if kind == "tts" else {}
'''

MLX_FAMILIES = {
    "tts/models/kokoro/kokoro.py": "class Model:\n    def generate(self, text, voice=None, speed=1.0, lang_code=None, **kw):\n        pass\n",
    # a family the curated table has never heard of, whose files import a package the environment lacks
    "tts/models/newtts/model.py": "import not_installed_pkg\n\nclass Model:\n    def generate(self, text, ref_audio=None, ref_text=None):\n        pass\n",
    "tts/models/newtts/__init__.py": "from .model import Model\n",
    # a family that loads another one's Model: an alias of it
    "tts/models/kokoro_alt/__init__.py": "from mlx_audio.tts.models.kokoro import Model\n",
    "stt/models/fluid_speech/fluid.py": "class Model:\n    def generate(self, audio, language=None, word_timestamps=False):\n        pass\n",
    "stt/models/parakeet/p.py": "class Model:\n    def generate(self, audio):\n        pass\n",
}

AUTO = '''from collections import OrderedDict
MODEL_FOR_CTC_MAPPING_NAMES = OrderedDict([("wav2vec2", "Wav2Vec2ForCTC"), ("newctc", "NewForCTC")])
MODEL_FOR_SPEECH_SEQ_2_SEQ_MAPPING_NAMES = OrderedDict([("whisper", "W"), ("cohere_asr", "C"), ("newseq", "N")])
MODEL_FOR_TEXT_TO_WAVEFORM_MAPPING_NAMES = OrderedDict([("vits", "V"), ("bark", "B"), ("musicgen", "M"), ("newwave", "X")])
MODEL_FOR_TEXT_TO_SPECTROGRAM_MAPPING_NAMES = OrderedDict([("speecht5", "S")])
'''


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("KAKAPO_RUNTIMES", str(tmp_path / "runtimes"))
    monkeypatch.setenv("KAKAPO_BACKEND", "mlx")
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: MAC)
    return tmp_path


def make_env(name, packages):
    """A venv under the runtimes folder (as the manager makes them) holding the given stand-in files."""
    env = config.runtimes_dir() / "envs" / name
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env)], check=True)
    site = next(env.glob("lib/python*/site-packages"))
    for rel, text in packages.items():
        f = site / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    (env / rm.READY).write_text("lock")
    return env


def mlx_env(name="mlx-a", version="0.6.10", families=MLX_FAMILIES, registry_py=REGISTRY):
    files = {"mlx_audio/__init__.py": REFUSE, "mlx_audio/registry.py": registry_py,
             f"mlx_audio-{version}.dist-info/METADATA": f"Metadata-Version: 2.1\nName: mlx-audio\nVersion: {version}\n"}
    files.update({f"mlx_audio/{k}": v for k, v in families.items()})
    return make_env(name, files)


def transformers_env(name="tf-a"):
    return make_env(name, {"transformers/__init__.py": REFUSE, "transformers/models/__init__.py": REFUSE,
                           "transformers/models/auto/__init__.py": REFUSE, "transformers/models/auto/modeling_auto.py": AUTO,
                           "transformers-5.23.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: transformers\nVersion: 5.23.0\n"})


def install(runtime, vid, env, active=True):
    build = rm.plugin_builds(runtime)[0]
    state = rm.load_state()
    state["installs"].setdefault(runtime, {})[vid] = {"env": str(env), "channel": "latest", "label": vid,
                                                      "variant": build.name, "backend": build.backend}
    if active:
        state["active"][runtime] = vid
    rm.save_state(state)


def runtime(plugin_id):
    return hub.Runtime(registry.load(installed=False, platform=MAC).get(plugin_id))


def test_an_installed_mlx_audio_says_what_it_runs(ws):
    install("mlx-audio", "v1", mlx_env())
    got = nd.build("mlx-audio", "v1")
    assert got == {"status": "ready", "families": 4, "reason": "", "version": "0.6.10", "checked": got["checked"]}
    speak = nd.families("mlx-audio", "speak/1")
    assert set(speak) == {"kokoro", "newtts"}  # kokoro_alt is kokoro under another name, not a family of its own
    assert speak["kokoro"]["aliases"] == ["kokoro-v1", "kokoro_alt"]
    assert (speak["kokoro"]["voice"], speak["kokoro"]["speed"], speak["kokoro"]["lang"], speak["kokoro"]["clone"]) == (True, True, True, False)
    assert (speak["newtts"]["clone"], speak["newtts"]["ref_text"], speak["newtts"]["missing"]) == (True, True, ["not_installed_pkg"])
    listen = nd.families("mlx-audio", "transcribe/1")
    assert (listen["fluid_speech"]["lang"], listen["fluid_speech"]["words"], listen["parakeet"]["lang"]) == (True, True, False)


def test_the_hub_runs_what_the_installed_version_has_with_curated_overrides(ws):
    rt = runtime("kakapo.mlx-audio")
    assert "bark" in rt.families("speak/1") and "newtts" not in rt.families("speak/1")  # no snapshot: the curated table
    install("mlx-audio", "v1", mlx_env(version="0.7.0"))
    nd.build("mlx-audio", "v1")
    rt = runtime("kakapo.mlx-audio")
    fams = rt.families("speak/1")
    assert set(fams) == {"kokoro", "newtts"}  # bark is not in the installed version
    assert rt.label.endswith("0.7.0")
    kokoro = fams["kokoro"]
    assert kokoro["native"] and kokoro["default_voice"] == "af_heart" and kokoro["requires"]  # curated where a library cannot say
    assert kokoro["voice"] is True and kokoro["clone"] is False  # the signature, not the table
    assert rt.family_of({"model_type": "kokoro-v1"}, "a/b") == "kokoro"
    new = {"id": "someone/newtts-small", "siblings": [{"rfilename": "model.safetensors"}, {"rfilename": "config.json"}],
           "library_name": "mlx-audio", "tags": ["mlx"]}
    j = hub.judge(new, rt, config={"model_type": "newtts"}, platform=MAC)
    assert j["family"] == "newtts" and not j["runs"] and "not_installed_pkg" in j["why"]["en"]


def test_a_changed_or_removed_version_stops_counting(ws):
    env = mlx_env()
    install("mlx-audio", "v1", env)
    nd.build("mlx-audio", "v1")
    dist = next(env.glob("lib/python*/site-packages/mlx_audio-*.dist-info"))
    os.utime(dist, ns=(1, 1))  # reinstalled
    assert nd.summary("mlx-audio", "v1")["status"] == "unavailable"
    assert "changed" in nd.summary("mlx-audio", "v1")["reason"]
    assert nd.families("mlx-audio", "speak/1") is None
    assert "bark" in runtime("kakapo.mlx-audio").families("speak/1")  # back to the curated table
    assert nd.refresh("mlx-audio", "v1")["status"] == "ready"
    # a second version, active; the first removed by the manager: its snapshot goes with it
    install("mlx-audio", "v2", mlx_env("mlx-b", version="0.7.1"))
    nd.build("mlx-audio", "v2")
    rm.Manager(in_use=lambda env: False).remove("mlx-audio", "v1")
    assert "v1" not in (nd._read()["runtimes"].get("mlx-audio") or {})
    assert nd.summary("mlx-audio", "v1") == {"status": "unavailable", "families": 0, "reason": "This version is not installed."}
    assert nd.facts("mlx-audio")["version"] == "0.7.1"


def test_a_failed_read_is_kept_with_a_short_reason_and_never_raises(ws):
    install("mlx-audio", "v1", mlx_env(registry_py="def broken(:\n"))
    got = nd.build("mlx-audio", "v1")
    assert got["status"] == "failed" and got["families"] == 0
    assert "SyntaxError" in got["reason"] and "/" not in got["reason"] and len(got["reason"]) <= 200
    assert nd.families("mlx-audio", "speak/1") is None
    install("mlx-audio", "v2", make_env("empty", {}))
    assert nd.build("mlx-audio", "v2")["reason"] == "The environment has no mlx-audio."
    with pytest.raises(ValueError):
        nd.build("mlx-audio", "nope")
    assert nd.summary("mlx-lm", "x")["status"] == "unavailable"
    assert nd.summary("mlx-audio", "v3")["reason"] == "This version is not installed."


def test_an_unread_version_says_so_and_refresh_reads_one_installed_before(ws):
    install("mlx-audio", "old", mlx_env())
    assert nd.summary("mlx-audio", "old") == {"status": "unavailable", "families": 0,
                                              "reason": "Not checked yet. Refresh to read what it supports."}
    assert nd.refresh("mlx-audio", "old")["status"] == "ready"


def test_the_manager_reads_a_version_when_it_is_activated(ws):
    env = mlx_env()
    install("mlx-audio", "v1", env, active=False)
    state = rm.load_state()
    state["installs"]["mlx-audio"]["v1"]["version"] = "0.6.10"
    rm.save_state(state)
    seen = []
    m = rm.Manager(probe=lambda python, request: {"version": "0.6.10", "imports": {}}, plugin_models=lambda r: [],
                   validate=lambda *a: {"inference": "worker checked"}, native=lambda r, v: seen.append((r, v)))
    m.activate("mlx-audio", "v1")
    assert seen == [("mlx-audio", "v1")]
    m = rm.Manager(probe=lambda python, request: {"version": "0.6.10", "imports": {}}, plugin_models=lambda r: [],
                   validate=lambda *a: {"inference": "worker checked"},
                   native=lambda r, v: (_ for _ in ()).throw(RuntimeError("probe broke")))
    m.activate("mlx-audio", "v1")  # a failed read never fails the activation
    assert rm.load_state()["active"]["mlx-audio"] == "v1"


def test_explicit_inspection_asks_the_installed_registry_once_per_config(ws):
    fluid = {"model_type": "parakeet", "fluid_speech": {"encoder": {}}}
    assert nd.model_type("mlx-audio", fluid) == "fluid_speech"  # nothing installed: as 0.6.10 resolves it
    install("mlx-audio", "v1", mlx_env())
    nd.build("mlx-audio", "v1")
    odd = {"model_type": "parakeet", "fluid_speech": {"x": 1}, "extra": True}
    assert nd.model_type("mlx-audio", odd, native_check=True) == "fluid_speech"
    assert nd.config_digest(odd) in nd.snapshot("mlx-audio")["types"]
    broken = lambda *a: (_ for _ in ()).throw(AssertionError("asked twice"))
    assert nd.model_type("mlx-audio", odd, native_check=True, run=broken) == "fluid_speech"  # kept with the snapshot
    rt = runtime("kakapo.mlx-audio")
    assert rt.family_of(fluid, "someone/parakeet-tdt", "transcribe/1", native=True) == "fluid_speech"


@pytest.mark.parametrize("cfg", [{"architectures": 7}, {"architectures": "MiMoAudioModel"}, {"model_type": 3},
                                 {"model_type": ["kokoro"]}, {"architecture": 1.5}, "not a dict", None])
def test_a_malformed_config_names_no_family_and_never_raises(cfg):
    assert nd.fallback_model_type("mlx-audio", cfg) in (None,)


def test_the_fallback_follows_mlx_audio_0_6_10():
    assert nd.fallback_model_type("mlx-audio", {"fluid_speech": {}}) == "fluid_speech"
    assert nd.fallback_model_type("mlx-audio", {"model_type": "parakeet"}) == "parakeet"
    assert nd.fallback_model_type("mlx-audio", {"flow_lm": {}, "mimi": {}}) == "pocket_tts"
    assert nd.fallback_model_type("mlx-audio", {"architectures": ["MiMoAudioModel"]}) == "mimo_audio"
    assert nd.fallback_model_type("transformers", {"architecture": "whisper"}) is None


def test_an_installed_transformers_reads_its_tables_without_importing_it(ws):
    install("transformers", "t1", transformers_env())
    assert nd.build("transformers", "t1")["status"] == "ready"
    rt = runtime("kakapo.transformers")
    listen = rt.families("transcribe/1")
    assert listen["newctc"]["kind"] == "ctc" and not listen["newctc"].get("unsupported")  # a new CTC model runs
    assert listen["newseq"]["unsupported"] == nd.NOT_RUN
    assert listen["whisper"]["lang"] is True and not listen["whisper"].get("unsupported")  # the worker's facts kept
    assert "tekken" not in listen["cohere_asr"]["unsupported"] and "CohereAsrTokenizer" in listen["cohere_asr"]["unsupported"]
    speak = rt.families("speak/1")
    assert not speak["vits"].get("unsupported") and speak["newwave"]["unsupported"] and "speecht5" in speak
    assert set(rt.families("music/1")) == {"musicgen"}


def test_the_worker_rules_match_the_transformers_worker():
    tree = ast.parse((ROOT / "src/kakapo/plugins/kakapo.transformers/worker.py").read_text())
    prompted = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], "id", "") == "PROMPTED")
    assert set(prompted) == nd.TRANSFORMERS_WORKER["prompted"]


def test_exact_repo_uses_pinned_config_and_the_installed_resolver(ws):
    registry_py = REGISTRY.replace('    return model_type', '    return "kokoro" if config.get("new_field") else model_type')
    install("mlx-audio", "v1", mlx_env(registry_py=registry_py))
    nd.build("mlx-audio", "v1")
    revision = "a" * 40
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("/config.json"):
            assert url.endswith(f"/owner/sample/resolve/{revision}/config.json")
            return {"new_field": True}
        return {"id": "owner/sample", "sha": revision, "library_name": "mlx-audio", "tags": ["mlx"],
                "siblings": [{"rfilename": f} for f in ("model.safetensors", "config.json")]}

    rows = hub.search("owner/sample", get=get, platform=MAC, registry=registry.load(installed=False, platform=MAC))
    assert rows[0]["family"] == "kokoro" and rows[0]["runs"]
    report = discovery.from_hub(rows[0])
    assert report["subject"]["runtime"]["version"] == "0.6.10"
    assert report["tasks"][0]["source"] == "runtime"
    assert report["tasks"][0]["state"] == "expected"
    assert len(calls) == 2


def test_config_lookup_skips_family_scan(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from kakapo.runtime import native_probe

    (tmp_path / "registry.py").write_text('def model_type_from_config(cfg): return cfg["model_type"]')
    spec = SimpleNamespace(submodule_search_locations=[str(tmp_path)])
    monkeypatch.setattr(native_probe.importlib.util, "find_spec", lambda _name: spec)
    answer = native_probe._mlx_audio({"key": {"model_type": "new"}})
    assert answer["types"] == {"key": "new"} and not answer["families"]
