"""Cross-provider action selection, measurements and approval safety."""
import json

import pytest

from kakapo.studio.conversation import quantities
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.planning import Args
from tests.test_action_registry import actions, post
from tests.test_action_registry import context as context
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, TRIES, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import local as local


def test_amount_hints_ignore_script_names_and_normalize_units():
    values = list(quantities.literals('Set “rain 50%” to −12 dB, fade 425ms, set 44.1kHz and ０．７秒, 25％'))
    assert [(unit.value, value) for unit, value, _ in values] == [
        ("dB", -12), ("seconds", .425), ("Hz", 44100), ("seconds", .7), ("fraction", .25)]
    assert not list(quantities.literals('unmeasured or quoted "25 dB" or 13:02 seconds or .001scale'))


@pytest.mark.parametrize("message", [
    'Set the selected clip to -6.25 dB. Leave “Theme” at -1.5 dB.',
    'Preserve “Theme” at -1.5 dB, set the selected clip to -6.25 dB.',
    '所选片段调到-6.25分贝。保留「Theme」的-1.5分贝。',
])
@pytest.mark.parametrize("gain", [-6.25, -1.5])
def test_the_models_reading_of_a_measurement_goes_to_approval(desk, model, message, gain):
    # Studio no longer checks the model's numbers against the words. The card shows them; the user approves.
    desk.store.change_clip(desk.p.id, "c2", gain_db=-1.5)
    before = stamp(desk)
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_db=gain)))
    result = ask(desk, message)
    assert stamp(desk) == before
    assert result.get("token") and len(log) == 1 and not queue, result
    assert not log[0][0].get("rejected")
    receipt = act(desk, result)
    updated = desk.store.load(desk.p.id)
    assert updated.clip("c1").gain_db == gain and updated.clip("c2").gain_db == -1.5
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("message,values", [
    ("Trim at 700 ms and pan 10% right", {"trim_start_s": .7, "pan": .8}),
    ("把录音移到2.7秒，靠左25%", {"pan": -.25, "start_s": 0}),
    ("Set the level to -5 dB and pan left 45 percent", {"pan": -.45}),
    ("Set this fader to −8 dB", {"gain_db": 8}),
    ("把这个片段调到+2分贝。", {"gain_db": -2}),
])
def test_a_model_value_that_differs_from_the_words_is_shown_for_approval(desk, model, message, values):
    queue, log = model
    old = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", **values)), KEEP])
    card = ask(desk, message)
    assert not log[0][0].get("rejected") and card.get("token") and card["details"], card
    assert stamp(desk) == old


def test_patch_requires_a_setting_even_when_it_names_a_target(desk, context):
    original = stamp(desk)
    for step in (dict(op="timeline_clip"), dict(op="timeline_track", track="Dialogue"), dict(op="timeline_project")):
        post(desk, "preview", context, 422, steps=[step])
    assert stamp(desk) == original


def test_relative_gain_starts_from_each_current_value_and_reverses_once(desk, context):
    desk.store.change_track(desk.p.id, "t1", gain_db=-7)
    desk.store.change_clip(desk.p.id, "c1", gain_db=3)
    original = stamp(desk)
    card = post(desk, "preview", context, steps=[
        dict(op="timeline_track", gain_change_db=1.5), dict(op="timeline_clip", gain_change_db=-2)])
    assert stamp(desk) == original
    receipt = act(desk, card)
    updated = desk.store.load(desk.p.id)
    assert updated.track("t1").gain_db == -5.5 and updated.clip("c1").gain_db == 1
    act(desk, receipt, undo=True)
    assert stamp(desk) == original
    for invalid in ({"gain_db": -1, "gain_change_db": 2}, {"gain_change_db": 24}):
        post(desk, "preview", context, 409, steps=[dict(op="timeline_clip", **invalid)])
        assert stamp(desk) == original


def test_chat_model_binds_multiple_controls_to_their_own_object(desk, local, context):
    queue, log = local
    old = stamp(desk)
    body = dict(controls=["open_models"], message="左移声像35%，再将当前音轨静音。", context=context)
    queue.extend(["plan", "timeline_clip", {"steps": ["timeline_clip", "timeline_track"]},
                  {"fields": ["timeline_clip.pan", "timeline_track.mute"]},
                  {"pan": -.35}, {"mute": True}, {"decision": "keep"}])
    card = desk.client.post("/api/assistant", json=body).json()
    assert "user_measurements" in log[4][1] and "0.35" in log[4][1]
    assert card["action"] == "timeline_transaction" and stamp(desk) == old
    receipt = act(desk, card)
    updated = desk.store.load(desk.p.id)
    assert updated.track("t1").mute and updated.clip("c1").pan == -.35
    act(desk, receipt, undo=True)
    assert stamp(desk) == old


def test_form_successors_use_the_same_executor_as_the_planner(desk, context):
    @desk.service.actions.action("isolated", Args, scope="clip", group="test", transaction="timeline",
                                 description="Host action with its own transaction handler.")
    def isolated(chat, steps):
        raise AssertionError("listing should never prepare an action")

    menu = actions(desk, context)
    assert "timeline_track" in menu["timeline_clip"]["next"]
    assert "isolated" not in menu["timeline_clip"]["next"]
    assert "delete_track" not in menu["timeline_clip"]["next"]
    assert not menu["delete_track"]["next"]
    post(desk, "preview", context, 422, steps=[dict(op="isolated"), dict(op="timeline_clip", pan=.1)])


def test_help_and_model_inspection_follow_new_registrations(desk, model, monkeypatch):
    queue, log = model

    @desk.service.actions.action("count_frames", scope="clip", group="test",
                                 description="Count available frames", label="Frame count")
    def count(chat, steps):
        raise AssertionError("inspecting available actions must not run them")

    with monkeypatch.context() as offline:
        # Without a chat model the assistant offers Models and Studio Actions, and runs nothing.
        offline.setattr(Director, "available", property(lambda self: False))
        card = ask(desk, "What can you do?")
        assert card["action"] == "clarify" and "token" not in card and "details" not in card
        assert [link["target"] for link in card["links"]] == ["models", "actions"]
    assert not log
    queue.extend([dict(kind="tool", name="lookup", arguments={"source": "actions"}), KEEP])
    reply = ask(desk, "Which measurements can I use?")
    assert "token" not in reply and reply["links"][0]["target"] == "actions"
    assert log[1][0]["observations"][0]["actions"]["count_frames"] == "Frame count"


def test_model_never_sees_private_form_fields(desk, model):
    queue, log = model

    class Local(Args):
        output_path: str = "protected"

    @desk.service.actions.action("host_internal", Local, group="host", description="Internal details.")
    def local_only(chat, steps):
        raise AssertionError("model should not have this tool")

    queue.extend([plan("host_internal")] * TRIES)  # A refused call is asked again, then fails closed.
    result = ask(desk, "Check the private configuration")
    assert "token" not in result
    # Studio never offers the tool or its fields. Only the model's own guessed call comes back to it.
    assert "host_internal" not in json.dumps([frame["tools"] for frame, _ in log] + [schema for _, schema in log])
    assert "output_path" not in json.dumps(log) and "protected" not in json.dumps(log)
    assert all(r["code"] == "unavailable_tool" for frame, _ in log for r in frame.get("rejected", ()))


def test_plugin_preview_uses_timeline_preferences_including_when_workers_are_missing(desk, sfx, context):
    executor = desk.service.workflow.plans
    selected = []

    def preference(op, installed):
        selected.append(op)
        return None, None

    executor.prefer = preference
    executor.prefer_step = lambda op, key: pytest.fail("A recipe payload is not a named Studio preference")
    before = stamp(desk)
    steps = [{"op": "enhance/1"}, {"op": "transcribe/1"}, {"op": "review/1", "workflow": "podcast"}]
    card = post(desk, "preview", context, steps=steps)
    assert card.get("token") and selected[:2] == ["enhance/1", "transcribe/1"]
    executor.installed = lambda: set()
    card = post(desk, "preview", context, steps=steps)
    assert card["action"] == "setup" and "token" not in card and card["details"]
    assert card["title"] != "enhance/1" and card["links"][0]["target"] == "models"
    assert stamp(desk) == before


def test_inspection_questions_discover_registered_reads_without_edit_disambiguation(desk, local, context):
    @desk.service.actions.action("inspect_words", group="recording", scope="clip", read_only=True,
                                 description="Report the word count of a saved clip")
    def count(chat, steps):
        return dict(action="inspect_words", title="Words", detail="A saved count")

    queue, log = local
    queue.extend(["plan", "inspect_words", "reply", "See the saved count."])
    reply = ask(desk, "How many words are on this clip?")
    assert reply["action"] == "inspect_words" and not queue
    assert "A saved count" in log[-1][1] and reply["intro"] == "See the saved count."
    assert "local_queries" in log[0][1] and "inspect_words" in log[0][1] and "timeline_clip" not in log[0][1]
    assert actions(desk, context)["inspect_words"]["read_only"]

    @desk.service.actions.action("unsafe_read", group="recording", read_only=True, description="Misdeclared inspection")
    def unsafe(chat, steps):
        return dict(action="unsafe_read", title="Read", detail="Read", execute=lambda: None)

    post(desk, "preview", context, 422, steps=[dict(op="unsafe_read")])


def test_registry_contract_and_fingerprint_are_separate_from_private_selection(desk, context):
    a = post(desk, "list", context)
    assert a["contract"] == "studio.actions/1" and len(a["schema_hash"]) == 64
    desk.store.change_clip(desk.p.id, "c1", gain_db=2)
    b = post(desk, "list", context)
    assert b["schema_hash"] == a["schema_hash"] and b["revision"] != a["revision"]

    @desk.service.actions.action("meter_clip", scope="clip", group="test", description="Report audio level")
    def meter(chat, steps):
        raise AssertionError("listing must not call the handler")

    c = post(desk, "list", context)
    assert c["revision"] == b["revision"] and c["schema_hash"] != b["schema_hash"]


def test_browsing_only_allows_registered_reads(desk, local):
    queue, log = local

    @desk.service.actions.action("count_takes", group="test", scope="clip", read_only=True, description="Count takes")
    def count(chat, steps):
        return dict(action="count_takes", title="Takes", detail="1")

    queue.extend(["browse", "count_takes", "reply", "One take."])
    result = ask(desk, "Which takes are available?")
    assert result["action"] == "count_takes" and "token" not in result
    assert result["intro"] == "One take."
    assert "timeline_clip" not in log[1][1] and "count_takes" in log[1][1]
