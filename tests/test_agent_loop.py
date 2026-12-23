"""Cross-workflow tool use with real registry bindings and disposable audio."""

import json

import pytest
from pydantic import Field

from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.planning import Args
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_conversation_dialogue import local as local


def inspect(op, **fields):
    return dict(kind="tool", name="inspect", arguments=dict(op=op, **fields))


def _whole_recording(desk):
    project = desk.store.load(desk.p.id)
    project.clip("c1").trim = {}
    desk.store.save(project)
    return stamp(desk)


def test_dub_selected_once_by_the_registry(desk, model, monkeypatch):
    original = _whole_recording(desk)
    queue, log = model
    queue.append(plan(dict(op="dub", to="zh")))
    card = ask(desk, "Dub this interview into Chinese", direct=True)
    menu = log[0][0]["tools"]["plan"]["operations"]
    assert "zh" in menu["dub"]["arguments"]["to"]["enum"]
    assert card.get("token"), card
    assert not desk.service.workflow.plans.jobs and stamp(desk) == original


def test_argument_resolver_cannot_add_hidden_fields_or_redirect():
    from kakapo.studio.conversation.planning import Operation, Planner

    for args in ({"op": "new"}, {"path": "private"}, None):
        spec = Operation("Test", Args, lambda *_: pytest.fail("unvalidated call"), resolve=lambda *_: args)
        planner = Planner({"check": spec})
        with pytest.raises(ValueError):
            planner.prepare(None, planner.validate({"steps": [{"op": "check"}]}))


@pytest.mark.parametrize("message, op, description, fields, expected", [
    ("Add rustling reeds to the background", "sfx/1", "Quiet rustling reeds", dict(placement="background"), (1.125, 4.1)),
    ("Add a metallic clang at 3 seconds", "sfx/1", "Sharp metallic clang", dict(start_s=3.), (3., 2.)),
    ("给这个片段加背景音乐", "music/1", "Warm string quartet", dict(placement="background"), (1.125, 4.1)),
])
def test_direct_layer_uses_clip_clock_then_reviews_and_undoes(desk, model, message, op, description, fields, expected):
    # Placement and timing are the model's typed arguments; the clicked clip bounds them.
    original = stamp(desk)
    queue, log = model
    queue.extend([plan(dict(op=op, prompt=description, **fields)), KEEP])
    ticket = ask(desk, message, direct=True)
    menu = log[0][0]["tools"]["plan"]["operations"]
    assert "speak/1" not in menu and "dur_s" not in menu[op]["required"]
    assert ticket.get("token") and "dur_s=" in str(ticket["details"])
    assert not desk.service.workflow.plans.jobs and stamp(desk) == original
    preview = act(desk, ticket)
    # The audition goes to the user. No second model call reviews or replaces it.
    assert preview["audio"] and len(log) == 1 and stamp(desk) == original
    receipt = act(desk, preview)
    saved = desk.store.load(desk.p.id)
    added, = set(saved.clips) - set(desk.p.clips)
    assert desk.store.times(saved)[added] == pytest.approx(expected, abs=.0001)
    assert all(saved.clip(cid) == clip for cid, clip in desk.p.clips.items())
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


@pytest.mark.parametrize("message, fields", [
    ("Add wind to the selected clip", {"start_s": .3}), ("Add rain behind this recording", {"dur_s": 10}),
])
def test_layer_proposals_cannot_escape_a_clicked_clip(desk, model, message, fields):
    queue, _ = model
    queue.append(plan(dict(op="sfx/1", prompt="Soft rain", **fields)))
    original = stamp(desk)
    card = ask(desk, message, direct=True)
    assert "token" not in card and not desk.service.workflow.plans.jobs and stamp(desk) == original


def test_direct_layer_rechecks_actual_worker_output(desk, model, monkeypatch):
    from kakapo.studio.conversation import tasks

    queue, log = model
    queue.extend([plan(dict(op="sfx/1", prompt="Swallows calling", placement="background")), KEEP])
    original = stamp(desk)
    card = ask(desk, "Add swallows in the background", direct=True)
    render = tasks._render

    def shifted(*args, **kwargs):
        draft, touched, files = render(*args, **kwargs)
        draft.clip(touched[0]).placement["start_s"] += .2
        return draft, touched, files

    monkeypatch.setattr(tasks, "_render", shifted)
    act(desk, card, status=409)
    # A failed render never asks the model for a host-chosen alternative.
    assert len(log) == 1 and stamp(desk) == original


def test_a_report_in_plan_returns_evidence_and_can_continue_to_an_edit(desk, model):
    queue, log = model
    original = stamp(desk)
    queue.extend([plan("project_licenses"), plan(dict(op="timeline_clip", pan=.3)), KEEP])
    card = ask(desk, "先看项目许可，再把片段偏右三成。", lang="zh")
    assert log[1][0]["observations"][0]["query"]["step"]["op"] == "project_licenses"
    assert card["token"] and card["checked"] and original == stamp(desk)
    receipt = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").pan == .3
    act(desk, receipt, undo=True)
    assert original == stamp(desk)


@pytest.mark.parametrize("first", [inspect("list_projects"), plan("list_projects")])
def test_a_repeated_read_runs_again_and_reports_an_unchanged_result(desk, model, first):
    queue, log = model
    queue.extend([first, plan("list_projects"), dict(kind="reply", text="One project.")])
    answer = ask(desk, "List the projects on this Mac.")
    full, repeat = log[2][0]["observations"]
    assert "Corrections desk" in str(full) and repeat["unchanged"] and repeat["status"] == "ok"
    assert "Corrections desk" not in str(repeat) and repeat["query"] == full["query"]
    assert len(log) == 3 and len(answer["checked"]) == 1 and "token" not in answer
    assert "Corrections desk" in answer["details"]


def test_failed_model_followup_cannot_hide_a_current_report_or_echo_raw_fields(desk, model):
    queue, log = model
    bad = plan(dict(op="timeline_clip", path="/Users/private/hidden"))
    queue.extend([plan("list_projects"), bad, bad, dict(kind="reply", text="I cannot set that field.")])
    answer = ask(desk, "List my projects before suggesting a new clip level.")
    assert "Corrections desk" in answer["details"] and answer["intro"] == "I cannot set that field."
    assert "hidden" not in str(answer) and "token" not in answer
    final = log[-1][0]
    assert final["evidence"]["code"] == "turn_limit" and [r["code"] for r in final["rejected"]] == ["unknown_field"] * 2


@pytest.mark.parametrize("step,lang,code", [
    (dict(op="unsupported_private_operation"), "en", "unavailable_tool"),
    (dict(op="timeline_clip", private="secret"), "zh", "unknown_field"),
])
def test_unavailable_tool_or_field_names_the_problem_without_echoing_inputs(desk, model, step, lang, code):
    queue, log = model
    queue.extend([plan(step), plan(step), dict(kind="reply", text="That is not available here.")])
    card = ask(desk, "Pan right", lang=lang)
    assert "private" not in str(card) and "secret" not in str(card) and "token" not in card
    # The model saw its own call beside the refusal.
    refused, = log[1][0]["rejected"]
    assert refused["nothing_ran"] and refused["status"] == "invalid" and refused["code"] == code
    assert refused["calls"] == [step]
    # The same refused call twice ends tool use. The limit is a result; the model answers in words.
    final = log[2][0]
    assert len(log) == 3 and final["evidence"]["code"] == "turn_limit" and final["tools"] == {}
    assert len(final["rejected"]) == 2 and card["detail"] == "That is not available here."


def test_inspections_inform_next_step_without_becoming_approvals(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([inspect("list_projects"), inspect("project_licenses"),
                  plan(dict(op="timeline_clip", gain_db=-2)), KEEP])
    card = ask(desk, "Check available projects and this project's usage limits. Turn the selected clip down by 2 dB.")
    first = log[0][0]["tools"]
    assert set(first["inspect"]["operations"]) == {key for key, op in first["plan"]["operations"].items() if op.get("read_only")}
    assert [o["query"]["step"]["op"] for o in log[2][0]["observations"]] == ["list_projects", "project_licenses"]
    assert "Corrections desk" in str(log[1][0]["observations"])
    assert len(card["checked"]) == 2 and card["token"] and stamp(desk) == before
    done = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -2
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_ordinary_provider_can_inspect_and_continue_in_mandarin(desk, studio, local):
    queue, log = local
    queue.extend(["inspect", "chapter_tracks", {}, "reply", "目前没有背景轨道。"])
    card = book(desk, studio, "检查这章的背景轨道再给个建议。", lang="zh", line=None)
    assert card["checked"] == ["Chapter tracks"]
    assert card["action"] == "discussion" and "token" not in card
    result = json.loads(log[-1][1].splitlines()[-1])["observations"][0]
    assert result["source"] == "inspect" and "0 条轨道" in result["detail"]


def test_register_once_to_inspect_and_filter_private_results(desk, model):
    class Page(Args):
        first: int = Field(ge=1)

    @desk.service.actions.action("show_pages", Page, group="library", description="Read catalog.", read_only=True)
    def read(chat, steps):
        return dict(action="show_pages", title="Catalog", detail="Page 2", details=["Ready", "/Users/private/source.wav",
                    "https://private.invalid", {"api_key": "secret"}, "token: private", *["x" * 500] * 65],
                    links=[{"target": "private"}], state={"session": "private"})

    queue, log = model
    queue.extend([inspect("show_pages", first=2), dict(kind="reply", text="Ready.")])
    card = ask(desk, "What is on the next page?")
    facts = log[-1][0]["observations"][0]
    assert "private" not in json.dumps(facts) and "secret" not in json.dumps(facts)
    assert facts["details"][0] == "Ready" and facts["partial"] and len(str(facts)) < 4400
    assert "token" not in card


@pytest.mark.parametrize("op", ["delete_clip", "timeline_clip", "missing", "list_banks"])
def test_inspect_cannot_call_an_edit_or_an_out_of_scope_tool(desk, model, op):
    queue, log = model
    before = stamp(desk)
    queue.extend([inspect(op), inspect(op), dict(kind="reply", text="I can only read settings here.")])
    card = ask(desk, "Read the current settings.")
    assert len(log) == 3 and "token" not in card and stamp(desk) == before
    assert log[1][0]["rejected"][0]["status"] == "invalid" and log[2][0]["evidence"]["code"] == "turn_limit"


@pytest.mark.parametrize("first", [inspect("list_projects"), plan("list_projects")])
def test_inspection_evidence_expires_when_the_selection_changes(desk, monkeypatch, first):
    calls = []

    def respond(self, frame, schema):
        calls.append(frame)
        if len(calls) == 1:
            return first
        saved = desk.store.load(desk.p.id)
        saved.clip("c1").gain_db = -8
        desk.store.save(saved)
        return plan(dict(op="timeline_clip", gain_db=3))

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", respond)
    answer = ask(desk, "Check my projects before boosting this clip.")
    assert answer["action"] == "clarify" and "token" not in answer
    assert "Corrections desk" not in answer.get("details", ())
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -8


@pytest.mark.parametrize("bad,code", [
    (dict(pan=75), "less_than_equal"),
    ({}, "change_at_least_one"),
    (dict(pan="/Users/secret/fake.wav"), "float_type"),
])
def test_public_argument_error_returns_to_the_model_before_approval(desk, model, bad, code):
    queue, log = model
    original = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", **bad)), plan(dict(op="timeline_clip", pan=-.75)), KEEP])
    card = ask(desk, "把这个片段的声像调到左边75%。", lang="zh")
    frame = log[1][0]
    refused, = frame["rejected"]
    assert refused["status"] == "invalid" and refused["nothing_ran"] and refused["issues"][0]["code"] == code
    assert refused["calls"] == [dict(op="timeline_clip", **bad)]
    # No scoped retry: the model keeps its full menu.
    assert frame["tools"] == log[0][0]["tools"]
    assert card["token"] and stamp(desk) == original
    done = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").pan == -.75
    act(desk, done, undo=True)
    assert stamp(desk) == original


def test_repeating_an_invalid_call_ends_tool_use_with_a_visible_limit(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", pan=11))] * 3)
    card = ask(desk, "Move the sound a little to the right.")
    assert "token" not in card and stamp(desk) == before
    # The third queued call is never offered tools: the final decision is words only.
    final = log[2][0]
    assert len(log) == 3 and final["tools"] == {} and final["evidence"]["code"] == "turn_limit"
    assert [r["issues"][0]["field"] for r in final["rejected"]] == ["pan", "pan"]


@pytest.mark.parametrize("retry", [
    plan("delete_clip"), plan(dict(op="timeline_clip", pan=.2), dict(op="timeline_clip", gain_db=-3)),
])
def test_another_proposal_after_an_invalid_call_is_checked_again_and_needs_approval(desk, model, retry):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", pan=11)), retry, KEEP])
    card = ask(desk, "Move the sound a little to the right.")
    assert log[1][0]["rejected"][0]["issues"][0]["field"] == "pan"
    assert card["token"] and "first proposal was blocked" in card["warning"] and stamp(desk) == before


def test_a_read_after_an_invalid_call_informs_the_answer_without_an_edit(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", pan=11)), inspect("list_projects"), KEEP])
    card = ask(desk, "Move the sound a little to the right.")
    assert "token" not in card and card["checked"] and stamp(desk) == before
    assert log[2][0]["rejected"][0]["status"] == "invalid" and log[2][0]["observations"]


def test_unknown_or_hidden_fields_in_any_step_are_refused_without_an_echo(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", pan=15), dict(op="timeline_track", path="hidden.wav"))] * 2
                 + [dict(kind="reply", text="I could not set those.")])
    card = ask(desk, "Set pan and track level.")
    assert len(log) == 3 and "token" not in card and "hidden" not in str(card)
    # The whole group is refused. Problems name registered fields; the calls are the model's own.
    refused = log[1][0]["rejected"][0]
    assert refused["code"] == "unknown_field" and refused["calls"][1] == dict(op="timeline_track", path="hidden.wav")
    clip, track = refused["problems"]
    assert "unknown_fields" not in clip and track["unknown_fields"] == ["path"] and "path" not in track["allowed_fields"]


def test_a_refused_call_can_be_followed_by_a_valid_proposal(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", pan=.2, path="hidden.wav")), plan(dict(op="timeline_clip", pan=.2)), KEEP])
    card = ask(desk, "Pan this clip a little to the right.")
    assert card["token"] and stamp(desk) == before
    assert "rejected" not in log[0][0] and len(log[1][0]["rejected"]) == 1
    assert log[1][0]["tools"] == log[0][0]["tools"]


def test_chat_adapter_receives_field_feedback_too(desk, local):
    queue, log = local
    # The refusal returns to the whole adapter: it routes, chooses and fills the call again.
    queue.extend(["plan", "timeline_clip", {"steps": ["timeline_clip"]}, ["pan"], {"pan": 33},
                  "plan", "timeline_clip", {"steps": ["timeline_clip"]}, ["pan"], {"pan": .33}, "keep"])
    card = ask(desk, "Pan this clip 33% right.")
    assert card["token"]
    assert any("less_than_equal" in prompt for _, prompt in log)


@pytest.mark.parametrize("repeat", [True, False])
def test_read_then_edit_in_one_model_response_runs_the_reads_and_returns_the_edit_unrun(desk, model, repeat):
    queue, log = model
    before = stamp(desk)
    edit = dict(op="timeline_clip", gain_db=-4)
    combined = plan("list_projects", "project_licenses", edit)
    queue.extend([combined, combined if repeat else plan(edit)])
    card = ask(desk, "请先查看项目和许可，然后把这个片段的音量调到 -4 分贝。", lang="zh")
    second = log[1][0]
    assert len(second["observations"]) == len(card["checked"]) == 2
    waiting, = second["rejected"]
    assert waiting["code"] == "awaiting_reads" and waiting["status"] == "interrupted" and waiting["calls"] == [edit]
    assert waiting["after_reads"] == 2
    # Repeating the reads with unchanged results means the edit was chosen on current data.
    assert len(log) == 2 and card["token"] and stamp(desk) == before
    done = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -4
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_reads_can_disqualify_the_tentative_edit(desk, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan("project_licenses", dict(op="timeline_clip", pan=.2)),
                  dict(kind="clarify", text="Which rights apply to this recording?")])
    card = ask(desk, "Check the rights and pan right if everything is cleared.")
    assert "token" not in card and card["action"] == "clarify"
    assert len(log) == 2 and stamp(desk) == before


def test_chat_can_request_multiple_records_then_continue(desk, local):
    queue, log = local
    queue.extend(["plan", "plan", {"steps": ["project_licenses", "list_projects"]},
                  "reply", "These are the projects you can review."])
    card = ask(desk, "Check this project's rights, then list my projects.")
    assert len(card["checked"]) == 2 and card["action"] == "discussion" and "token" not in card
    assert "observations" in log[-1][1]


@pytest.mark.parametrize("request_text", [
    "Read the chapter first. Add sound effects only where the story calls for them. Keep the music and narration untouched.",
    "First, check the plot. Then add appropriate effects.",
    "Review this chapter first, then add sound effects.",
])
def test_ordering_steps_does_not_narrow_the_default_chapter(desk, studio, model, request_text):
    queue, _ = model
    queue.append(plan(dict(op="score", layers=["effects"])))
    result = book(desk, studio, request_text, line=None)
    assert "token" in result and "1–4" in result["detail"], result


def advance(desk, card, *, status=200, **changes):
    context = dict(workspace="timeline", project=desk.p.id, clip="c1", lang="en")
    context.update(changes)
    result = desk.client.post("/api/assistant/advance", json=dict(turn=card["turn"], context=context))
    assert result.status_code == status, result.text
    return result.json()


@pytest.mark.parametrize("when", ["changed", "model", "followup"])
def test_next_step_is_bound_to_the_same_request_model_and_revision(desk, model, monkeypatch, when):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", pan=.24), dict(op="mix", gain_db=-2)))
    first = ask(desk, "Pan this clip slightly right. Then lower it by 2 dB.")
    card = act(desk, first)
    assert card["canAdvance"]
    if when == "changed":
        desk.store.change_clip(desk.p.id, "c1", pan=-.9)
    elif when == "model":
        monkeypatch.setattr("kakapo.llm.selection_identity", lambda: ("plugin", "other"))
    else:
        queue.append(dict(kind="reply", text="Sure."))
        ask(desk, "Forget this.", previous=card)
    before = stamp(desk)
    advance(desk, card, status=409)
    assert stamp(desk) == before


@pytest.mark.parametrize("change", ["pending", "unrelated"])
def test_only_pending_tool_contracts_are_pinned_across_approvals(desk, model, change):
    from kakapo.studio.conversation.planning import Operation

    menu = {"next_step": "Inspect the output"}
    prepared = []

    def prepare(chat, steps):
        prepared.append(steps)
        return dict(action="report", title="Ready", detail="No changes")

    @desk.service.actions.provider("test", scope="clip")
    def tools(chat):
        return {name: Operation(description, Args, prepare, read_only=True) for name, description in menu.items()}

    queue, _ = model
    # The model keeps its planned next step when asked after the first approval.
    queue.extend([plan(dict(op="timeline_clip", pan=.2), "next_step"), plan("next_step"), KEEP])
    original = stamp(desk)
    first = ask(desk, "Pan this slightly right then inspect it.")
    if change == "pending":
        menu["next_step"] = "A different plugin report"
    else:
        menu["other"] = "An unrelated report"
    receipt = act(desk, first)
    assert receipt["canAdvance"] and not prepared
    advance(desk, receipt, status=409 if change == "pending" else 200)
    assert bool(prepared) == (change == "unrelated")
    act(desk, receipt, undo=True)
    assert stamp(desk) == original


def test_separate_approvals_keep_undo_and_never_execute_the_next_action(desk, model):
    queue, _ = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", gain_db=-5), dict(op="mix", pan=.2)),
                  plan(dict(op="mix", pan=.2)), KEEP, KEEP])
    first = ask(desk, "Set this clip to -5 dB. Then pan it 20% right.")
    assert first["token"] and first["remaining"] and not first.get("canAdvance")
    assert stamp(desk) == before
    advance(desk, first, status=409)
    receipt = act(desk, first)
    assert receipt["canAdvance"] and receipt["undo"]
    after_first = stamp(desk)
    assert desk.store.load(desk.p.id).clip("c1").pan == -.2
    second = advance(desk, receipt)
    assert second["token"] and second["undo"] and stamp(desk) == after_first
    preview = act(desk, second)
    assert preview["token"] and preview["audio"] and preview["undo"] and stamp(desk) == after_first
    second_done = act(desk, preview)
    assert desk.store.load(desk.p.id).clip("c1").pan == .2
    restored = act(desk, second_done, undo=True)
    assert restored["undo"] and stamp(desk) == after_first
    act(desk, restored, undo=True)
    assert stamp(desk) == before
    act(desk, receipt, undo=True, status=409)


def test_a_malformed_later_action_never_stages_the_first(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", gain_db=-5), dict(op="mix", clip="c2"))] * 2
                 + [dict(kind="reply", text="I could not prepare that.")])
    before = stamp(desk)
    result = ask(desk, "Set this clip to -5 dB and pan it right.")
    assert len(log) == 3 and log[2][0]["evidence"]["code"] == "turn_limit" and "token" not in result and not result.get("canAdvance") and stamp(desk) == before


def test_unavailable_prerequisite_cannot_be_treated_as_a_clearance(desk, model):
    @desk.service.actions.action("read_terms", description="Read usage terms", read_only=True, group="library")
    def unavailable(chat, steps):
        raise OSError("/Users/private/missing")

    queue, log = model
    queue.extend([plan("read_terms", dict(op="timeline_clip", pan=.2)), dict(kind="reply", text="No results.")])
    answer = ask(desk, "Read the terms, then pan this layer if allowed.")
    assert not answer.get("canAdvance") and "token" not in answer
    assert "pending_proposal" not in log[1][0] and "private/missing" not in str(log)
    assert "inspect" in log[1][0]["tools"] and log[1][0]["observations"][0]["status"] == "failed"


def test_undoing_before_the_second_approval_invalidates_that_preview(desk, model):
    queue, _ = model
    before = stamp(desk)
    queue.extend([plan(dict(op="timeline_clip", pan=.1), dict(op="mix", gain_db=-2)),
                  plan(dict(op="mix", gain_db=-2)), KEEP, KEEP])
    first = ask(desk, "Pan slightly right then lower this clip by 2 dB.")
    receipt = act(desk, first)
    preview = act(desk, advance(desk, receipt))
    assert preview["undo"] and preview["token"]
    act(desk, preview, undo=True)
    act(desk, preview, status=409)
    assert stamp(desk) == before


def test_ordinary_chat_can_keep_all_valid_groups(desk, local):
    queue, _ = local
    before = stamp(desk)
    queue.extend(["plan", "plan", {"steps": ["timeline_clip", "mix"]}, "separate",
                  {"fields": ["timeline_clip.pan", "mix.gain_db"]}, {"pan": .2}, {"gain_db": -1}, "keep"])
    first = ask(desk, "Pan 20% right then lower it by 1 dB.")
    assert first["token"] and first["remaining"] and stamp(desk) == before
    done = act(desk, first)
    assert done["canAdvance"] and desk.store.load(desk.p.id).clip("c1").pan == .2
    act(desk, done, undo=True)
    advance(desk, done, status=409)
    assert stamp(desk) == before
