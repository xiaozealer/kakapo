"""Contract tests fix the calls and vary only context, language or the tool result."""

import json

import pytest
from pydantic import Field

from kakapo.action_schema import MAX_STEPS
from kakapo.studio.conversation.feedback import ChoiceConflict, Issue, Preflight, RecordLimits
from kakapo.studio.conversation.planning import Args
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_conversation_dialogue import local as local
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def test_refusal_facts_name_only_public_choices_and_bounds():
    failure = ChoiceConflict("Excluded.", field="formats", allowed=("wav", "flac"))
    facts = failure.public()
    assert facts["code"] == "excluded" and facts["field"] == "formats" and facts["allowed"] == ["wav", "flac"]
    assert facts["reason"] and facts["detail"] == "Excluded."

    limits = Preflight("Shorten the sounds.", Issue.DURATION, field="bands",
                       records=RecordLimits("boost", {0: (2, 4.0), 1: (4, 6.0)}))
    facts = limits.public()
    assert facts["code"] == "duration" and facts["field"] == "bands"
    assert facts["limits"] == [dict(item=0, position=2, property="boost", maximum=4.0),
                               dict(item=1, position=4, property="boost", maximum=6.0)]


@pytest.mark.parametrize("reply", [
    "Narration only.", "Only the narrator, thanks.", "Stick to the narrator.",
    "只改旁白。", "旁白就好。", "我想还是旁白吧。",
])
def test_bound_speaker_response_has_no_filler_vocabulary(studio, desk, model, reply):
    queue, log = model
    lang = "en" if reply.isascii() else "zh"
    message = "Speed up this chapter by 9%." if lang == "en" else "把本章语速加快百分之九。"
    queue.extend([dict(kind="clarify", text="Which speaker?"),
                  plan(dict(op="pace", speakers=["narrator"], direction="faster", percent=9))])
    before = rows(studio)
    question = book(desk, studio, message, lang=lang, line=None)
    draft = book(desk, studio, reply, previous=question, lang=lang, line=None)
    assert len(log) == 2 and not queue and rows(studio) == before
    assert draft.get("token") and [item["line"] for item in draft["auditions"]["items"]] == [1, 3], draft
    receipt = act(desk, draft)
    for number, row in enumerate(rows(studio), 1):
        if number in (1, 3):
            assert row["res"]["edit"]["ops"][0]["factor"] == pytest.approx(1.09)
        else:
            assert row == before[number - 1]
    act(desk, receipt, undo=True)
    assert rows(studio) == before


class Item(Args):
    index: int = Field(ge=0)


@pytest.mark.parametrize("message", ["Give this delivery more drive.", "这场表演我想听听更利落的版本。"])
def test_an_explicit_selected_take_does_not_need_a_second_spoken_address(studio, desk, model, message):
    queue, _ = model
    before = rows(studio)
    queue.append(plan(dict(op="pace", direction="faster", percent=6, speakers=["Nia"])))
    draft = book(desk, studio, message, line=2, direct=True, enhance=None)
    assert draft.get("token") and draft["audio"] and "Nia" in str(draft["details"]), draft.get("detail")
    assert rows(studio) == before
    saved = act(desk, draft)
    assert [i for i, (a, b) in enumerate(zip(before, rows(studio), strict=True), 1) if a != b] == [2]
    assert rows(studio)[1]["res"]["edit"]["ops"][0]["factor"] == pytest.approx(1.06)
    act(desk, saved, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("speaker", ["narrator", "Teo", "Nobody"])
def test_model_cannot_use_the_wrong_actor_on_a_clicked_take(studio, desk, model, speaker):
    queue, calls = model
    before = rows(studio)
    step = dict(op="pace", direction="faster", percent=6, speakers=[speaker])
    queue.extend([plan(step), plan(dict(step, speakers=["Teo"]))])
    draft = book(desk, studio, "Give this delivery more drive.", line=2, direct=True, enhance=None)
    # Each refusal returns to the model with Studio's reason. The second guess is a
    # real actor on a different line, still outside the clicked scope.
    assert len(calls) >= 2 and calls[1][0]["rejected"]
    assert "token" not in draft and rows(studio) == before


@pytest.mark.parametrize("value", [18, 57])
@pytest.mark.parametrize("protocol", ["model", "provider", "local"])
def test_batched_reads_all_run_and_the_provider_rebinds_dependent_arguments(desk, request, protocol, value):
    executed = []

    @desk.service.actions.action("locate_item", group="library", description="Locate the item.", read_only=True)
    def locate(chat, steps):
        executed.append("locate")
        return dict(action="located", title="Item", detail=str(value))

    @desk.service.actions.action("fetch_item", group="library", description="Read an item.", read_only=True, fields=Item)
    def fetch(chat, steps):
        executed.append(steps[0]["index"])
        return dict(action="fetched", title="Data", detail="result")

    original = stamp(desk)
    queue, log = request.getfixturevalue(protocol)
    if protocol == "model":
        queue.extend([plan("locate_item", dict(op="fetch_item", index=0)),
                      plan(dict(op="fetch_item", index=value)), dict(kind="reply", text="Done")])
    elif protocol == "provider":
        queue.extend([response(call("studio_locate_item", {}), call("studio_fetch_item", dict(index=0))),
                      response(call("studio_fetch_item", dict(index=value))), response(text="Done")])
    else:
        queue.extend(["plan", "plan", dict(steps=["locate_item", "fetch_item"]), dict(index=0),
                      "inspect", "fetch_item", dict(index=value), "reply", "Done"])
    card = ask(desk, "Locate the item and tell me what's there.")
    # Reads have no effect, so every read the model sent runs and returns its result.
    # The model sees the located value and calls again with the argument it implies.
    assert executed == ["locate", 0, value]
    if protocol == "model":
        assert [o["detail"] for o in log[1][0]["observations"]] == [str(value), "result"]
        assert log[2][0]["observations"][-1]["detail"] == "result"
        assert log[2][0]["observations"][-1]["query"]["step"]["index"] == value
        schema = next(v for v in log[0][1]["anyOf"] if v["properties"].get("name", {}).get("enum") == ["plan"])
        options = schema["properties"]["arguments"]["properties"]["steps"]["anyOf"]
        limits = {item["properties"]["op"]["enum"][0]: opt["maxItems"]
                  for opt in options for item in opt["items"]["anyOf"]}
        assert limits["fetch_item"] == limits["locate_item"] == 1
        assert limits["timeline_clip"] == MAX_STEPS
    elif protocol == "provider":
        results = [json.loads(m["content"]) for m in log[2]["messages"] if m["role"] == "tool"]
        assert [r["detail"] for r in results] == [str(value), "result", "result"]
        assert results[-1]["query"]["step"]["index"] == value
    else:
        facts = json.loads(log[-1][1].splitlines()[-1])["observations"]
        assert [r["detail"] for r in facts] == [str(value), "result", "result"]
    assert not queue
    assert "token" not in card and stamp(desk) == original


@pytest.mark.parametrize("punctuation", [".", "?", "？"])
def test_observed_fields_reach_the_chat_argument_selector(desk, local, punctuation):
    @desk.service.actions.action("read_setting", group="library", description="Read mix settings.", read_only=True)
    def read(chat, steps):
        return dict(action="read_setting", title="Settings", detail="pan 0.37")

    queue, log = local
    queue.extend(["inspect", "read_setting", "plan", "timeline_clip", dict(steps=["timeline_clip"]),
                  ["pan"], dict(pan=.37)])
    card = ask(desk, "Could you use the stored setting on this clip" + punctuation)
    assert card.get("token") and not queue, card
    fields, = [prompt for key, prompt in log if key == "fields"]
    assert json.loads(fields.splitlines()[-1])["observations"][0]["detail"] == "pan 0.37"
    before = stamp(desk)
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").pan == .37
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("message", ["What can you do here?", "你能做什么？"])
def test_available_model_receives_capability_questions(desk, model, message):
    queue, log = model
    queue.extend([dict(kind="tool", name="lookup", arguments=dict(source="actions")),
                  dict(kind="reply", text="There are actions for this workspace.")])
    card = ask(desk, message)
    assert len(log) == 2 and log[1][0]["observations"][0]["source"] == "actions"
    assert "token" not in card


@pytest.mark.parametrize("message", [
    "Make this chapter cinematic.", "给这一章增加电影感。", "Give this chapter a more intimate sound.",
])
def test_a_broad_brief_cannot_add_layers_outside_a_typed_proposal(studio, desk, model, message):
    queue, _ = model
    queue.append(plan(dict(op="score", layers=["music"], music_mood="memory")))
    before = rows(studio)
    card = book(desk, studio, message, line=None)
    assert card.get("token") and card["details"][0] == "Music", card
    assert rows(studio) == before


@pytest.mark.parametrize("message", [
    "Add a cinematic score, an airy backdrop and sound effects.",
    "Frame the action with foley, strings and the surrounding space.",
    "加点配乐、林中气息和沿途动静。",
    "Only three lines remain. Add the score, surrounding space and foley.",
    "这一章要有音效、周围的动静和能带动情绪的旋律。",
])
def test_a_partial_word_match_cannot_shrink_a_typed_layer_set(studio, desk, model, message):
    queue, _ = model
    layers = ["ambience", "music", "effects"]
    queue.append(plan(dict(op="score", layers=layers, music_mood="memory")))
    before = rows(studio)
    reply = book(desk, studio, message, line=None)
    assert reply.get("token") and reply["details"][0] == "Music · Ambience · Synchronized effects"
    assert rows(studio) == before and not studio.workflow.plans.jobs


@pytest.mark.parametrize("message", [
    "The chapter has only narration. Add music, location sound and effects.",
    "这一章只有旁白，请加上配乐、环境声和音效。",
])
def test_a_single_role_cannot_narrow_an_all_narration_chapter(studio, desk, model, message):
    queue, _ = model
    original = rows(studio)
    studio.workflow.shelf.save_lines(studio.context["book"], 1, [dict(row, label="NARRATOR") for row in original])
    before = rows(studio)
    queue.append(plan(dict(op="score", layers=["music", "effects", "ambience"], music_mood="grief")))
    card = book(desk, studio, message, line=None)
    assert card.get("token") and card["details"][0] == "Music · Ambience · Synchronized effects", card
    assert rows(studio) == before and not studio.workflow.plans.jobs


@pytest.mark.parametrize("message", [
    "Put people talking in the background.", "Set the scene for an unhurried afternoon.", "展现一个午后的街角。",
])
def test_acoustic_prompt_and_background_placement_survive_to_the_worker(desk, model, monkeypatch, message):
    before = stamp(desk)
    queue, log = model
    prompt = "Soft indistinct conversations on a sunlit cafe terrace"
    queue.extend([plan(dict(op="sfx/1", prompt=prompt, placement="background")), KEEP])
    executor = desk.service.workflow.plans
    calls = []
    check = executor.check

    def capture(project_id, steps, **kwargs):
        calls.append(steps)
        return check(project_id, steps, **kwargs)

    monkeypatch.setattr(executor, "check", capture)
    token = ask(desk, message, direct=True)
    assert token.get("token") and not executor.jobs, token
    assert "placement" in log[0][0]["tools"]["plan"]["operations"]["sfx/1"]["arguments"]
    worker, = calls[0]
    assert worker["args"]["prompt"] == prompt and "placement" not in worker["args"]
    preview = act(desk, token)
    assert preview["audio"] and stamp(desk) == before
    receipt = act(desk, preview)
    saved = desk.store.load(desk.p.id)
    added, = set(saved.clips) - set(desk.p.clips)
    assert saved.track(saved.clip(added).track).extra["layer"] == "ambience"
    assert desk.store.times(saved)[added] == pytest.approx((1.125, 4.1), abs=.0001)
    assert all(saved.clip(cid) == clip for cid, clip in desk.p.clips.items())
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_each_layer_uses_its_own_typed_placement_and_clock(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="sfx/1", placement="background", prompt="Breezy meadow"),
                       dict(op="sfx/1", placement="cue", prompt="Twig snapping", start_s=2.5, dur_s=1.0)), KEEP])
    original = stamp(desk)
    token = ask(desk, "Place a meadow in the background and a twig snap.", direct=True)
    assert token.get("token"), token.get("detail")
    draft = act(desk, token)
    assert draft.get("audio") and stamp(desk) == original, draft.get("detail")
    receipt = act(desk, draft)
    project = desk.store.load(desk.p.id)
    times = desk.store.times(project)
    bed, cue = sorted(set(project.clips) - set(desk.p.clips), key=times.get)
    assert times[bed] == pytest.approx((1.125, 4.1), abs=.0001)
    assert times[cue] == pytest.approx((2.5, 1.), abs=.0001)
    assert project.track(project.clip(bed).track).extra.get("layer") == "ambience"
    assert project.track(project.clip(cue).track).extra.get("layer") != "ambience"
    assert all(project.clip(cid) == clip for cid, clip in desk.p.clips.items())
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


@pytest.mark.parametrize("message", [
    "For our Mandarin audience, dub this clip.", "为中文听众配音这段录音。", "Dub this clip into Mandarin.",
])
def test_typed_target_language_is_grounded_without_requiring_a_word_order(desk, model, message):
    project = desk.store.load(desk.p.id)
    project.clip("c1").trim = {}
    desk.store.save(project)
    before = stamp(desk)
    queue, _ = model
    queue.append(plan(dict(op="dub", to="zh")))
    card = ask(desk, message, direct=True)
    assert card.get("token") and card["action"] == "dub", card.get("detail")
    assert stamp(desk) == before and not desk.service.workflow.plans.jobs
