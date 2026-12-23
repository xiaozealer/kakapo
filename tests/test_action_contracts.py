"""Vary the wording, hold tool decisions fixed. Only the model and installed picker are scripted."""
from copy import deepcopy

import pytest

from kakapo.project.store import LOCKED
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank
from tests.test_model_catalog_ops import models as models
from tests.test_model_control_ops import controls as controls


def propose(desk, model, text, step, **context):
    queue, log = model
    queue.append(plan(step))
    response = desk.client.post("/api/assistant", json=dict(context=context, message=text))
    assert response.status_code == 200, response.text
    assert not queue and step["op"] in log[0][0]["tools"]["plan"]["operations"]
    return response.json()


@pytest.mark.parametrize("lang,text", [
    ("en", "Create a mono project called “桐花” at 48 kHz."),
    ("zh", "请开一个新工程，名字叫“桐花”，单声道，采样率四万八千赫兹。"),
])
def test_create_separate_project(desk, model, lang, text):
    original = stamp(desk)
    projects = {p.id for p in desk.store.list()}
    step = dict(op="new_project", name="桐花", sample_rate=48000, channels=1)
    card = propose(desk, model, text, step, workspace="studio", lang=lang)
    assert card.get("token") and {p.id for p in desk.store.list()} == projects, card
    created = desk.store.load(act(desk, card)["project"])
    assert (created.name, created.sample_rate, created.channels) == ("桐花", 48000, 1)
    act(desk, card, status=409)
    assert created.id not in projects and {p.id for p in desk.store.list()} == projects | {created.id}
    assert stamp(desk) == original


@pytest.mark.parametrize("lang,text", [
    ("en", "Use Voice two for speech synthesis."),
    ("zh", "以后朗读就用“Voice two”吧。"),
])
def test_switch_only_requested_model(desk, model, controls, lang, text):
    before = deepcopy(desk.service.models())
    step = dict(op="switch_model", role="speech", model="Voice two")
    card = propose(desk, model, text, step, workspace="studio", lang=lang)
    assert card.get("token") and desk.service.models() == before, card
    receipt = act(desk, card)
    after = deepcopy(before)
    after["speech"]["current"] = "voxcpm2"
    assert desk.service.models() == after
    act(desk, receipt, undo=True)
    assert desk.service.models() == before


@pytest.mark.parametrize("lang,text", [
    ("en", "Set Sam as narrator."),
    ("en", "I'd like this voice to narrate."),
    ("zh", "让当前选中的声音来念旁白。"),
])
@pytest.mark.parametrize("target", [{}, {"voice": "Sam"}], ids=["selection", "selection-repeated"])
def test_selected_voice_can_be_omitted_or_named_in_tool_call(desk, model, bank, lang, text, target):
    before = deepcopy(bank.meta)
    card = propose(desk, model, text, dict(op="set_narrator", **target), workspace="voices", voice="Sam", lang=lang)
    assert bank.narrator() == "Maya" and bank.meta == before
    assert card.get("token") and card["detail"] == "Sam", card
    receipt = act(desk, card)
    assert bank.narrator() == "Sam"
    act(desk, receipt, undo=True)
    assert bank.meta == before


@pytest.mark.parametrize("message", [
    "Pan the selected clip 20% right. Leave the current playback speed alone.",
    "选中的片段向右偏20%。保留当前播放速度。",
    "Pan the selected clip 20% right. Leave “Current” alone.",
])
def test_an_unrelated_protected_property_does_not_lock_the_selection(desk, model, message):
    original = stamp(desk)
    queue, _ = model
    queue.extend([plan(dict(op="timeline_clip", pan=.2)), KEEP])
    card = ask(desk, message)
    assert card.get("token") and stamp(desk) == original, card
    receipt = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").pan == .2
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


def reference_edit(desk, monkeypatch, lang, text, level):
    """Script the same read and write even when the second call should be rejected."""
    project = desk.store.load(desk.p.id)
    reference = project.clip("c2")
    reference.gain_db = level
    project.track(reference.track).extra[LOCKED] = "protected"
    desk.store.save(project)
    original = stamp(desk)
    reads = []

    @desk.service.actions.action("reference_gain", group="library", description="Read the reference gain in dB.", read_only=True)
    def read(chat, steps):
        reads.append(steps)
        return dict(action="reference_gain", title="Reference", detail=str(chat.project.clip("c2").gain_db))

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        if frame.get("phase") == "review":
            return KEEP
        if not frame.get("observations"):
            assert "reference_gain" in frame["tools"]["inspect"]["operations"]
            return dict(kind="tool", name="inspect", arguments=dict(op="reference_gain"))
        fact, = frame["observations"]
        assert len(reads) == 1 and fact["query"]["step"]["op"] == "reference_gain"
        return plan(dict(op="timeline_clip", gain_db=float(fact["detail"])))

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", turn)
    card = ask(desk, text, clip="c1", lang=lang)
    assert stamp(desk) == original, card
    return card, project, original


@pytest.mark.parametrize("lang,text", [
    ("en", "Set the selected clip's gain to the reference level."),
    ("zh", "所选片段的增益请与参考值保持一致。"),
])
@pytest.mark.parametrize("level", [-3.25, 1.5])
def test_new_read_supplies_the_value_for_an_approved_edit(desk, monkeypatch, lang, text, level):
    card, project, original = reference_edit(desk, monkeypatch, lang, text, level)
    assert card.get("token") and len(card["checked"]) == 1, card
    receipt = act(desk, card)
    project.clip("c1").gain_db = level
    assert stamp(desk) == fingerprint(project)
    act(desk, receipt, undo=True)
    assert stamp(desk) == original
