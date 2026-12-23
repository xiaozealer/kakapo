"""Local model management and audition through the action registry. Never network."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo.runtime import setup
from kakapo.studio import server
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_action_registry import actions, post
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_model_catalog_ops import GLOBAL
from tests.test_model_catalog_ops import models as models
from tests.test_projects_api import wav_bytes


@pytest.fixture
def controls(optional_speech_catalogue, desk, models):
    state = dict(job=None, active=False)
    info = dict(speech=dict(current="drama3", options=[
        dict(id="drama3", label="Drama 3", available=True), dict(id="voxcpm2", label="Voice two", available=True),
        dict(id="2.0", label="IndexTTS 2.0", available=True),
        dict(id="missing", label="Offline", available=False)]),
        llm=dict(current="/private/local/First", options=[dict(id="/private/local/First", label="First"),
                                                      dict(id="/private/local/Second", label="Second")]))
    info["assistant"] = dict(current=info["llm"]["current"], options=info["llm"]["options"], follows=True)

    info["reviewer"] = dict(info["assistant"])

    def get():
        return info

    def change(*, speech=None, folder=None, assistant=None, reviewer=None):
        if speech:
            info["speech"]["current"] = speech
        if folder:
            info["llm"]["current"] = folder
        if reviewer is not None:
            info["reviewer"].update(current=reviewer or info["llm"]["current"], follows=not reviewer)
        if assistant is not None:
            info["assistant"].update(current=assistant or info["llm"]["current"], follows=not assistant)

    get.setup_status = lambda p: (state["job"], state["active"])
    desk.service.models, desk.service.select_model = get, change
    engine = desk.service.workflow.engine
    engine.speech.facts = lambda: dict(words=True, refs=2)
    engine.status = lambda: dict(loaded=True, busy=True, gpu_mb=123, private="hidden")
    engine.progress = dict(frac=.1, job="hidden", work={"unit": "steps", "completed": 1, "total": 2})
    return state


def stage(desk, op, status=200, **kw):
    return post(desk, "preview", GLOBAL, status, steps=[dict(op=op, **kw)])


def test_capability_discovery_respects_editor_and_selection(desk, controls):
    inspect = {"model_settings", "direction_mode", "model_activity"}
    manage = {"online_model_search", "add_plugin", "switch_model", "model_setup"}
    protected = inspect | manage | {"preview_narration"}
    menu = actions(desk, GLOBAL)
    assert inspect | manage <= menu.keys()
    assert menu["switch_model"]["parameters"]["properties"]["direction"]["enum"] == ["words", "clips"]
    assert not protected & actions(desk, GLOBAL, external=True).keys()
    clip = dict(workspace="timeline", project=desk.p.id, clip="c1")
    assert actions(desk, clip).keys() & protected == inspect
    for options in [dict(direct=True), dict(dirty=True), dict(rangeStart=.1, rangeEnd=1)]:
        assert not protected & actions(desk, dict(clip, **options)).keys()


def test_model_settings_and_activity_explain_fixed_direction_modes(desk, controls):
    card = stage(desk, "model_activity")
    assert "123 MB" in str(card["details"]) and "50%" in str(card["details"]) and "hidden" not in str(card)
    card = stage(desk, "model_settings", task="music")
    assert "ACE-Step" in str(card["details"])
    assert card["commandArgs"]["step"]["task"] == "music"
    for mode in ["words", "clips"]:
        result = stage(desk, "direction_mode", mode=mode)
        assert "words" in str(result["details"]) and ("warning" in result) == (mode == "clips")
        assert "token" not in result


def test_installed_model_switch_uses_approval_and_undo(desk, controls):
    stage(desk, "switch_model", 409, role="speech", model="Offline")
    stage(desk, "switch_model", 409, role="director", model="/private/local/Second")
    for role, key, label in [("speech", "speech", "Voice two"), ("director", "llm", "Second"),
                             ("assistant", "assistant", "Second"), ("reviewer", "reviewer", "Second")]:
        others = {k: v["current"] for k, v in desk.service.models().items() if k != key}
        previous = desk.service.models()[key]["current"]
        ready = stage(desk, "switch_model", role=role, model=label)
        assert "/private" not in str(ready) and desk.service.models()[key]["current"] == previous
        receipt = act(desk, ready)
        assert desk.service.models()[key]["current"] != previous and "/private" not in str(receipt)
        # One role changes at a time: the assistant's model leaves the Director's alone.
        assert others == {k: v["current"] for k, v in desk.service.models().items() if k != key}
        act(desk, receipt, undo=True)
        assert desk.service.models()[key]["current"] == previous
    stale = stage(desk, "switch_model", role="speech", model="Voice two")
    desk.service.models()["speech"]["current"] = "different"
    act(desk, stale, status=409)


def test_switch_and_undo_preserve_later_manual_model_choices(desk, controls):
    state = desk.service.models()
    draft = stage(desk, "switch_model", role="director", model="Second")
    state["llm"]["options"][1]["loaded"] = False
    active = act(desk, draft)
    state["speech"]["current"] = "2.0"
    act(desk, active, undo=True)
    assert state["speech"]["current"] == "2.0" and state["llm"]["current"].endswith("/First")
    speech = act(desk, stage(desk, "switch_model", role="speech", model="Voice two"))
    state["speech"]["current"] = "drama3"
    act(desk, speech, undo=True, status=409)
    assert state["speech"]["current"] == "drama3"


def test_direction_change_requires_compatible_installed_plugin_and_undo(desk, controls):
    state = desk.service.models()["speech"]
    result = stage(desk, "direction_mode", mode="clips")
    assert "IndexTTS 2.0" in result["details"] and "Voice two" not in result["details"]
    speech = dict(role="speech", direction="clips", model="indexteam.indextts2")
    stage(desk, "switch_model", 409, role="director", direction="clips", model="Second")
    stage(desk, "switch_model", 409, role="speech", direction="clips", model="Voice two")
    proposal = post(desk, "preview", GLOBAL, message="切换到 IndexTTS 2.0", steps=[dict(op="switch_model", **speech)])
    assert state["current"] == "drama3" and "clips" in str(proposal["details"])
    receipt = act(desk, proposal)
    assert state["current"] == "2.0"
    act(desk, receipt, undo=True)
    assert state["current"] == "drama3"
    stale = stage(desk, "switch_model", **speech)
    state["options"][2]["available"] = False
    act(desk, stale, status=409)
    assert state["current"] == "drama3"
    assert "IndexTTS 2.0" not in stage(desk, "direction_mode", mode="clips")["details"]


def test_review_handoffs_cannot_install_and_never_send_a_search(desk, controls, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("No Hugging Face or setup request during draft")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    for source in ["folder", "zip"]:
        add = stage(desk, "add_plugin", source=source)
        assert "token" not in add and add["commandArgs"]["step"]["source"] == source
    stage(desk, "add_plugin", 422, source="folder", path="/tmp")
    stage(desk, "add_plugin", 422, source="zip", replace=True)
    for query in ["/private/recording", "../outside", "hf_private", "https://example.org"]:
        stage(desk, "online_model_search", 409, task="speech", query=query)
    result = stage(desk, "online_model_search", task="speech", query="publisher/test-model")
    assert result["commandArgs"]["step"]["query"] == "publisher/test-model"
    assert "token" not in result and result["command"] == "review_model_operation"
    assert not ({"model_setup", "online_model_search", "add_plugin", "preview_narration", "switch_model"}
                & actions(desk, GLOBAL, external=True).keys())


def test_install_remove_and_stop_are_disjoint_and_job_bound(desk, controls, monkeypatch):
    installed = False
    monkeypatch.setattr(setup, "state", lambda p, ws, discover: dict(
        installed=installed, ready=installed, environment=dict(makes=True), download_mb=117.0, path="/private/work"))

    def manage(mode, status=200):
        card = stage(desk, "model_setup", status, mode=mode, model="openbmb.voxcpm2")
        assert "/private" not in str(card) and "token" not in card
        return card

    assert "117 MB" in manage("setup")["detail"]
    manage("remove", 409)
    manage("stop", 409)
    controls["job"] = "private-worker-id"
    stop = manage("stop")
    assert "private-worker-id" not in str(stop)
    controls["job"] = "second"
    assert manage("stop")["commandArgs"] != stop["commandArgs"]
    manage("setup", 409)
    installed = True
    controls.update(job=None, active=True)
    manage("remove", 409)
    manage("setup", 409)
    controls.update(active=False)
    assert manage("remove")["command"] == "review_model_operation"
    stage(desk, "model_setup", 422, mode="setup", model="anything", accept=True)
    stage(desk, "model_setup", 409, mode="setup", model="generic.http-speech")


class TestRegisteredPreview(WorkspaceCase):
    def test_typed_preview_uses_selected_reference_and_returns_actual_audio(self):
        path = Path(self.ws, "guest.wav")
        path.write_bytes(wav_bytes(2, freq=420))
        self.write_json("clone/bank/bank.json", {"Guest": [clip("guest", audio=path.name, dur=2)]})
        banks.set_rights(self.ws, "default", ["Guest"], "consent", "private note")
        engine = speech_engine(self, version="drama3")
        with TestClient(server.create_app(engine, line_checker=None)) as client:
            desk = SimpleNamespace(client=client)
            ctx = dict(workspace="voices", voice="Guest")
            with patch.object(setup, "set_up", side_effect=AssertionError("Never set up a model automatically")):
                menu = actions(desk, ctx)
                assert {"model_activity", "preview_narration", "switch_model", "model_setup", "add_plugin"} <= menu.keys()
                step = dict(op="preview_narration", text="我们明天再见。")
                post(desk, "preview", ctx, 409, steps=[dict(step, model="Different")])
                post(desk, "preview", ctx, 409, steps=[dict(step, voice="Other")])
                proposal = post(desk, "preview", ctx, steps=[step])
                assert len(proposal["audio"]) == 1 and "private note" not in str(proposal)
                response = act(desk, proposal)
                old, new = (client.get(sample["url"]) for sample in response["audio"])
                assert old.content == path.read_bytes() and new.content[:4] == b"RIFF" and new.content != old.content
                assert not response.get("undo") and engine.pick_ref("Guest")["id"] == "guest"

    def test_preset_preview_validates_the_voice_and_needs_approval_before_rendering(self):
        from kakapo.tts.engine import SpeechEngine
        from tests.test_any_narrator import add_plugin
        from tests.test_preset_narrator import NAME, OWN, PID

        add_plugin(self.ws, OWN, pid=PID, name=NAME)
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        engine = SpeechEngine(idle_unload_s=0, version=PID)
        self.addCleanup(engine.close)
        with TestClient(server.create_app(engine, line_checker=None)) as client:
            desk = SimpleNamespace(client=client)
            step = dict(op="preview_narration", text="Keep the door open.", voice="af_bella")
            post(desk, "preview", GLOBAL, 409, steps=[dict(step, voice="Unknown voice")])
            # Commercial use is a typed choice now; it applies the commercial-safe licence policy.
            post(desk, "preview", GLOBAL, 409, steps=[dict(step, commercial=True)])
            proposal = post(desk, "preview", GLOBAL, message="Read Keep the door open. with af_bella", steps=[step])
            assert "audio" not in proposal
            audio, = act(desk, proposal)["audio"]
            assert audio["label"] == "af_bella"
            assert client.get(audio["url"]).content[:4] == b"RIFF"
            assert engine.version == PID


def test_models_summary_is_read_only_whatever_the_wording(desk, controls):
    # Switching is the typed switch_model tool. The summary never reads a request, so it never runs.
    from kakapo.studio.conversation import library

    desk.service.workflow.plans.ready = lambda: set()
    card = library.models(desk.service, lambda en, zh: en)
    assert "execute" not in card and "drama3" in card["detail"]
    assert desk.service.models()["speech"]["current"] == "drama3"
