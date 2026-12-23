"""Read-only model actions use a real bundled catalogue in an isolated workspace."""
from dataclasses import replace

import pytest

from kakapo import config, llm_builtin
from kakapo.runtime import registry, setup
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import desk as desk
from tests.test_conversation import stamp

GLOBAL = dict(workspace="studio")


@pytest.fixture
def models(desk, studio, monkeypatch, tmp_path):
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_MODELS", str(tmp_path / "models"))
    monkeypatch.setenv("KAKAPO_BACKEND", "mlx")
    monkeypatch.delenv("KAKAPO_LLM_PATH", raising=False)

    def forbidden(*a, **kw):
        pytest.fail("No setup, network licence retrieval or model loading during inspection")

    monkeypatch.setattr(setup, "set_up", forbidden)
    monkeypatch.setattr(setup, "licence_view", forbidden)
    studio.workflow.engine.version = "drama3"
    reg = registry.Registry(backend="mlx", platform="darwin-arm64", installed=False)
    studio.workflow.plans.registry = reg
    return reg


def read(desk, op, ctx=GLOBAL, **kw):
    card = post(desk, "preview", ctx, steps=[dict(op=op, **kw)])
    assert not {"token", "undo", "confirm", "job"} & card.keys()
    assert card["action"] == op and "models" in str(card["links"])
    return card


def test_agent_can_find_a_model_by_track_and_inspect_its_evidence(desk, models, tmp_path):
    from kakapo.runtime import discovery

    rows = read(desk, "search_models", operation="separate", stem="piano")["details"]
    assert len(rows) == 1 and "demucs.htdemucs-6s" in rows[0]
    pid = "demucs.htdemucs-6s"
    before = read(desk, "inspect_model", model=pid)["details"]
    assert any("guitar" in line and "piano" in line for line in before)
    assert any("not yet verified" in line for line in before)
    discovery.record_run(models.get(pid), tmp_path, "separate/1", {"stems": ["piano"]})
    after = read(desk, "inspect_model", model=pid)["details"]
    assert any(line.endswith("verified: piano") for line in after)


def test_scoped_search_uses_only_filtered_local_status(desk, models, monkeypatch, tmp_path):
    calls = []

    def local(p, root, *, discover):
        assert not p.remote and discover is False and root == tmp_path
        calls.append(p.id)
        return dict(ready=p.id == "fishaudio.drama3", path="/private/location", secret="credential")

    monkeypatch.setattr(setup, "state", local)
    tools = {"search_models", "inspect_model"}
    assert tools <= actions(desk, GLOBAL).keys()
    assert not tools & actions(desk, GLOBAL, external=True).keys()
    assert not tools & actions(desk, dict(workspace="timeline", project=desk.p.id, clip="c1", direct=True)).keys()
    assert not calls
    card = read(desk, "search_models", query="Drama 3", operation="speak", language="zh", installed=True)
    assert calls == ["fishaudio.drama3"]
    row, = card["details"]
    assert "fishaudio.drama3" in row and "Installed and ready" in row and "speak/1" in row
    assert "/private" not in str(card) and "credential" not in str(card)
    assert "No matches" in read(desk, "search_models", query="Drama 3", language="zz")["detail"]
    assert "No matches" in read(desk, "search_models", query="Drama 3", commercial_only=True)["detail"]
    assert calls == ["fishaudio.drama3"]
    # A yes declaration alone cannot bypass the runtime's verification requirement.
    p = models.get("openbmb.voxcpm2")
    manifest = replace(p.manifest, licence=replace(p.manifest.licence, verified=True))
    monkeypatch.setattr(models, "plugins", lambda: [replace(p, manifest=manifest), models.get("generic.http-speech")])
    safe = read(desk, "search_models", operation="speech", installed=False, commercial_only=True)
    assert "openbmb.voxcpm2" in str(safe) and "fishaudio.drama3" not in str(safe)
    assert "Requires network" in read(desk, "inspect_model", model="generic.http-speech")["detail"]


def test_real_inspection_explains_capabilities_and_policy_without_mutation(desk, models, tmp_path):
    ctx = dict(workspace="timeline", project=desk.p.id)
    desk.p.policy = "commercial-safe"
    desk.store.save(desk.p)
    before = stamp(desk)
    card = read(desk, "inspect_model", ctx, model="fishaudio.drama3")
    assert "Needs setup" in card["detail"]
    details = str(card["details"])
    assert "speak/1" in details and "references 1–5" in details and "Selected speech model" in details
    assert "Commercial use · conditional" in details and "Project policy (commercial-safe) · excluded" in details
    assert str(tmp_path) not in str(card)
    assert "商用" in str(read(desk, "inspect_model", dict(GLOBAL, lang="zh"), model=card["title"]))
    assert stamp(desk) == before
    for step in [dict(op="inspect_model", model="test", accept=True), dict(op="search_models", path="/tmp"),
                 dict(op="search_models", first=0), dict(op="inspect_model")]:
        post(desk, "preview", GLOBAL, 422, steps=[step])


def test_untrusted_metadata_and_runtime_errors_are_private(desk, models, monkeypatch):
    p = models.get("fishaudio.drama3")
    licence = replace(p.manifest.licence, weights="hf_credential", verified=False, url="https://private.example")
    manifest = replace(p.manifest, name="/Users/me/private", id="sample.local", licence=licence)
    plugin = replace(p, source="installed", manifest=manifest)
    monkeypatch.setattr(models, "plugins", lambda: [plugin])

    def unavailable(*a, **kw):
        raise OSError("private error")

    monkeypatch.setattr(setup, "state", unavailable)
    found = read(desk, "search_models", query="sample")
    assert "sample.local" in str(found) and "private" not in str(found)
    card = read(desk, "inspect_model", model="sample.local")
    assert card["title"] == "sample.local" and "Status unavailable" in card["detail"]
    assert "Unverified manifest" in str(card) and "credential" not in str(card) and "private" not in str(card)
    assert "private" not in str(read(desk, "inspect_model", model="/Users/me/private"))


def test_unmanaged_local_chat_folders_are_unverified_and_paginated(desk, models, monkeypatch, tmp_path):
    for i in range(21):
        path = config.llm_dir() / f"Example{i:02d}"
        path.mkdir(parents=True)
        for file in ("config.json", "tokenizer.json", "weights.safetensors"):
            (path / file).touch()
    monkeypatch.setattr(llm_builtin, "problem", lambda folder: "")
    card = read(desk, "search_models", query="example", operation="chat/1", first=21)
    assert "21–21 / 21" in card["detail"] and "Example20" in str(card["details"])
    card = read(desk, "inspect_model", model="Example20")
    assert "Installed and ready" in card["detail"] and "unverified" in str(card["details"])
    assert str(tmp_path) not in str(card)
    assert "No matches" in read(desk, "search_models", query="example", commercial_only=True)["detail"]


def test_model_can_request_same_inspection_without_setup(desk, model, models, monkeypatch):
    queue, log = model
    monkeypatch.setattr(desk.service.workflow.plans, "reload", lambda: models)
    queue.extend([plan(dict(op="inspect_model", model="openbmb.voxcpm2")),
                  dict(kind="reply", text="The model catalogue has the licence information.")])
    result = desk.client.post("/api/assistant", json=dict(context=GLOBAL, message="Check VoxCPM 2 licence and voices"))
    assert result.status_code == 200 and result.json()["action"] == "inspect_model", result.text
    assert "Commercial use · yes" in result.text and "token" not in result.json() and len(log) == 2
    assert log[1][0]["observations"][0]["query"]["step"]["op"] == "inspect_model"


def test_every_catalogue_model_is_inspectable_in_a_cold_workspace(desk, models, tmp_path):
    before = set(tmp_path.rglob("*"))
    for plugin in models.plugins():
        if plugin.manifest.runtime:
            continue
        card = read(desk, "inspect_model", model=plugin.id)
        assert plugin.id in card["detail"]
        assert all(op in str(card["details"]) for op in plugin.ops)
        assert str(tmp_path) not in str(card) and "https://" not in str(card)
    assert set(tmp_path.rglob("*")) == before
