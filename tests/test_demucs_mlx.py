"""Generic separator metadata and the Demucs runtime boundary, without downloads or MLX."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo import hub
from kakapo.runtime import manifest, registry, setup

MAC = "darwin-arm64"
FOUR = ("drums", "bass", "other", "vocals")
SIX = (*FOUR, "guitar", "piano")


def test_both_models_borrow_one_runtime_and_have_disjoint_downloads(tmp_path):
    reg = registry.load(backend="mlx", platform=MAC, workspace=tmp_path)
    runtime = reg.get("kakapo.demucs-mlx")
    files = set()
    for name, stems in (("demucs.htdemucs", FOUR), ("demucs.htdemucs-6s", SIX)):
        plugin = reg.get(name)
        assert plugin.manifest.model.runtime == runtime.id
        assert plugin.code_folder == runtime.folder
        assert setup.lock_key(plugin) == setup.lock_key(runtime) and setup.lock_key(plugin)
        assert plugin.op("separate/1").stems == stems
        assert not list(Path(plugin.folder).glob("*.py"))
        w, = plugin.variant.weights
        assert w.revision and len(w.only) == 2 and not files.intersection(w.only)
        files.update(w.only)
    assert registry.load(backend="cpu", platform="linux-x86_64", workspace=tmp_path).get(name).variant is None


def test_only_small_config_needed_for_a_listed_model(tmp_path):
    reg = registry.load(backend="mlx", platform=MAC, workspace=tmp_path)
    rows = hub.search("demucs", task="cleaning", get=lambda _: [], platform=MAC, registry=reg)
    row, = [x for x in rows if x["runtime"] == "kakapo.demucs-mlx"]
    assert row["contract"] == "separate/1"
    files = ["htdemucs_ft_config.json", "htdemucs_ft.safetensors"]
    revision = "e" * 40
    sources = ["vocal", "piano", "brass"]
    urls = []

    def get(url):
        urls.append(url)
        if "/api/models/" in url:
            return {"sha": revision, "siblings": [{"rfilename": name, "size": 1000} for name in files]}
        assert url.endswith("/resolve/" + revision + "/" + files[0])
        return {"kwargs": {"sources": sources}}

    facts = hub.inspect(row["repo"], get=get, task="cleaning", platform=MAC, registry=reg)
    assert len(urls) == 2 and facts["stems"] == sources and facts["languages"] == []
    folder = hub.make(facts, tmp_path / "added")
    assert manifest.load(folder).ops[0].stems == tuple(sources)
    assert json.loads((folder / "model.json").read_text())["stems"] == sources


@pytest.mark.parametrize("values", [[], ["bass", "bass"], ["../file"], ["hi\n"], [1], ["a"] * 17, None])
def test_invalid_declared_sources_are_rejected(values):
    with pytest.raises(hub.HubError, match="output tracks"):
        hub._listed_stems({"stems": values}, "", {}, None)


@pytest.fixture
def worker(monkeypatch):
    folder = registry.BUNDLED / "kakapo.demucs-mlx"
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("demucs_worker", folder / "worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    instance = mod.Demucs()
    instance.stems = FOUR
    instance.window_s, instance.overlap_s = 3, 1
    return instance


def test_windowed_subset_and_cancellation_keep_alignment_and_no_partial_files(worker, tmp_path):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    sr = 16000
    audio = np.random.default_rng(42).uniform(-0.5, 0.5, (sr * 5 + 1, 2)).astype("float32")
    src = tmp_path / "recording.wav"
    sf.write(src, audio, sr, subtype="FLOAT")
    output = tmp_path / "bass.wav"
    item = dict(audio=str(src), stems=["bass"], out={"bass": str(output)})
    worker.separate = lambda block, rate, stems: [("bass", block)]
    points = []
    result = worker.run_item("separate/1", item, {}, lambda ratio, _: points.append(ratio))
    assert list(result["stems"]) == ["bass"] and len(points) == 3 and points[-1] == 1
    assert np.allclose(sf.read(output)[0], audio, atol=2e-7)
    output.unlink()

    def cancel(*_):
        raise InterruptedError()

    with pytest.raises(InterruptedError):
        worker.run_item("separate/1", item, {}, cancel)
    assert not output.exists() and not list(tmp_path.glob("*.part"))


def test_shape_mismatch_is_not_silently_accepted(worker, tmp_path):
    import _vs_worker

    with pytest.raises(_vs_worker.WorkerError, match="does not produce"):
        worker.run_item("separate/1", {"stems": ["guitar"]}, {}, None)


def test_worker_rejects_short_outputs_instead_of_padding_missing_audio(worker):
    import _vs_worker

    np = pytest.importorskip("numpy")
    pytest.importorskip("soxr")
    worker.separator = SimpleNamespace(samplerate=44100, separate_tensor=lambda mix: (None, {"bass": mix[:, :-500]}))
    with pytest.raises(_vs_worker.WorkerError, match="duration"):
        list(worker.separate(np.zeros((44100, 2)), 44100, ["bass"]))
