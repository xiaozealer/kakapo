"""The worker shim: one source file and its copies (scripts/sync_shim.py), and what it adds for every worker: the batch
hook `run_items` (items handed over in chunks of the manifest's batch, each still answering on its own, progress and
cancel as for `run_item`) and the `torch_device` helper."""
import importlib
import json
import os
import runpy
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "sdk"
SHIM = SDK / "kakapo_plugin" / "_vs_worker.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
kit_host = importlib.import_module("vs_conformance.host")
sync = runpy.run_path(str(ROOT / "scripts" / "sync_shim.py"))


def test_every_copy_is_made_from_the_one_source_file():
    found = sorted(p for top in ("src", "sdk") for p in (ROOT / top).rglob("_vs_worker.py") if p != SHIM)
    assert sync["copies"]() == found  # no copy the script does not know of
    workers = [*ROOT.glob("src/kakapo/plugins/*/worker.py"), SDK / "template/worker.py",
               *SDK.glob("examples/*/worker.py")]
    assert set(found) == {worker.with_name("_vs_worker.py") for worker in workers}
    assert sync["stale"]() == [], "run scripts/sync_shim.py"


WORKER = '''
import os, sys, time
from _vs_worker import Worker, WorkerError

class Batcher(Worker):
    plugin = "test.batch@1.0.0"; variant = "cpu"; ops = ["embed_speaker/1", "score_quality/1"]

    def load(self, weights, cache, tmp, options, progress):
        self.calls = []
        return {}

    def run_item(self, op, item, options, progress):  # score_quality/1 has batch 1: one at a time, as before
        return {"score": float(item["n"]), "flags": ["alone"]}

    def run_items(self, op, items, options, progress):
        print("chunk", [i["key"] for i in items], file=sys.stderr, flush=True)
        if any(i.get("boom") for i in items):
            raise RuntimeError("the whole chunk broke")
        if any(i.get("oom") for i in items):
            raise RuntimeError("CUDA out of memory")
        out = []
        for k, i in enumerate(items):
            progress((k + 1) / len(items), "embedding")
            if i.get("slow"):
                time.sleep(float(i["slow"]))
            out.append(WorkerError("invalid", "Too short.", {"reason": "too_short"}) if i.get("short") else
                       {"vector": [float(i["n"]), 1.0], "normalised": False, "flags": [f"batch of {len(items)}"]})
        return out

if __name__ == "__main__":
    Batcher().serve()
'''
MANIFEST = '''
[[op]]
contract = "embed_speaker/1"
batch = {max = 3}
[[op]]
contract = "score_quality/1"
batch = 1
'''


@pytest.fixture
def worker(tmp_path):
    folder = tmp_path / "test.batch"
    folder.mkdir()
    (folder / "_vs_worker.py").write_bytes(SHIM.read_bytes())
    (folder / "worker.py").write_text(WORKER)
    (folder / "plugin.toml").write_text(MANIFEST)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    w = kit_host.WorkerProcess([sys.executable, str(folder / "worker.py")], str(cwd), kit_host.environment())
    w.__enter__()
    reply, _, why = w.request("load", {"weights": {}, "cache": str(tmp_path), "tmp": str(tmp_path), "options": {}}, 30)
    assert reply and "result" in reply, why
    yield w
    w.__exit__(None, None, None)


def items(n, extra=None):
    return [{"key": f"k{i}", "audio": "/x.wav", "n": i, **(extra or {}).get(i, {})} for i in range(n)]


def test_items_go_to_run_items_in_chunks_of_the_manifests_batch_and_answer_one_by_one(worker):
    run = items(7, {2: {"short": True}, 4: {"audio": None}})
    reply, progress, why = worker.request("run", {"op": "embed_speaker/1", "options": {}, "items": run}, 30)
    res = reply["result"]["items"]
    assert [r["key"] for r in res] == [f"k{i}" for i in range(7)]
    assert [r["ok"] for r in res] == [True, True, False, True, False, True, True]
    assert res[2]["error"] == {"code": "invalid", "message": "Too short.", "data": {"reason": "too_short"}}
    assert res[4]["error"]["code"] == "invalid" and "audio" in res[4]["error"]["message"]  # failed before the chunk
    assert res[0]["vector"] == [0.0, 1.0] and res[0]["dim"] == 2  # finished as run_item's results are
    assert [r["flags"] for r in res if r["ok"]] == [["batch of 3"]] * 2 + [["batch of 2"]] * 2 + [["batch of 1"]]
    for _ in range(100):  # stderr is read beside the replies: its last lines may come a moment later
        chunks = [line for line in list(worker.stderr) if line.startswith("chunk")]
        if len(chunks) >= 3:
            break
        time.sleep(0.02)
    assert chunks == ["chunk ['k0', 'k1', 'k2']", "chunk ['k3', 'k5']", "chunk ['k6']"]
    fracs = [p["frac"] for p in progress]
    assert fracs == sorted(fracs) and fracs[-1] == 1.0
    finished = [p for p in progress if p.get("stage") == "item finished"]
    assert [p["item"] for p in finished] == list(range(7)) and [p["result"]["key"] for p in finished] == [r["key"] for r in res]


def test_an_op_of_batch_one_still_goes_to_run_item(worker):
    reply, _, _ = worker.request("run", {"op": "score_quality/1", "options": {}, "items": items(2)}, 30)
    assert [(r["score"], r["flags"]) for r in reply["result"]["items"]] == [(0.0, ["alone"]), (1.0, ["alone"])]


def test_a_chunk_that_raises_fails_its_items_and_the_run_goes_on(worker):
    reply, _, _ = worker.request("run", {"op": "embed_speaker/1", "options": {}, "items": items(5, {1: {"boom": True}})}, 30)
    res = reply["result"]["items"]
    assert [r["ok"] for r in res] == [False, False, False, True, True]
    assert res[0]["error"]["code"] == "failed" and "the whole chunk broke" in res[0]["error"]["message"]


def test_out_of_memory_stops_the_run_with_the_items_finished(worker):
    reply, _, _ = worker.request("run", {"op": "embed_speaker/1", "options": {}, "items": items(5, {4: {"oom": True}})}, 30)
    assert reply["error"]["code"] == "out_of_memory" and reply["error"]["retryable"] is True
    assert [r["key"] for r in reply["error"]["data"]["items"]] == ["k0", "k1", "k2"]


def test_a_cancel_stops_the_run_in_mid_chunk_with_the_chunks_finished(worker):
    sent = []
    rid = worker.next_id

    def cancel(p):
        if p.get("stage") == "item finished" and not sent:
            sent.append(1)
            worker.send({"method": "cancel", "params": {"id": rid}})

    run = items(6, {i: {"slow": 0.3} for i in range(3, 6)})
    reply, _, why = worker.request("run", {"op": "embed_speaker/1", "options": {}, "items": run}, 30, cancel)
    assert reply["error"]["code"] == "cancelled", why
    assert [r["key"] for r in reply["error"]["data"]["items"]] == ["k0", "k1", "k2"]
    reply, _, _ = worker.request("run", {"op": "embed_speaker/1", "options": {}, "items": items(1)}, 30)
    assert reply["result"]["items"][0]["ok"]  # serves the next run


def test_torch_device_is_the_studios_choice(monkeypatch):
    sys.path.insert(0, str(SHIM.parent))
    try:
        shim = importlib.import_module("_vs_worker")
    finally:
        sys.path.remove(str(SHIM.parent))
    monkeypatch.setenv("KAKAPO_DEVICE", "cpu")
    monkeypatch.delenv("PYTORCH_ENABLE_MPS_FALLBACK", raising=False)
    assert shim.torch_device() == "cpu" and os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] == "1"
    monkeypatch.setenv("PYTORCH_ENABLE_MPS_FALLBACK", "0")
    assert shim.Worker.torch_device(mps_fallback=True) == "cpu" and os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] == "0"  # what was set is kept
    assert shim.manifest_batches(str(ROOT / "src/kakapo/plugins/fishaudio.drama3")) == {"speak/1": 8}
    assert json.loads(json.dumps(shim.manifest_batches("/no/such/folder"))) == {}


def test_no_worker_copies_the_device_choice_any_more():
    worker = (ROOT / "src/kakapo/plugins/sarulab.utmos22-strong/worker.py").read_text()
    assert "torch_device" in worker and "def device" not in worker and "MPS_FALLBACK" not in worker
