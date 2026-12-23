"""Scripted providers, real editor proposals. The model never owns the approval."""
import json

from kakapo.project.store import LOCKED
from kakapo.studio.conversation import harness
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import story
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider


def track(name, **values):
    return plan(dict(op="timeline_track", track=name, **values))


def test_refusal_returns_the_models_own_call_with_facts_and_the_full_menu(desk, provider):
    queue, requests = provider
    before = stamp(desk)
    queue.extend([response(call("studio_timeline_track", dict(track="private-guess", solo=True))),
                  response(call("studio_timeline_track", dict(track="Interview", solo=True))),
                  response(text="Keep")])
    card = ask(desk, "Solo the Interview track.", clip=None)
    retry = requests[1]
    # No scoped retry: the model keeps every tool it had and may choose another.
    assert [t["function"]["name"] for t in retry["tools"]] == [t["function"]["name"] for t in requests[0]["tools"]]
    attempt, observation = retry["messages"][-2:]
    assert observation["role"] == "tool" and observation["tool_call_id"] == attempt["tool_calls"][0]["id"]
    assert json.loads(attempt["tool_calls"][0]["function"]["arguments"]) == {"track": "private-guess", "solo": True}
    facts = json.loads(observation["content"])
    assert facts["status"] == "refused" and facts["nothing_ran"] and facts["code"] == "target"
    assert facts["field"] == "track" and facts["reason"]
    # The replacement is a fresh proposal: checked again and approved separately.
    assert card.get("token") and stamp(desk) == before and "first proposal was blocked" in card["warning"]
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).track("t1").solo
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_repeating_the_same_refused_call_ends_tool_use_with_a_visible_limit(desk, model):
    queue, calls = model
    before = stamp(desk)
    queue.extend([track("Interview", solo=False)] * 2)
    result = ask(desk, "Solo the Interview track.", clip=None)
    assert len(calls) == 3 and not result.get("token") and stamp(desk) == before
    assert calls[1][0]["rejected"][0]["code"] == "no_change"
    final = calls[2][0]
    assert final["tools"] == {} and final["evidence"]["code"] == "turn_limit"
    assert [r["code"] for r in final["rejected"]] == ["no_change", "no_change"]


def test_a_different_proposal_after_a_refusal_is_checked_again_and_needs_approval(desk, model):
    queue, calls = model
    before = stamp(desk)
    # A different destination after a no-op is the model's call, shown for approval with a warning.
    queue.extend([track("Interview", solo=False), track("Room tone", solo=True), KEEP])
    result = ask(desk, "Solo the Interview track.", clip=None)
    assert calls[1][0]["rejected"][0]["code"] == "no_change"
    assert calls[1][0]["rejected"][0]["calls"] == [dict(op="timeline_track", track="Interview", solo=False)]
    assert result.get("token") and "first proposal was blocked" in result["warning"] and stamp(desk) == before


def test_an_unknown_field_after_a_refusal_is_refused_again_without_running(desk, model):
    queue, calls = model
    before = stamp(desk)
    queue.extend([track("Interview", solo=False), track("Interview", solo=True, unknown=True),
                  dict(kind="clarify", text="Which setting?")])
    result = ask(desk, "Solo the Interview track.", clip=None)
    refused = calls[2][0]["rejected"]
    assert [r["status"] for r in refused] == ["refused", "invalid"] and refused[1]["code"] == "unknown_field"
    assert not result.get("token") and stamp(desk) == before


def test_alternative_after_a_lock_requires_approval_and_leaves_locked_track_untouched(desk, model):
    queue, calls = model
    desk.p.track("t1").extra[LOCKED] = "reserved"
    desk.store.save(desk.p)
    queue.extend([track("Interview", mute=True), track("Theme", mute=True), KEEP])
    before = stamp(desk)
    card = ask(desk, "Mute the Interview track.", clip=None)
    assert "alternative" in card["warning"] and "Theme" in str(card) and stamp(desk) == before
    assert calls[1][0]["rejected"][0]["nothing_ran"]
    saved = act(desk, card)
    actual = desk.store.load(desk.p.id)
    assert not actual.track("t1").mute and actual.track("t2").mute
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_change_after_a_refusal_cannot_issue_a_ticket(desk, model, monkeypatch):
    queue, calls = model
    original = harness.Loop.rejected

    def rejected(self, decision, failure):
        recorded = original(self, decision, failure)
        desk.store.rename(desk.p.id, "Changed by hand")
        return recorded

    monkeypatch.setattr(harness.Loop, "rejected", rejected)
    queue.extend([track("Bad name", mute=True), track("Interview", mute=True)])
    result = ask(desk, "Mute the Interview track.", clip=None)
    assert len(calls) == 1 and not result.get("token")
    assert "timeline changed" in result["detail"]
    persisted = desk.store.load(desk.p.id)
    assert persisted.name == "Changed by hand" and not persisted.track("t1").mute


def test_shared_budget_after_refused_calls(desk, model):
    queue, calls = model
    queue.extend([plan(dict(op="timeline_clip", **{f"private{i}": True})) for i in range(harness.MAX_FAILURES)])
    queue.append(track("Wrong", mute=True))
    result = ask(desk, "Mute the Interview track.", clip=None)
    # Every failed call is returned. The one past the allowance ends tool use; the model then answers in words.
    assert len(calls) == harness.MAX_FAILURES + 2 and not result.get("token")
    final = calls[-1][0]
    assert final["tools"] == {} and final["evidence"]["code"] == "turn_limit"
    assert len(final["rejected"]) == harness.MAX_FAILURES + 1 and final["rejected"][-1]["code"] == "target"


def test_out_of_range_correction_has_public_bounds(desk, provider):
    queue, requests = provider
    queue.extend([response(call("studio_timeline_clip", dict(pan=45))),
                  response(text="How far to the left?")])
    card = ask(desk, "Pan the selected take a little to the left")
    assert "token" not in card
    facts = json.loads(requests[1]["messages"][-1]["content"])
    issue, = facts["issues"]
    assert issue["field"] == "pan" and issue["minimum"] == -1 and issue["maximum"] == 1


def test_collection_repair_can_reconsider_coupled_fields_before_preview(desk, studio, model):
    story(studio, ["Thunder rolled.", "The gate creaked.", "It began to hail."])
    first = dict(line=1, quote="Thunder", sound="thunder roll")
    bad = dict(line=75, quote="bad guess", sound="dry hinge")
    corrected = [first, dict(bad, line=2, quote="gate", sound="creaking iron gate")]
    queue, calls = model
    queue.extend([plan(dict(op="cues", cues=[first, bad])), plan(dict(op="cues", cues=corrected))])
    result = book(desk, studio, "为雷声和铁门配音效。", line=None)
    refused, = calls[1][0]["rejected"]
    assert len(calls) == 2 and refused["status"] in ("invalid", "refused") and refused["nothing_ran"]
    assert refused["calls"] == [dict(op="cues", cues=[first, bad])]
    assert result.get("token") and not studio.workflow.plans.jobs


def test_repaired_call_still_checks_locks(desk, model):
    queue, calls = model
    desk.p.track("t1").extra[LOCKED] = "reserved"
    desk.store.save(desk.p)
    before = stamp(desk)
    queue.extend([track("Wrong", solo=True), track("Interview", solo=True)])
    card = ask(desk, "Solo the Interview track.", clip=None)
    # The replacement meets the lock; the scripted model then asks instead of trying again.
    assert "token" not in card and len(calls) == 3 and stamp(desk) == before
    assert [r["status"] for r in calls[2][0]["rejected"]] == ["refused", "refused"]


def test_repair_can_reconsider_the_control_and_needs_approval(desk, model):
    queue, calls = model
    before = stamp(desk)
    queue.extend([track("Interview", solo=False), track("Interview", mute=True), KEEP])
    result = ask(desk, "Mute the Interview track.", clip=None)
    assert calls[1][0]["rejected"][0]["calls"] == [dict(op="timeline_track", track="Interview", solo=False)]
    assert result.get("token") and stamp(desk) == before
    saved = act(desk, result)
    assert desk.store.load(desk.p.id).track("t1").mute
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_failed_read_explains_the_failure_without_echoing_diagnostics(desk, provider, monkeypatch):
    from kakapo.project.model import ProjectError
    from kakapo.studio.conversation import reference

    def fail(card):
        raise ProjectError("/private/source.wav")

    monkeypatch.setattr(reference, "inspection", fail)
    queue, requests = provider
    queue.extend([response(call("studio_list_projects", {})), response(text="I could not read it.")])
    result = ask(desk, "What projects are here?")
    facts = json.loads(requests[-1]["messages"][-1]["content"])
    assert facts["status"] == "refused" and facts["code"] == "read_failed" and facts["reason"]
    assert "/private/source.wav" not in str(requests) and not result.get("token")


def test_record_status_cannot_replace_the_tool_status():
    from kakapo.studio.conversation.function_calls import _messages

    read = dict(query={"source": "voices"}, source="voices", status="archived")
    messages = _messages(dict(user="List them", observations=[read]))
    facts = json.loads(messages[-1]["content"])
    assert facts["status"] == "ok" and facts["record_status"] == "archived"


def test_repeated_invalid_target_stops_without_a_new_proposal(desk, model):
    queue, calls = model
    before = stamp(desk)
    queue.extend([track("Ghost", solo=True)] * 2)
    result = ask(desk, "Solo the Interview track.", clip=None)
    assert len(calls) == 3 and calls[2][0]["evidence"]["code"] == "turn_limit"
    assert not result.get("token") and stamp(desk) == before


def test_repair_can_return_a_question_instead_of_an_edit(desk, model):
    queue, calls = model
    before = stamp(desk)
    question = "Which track should I solo?"
    queue.extend([track("Ghost", solo=True), dict(kind="clarify", text=question)])
    result = ask(desk, "Solo my track.", clip=None)
    assert question in str(result) and len(calls) == 2
    assert not result.get("token") and stamp(desk) == before


def test_unavailable_material_returns_grounded_facts_and_live_button_without_recording(desk, studio, provider, sfx):
    from kakapo import books
    from tests.chapter_fixture import rows

    lines = rows(studio)
    lines[1].update(text="I hear thunder.", res=None)
    lines[1]["req"] = dict(lines[1]["req"], text=lines[1]["text"])
    lines[1]["key"] = books.line_key(lines[1]["req"])
    lines[2]["locked"] = True
    studio.workflow.shelf.save_lines(studio.context["book"], 1, lines)
    before = rows(studio)
    queue, requests = provider
    queue.extend([
        response(call("studio_arrange_audio", dict(events=[
            dict(source="music", prompt="private-draft", line=1, dur_s=6)]))),
        response(call("assistant_excerpt", dict(first=2, count=2))),
        response(call("assistant_control", dict(command="record_gap", reason="先补录第 2 行吗？"))),
    ])
    ctx = dict(studio.context, line=None, enhance="auto", lang="zh")
    result = desk.client.post("/api/assistant", json=dict(context=ctx, message="先安排一段配乐。",
                              controls=["record_gap"], controlLabels={"record_gap": "补录并导出"})).json()
    assert result["command"] == "record_gap" and result["detail"] == "先补录第 2 行吗？"
    assert not result.get("token") and not studio.workflow.plans.jobs and rows(studio) == before
    assert "recording_gaps" in str(requests[0]["messages"])
    messages = requests[-1]["messages"]
    rejection, excerpt = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    assert rejection["missing_lines"] == [2] and rejection["protected_lines"] == [3]
    assert rejection["nothing_ran"] and excerpt["status"] == "ok"
    # The model sees its own refused call, arguments included, beside the result.
    refused_call = next(m for m in messages if m["role"] == "assistant" and m.get("tool_calls")
                        and m["tool_calls"][0]["function"]["name"] == "studio_arrange_audio")
    assert "private-draft" in refused_call["tool_calls"][0]["function"]["arguments"] and "补录并导出" in str(messages)


def test_failed_preparation_can_inspect_then_propose_another_operation(desk, provider):
    from kakapo.project.model import ProjectError

    @desk.service.actions.action("first_attempt", description="Prepare an edit", group="editing", scope="clip")
    def first(chat, steps):
        raise ProjectError("/private/worker.txt")

    before = stamp(desk)
    queue, requests = provider
    queue.extend([response(call("studio_first_attempt", {})),
                  response(call("studio_list_projects", {})),
                  response(call("studio_timeline_clip", dict(pan=.2))), response(text="Keep")])
    card = ask(desk, "Check my project and try a little right pan.")
    assert "worker.txt" not in str(requests) and "alternative" in card["warning"]
    assert stamp(desk) == before
    saved = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").pan == .2
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_ask_user_offers_choices_and_runs_nothing(desk, provider):
    queue, requests = provider
    before = stamp(desk)
    queue.append(response(call("assistant_ask_user", dict(question="Which track should I solo?",
                                                          options=["Interview", "Theme", "Interview"]))))
    card = ask(desk, "Solo my track.", clip=None)
    assert "assistant_ask_user" in [t["function"]["name"] for t in requests[0]["tools"]]
    assert card["action"] == "clarify" and card["detail"] == "Which track should I solo?"
    assert card["choices"] == ["Interview", "Theme"] and not card.get("token") and stamp(desk) == before


def test_a_read_that_times_out_is_interrupted_and_the_turn_continues(desk, provider, monkeypatch):
    from kakapo.studio.conversation import reference

    def slow(card):
        raise TimeoutError("/private/worker/log.txt")

    monkeypatch.setattr(reference, "inspection", slow)
    queue, requests = provider
    queue.extend([response(call("studio_list_projects", {})), response(text="The read timed out.")])
    result = ask(desk, "What projects are here?")
    facts = json.loads(requests[-1]["messages"][-1]["content"])
    assert facts["status"] == "interrupted" and facts["code"] == "timeout" and facts["nothing_ran"]
    assert result["detail"] == "The read timed out." and not result.get("token")
    assert "/private/worker" not in str(requests)


def test_the_step_limit_ends_the_turn_with_a_written_answer(desk, provider, monkeypatch):
    from kakapo.studio.conversation import feedback

    monkeypatch.setattr(harness, "Limits", lambda: feedback.Limits(decisions=1))
    queue, requests = provider
    queue.extend([response(call("studio_list_projects", {})), response(text="I checked the project list.")])
    result = ask(desk, "Check everything, then tidy it.")
    assert len(requests) == 2 and not requests[1]["tools"]
    assert "step limit" in str(requests[1]["messages"])
    assert "I checked the project list." in (result.get("intro"), result.get("detail")) and not result.get("token")
