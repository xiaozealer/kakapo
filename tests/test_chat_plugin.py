"""The studio's own chat models, Kakapo Director 0.8B and 2B, as bundled protocol-1 plugins serving chat/1. The
worker is the shipped worker.py over the real kakapo.llm_builtin, with stand-ins for its model loading and
generating (tests/plugins_audio/director_standin.py); no model is loaded."""
import importlib
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

from kakapo import config, models
from kakapo.runtime import registry as rg
from kakapo.runtime import setup

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
STANDIN = ROOT / "tests" / "plugins_audio" / "director_standin.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")

SMALL, LARGE = "kakapo.director-0.8b", "kakapo.director-2b"
CATALOGUE_ID = {SMALL: "director-0.8b", LARGE: "director-2b"}
CHAT = kit_schema.op_schema("chat/1")


def model_folder(tmp_path, name="model"):
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class Director:
    """The stand-in worker, started as the host starts a plugin's, through the kit's fake host, loaded with `folder`."""

    def __init__(self, tmp_path, folder, plugin_id=SMALL, env=None):
        environ = kit_host.environment()
        environ.update({"VS_STANDIN_PLUGIN": plugin_id, **(env or {})})
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(STANDIN)], str(cwd), environ)
        self.load_reply, _, why = self.w.request("load", {"weights": {"main": str(folder)}, "cache": str(tmp_path), "tmp": str(tmp_path),
                                                          "options": {}}, 60)
        assert self.load_reply is not None, why

    def describe(self):
        reply, _, why = self.w.request("describe", {}, 10)
        assert reply and "result" in reply, why or reply
        return reply["result"]

    def run(self, items, on_progress=None, timeout=60):
        reply, progress, why = self.w.request("run", {"op": "chat/1", "options": {}, "items": items}, timeout, on_progress)
        assert reply is not None, why
        return reply, progress

    def results(self, items):
        reply, _ = self.run(items)
        assert "result" in reply, reply
        res = reply["result"]["items"]
        for r in res:
            assert kit_schema.validate(r, CHAT, "#/$defs/result") == [], r
        return res

    def close(self):
        self.w.__exit__(None, None, None)
        assert not self.w.noise, self.w.noise
        assert not self.w.envelope_errors, self.w.envelope_errors


@pytest.fixture
def director(tmp_path):
    made = []

    def start(folder, plugin_id=SMALL, **env):
        d = Director(tmp_path, folder, plugin_id, env)
        made.append(d)
        return d

    yield start
    for d in made:
        d.close()


def seen(res):
    """What reached the stand-in model, from its answer."""
    return json.loads(res["text"])


# ----- the manifests and the registry -----

def test_both_plugins_are_listed_under_chat_on_both_backends():
    entries = {e["id"]: e for e in models.CATALOGUE}
    for backend in ("mlx", "cuda"):
        reg = rg.load(backend=backend, installed=False)
        assert reg.problems == []
        for op in ("chat", "chat/1"):
            assert {SMALL, LARGE} <= {p.id for p in reg.serving(op)}
        for pid in (SMALL, LARGE):
            p = reg.get(pid)
            assert p.source == "bundled" and p.manifest.protocol == 1 and p.manifest.catalogue["id"] == CATALOGUE_ID[pid]
            assert p.variant.backend == backend and p.variant.name == backend and p.variant.env == ("main" if backend == "mlx" else "pipeline")
            assert p.command("/env/python") == ["/env/python", str(PLUGINS / pid / "worker.py")]
            assert p.manifest.licence.verified is False and p.manifest.licence.commercial_use == "yes"
            entry = entries[CATALOGUE_ID[pid]]
            assert p.manifest.name == entry["name"]
            assert (p.variant.size_mb, p.variant.memory_gb) == (entry["mb"], entry["memory_gb"])
            assert [w.repo for w in p.variant.weights] == [entry["weights"][1]]
            assert setup.weights_paths(p) == {"main": str(config.llm_download_dir(CATALOGUE_ID[pid]))}


def test_both_plugins_share_one_worker():
    assert (PLUGINS / SMALL / "worker.py").read_bytes() == (PLUGINS / LARGE / "worker.py").read_bytes()


# ----- the conformance kit -----

@pytest.mark.parametrize("plugin_id", [SMALL, LARGE])
def test_the_kits_protocol_checks_pass(tmp_path, monkeypatch, plugin_id):
    """Every check of the kit, golden requests, a failing item and a cancel of chat/1 included (the chat/1 checks are
    below). It passes an empty weights folder, which the stand-in takes for a model's folder. The stand-in answers with
    JSON saying what reached it, so the plugin's own golden request (tests/golden.json) asks for a schema it fits."""
    folder = tmp_path / plugin_id
    shutil.copytree(PLUGINS / plugin_id, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n", encoding="utf-8")
    monkeypatch.setenv("VS_STANDIN_PLUGIN", plugin_id)
    # A zero-cost response can finish all 50 items before the host receives the first progress event.
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.02")
    fits = {"type": "object", "properties": {"prompt": {"type": "string"}}, "required": ["prompt"]}
    (folder / "tests").mkdir(exist_ok=True)
    (folder / "tests" / "golden.json").write_text(json.dumps({"chat/1": [{"prompt": "Say hello."}, {"prompt": "Name a fruit.", "schema": fits}]}))
    report = vs.run(folder, python=sys.executable, timeout=60)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- chat/1 -----

@pytest.mark.parametrize("plugin_id", [SMALL, LARGE])
def test_each_worker_says_which_plugin_it_is(director, tmp_path, plugin_id):
    d = director(model_folder(tmp_path), plugin_id)
    assert d.describe()["plugin"] == f"{plugin_id}@1.0.0"
    settings = d.load_reply["result"]["settings"]
    assert settings["model"] == "model" and settings["engine"] in ("mlx", "torch")


def test_the_items_schema_and_max_tokens_reach_the_model_unchanged(director, tmp_path):
    d = director(model_folder(tmp_path))
    schema = {"type": "object", "properties": {"speaker": {"type": "string"}}, "required": ["speaker"]}
    given, default, free = d.results([
        {"key": "a", "prompt": "Who says this line?", "schema": schema, "max_tokens": 64},
        {"key": "b", "prompt": "Who says it?", "schema": schema},
        {"key": "c", "prompt": "Say something.", "schema": None}])
    assert given["ok"] and given["key"] == "a"
    assert seen(given) == {**seen(given), "prompt": "Who says this line?", "schema": schema, "max_tokens": 64}
    assert given["usage"] == {"prompt_tokens": 4, "completion_tokens": 5} and given["flags"] == []
    assert seen(default)["max_tokens"] == 800
    assert seen(free)["schema"] is None and free["ok"]


def test_an_answer_that_ran_into_max_tokens_is_cut_off(director, tmp_path):
    d = director(model_folder(tmp_path))
    long, short = d.results([{"key": "a", "prompt": "LONG answer please", "max_tokens": 7},
                             {"key": "b", "prompt": "short answer please", "max_tokens": 7}])
    assert long["flags"] == ["cut_off"] and long["usage"]["completion_tokens"] == 7
    assert short["flags"] == [] and short["usage"]["completion_tokens"] == 5


def test_a_bad_item_fails_alone(director, tmp_path):
    d = director(model_folder(tmp_path))
    good, empty, no_prompt, bad_schema, list_schema, zero, text_tokens, bool_tokens, good2 = d.results([
        {"key": "a", "prompt": "hello"},
        {"key": "b", "prompt": ""},
        {"key": "c"},
        {"key": "d", "prompt": "hello", "schema": "an object please"},
        {"key": "e", "prompt": "hello", "schema": [{"type": "string"}]},
        {"key": "f", "prompt": "hello", "max_tokens": 0},
        {"key": "g", "prompt": "hello", "max_tokens": "800"},
        {"key": "h", "prompt": "hello", "max_tokens": True},
        {"key": "i", "prompt": "hello again"}])
    assert good["ok"] and good2["ok"]
    for bad in (empty, no_prompt, bad_schema, list_schema, zero, text_tokens, bool_tokens):
        assert bad["ok"] is False and bad["error"]["code"] == "invalid", bad


def test_a_model_that_becomes_unavailable_fails_the_item(director, tmp_path):
    folder = model_folder(tmp_path)
    d = director(folder)
    first = d.results([{"key": "a", "prompt": "hello"}])[0]
    assert first["ok"]
    folder.rmdir()  # llm_builtin.complete finds no model's folder there: llm_builtin.Unavailable
    gone = d.results([{"key": "b", "prompt": "hello"}])[0]
    assert gone["error"]["code"] == "failed" and "is not a chat model's folder" in gone["error"]["message"]


def test_a_timeout_fails_the_item(director, tmp_path):
    d = director(model_folder(tmp_path))
    slow, fine = d.results([{"key": "a", "prompt": "SLOW"}, {"key": "b", "prompt": "quick"}])
    assert slow["error"]["code"] == "failed" and "in time" in slow["error"]["message"]
    assert fine["ok"]


def test_a_folder_that_cannot_run_fails_the_load_with_the_reason(director, tmp_path):
    d = director(tmp_path / "nothing-here")
    err = d.load_reply["error"]
    assert err["code"] == "failed" and err["message"].endswith("is not a chat model's folder.")


def test_the_worker_runs_the_folder_the_host_passed_not_the_studios_chat_model(director, tmp_path):
    host_folder, studio_folder = model_folder(tmp_path, "host-model"), model_folder(tmp_path, "studio-model")
    d = director(host_folder, KAKAPO_LLM_PATH=str(studio_folder))
    res = d.results([{"key": "a", "prompt": "hello"}, {"key": "b", "prompt": "hello again"}])
    expect = str(host_folder.parent.resolve() / host_folder.name)
    for r in res:
        assert seen(r)["path"] == expect and seen(r)["loads"] == [expect]
    assert d.load_reply["result"]["settings"]["model"] == "host-model"


def test_a_cancel_stops_the_answer_under_way_at_its_next_token(director, tmp_path):
    d = director(model_folder(tmp_path), VS_STANDIN_DELAY="3")
    rid, sent = d.w.next_id, []

    def cancel_once(p):
        if not sent:
            sent.append(time.monotonic())
            d.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = d.run([{"key": f"k{i}", "prompt": "hello"} for i in range(6)], cancel_once)
    assert reply["error"]["code"] == "cancelled"
    assert reply["error"]["data"]["items"] == []  # the answer under way was stopped, not finished
    assert time.monotonic() - sent[0] < 1.5  # long before its 3 s answer would have ended
    # The model thread stopped too: a quick request is answered at once, not after the abandoned answer.
    started = time.monotonic()
    assert d.results([{"key": "after", "prompt": "QUICK hello"}])[0]["ok"]
    assert time.monotonic() - started < 1.5


def test_answers_finished_before_a_cancel_are_kept(director, tmp_path):
    d = director(model_folder(tmp_path), VS_STANDIN_DELAY="0.3")
    rid, sent = d.w.next_id, []

    def cancel_in_the_second(p):
        if p.get("item") == 1 and not sent:
            sent.append(True)
            d.w.send({"method": "cancel", "params": {"id": rid}})

    reply, _ = d.run([{"key": f"k{i}", "prompt": "hello"} for i in range(6)], cancel_in_the_second)
    assert sent and reply["error"]["code"] == "cancelled"
    done = reply["error"]["data"]["items"]
    assert [x["key"] for x in done] == ["k0"] and done[0]["ok"]
