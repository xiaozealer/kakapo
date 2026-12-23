"""CAM++ voiceprints of many parts of one recording through the shim's batch hook (plugins/funasr.paraformer-zh's
run_items): the windows of every part go to the network together (as the studio's own CAM++ batched them before it
moved to the plugin), and each part's vector is the one the worker makes for it alone. The stand-in CAM++ of the recognition tests; no model."""
import sys

import numpy as np
import pytest

from kakapo.pipeline import transcribe as tr
from tests.test_recognition_steps import PARAFORMER, module, net, tone

SENTENCES = [(0.0, 2.5), (2.5, 2.9), (3.0, 7.75), (7.8, 8.6), (0.0, 0.5), (9.0, 12.4), (11.99999, 12.0)]


@pytest.fixture
def worker():
    sys.path.insert(0, str(PARAFORMER))
    try:
        mod = module(PARAFORMER, "worker")
        fm = module(PARAFORMER, "funasr_models")
        w = mod.ParaformerZh()
        calls = []

        def counted(x):
            calls.append(len(x))
            return net(x)

        w.net, w.net_backend, w.mlx, w.dev, w._audio, w.model = counted, "stand-in", False, "cpu", None, None
        yield mod, fm, w, calls
    finally:
        sys.path.remove(str(PARAFORMER))


def test_the_parts_of_a_run_are_one_batch_of_windows_and_each_vector_is_its_own(worker, tmp_path):
    mod, fm, w, calls = worker
    path = tone(tmp_path / "episode.wav", 12.0)
    items = [{"key": str(i), "audio": path, "start": s, "end": e} for i, (s, e) in enumerate(SENTENCES)]
    got = w.run_items("embed_speaker/1", items, {}, lambda *a: None)
    assert calls == [sum(tr.windows_of(min(int(e * 100), 1198) - int(s * 100)) for s, e in SENTENCES[:-1])]  # one call
    assert isinstance(got[-1], mod.WorkerError) and got[-1].data["reason"] == "too_short"
    f = fm.fbank(fm.read_16k(path), "cpu")
    for (s, e), res in zip(SENTENCES[:-1], got):
        a, b = fm.span(len(f), s, e)
        np.testing.assert_allclose(res["vector"], fm.embed(net, f[a:b]), atol=1e-6)  # what run_item makes for it alone
        assert res["normalised"] is True


def test_windows_go_to_the_network_a_few_hundred_at_a_time(worker, tmp_path):
    mod, fm, w, calls = worker
    path = tone(tmp_path / "episode.wav", 12.0)
    f = fm.fbank(fm.read_16k(path), "cpu")
    parts = [f[0:250], f[300:775], f[900:1200]]
    told = []
    vectors = mod.embed_many(net, parts, told.append, windows=4)
    assert told == [4 / 9, 8 / 9, 1.0]  # 2 + 5 + 2 windows (the recording has 1198 frames)
    for v, p in zip(vectors, parts):
        np.testing.assert_allclose(v, fm.embed(net, p), atol=1e-6)
    assert mod.embed_many(net, []) == []


def test_transcribe_items_still_go_one_by_one(worker, tmp_path):
    mod, fm, w, calls = worker
    seen = []
    w.run_item = lambda op, item, options, progress: seen.append(item["key"]) or {"text": ""}
    assert w.run_items("transcribe/1", [{"key": "a"}, {"key": "b"}], {}, None) == [{"text": ""}, {"text": ""}]
    assert seen == ["a", "b"]
