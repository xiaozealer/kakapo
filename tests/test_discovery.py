"""Capability discovery (runtime/discovery.py): one task-typed report per model for the page, the agent and model
choice. Metadata and declarations are expected, never verified; a worker that starts is only "checked"; a checked run
verifies, per stem; a failed check is not unsupported; observations are kept under an identity (schema, revision,
runtime build, platform) and dropped when it changes; listing starts nothing. Plus the separate/1 manifest rules."""
import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.runtime import discovery, verify
from kakapo.runtime import manifest as mf
from kakapo.studio import plugins_api
from tests.test_multi_stem import FOUR, SIX, install_stems
from tests.test_pool import make_registry

SEP = """\
[plugin]
id = "me.split"
name = "Split"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "Splits."
zh = "分离。"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[[variant]]
backend = "cpu"
python = "3.13"
memory_gb = 0.1
[[op]]
contract = "separate/1"
"""


def parse(text):
    return mf.parse(mf.tomllib.loads(text), Path("/nowhere/plugin.toml"))


@pytest.mark.parametrize("stems", [["vocals", "drums", "bass", "guitar", "piano", "other"], ["lead_guitar"], ["speech", "music"]])
def test_declared_stems_are_kept_in_order(stems):
    m = parse(SEP + f"stems = {json.dumps(stems)}\n")
    assert m.op("separate/1").stems == tuple(stems)


@pytest.mark.parametrize("stems", [["Drums"], ["../x"], ["a b"], ["vocals", "vocals"], [f"s{i}" for i in range(17)], ["vocals\n"], ["1st"]])
def test_unsafe_or_repeated_stems_are_refused(stems):
    with pytest.raises(mf.ManifestError, match="stems"):
        parse(SEP + f"stems = {json.dumps(stems)}\n")


def test_stems_belong_to_separate_only():
    with pytest.raises(mf.ManifestError, match="only for separate/1"):
        parse(SEP.replace('contract = "separate/1"', 'contract = "enhance/1"') + 'stems = ["vocals"]\n')


@pytest.fixture
def ws(tmp_path):
    install_stems(tmp_path, "test.stems6", SIX)
    install_stems(tmp_path, "test.stems4", FOUR)
    return tmp_path


def test_a_declaration_is_expected_and_listing_starts_nothing(ws):
    reg = make_registry(ws)
    t0 = time.time()
    reps = discovery.reports(reg, ws, op="separate/1")
    assert time.time() - t0 < 1.0
    assert {r["subject"]["id"] for r in reps} == {"test.stems6", "test.stems4"}
    for r in reps:
        task = discovery.task(r, "separate/1")
        assert task["state"] == "expected" and task["checks"]["worker"] is None and task["checks"]["run"] is None
        assert task["capabilities"]["stems"]["source"] == "config"
    assert not (ws / "work" / "capabilities.json").exists()  # nothing was observed, so nothing written


def test_a_started_worker_is_checked_never_verified_and_a_failure_is_not_unsupported(ws):
    p = make_registry(ws).get("test.stems6")
    rep = discovery.validate(p, ws, describe=lambda plugin, w: {"ops": ["separate/1"], "plugin": "test.stems6@1.0.0"})
    task = discovery.task(rep, "separate/1")
    assert (task["state"], task["checks"]["worker"]) == ("expected", "checked")
    rep = discovery.validate(p, ws, describe=lambda plugin, w: (_ for _ in ()).throw(RuntimeError("it did not start")))
    task = discovery.task(rep, "separate/1")
    assert (task["state"], task["checks"]["worker"]) == ("expected", "failed")
    assert "did not start" in task["checks"]["worker_why"]


def test_a_plugin_not_set_up_is_never_installed_to_check_it(ws):
    p = make_registry(ws).get("test.stems6")
    with pytest.raises(ValueError, match="Set up"):
        discovery.validate(p, ws)


def test_a_run_verifies_what_it_made_and_a_changed_identity_forgets_it(ws):
    reg = make_registry(ws)
    p = reg.get("test.stems6")
    discovery.record_run(p, ws, "separate/1", {"stems": ["vocals", "drums"]})
    stems = discovery.capabilities(discovery.inspect(p, ws), "separate/1")["stems"]
    assert stems["verified"] == ["vocals", "drums"] and stems["state"] == "expected"
    discovery.record_run(p, ws, "separate/1", {"stems": SIX})
    rep = discovery.inspect(p, ws)
    assert discovery.capabilities(rep, "separate/1")["stems"]["state"] == "verified"
    assert discovery.supports(rep, "separate/1", ["stem:piano"])["state"] == "verified"
    # a new version of the plugin is another identity: what the old one did no longer counts
    toml = Path(p.folder) / "plugin.toml"
    toml.write_text(toml.read_text().replace('version = "1.0.0"', 'version = "1.0.1"'))
    p2 = make_registry(ws).get("test.stems6")
    assert discovery.identity(p2) != discovery.identity(p)
    assert discovery.task(discovery.inspect(p2, ws), "separate/1")["state"] == "expected"
    discovery.record_run(p2, ws, "separate/1", {"stems": ["bass"]})
    kept = json.loads((ws / "work" / "capabilities.json").read_text())
    assert discovery.identity(p) not in json.dumps(kept)  # dropped at the next write


def test_another_platform_is_another_identity(ws):
    p = make_registry(ws).get("test.stems6")
    assert discovery.identity(p, platform="darwin-arm64") != discovery.identity(p, platform="linux-x86_64")


def test_a_verify_record_counts_only_under_the_same_identity(ws, monkeypatch):
    p = make_registry(ws).get("test.stems4")
    record = {"plugin": p.id, "version": "1.0.0", "variant": "cpu", "contract": "separate/1", "verdict": "passed"}
    monkeypatch.setattr(verify, "records", lambda w=None: {p.id: dict(record)})
    assert discovery.task(discovery.inspect(p, ws), "separate/1")["state"] == "expected"  # no identity: not trusted
    monkeypatch.setattr(verify, "records", lambda w=None: {p.id: dict(record, discovery_identity="something else")})
    assert discovery.task(discovery.inspect(p, ws), "separate/1")["state"] == "expected"
    monkeypatch.setattr(verify, "records", lambda w=None: {p.id: dict(record, discovery_identity=discovery.identity(p))})
    task = discovery.task(discovery.inspect(p, ws), "separate/1")
    assert (task["state"], task["by"]) == ("verified", "verify")


def test_the_loaded_models_own_report_outranks_its_declaration(ws):
    p = make_registry(ws).get("test.stems4")
    discovery.record_settings(p, ws, "separate/1", {"stems": ["vocals", "drums", "bass", "other", "piano"]})
    stems = discovery.capabilities(discovery.inspect(p, ws), "separate/1")["stems"]
    assert (stems["source"], stems["state"]) == ("runtime", "expected")
    assert stems["value"][-1] == "piano"
    discovery.record_settings(p, ws, "separate/1", {"stems": ["Bad\n"]})  # not stem ids: ignored
    assert discovery.capabilities(discovery.inspect(p, ws), "separate/1")["stems"]["value"][-1] == "piano"


def test_hub_metadata_is_expected_unknown_or_unsupported_never_verified():
    listed = discovery.from_hub({"repo": "a/demucs", "contract": "separate/1", "family": "htdemucs", "runs": True,
                                 "stems": ["drums", "bass", "other", "vocals"]})
    task = discovery.task(listed, "separate/1")
    assert task["state"] == "expected" and task["capabilities"]["stems"]["value"] == ["drums", "bass", "other", "vocals"]
    assert discovery.supports(listed, "separate/1", ["stem:drums"])["state"] == "expected"
    no_stems = discovery.from_hub({"repo": "a/b", "contract": "separate/1", "family": "x", "runs": True})
    assert discovery.capabilities(no_stems, "separate/1")["stems"]["state"] == "unknown"
    refused = discovery.from_hub({"repo": "a/c", "family": "kokoro", "runs": False, "why": {"en": "No.", "zh": "不。"}})
    assert discovery.task(refused, "speak/1")["state"] == "unsupported"
    unknown = discovery.from_hub({"repo": "a/d", "family": None, "runs": False, "why": {"en": "?", "zh": "?"}})
    assert discovery.task(unknown, "speak/1")["state"] == "unknown"


def test_supports_names_what_is_missing():
    rep = discovery.from_hub({"repo": "a/demucs", "contract": "separate/1", "family": "htdemucs", "runs": True, "stems": ["drums"]})
    no = discovery.supports(rep, "separate/1", ["stem:guitar"])
    assert no["state"] == "unsupported" and "guitar" in no["why"]["en"] and no["why"]["zh"]
    assert discovery.supports(rep, "speak/1")["state"] == "unsupported"


def test_the_api_lists_reports_with_readiness_and_checks_only_what_is_set_up(ws):
    app = FastAPI()
    plugins_api.mount(app, ws, registry=make_registry(ws))
    c = TestClient(app)
    got = c.get("/api/discovery", params={"op": "separate/1"}).json()
    assert got["schema"] == discovery.SCHEMA
    assert sorted(m["subject"]["id"] for m in got["models"]) == ["test.stems4", "test.stems6"]
    assert all(m["ready"] is False for m in got["models"])
    one = c.get("/api/discovery/test.stems6").json()
    assert discovery.capabilities(one, "separate/1")["stems"]["value"] == SIX
    r = c.post("/api/discovery/test.stems6/check")
    assert r.status_code == 409 and "Set up" in r.json()["detail"]
    assert c.get("/api/discovery/nobody.here").status_code == 404
